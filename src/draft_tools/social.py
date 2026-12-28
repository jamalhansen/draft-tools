"""Tell Bluesky about a post, in the owner's own words: the question that closes that week's letter.

Nothing here writes words. The text is the letter's closing question, the post's description, or
whatever is passed in. The link gets a card with the page's own title, description and picture.
"""

import html
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

PDS = "https://bsky.social/xrpc"
PUBLIC = "https://public.api.bsky.app/xrpc"
HANDLE = "jamalhansen.bsky.social"  # the only account this posts from
KEYCHAIN = "bluesky"  # Keychain item: account = handle, password = app password. The environment wins.
LIMIT = 300  # Bluesky's length limit for a post
THUMB_BYTES = 976_000  # Bluesky refuses a bigger picture
SIGN_OFF = re.compile(r"^-\s*\w+\s*$")
META = re.compile(r"<meta\s[^>]*>", re.IGNORECASE)
ATTR = re.compile(r"""([\w:-]+)\s*=\s*(["'])(.*?)\2""", re.DOTALL)


@dataclass(frozen=True)
class Card:
    title: str
    description: str
    image: str


def closing_question(body: str) -> str:
    """The last paragraph before the sign-off. Empty while it is still a placeholder or a link."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    while paragraphs and SIGN_OFF.match(paragraphs[-1]):
        paragraphs.pop()
    if not paragraphs:
        return ""
    last = " ".join(paragraphs[-1].split())
    return "" if last.startswith((">", "[", "#", "!")) else last


def tagged(url: str, source: str, campaign: str) -> str:
    """The address with tags, so Plausible shows which service and which post sent a visitor."""
    parts = urlsplit(url)
    tags = f"utm_source={source}&utm_medium=social&utm_campaign={campaign}"
    return urlunsplit(parts._replace(query=f"{parts.query}&{tags}" if parts.query else tags))


def shown(url: str) -> str:
    """How the link reads in the post: no https://, no tags."""
    parts = urlsplit(url)
    return f"{parts.hostname or ''}{parts.path}"


def post_text(words: str, url: str) -> str:
    return f"{words.strip()}\n\n{shown(url)}"


def page_card(url: str, page: str) -> Card:
    """Title, description and picture as the page itself gives them to link previews."""
    found: dict[str, str] = {}
    for tag in META.findall(page):
        attrs = {m[1].lower(): html.unescape(m[3]) for m in ATTR.finditer(tag)}
        name = (attrs.get("property") or attrs.get("name") or "").lower()
        if name and "content" in attrs:
            found.setdefault(name, attrs["content"].strip())
    image = found.get("og:image", "")
    return Card(
        found.get("og:title", ""),
        found.get("og:description") or found.get("description", ""),
        urljoin(url, image) if image else "",
    )


def record(
    words: str, url: str, campaign: str, card: Card, thumb: dict[str, Any] | None, now: datetime
) -> dict[str, Any]:
    """The Bluesky post: the words, the link made clickable, and the card under it."""
    text = post_text(words, url)
    link = tagged(url, "bluesky", campaign)
    start = len(text.encode()) - len(shown(url).encode())
    external: dict[str, Any] = {"uri": link, "title": card.title, "description": card.description}
    if thumb:
        external["thumb"] = thumb
    return {
        "$type": "app.bsky.feed.post",
        "text": text,
        "createdAt": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "langs": ["en"],
        "facets": [
            {
                "index": {"byteStart": start, "byteEnd": len(text.encode())},
                "features": [{"$type": "app.bsky.richtext.facet#link", "uri": link}],
            }
        ],
        "embed": {"$type": "app.bsky.embed.external", "external": external},
    }


def links_in(feed: dict[str, Any]) -> list[str]:
    """Every address the account's recent posts link to, without tags."""
    out: list[str] = []
    for item in feed.get("feed") or []:
        rec = (item.get("post") or {}).get("record") or {}
        uris = [str(((rec.get("embed") or {}).get("external") or {}).get("uri") or "")]
        for facet in rec.get("facets") or []:
            uris += [str(f.get("uri") or "") for f in facet.get("features") or []]
        out += [urlunsplit(urlsplit(u)._replace(query="", fragment="")) for u in uris if u]
    return out


def already_posted(url: str, feed: dict[str, Any]) -> bool:
    return url.rstrip("/") in {u.rstrip("/") for u in links_in(feed)}


def credentials() -> tuple[str, str]:
    """(handle, app password) from the environment, otherwise from the Keychain. Empty strings when missing."""
    handle = os.environ.get("BLUESKY_HANDLE", "").strip()
    password = os.environ.get("BLUESKY_APP_PASSWORD", "").strip()
    if handle and password:
        return handle, password
    found = subprocess.run(
        ["security", "find-generic-password", "-s", KEYCHAIN, "-g"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    account = re.search(r'"acct"<blob>="([^"]+)"', found.stdout)
    secret = re.search(r'^password: "(.*)"$', found.stderr, re.MULTILINE)
    return (account.group(1), secret.group(1)) if account and secret else ("", "")


def request(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None, timeout: int = 30) -> bytes:
    """One HTTP call. Raises RuntimeError with the answer when it fails."""
    asked = urllib.request.Request(url, data=data, headers={"User-Agent": "draft-tools", **(headers or {})})
    try:
        with urllib.request.urlopen(asked, timeout=timeout) as answer:
            return answer.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(
            f"{urlsplit(url).hostname} answered {e.code}: {e.read().decode(errors='replace')[:200]}"
        ) from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"Could not reach {urlsplit(url).hostname}: {e}") from e


def recent_feed(handle: str) -> dict[str, Any]:
    return json.loads(request(f"{PUBLIC}/app.bsky.feed.getAuthorFeed?actor={handle}&limit=50"))


def send(rec: dict[str, Any], image: bytes | None, image_type: str, handle: str, password: str) -> str:
    """Post it. Returns the post's address on bsky.app."""
    as_json = {"Content-Type": "application/json"}
    login = json.dumps({"identifier": handle, "password": password}).encode()
    session = json.loads(request(f"{PDS}/com.atproto.server.createSession", data=login, headers=as_json))
    auth = {"Authorization": f"Bearer {session['accessJwt']}"}
    if image:
        blob = json.loads(
            request(f"{PDS}/com.atproto.repo.uploadBlob", data=image, headers={**auth, "Content-Type": image_type})
        )
        rec["embed"]["external"]["thumb"] = blob["blob"]
    body = json.dumps({"repo": session["did"], "collection": "app.bsky.feed.post", "record": rec}).encode()
    made = json.loads(request(f"{PDS}/com.atproto.repo.createRecord", data=body, headers={**auth, **as_json}))
    return f"https://bsky.app/profile/{handle}/post/{str(made['uri']).rsplit('/', 1)[-1]}"


def image_type(url: str) -> str:
    return "image/png" if urlsplit(url).path.lower().endswith(".png") else "image/jpeg"

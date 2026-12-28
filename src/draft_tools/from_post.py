"""Turn a published blog post into the starting note for that week's letter.

The note embeds the post instead of copying it, so there is one copy of the post's words. When a letter
command runs, the embed becomes the post with its links made absolute. The owner's words are never
written here: where they belong there is a placeholder that `letter check` stops on.
"""

import json
import re
import struct
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urljoin

from local_first_common.obsidian import parse_frontmatter_text

from .outline import FENCE

WEEK = 7
# A todo callout is already a STOP line in vale/styles/Leftovers, so no rule of its own is needed.
OPENING = "> [!todo] Replace this line with three lines of your own."
QUESTION = "> [!todo] Replace this line with one question to reply to."
SPOKEN = "What you said for this letter, word for word. Use it for the opening and the question, then delete this box:"
FOR_LETTER = re.compile(r"^## For the letter[^\n]*\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)

CODE_SPAN = re.compile(r"(`[^`\n]*`)")
COMMENT = re.compile(r"<!--.*?-->|%%.*?%%", re.DOTALL)
SOCIAL = re.compile(r"\{\{[<%]\s*social-embed\s[^}]*?url=\"([^\"]+)\"[^}]*\}\}")
SHORTCODE = re.compile(r"\{\{[<%].*?[%>]\}\}")
EMBED = re.compile(r"!\[\[([^\]|]+)(?:\|([^\]]*))?\]\]")
WIKILINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]*))?\]\]")
CALLOUT = re.compile(r"^(>\s*)\[!(\w+)\][+-]?[ \t]*(.*)$")
# The address part of [text](address "title") and ![alt](address).
TARGET = re.compile(r"(!?)(\[(?:[^\[\]]|\[[^\]]*\])*\]\()(<[^>\n]+>|[^)\s]+)")
REFERENCE = re.compile(r"^(\s{0,3}\[[^\]^]+\]:\s+)(\S+)")
HTML_SRC = re.compile(r"""\b(src|href)=(["'])(.*?)\2""")


@dataclass(frozen=True)
class Post:
    path: Path
    slug: str
    title: str
    description: str
    day: date
    url: str
    cover: str
    cover_alt: str
    body: str


def _date(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def published_posts(blog_dir: Path, site: str) -> list[Post]:
    """Every published post under posts/ and series/, newest first."""
    found: list[Post] = []
    for path in sorted([*blog_dir.glob("posts/**/*.md"), *blog_dir.glob("series/**/*.md")]):
        if path.name.endswith("-working.md") or path.name.lower() in ("promo.md", "readme.md", "index.md"):
            continue
        fm, body = parse_frontmatter_text(path.read_text(encoding="utf-8"))
        day = _date(fm.get("published_date"))
        if day is None or fm.get("status") != "published" or "[[Blog Post]]" not in str(fm.get("category") or ""):
            continue
        canonical = str(fm.get("canonical_url") or "").strip()
        slug = str(fm.get("slug") or "").strip() or canonical.rstrip("/").rsplit("/", 1)[-1] or path.stem
        raw: Any = fm.get("cover")
        cover: dict[str, Any] = raw if isinstance(raw, dict) else {}
        found.append(
            Post(
                path,
                slug,
                str(fm.get("title") or path.stem).strip(),
                str(fm.get("description") or fm.get("summary") or "").strip(),
                day,
                canonical.rstrip("/") + "/" if canonical else f"{site}/blog/{slug}/",
                str(cover.get("image") or fm.get("image") or "").strip(),
                str(cover.get("alt") or fm.get("alt") or "").strip(),
                body,
            )
        )
    return sorted(found, key=lambda p: (p.day, p.path.as_posix()), reverse=True)


def this_week(posts: list[Post], today: date) -> list[Post]:
    """Posts dated in the seven days ending today. A post scheduled for later is not out yet."""
    return [p for p in posts if today - timedelta(days=WEEK) < p.day <= today]


def _bundle_name(name: str, post: Post, content: Path | None) -> str:
    """The name the site has the image under.

    The post's page folder in the site repo says so. Without one, go by obsidian-hugo-bridge's rule:
    a PNG with no transparency ships as JPEG. Posts published before that rule kept their PNGs.
    """
    jpeg = str(Path(name).with_suffix(".jpg"))
    # Folders are the slug, with the series position in front of it in a series ("04-<slug>").
    pattern = re.compile(rf"(?:\d+\w?-)?{re.escape(post.slug)}")
    bundles = content.rglob(f"*{post.slug}") if content and content.is_dir() else []
    for bundle in (b for b in bundles if pattern.fullmatch(b.name)):
        for candidate in (name, jpeg):
            if (bundle / candidate).is_file():
                return candidate
    folder = post.path.parent
    source = folder / name
    if source.suffix.lower() != ".png" or not source.is_file():
        return name
    data = source.read_bytes()
    if len(data) < 26 or not data.startswith(b"\x89PNG"):
        return name
    colour_type = struct.unpack(">B", data[25:26])[0]
    if colour_type in (4, 6) or b"tRNS" in data.split(b"IDAT", 1)[0]:
        return name
    return jpeg


def _absolute(address: str, post: Post, site: str, content: Path | None, *, image: bool = False) -> str:
    address = address.strip("<>")
    if re.match(r"[a-z][a-z0-9+.-]*:|//", address, re.IGNORECASE):
        return address
    if address.startswith("/"):
        return urljoin(site, address)
    if address.startswith("#"):
        return post.url + address
    if image:
        address = _bundle_name(unquote(address), post, content)
    return urljoin(post.url, quote(address, safe="/%#?=&"))


def _outside_code(body: str, change: Callable[[str], str]) -> str:
    """Apply `change` to everything but fenced blocks and inline code."""
    out: list[str] = []
    prose: list[str] = []
    in_fence = False

    def flush() -> None:
        if prose:
            # Comments can run over several lines, so they are removed from the whole stretch at once.
            parts = CODE_SPAN.split(COMMENT.sub("", "\n".join(prose)))
            out.append("".join(p if i % 2 else change(p) for i, p in enumerate(parts)))
            prose.clear()

    for line in body.split("\n"):
        if FENCE.match(line):
            flush()
            in_fence = not in_fence
            out.append(line)
        elif in_fence:
            out.append(line)
        else:
            prose.append(line)
    flush()
    return "\n".join(out)


def email_body(post: Post, site: str, content: Path | None = None) -> str:
    """The post's Markdown, changed only as far as an email needs."""

    def target(m: re.Match[str]) -> str:
        return m[1] + m[2] + _absolute(m[3], post, site, content, image=bool(m[1]))

    def line_changes(line: str) -> str:
        line = CALLOUT.sub(lambda m: f"{m[1]}**{m[3] or m[2].capitalize()}**", line)
        return REFERENCE.sub(lambda m: m[1] + _absolute(m[2], post, site, content), line)

    def change(text: str) -> str:
        text = SOCIAL.sub(lambda m: f"[{m[1]}]({m[1]})", text)
        text = SHORTCODE.sub("", text)
        text = EMBED.sub(lambda m: f"![{m[2] or ''}](<{m[1]}>)", text)
        text = WIKILINK.sub(lambda m: m[2] or m[1].split("#")[0], text)
        text = TARGET.sub(target, text)
        text = HTML_SRC.sub(
            lambda m: f"{m[1]}={m[2]}{_absolute(m[3], post, site, content, image=m[1] == 'src')}{m[2]}", text
        )
        return "\n".join(line_changes(line) for line in text.split("\n"))

    return re.sub(r"\n{3,}", "\n\n", _outside_code(post.body, change)).strip()


def post_block(post: Post, site: str, content: Path | None = None) -> str:
    """What stands in the email where the letter note embeds the post: cover, the post, a link to it."""
    cover = ""
    if post.cover:
        alt = post.cover_alt.replace("[", "(").replace("]", ")")
        cover = f"![{alt}]({_absolute(post.cover, post, site, content, image=True)})\n\n"
    return f"{cover}{email_body(post, site, content)}\n\n[Read this on the site]({post.url})"


def spoken_for_letter(working: Path) -> str:
    """What he said for this week's letter: the `## For the letter` section of the letter's working file.

    The queue job saves it there, word for word, from the weekly two-question recording. Empty when there is none.
    """
    if not working.is_file():
        return ""
    found = FOR_LETTER.search(working.read_text(encoding="utf-8"))
    return found[1].strip() if found else ""


def letter_note(post: Post, today: date, spoken: str = "") -> str:
    """The whole letter note: frontmatter, two placeholders around an embed of the post, and the sign-off.

    The post is not copied. Obsidian shows it in place, and the letter commands read it when they run.
    """
    # JSON strings are valid YAML, so quotes and colons in a title need no care.
    fields = {
        "title": json.dumps(post.title, ensure_ascii=False),
        "subtitle": json.dumps(post.description, ensure_ascii=False),
        "category": "'[[Newsletter]]'",
        "status": "draft",
        "created": today.isoformat(),
        "published_date": "",
        "canonical_url": "''",
        "from_post": post.slug,
    }
    head = "".join(f"{key}: {value}".rstrip() + "\n" for key, value in fields.items())
    # His own words from the recording, inside the todo callout, so the letter cannot go out until he has used them.
    said = "".join(f"> {line}".rstrip() + "\n" for line in [SPOKEN, *spoken.splitlines()]) if spoken else ""
    return f"---\n{head}tags:\n- newsletter\n---\n{OPENING}\n{said}\n![[{post.path.stem}]]\n\n{QUESTION}\n\n-Jamal\n"

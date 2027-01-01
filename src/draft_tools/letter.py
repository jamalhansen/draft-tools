"""letter: start one from a post, check it, preview it, hand it to Buttondown, and file it once it is sent."""

import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import typer
from local_first_common.cli import dry_run_option
from local_first_common.config import get_setting
from local_first_common.http import fetch_url
from local_first_common.obsidian import parse_frontmatter, parse_frontmatter_text
from local_first_common.tracking import timed_run
from markdown_it import MarkdownIt

from . import social as bluesky
from .from_post import Post, _outside_code, letter_note, post_block, published_posts, spoken_for_letter, this_week
from .outline import parse_note, set_frontmatter_value
from .prose import TOOL, CheckError, Finding, check_text, report
from .save import save

VAULT = "~/vaults/BrainSync"
SITE = "https://buttondown.com/wronginpublic"
EDITOR = "https://buttondown.com/emails/new"
API = "https://api.buttondown.com/v1/emails"
KEYCHAIN = "buttondown"  # the Keychain item that holds the API key; BUTTONDOWN_API_KEY wins if set
TEST_MAILBOX = "tldr-feed"  # the Keychain item whose account is the feed mailbox, where --test goes
BLOG = "https://jamalhansen.com"
SITE_REPO = "~/projects/jamalhansen.com"
SEND_ZONE = "America/Chicago"
SEND_TIME = "10:00"  # the letter goes out at this time, in SEND_ZONE
SEND_WEEKDAY = 4  # Friday; Monday is 0
FIRST_LETTER = date(2026, 3, 1)  # pages before this are the old SQL emails, which have no letter note
IMAGE = re.compile(r"!\[[^\]\n]*\]\((?!https?:)([^)\n]+)\)")
INLINE_LINK = re.compile(r"(?<!!)(\[[^\]\n]*\]\()([^)\s]+)(\))")
LIST_START = re.compile(r"(?:[-*+]|1[.)])[ \t]+\S")
FENCE_MARK = re.compile(r" {0,3}(`{3,}|~{3,})")
POST_EMBED = re.compile(r"^!\[\[([^\]|#\n]+)\]\][ \t]*$", re.MULTILINE)
LINK_DEFINITION = re.compile(r"^(\[[^\]\n]+\]:[ \t]+)(\S+)", re.MULTILINE)

PAGE = """<!doctype html><meta charset="utf-8"><base href="{base}"><title>{title}</title>
<style>body{{font:17px/1.6 Georgia,serif;max-width:600px;margin:2rem auto;padding:0 1rem;color:#222}}
header{{font-family:-apple-system,sans-serif;border-bottom:1px solid #ccc;margin-bottom:1.5rem}}
h1{{font-size:1.5rem;margin:0}}header p{{color:#666;margin:.3rem 0 1rem}}img{{max-width:100%}}
pre{{background:#f4f4f4;padding:.8rem;overflow:auto;font-size:14px}}hr{{border:0;border-top:1px solid #ccc}}</style>
<header><h1>{title}</h1><p>{subtitle}</p></header>
{body}"""

app = typer.Typer(help=__doc__, no_args_is_help=True)


@dataclass(frozen=True)
class Letter:
    path: Path
    title: str
    subtitle: str
    status: str
    published_date: str
    canonical_url: str


def newsletter_dir() -> Path:
    return Path(get_setting(TOOL, "vault", default=VAULT)).expanduser() / "newsletter"


def blog_dir() -> Path:
    return newsletter_dir().parent / "blog"


def site_content() -> Path:
    """The site repo's pages, which show what each published image is called."""
    return Path(get_setting(TOOL, "site_repo", default=SITE_REPO)).expanduser() / "content" / "blog"


def slugify(title: str) -> str:
    """A title in lower case with hyphens: "I'm trying" becomes "i-m-trying". Titles are compared this way."""
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def letters(root: Path) -> list[Letter]:
    found: list[Letter] = []
    for path in sorted(root.rglob("*.md")):
        fm = parse_frontmatter(path)
        if "[[Newsletter]]" not in str(fm.get("category") or "") or not fm.get("title"):
            continue

        def value(key: str, fm: dict = fm) -> str:
            return str(fm.get(key) or "").strip()

        found.append(
            Letter(
                path,
                value("title"),
                value("subtitle"),
                value("status"),
                value("published_date"),
                value("canonical_url"),
            )
        )
    return found


def find_letter(name: str | None) -> Letter:
    """By path, or by any part of its title or file name. No name: the only draft."""
    if name and Path(name).expanduser().is_file():
        want = Path(name).expanduser().resolve()
        hits = [x for x in letters(want.parent) if x.path.resolve() == want]
    elif name:
        key = slugify(name)
        everything = letters(newsletter_dir())
        hits = [x for x in everything if key in (slugify(x.title), x.path.stem)]
        hits = hits or [x for x in everything if key in slugify(x.title) or key in x.path.stem]
    else:
        hits = [x for x in letters(newsletter_dir()) if x.status == "draft"]
    if len(hits) == 1:
        return hits[0]
    what = f"matching '{name}'" if name else "in draft"
    typer.echo(f"{len(hits) or 'No'} letters {what}." + (" Name one:" if hits else ""), err=True)
    for x in hits:
        typer.echo(f"  {x.path.stem}", err=True)
    raise typer.Exit(2)


def whole(text: str) -> tuple[str, int, int]:
    """The note's text with its embedded post written out, as the email will have it.

    Also the embed's line in the note and how many lines writing it out added, both 0 when the note
    embeds no published post. An embed of anything else is left as it is, and `letter check` stops on it.
    """
    if not POST_EMBED.search(text):
        return text, 0, 0
    posts = {p.path.stem: p for p in published_posts(blog_dir(), BLOG)}
    hit = next((m for m in POST_EMBED.finditer(text) if m[1].strip() in posts), None)
    if hit is None:
        return text, 0, 0
    block = post_block(posts[hit[1].strip()], BLOG, site_content())
    return text[: hit.start()] + block + text[hit.end() :], text.count("\n", 0, hit.start()) + 1, block.count("\n")


def letter_text(letter: Letter) -> str:
    return whole(letter.path.read_text(encoding="utf-8"))[0]


def note_lines(findings: list[Finding], at: int, added: int) -> list[Finding]:
    """Findings numbered by the note's own lines: one inside the embedded post is given the embed's line."""
    out: list[Finding] = []
    for f in findings:
        if at and at <= f.line <= at + added:
            f = Finding(at, f.level, f"in the post: {f.message}")
        elif at and f.line > at + added:
            f = Finding(f.line - added, f.level, f.message)
        if f not in out:
            out.append(f)
    return out


def checked(letter: Letter) -> bool:
    """Print the check. True when nothing blocks sending."""
    try:
        full, at, added = whole(letter.path.read_text(encoding="utf-8"))
        text, blocked = report(letter.title, note_lines(check_text(full, "letter"), at, added))
    except CheckError as e:
        typer.echo(f"Not checked: {e}", err=True)
        raise typer.Exit(2) from e
    typer.echo(text)
    return not blocked


def tag_link(href: str, campaign: str) -> str:
    """Mark a link to the blog as coming from this letter, so Plausible can count it.

    Other sites are left alone, and so is a link that already has tags. `/blog/x/` becomes a full address,
    because a letter has no site of its own to be relative to. No campaign, no tags.
    """
    if href.startswith("/") and not href.startswith("//"):
        href = urljoin(BLOG, href)
    url = urlsplit(href)
    if url.scheme not in ("http", "https") or url.hostname not in ("jamalhansen.com", "www.jamalhansen.com"):
        return href
    if not campaign or "utm_" in url.query:
        return href
    tags = f"utm_source=newsletter&utm_medium=email&utm_campaign={campaign}"
    return urlunsplit(url._replace(query=f"{url.query}&{tags}" if url.query else tags))


def render(letter: Letter, *, tagged: bool = True) -> tuple[str, str]:
    """The letter's body as HTML with its blog links tagged, and the Markdown it came from, unchanged."""
    campaign = slugify(letter.path.stem) if tagged else ""
    body = parse_frontmatter_text(letter_text(letter))[1].strip() + "\n"
    md = MarkdownIt("commonmark").enable("table")
    tokens = md.parse(body)
    for token in (child for t in tokens for child in t.children or []):
        if token.type == "link_open":
            token.attrSet("href", tag_link(str(token.attrGet("href") or ""), campaign))
    return md.renderer.render(tokens, md.options, {}), body


def tag_markdown(body: str, campaign: str) -> str:
    """The letter's Markdown with its blog links tagged. Pictures and code are left alone."""

    def change(text: str) -> str:
        text = INLINE_LINK.sub(lambda m: m[1] + tag_link(m[2], campaign) + m[3], text)
        return LINK_DEFINITION.sub(lambda m: m[1] + tag_link(m[2], campaign), text)

    return _outside_code(body, change)


def space_lists(body: str) -> str:
    """A blank line before each list that starts right under a line of text.

    The blog shows those as lists. Buttondown runs them together into one line.
    """
    out: list[str] = []
    fence = ""
    in_list = False
    for line in body.split("\n"):
        mark = FENCE_MARK.match(line)
        if mark and not fence:
            fence = mark[1]
        elif mark and mark[1].startswith(fence):
            fence = ""
        elif not fence:
            if not line.strip():
                in_list = False
            elif LIST_START.match(line):
                if out and out[-1].strip() and not in_list:
                    out.append("")
                in_list = True
        out.append(line)
    return "\n".join(out)


def copy_plain(text: str) -> bool:
    done = subprocess.run(["pbcopy"], input=text, text=True, capture_output=True, timeout=30, check=False)
    return done.returncode == 0


def api_key() -> str:
    """The Buttondown API key from the environment or the Keychain. Empty when there is none."""
    key = os.environ.get("BUTTONDOWN_API_KEY", "").strip()
    if key:
        return key
    found = subprocess.run(
        ["security", "find-generic-password", "-s", KEYCHAIN, "-w"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return found.stdout.strip() if found.returncode == 0 else ""


def test_mailbox() -> str:
    """The feed mailbox's address, read from its Keychain item so it is written nowhere else. Empty when missing."""
    found = subprocess.run(
        ["security", "find-generic-password", "-s", TEST_MAILBOX],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    match = re.search(r'"acct"<blob>="([^"]+)"', found.stdout)
    return match.group(1) if match else ""


def call_api(url: str, key: str, data: dict | None, method: str = "POST") -> dict:
    """Ask Buttondown (POST unless told otherwise). Raises RuntimeError with its answer when it says no."""
    request = urllib.request.Request(
        url,
        data=None if data is None else json.dumps(data).encode(),
        headers={"Authorization": f"Token {key}", "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return json.loads(answer.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Buttondown answered {e.code}: {e.read().decode(errors='replace')[:300]}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Could not reach Buttondown: {e.reason}") from e


def source_post(letter: Letter) -> Post | None:
    """The post this letter came from, or nothing."""
    slug = str(parse_frontmatter(letter.path).get("from_post") or "")
    return next((p for p in published_posts(blog_dir(), BLOG) if slug and p.slug == slug), None)


def original_post(letter: Letter) -> str:
    """The address of the post this letter came from, or nothing."""
    post = source_post(letter)
    return post.url if post else ""


def send_time(post_day: date | None, on: str | None, now: datetime) -> datetime:
    """When a scheduled letter goes out: the day given, otherwise the first send day after the post's day.

    Raises ValueError when there is no day to go by, or the time has passed.
    """
    zone = ZoneInfo(get_setting(TOOL, "send_zone", default=SEND_ZONE))
    hour, minute = (int(x) for x in str(get_setting(TOOL, "send_time", default=SEND_TIME)).split(":"))
    if on:
        day = date.fromisoformat(on)
    elif post_day:
        weekday = int(get_setting(TOOL, "send_weekday", default=SEND_WEEKDAY))
        day = post_day + timedelta(days=(weekday - post_day.weekday() - 1) % 7 + 1)
    else:
        raise ValueError("this letter did not start from a post, so give the day: --on YYYY-MM-DD")
    when = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
    if when <= now:
        raise ValueError(f"{when:%A %Y-%m-%d %H:%M} has passed; give a later day with --on YYYY-MM-DD")
    return when


def scheduled_emails(key: str) -> list[dict]:
    """Every email waiting in Buttondown with a send time."""
    return list(call_api(f"{API}?status=scheduled", key, None, "GET").get("results") or [])


def when_of(email: dict) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(email.get("publish_date") or ""))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def not_ready(emails: list[dict], now: datetime, loads: Callable[[str], bool], days: int = 2) -> list[str]:
    """A line for each letter going out within `days` whose post or pictures on the blog do not load."""
    out: list[str] = []
    for email in emails:
        when = when_of(email)
        if when is None or not now <= when <= now + timedelta(days=days):
            continue
        body = str(email.get("body") or "")
        urls = [str(email.get("canonical_url") or ""), *re.findall(r"!\[[^\]\n]*\]\(<?(https?://[^)>\s]+)", body)]
        bad = [u for u in dict.fromkeys(urls) if u and urlsplit(u).hostname == urlsplit(BLOG).hostname and not loads(u)]
        if bad:
            local = when.astimezone(ZoneInfo(SEND_ZONE))
            out.append(f"LOOK: '{email.get('subject')}' goes out {local:%A %H:%M} but does not load: {', '.join(bad)}")
    return out


def loads(url: str) -> bool:
    try:
        bluesky.request(url, timeout=20)
    except RuntimeError:
        return False
    return True


def find_post(name: str | None, today: date) -> Post:
    """By any part of a post's title or slug, however old. No name: the newest of the last seven days."""
    posts = published_posts(blog_dir(), BLOG)
    if not name:
        week = this_week(posts, today)
        if not week:
            typer.echo("No post published in the last 7 days. Name an older one.", err=True)
            raise typer.Exit(2)
        for other in week[1:]:
            typer.echo(f"Left out: {other.title} ({other.day}); `letter from-post {other.slug}` picks it.")
        return week[0]
    key = slugify(name)
    hits = [p for p in posts if key in (p.slug, slugify(p.title))]
    hits = hits or [p for p in posts if key and (key in p.slug or key in slugify(p.title))]
    if len(hits) == 1:
        return hits[0]
    typer.echo(f"{len(hits) or 'No'} published posts matching '{name}'." + (" Name one:" if hits else ""), err=True)
    for p in hits:
        typer.echo(f"  {p.slug}", err=True)
    raise typer.Exit(2)


@app.command("from-post")
def from_post_cmd(
    name: Annotated[
        str | None, typer.Argument(help="Part of the post's title or slug. Leave out for the newest.")
    ] = None,
    dry_run: Annotated[bool, dry_run_option()] = False,
) -> None:
    """Start this week's letter from a published post, with places left for your own words."""
    today = datetime.now().astimezone().date()
    post = find_post(name, today)
    stem = f"letter-{post.slug}"  # not the post's own name, so [[wikilinks]] to the post stay unambiguous
    path = newsletter_dir() / "starters" / stem / f"{stem}.md"
    existing = [x.path for x in letters(newsletter_dir()) if parse_frontmatter(x.path).get("from_post") == post.slug]
    if existing or path.exists():
        typer.echo(f"Not written: there is already a letter for this post: {(existing or [path])[0]}", err=True)
        raise typer.Exit(1)
    spoken = spoken_for_letter(path.with_name(f"{stem}-working.md"))
    text = letter_note(post, today, spoken)
    if post.day > today:
        typer.echo(f"Note: the post is dated {post.day}, so its page may not be live yet.")
    if not post.description:
        typer.echo("The post has no description, so the letter has no subtitle yet.")
    if dry_run:
        typer.echo(text)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:
        f.write(text)
    typer.echo(f"Wrote {path}\nFrom: {post.title} ({post.day})")
    if spoken:
        typer.echo("It includes what you said for this letter in the weekly recording.")


NameArg = Annotated[str | None, typer.Argument(help="Part of the title, or a path. Leave out for your only draft.")]


@app.command()
def check(name: NameArg = None) -> None:
    """List what is left to fix. Exits 1 if anything must not be sent."""
    if not checked(find_letter(name)):
        raise typer.Exit(1)


@app.command()
def preview(name: NameArg = None) -> None:
    """Show the letter in the browser, with its subject line and preview text."""
    letter = find_letter(name)
    folder = Path(tempfile.gettempdir()) / "letter-preview"
    folder.mkdir(exist_ok=True)
    out = folder / f"{letter.path.stem}.html"
    base = letter.path.parent.resolve().as_uri() + "/"
    out.write_text(
        PAGE.format(
            base=base,
            title=html.escape(letter.title),
            subtitle=html.escape(letter.subtitle),
            body=render(letter, tagged=False)[0],  # his own clicks are not newsletter visits
        ),
        encoding="utf-8",
    )
    webbrowser.open(out.as_uri())
    typer.echo(str(out))


@app.command()
def publish(
    name: NameArg = None,
    test: Annotated[bool, typer.Option("--test", help="Also send the draft to the feed mailbox as a test.")] = False,
    test_to: Annotated[
        str | None, typer.Option("--test-to", help="Also send the draft to this address as a test.")
    ] = None,
    schedule: Annotated[
        bool,
        typer.Option(
            "--schedule", help="Schedule it to go to the list: the first Friday after its post, 10 AM Central."
        ),
    ] = False,
    on: Annotated[str | None, typer.Option("--on", help="With --schedule: send on this day (YYYY-MM-DD).")] = None,
) -> None:
    """Check the letter and put it in Buttondown as a draft. With --schedule it goes to the list by itself."""
    letter = find_letter(name)
    if letter.status == "published":
        typer.echo(f"Already sent: {letter.canonical_url or letter.published_date}", err=True)
        raise typer.Exit(1)
    recipients = [test_to] if test_to else []
    if test:
        mailbox = test_mailbox()
        if not mailbox:
            typer.echo(f"No test sent: the Keychain has no '{TEST_MAILBOX}' item to read the address from.", err=True)
            raise typer.Exit(1)
        recipients.append(mailbox)
    key = api_key()
    when: datetime | None = None
    if schedule or on:
        if not key:
            typer.echo(f"Not scheduled: that needs the API key in the Keychain item '{KEYCHAIN}'.", err=True)
            raise typer.Exit(1)
        post = source_post(letter)
        try:
            when = send_time(post.day if post else None, on, datetime.now().astimezone())
            taken = [e for e in scheduled_emails(key) if (w := when_of(e)) and w.date() == when.astimezone(UTC).date()]
        except (ValueError, RuntimeError) as e:
            typer.echo(f"Not scheduled: {e}", err=True)
            raise typer.Exit(1) from e
        if taken:
            typer.echo(f"Not scheduled: '{taken[0].get('subject')}' already goes out on {when:%A %Y-%m-%d}.", err=True)
            raise typer.Exit(1)
    if recipients and not key:
        typer.echo(f"No test sent: that needs the API key in the Keychain item '{KEYCHAIN}'.", err=True)
        raise typer.Exit(1)
    if not checked(letter):
        typer.echo("Not handed over. Fix the STOP lines first.", err=True)
        raise typer.Exit(1)
    campaign = slugify(letter.path.stem)
    plain = parse_frontmatter_text(letter_text(letter))[1].strip() + "\n"
    body = space_lists(tag_markdown(plain, campaign))
    missing = IMAGE.findall(plain)
    if key:
        email = {
            "subject": letter.title,
            "description": letter.subtitle,
            "body": "<!-- buttondown-editor-mode: plaintext -->" + body,
            "status": "draft",
        }
        if post := original_post(letter):
            email["canonical_url"] = post
        try:
            made = call_api(API, key, email)
            typer.echo(f"\nDraft made in Buttondown: {letter.title}")
            if recipients:
                call_api(f"{API}/{made['id']}/send-draft", key, {"recipients": recipients})
                typer.echo(f"  Test sent to {', '.join(recipients)}")
            if when:
                change = {"status": "scheduled", "publish_date": when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
                call_api(f"{API}/{made['id']}", key, change, "PATCH")
        except (RuntimeError, KeyError) as e:
            typer.echo(f"Not handed over: {e}", err=True)
            raise typer.Exit(1) from e
        webbrowser.open("https://buttondown.com/emails")
        if when:
            typer.echo(f"  Scheduled: it goes to the list by itself on {when:%A %Y-%m-%d at %H:%M} ({when.tzname()}).")
            typer.echo("  To stop it, open it in Buttondown and move it back to draft.")
        else:
            typer.echo("  Nothing has gone to the list. Open the draft in Buttondown, look at it, and press send.")
    else:
        if not copy_plain(body):
            typer.echo("Could not copy to the clipboard.", err=True)
            raise typer.Exit(1)
        webbrowser.open(EDITOR)
        typer.echo(f"\nNo API key in the Keychain item '{KEYCHAIN}', so the letter is copied as Markdown.")
        typer.echo(f"In Buttondown, start a new email and paste.\n  Subject:     {letter.title}")
        typer.echo(f"  Description: {letter.subtitle}")
    typer.echo(f"  Links to your blog are tagged: utm_campaign={campaign}")
    for image in missing:
        typer.echo(f"  Add this picture by hand: {letter.path.parent / image}")
    typer.echo("Keep the subject as it is: `letter sync` finds the sent letter by its title.")


def due_letter(today: date) -> Letter | None:
    """The letter whose post came out most recently, today included."""
    posts = {p.slug: p for p in published_posts(blog_dir(), BLOG) if p.day <= today}
    hits = [(posts[slug].day, x) for x in letters(newsletter_dir()) if (slug := _from_post(x)) in posts]
    return max(hits, key=lambda h: h[0])[1] if hits else None


def _from_post(letter: Letter) -> str:
    return str(parse_frontmatter(letter.path).get("from_post") or "")


@app.command()
def social(
    name: NameArg = None,
    text: Annotated[str | None, typer.Option("--text", help="Your own words, instead of the closing question.")] = None,
    description: Annotated[
        bool, typer.Option("--description", help="Use the post's description instead of the closing question.")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", help="Post without asking, and skip the LinkedIn copy.")] = False,
    dry_run: Annotated[bool, dry_run_option()] = False,
) -> None:
    """Post the letter's closing question and its post's link to Bluesky, and copy the same for LinkedIn."""
    today = datetime.now().astimezone().date()
    letter = find_letter(name) if name else due_letter(today)
    post = source_post(letter) if letter else None
    if letter is None or post is None:
        typer.echo("Nothing to post: no letter that started from a published post.")
        raise typer.Exit(0 if not name else 1)
    if post.day > today:
        typer.echo(f"Not posted: {post.title} is dated {post.day}, so it is not out yet.", err=True)
        raise typer.Exit(1)
    body = parse_frontmatter_text(letter.path.read_text(encoding="utf-8"))[1]
    words = (text or (letter.subtitle if description else bluesky.closing_question(body))).strip()
    if not words:
        typer.echo("Not posted: the letter has no closing question yet. Write it, or pass --text.", err=True)
        raise typer.Exit(1)
    message = bluesky.post_text(words, post.url)
    if len(message) > bluesky.LIMIT:
        typer.echo(f"Not posted: {len(message)} characters, and Bluesky takes {bluesky.LIMIT}. Pass --text.", err=True)
        raise typer.Exit(1)
    handle, password = bluesky.credentials()
    wanted = get_setting(TOOL, "bluesky_handle", default=bluesky.HANDLE)
    try:
        page = bluesky.request(post.url).decode(errors="replace")
        if bluesky.already_posted(post.url, bluesky.recent_feed(wanted)):
            typer.echo(f"Already on Bluesky: {post.url}")
            return
        card = bluesky.page_card(post.url, page)
        typer.echo(f"{message}\n\n  [card: {card.title or post.title}]")
        if dry_run:
            return
        if handle != wanted or not password:
            typer.echo(f"Not posted: no Bluesky login for {wanted} (found: {handle or 'none'}).", err=True)
            raise typer.Exit(1)
        if not yes and not typer.confirm(f"Post this to {handle}?"):
            raise typer.Exit(1)
        picture: bytes | None = None
        if card.image:
            try:
                picture = bluesky.request(card.image)
            except RuntimeError:
                picture = None
        if picture and len(picture) > bluesky.THUMB_BYTES:
            picture = None
        made = bluesky.record(words, post.url, post.slug, card, None, datetime.now().astimezone())
        where = bluesky.send(made, picture, bluesky.image_type(card.image), handle, password)
    except (RuntimeError, KeyError) as e:
        typer.echo(f"Not posted: {e}", err=True)
        raise typer.Exit(1) from e
    typer.echo(f"Posted: {where}" + ("" if picture else "  (no picture on the card)"))
    if not yes and copy_plain(f"{words}\n\n{bluesky.tagged(post.url, 'linkedin', post.slug)}"):
        typer.echo("Copied for LinkedIn: start a post there and paste.")


def parse_feed(xml: str) -> tuple[dict[str, date], dict[str, str]]:
    """({page address: date}, {page address: title}) for every letter in Buttondown's archive feed."""
    pages: dict[str, date] = {}
    titles: dict[str, str] = {}
    for item in ET.fromstring(xml).iterfind("channel/item"):
        loc = (item.findtext("link") or "").strip()
        when = (item.findtext("pubDate") or "").strip()
        title = (item.findtext("title") or "").strip()
        if loc.startswith(f"{BLOG}/") and title:
            # A letter that carries a post has the post's address as its canonical one, and the feed shows that.
            loc = f"{SITE}/archive/{slugify(title)}/"
        if "/archive/" in loc and when:
            pages[loc] = parsedate_to_datetime(when).astimezone().date()
            titles[loc] = title
    return pages, titles


def elsewhere(letter: Letter, url: str) -> bool:
    """True when the note has no page address, or one on another service than `url` (the old beehiiv pages)."""
    return urlsplit(letter.canonical_url).hostname != urlsplit(url).hostname


def sync_letters(
    root: Path,
    pages: dict[str, date],
    dry_run: bool,
    keep: Callable[[Path, str], object],
    titles: dict[str, str] | None = None,
) -> list[str]:
    """Mark sent letters published and file them in issues/. Returns what was done or needs a look.

    A page is matched by the note's canonical_url, otherwise by its title. A note that still points to
    the letter's old page on another service gets the new address.
    """
    notes = letters(root)
    out: list[str] = []
    for url, day in sorted(pages.items(), key=lambda p: p[1]):
        slug = slugify((titles or {}).get(url, "")) or url.rstrip("/").rsplit("/", 1)[-1]
        hits = [x for x in notes if x.canonical_url.rstrip("/") == url.rstrip("/")]
        hits = hits or [x for x in notes if elsewhere(x, url) and slugify(x.title) == slug]
        if not hits:
            if day >= FIRST_LETTER:
                out.append(f"LOOK: {url} is live but no letter has that title. Put it in the note's canonical_url.")
            continue
        if len(hits) > 1:
            out.append(f"LOOK: {len(hits)} letters match {url}: {', '.join(x.path.stem for x in hits)}")
            continue
        letter = hits[0]
        changes: dict[str, str] = {}
        if letter.status != "published":
            changes["status"] = "published"
        if not letter.published_date:
            changes["published_date"] = day.isoformat()
        if elsewhere(letter, url):
            changes["canonical_url"] = url

        folder = letter.path.parent
        dest = root / "issues" / f"{letter.published_date[:10] or day.isoformat()}-{folder.name}"
        move = folder.parent == root / "starters"
        if move and dest.exists():
            out.append(f"LOOK: {folder.name} is sent, but {dest.name} already exists in issues/")
            continue
        if not changes and not move:
            continue
        if not dry_run:
            if changes:
                note = parse_note(letter.path.read_text(encoding="utf-8"))
                raw = note.frontmatter or ""
                for key, value in changes.items():
                    raw = set_frontmatter_value(raw, key, value)
                note.frontmatter = raw
                keep(letter.path, note.render())
            if move:
                dest.parent.mkdir(exist_ok=True)
                shutil.move(folder, dest)
        did = [f"set {', '.join(changes)}"] if changes else []
        did += [f"moved to issues/{dest.name}"] if move else []
        out.append(f"{letter.title}: {'; '.join(did)}")
    return out


def notify(message: str) -> None:
    script = 'on run argv\ndisplay notification (item 1 of argv) with title "Newsletter"\nend run'
    subprocess.run(["osascript", "-e", script, message], capture_output=True, timeout=30, check=False)


@app.command()
def sync(
    dry_run: Annotated[bool, dry_run_option()] = False,
    quiet: Annotated[bool, typer.Option("--no-notify", help="Do not show a macOS notification")] = False,
) -> None:
    """Find letters that Buttondown has sent, mark them published, and move them to issues/."""
    site = get_setting(TOOL, "newsletter_site", default=SITE)
    with timed_run(TOOL, None, source_location=site) as run:
        pages, titles = parse_feed(fetch_url(f"{site}/rss"))
        if not pages:
            typer.echo("The feed lists no letters, so nothing was changed.", err=True)
            raise typer.Exit(1)
        lines = sync_letters(newsletter_dir(), pages, dry_run, save, titles)
        if key := api_key():
            try:
                lines += not_ready(scheduled_emails(key), datetime.now().astimezone(), loads)
            except RuntimeError as e:
                typer.echo(f"Scheduled letters not checked: {e}", err=True)
        run.item_count = len(lines)
    for line in lines:
        typer.echo(line)
    typer.echo(
        f"letter sync: {len(pages)} sent pages, {len(lines)} changed or to look at{' (dry run)' if dry_run else ''}"
    )
    if lines and not dry_run and not quiet:
        notify("\n".join(lines))


if __name__ == "__main__":
    app()

"""letter: start one from a post, check it, preview it, copy it for beehiiv, and file it once it is sent."""

import html
import re
import shutil
import subprocess
import tempfile
import webbrowser
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import urljoin, urlsplit, urlunsplit

import typer
from local_first_common.cli import dry_run_option
from local_first_common.config import get_setting
from local_first_common.http import fetch_url
from local_first_common.obsidian import parse_frontmatter, parse_frontmatter_text
from local_first_common.tracking import timed_run
from markdown_it import MarkdownIt

from .from_post import Post, letter_note, published_posts, this_week
from .outline import parse_note, set_frontmatter_value
from .prose import TOOL, CheckError, check_text, report
from .save import save

VAULT = "~/vaults/BrainSync"
SITE = "https://jamalhansen.beehiiv.com"
EDITOR = "https://app.beehiiv.com/"
BLOG = "https://jamalhansen.com"
SITE_REPO = "~/projects/jamalhansen.com"
FIRST_LETTER = date(2026, 3, 1)  # pages before this are the old SQL emails, which have no letter note
SITEMAP_NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
IMAGE = re.compile(r"!\[[^\]\n]*\]\((?!https?:)([^)\n]+)\)")

PAGE = """<!doctype html><meta charset="utf-8"><base href="{base}"><title>{title}</title>
<style>body{{font:17px/1.6 Georgia,serif;max-width:600px;margin:2rem auto;padding:0 1rem;color:#222}}
header{{font-family:-apple-system,sans-serif;border-bottom:1px solid #ccc;margin-bottom:1.5rem}}
h1{{font-size:1.5rem;margin:0}}header p{{color:#666;margin:.3rem 0 1rem}}img{{max-width:100%}}
pre{{background:#f4f4f4;padding:.8rem;overflow:auto;font-size:14px}}hr{{border:0;border-top:1px solid #ccc}}</style>
<header><h1>{title}</h1><p>{subtitle}</p></header>
{body}"""

# Puts the letter on the clipboard twice: formatted for beehiiv's editor, plain for anything else.
COPY_JS = """function run(argv) {
  ObjC.import('AppKit');
  const read = p => $.NSString.stringWithContentsOfFileEncodingError(p, $.NSUTF8StringEncoding, null);
  const board = $.NSPasteboard.generalPasteboard;
  board.clearContents;
  const ok = board.setStringForType(read(argv[0]), 'public.html');
  return ok && board.setStringForType(read(argv[1]), 'public.utf8-plain-text') ? 'copied' : 'failed';
}"""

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
    """beehiiv's page address for a title: "I'm trying" becomes "i-m-trying"."""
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


def checked(letter: Letter) -> bool:
    """Print the check. True when nothing blocks sending."""
    try:
        text, blocked = report(letter.title, check_text(letter.path.read_text(encoding="utf-8"), "letter"))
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
    body = parse_frontmatter_text(letter.path.read_text(encoding="utf-8"))[1].strip() + "\n"
    md = MarkdownIt("commonmark").enable("table")
    tokens = md.parse(body)
    for token in (child for t in tokens for child in t.children or []):
        if token.type == "link_open":
            token.attrSet("href", tag_link(str(token.attrGet("href") or ""), campaign))
    return md.renderer.render(tokens, md.options, {}), body


def copy_rich(page: str, plain: str) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        files = [Path(tmp) / "letter.html", Path(tmp) / "letter.txt"]
        for f, content in zip(files, (page, plain), strict=True):
            f.write_text(content, encoding="utf-8")
        done = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", COPY_JS, *map(str, files)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    return done.returncode == 0 and done.stdout.strip() == "copied"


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
    text = letter_note(post, BLOG, today, site_content())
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
def publish(name: NameArg = None) -> None:
    """Check the letter, copy it with its formatting, and open beehiiv. You paste it and press send."""
    letter = find_letter(name)
    if letter.status == "published":
        typer.echo(f"Already sent: {letter.canonical_url or letter.published_date}", err=True)
        raise typer.Exit(1)
    if not checked(letter):
        typer.echo("Not copied. Fix the STOP lines first.", err=True)
        raise typer.Exit(1)
    page, plain = render(letter)
    if not copy_rich(page, plain):
        typer.echo("Could not copy to the clipboard.", err=True)
        raise typer.Exit(1)
    webbrowser.open(EDITOR)
    typer.echo(f"\nCopied. In beehiiv, start a new post and paste.\n  Title:    {letter.title}")
    typer.echo(f"  Subtitle: {letter.subtitle}")
    typer.echo(f"  Links to your blog are tagged: utm_campaign={slugify(letter.path.stem)}")
    for image in IMAGE.findall(plain):
        typer.echo(f"  Add this picture by hand: {letter.path.parent / image}")
    typer.echo("Keep the title as it is: `letter sync` finds the sent letter by its title.")


def parse_sitemap(xml: str) -> dict[str, date]:
    """{page address: date} for every sent letter."""
    pages: dict[str, date] = {}
    for url in ET.fromstring(xml).iterfind("s:url", SITEMAP_NS):
        loc = (url.findtext("s:loc", "", SITEMAP_NS) or "").strip()
        day = (url.findtext("s:lastmod", "", SITEMAP_NS) or "").strip()[:10]
        if "/p/" in loc and day:
            pages[loc] = date.fromisoformat(day)
    return pages


def sync_letters(root: Path, pages: dict[str, date], dry_run: bool, keep: Callable[[Path, str], object]) -> list[str]:
    """Mark sent letters published and file them in issues/. Returns what was done or needs a look.

    A page is matched by the note's canonical_url if it has one, otherwise by its title.
    """
    notes = letters(root)
    out: list[str] = []
    for url, day in sorted(pages.items(), key=lambda p: p[1]):
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        hits = [x for x in notes if x.canonical_url.rstrip("/") == url.rstrip("/")]
        hits = hits or [x for x in notes if not x.canonical_url and slugify(x.title) == slug]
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
        if not letter.canonical_url:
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
    """Find letters that beehiiv has sent, mark them published, and move them to issues/."""
    site = get_setting(TOOL, "newsletter_site", default=SITE)
    with timed_run(TOOL, None, source_location=site) as run:
        pages = parse_sitemap(fetch_url(f"{site}/sitemap.xml"))
        if not pages:
            typer.echo("The sitemap lists no letters, so nothing was changed.", err=True)
            raise typer.Exit(1)
        lines = sync_letters(newsletter_dir(), pages, dry_run, save)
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

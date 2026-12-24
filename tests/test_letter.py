import shutil
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from draft_tools import letter, prose
from draft_tools.cli import app as draft_app
from draft_tools.tidy import tidy

needs_vale = pytest.mark.skipif(shutil.which("vale") is None, reason="vale is not installed")
runner = CliRunner()
SITE = "https://jamalhansen.beehiiv.com"


def note(title="I've Been Quiet", status="draft", body="Hello there.\n\nWhat do you think?\n\n-Jamal\n", **extra):
    fields = {"title": title, "subtitle": "Sub", "category": "'[[Newsletter]]'", "status": status}
    fields |= {"published_date": "", "canonical_url": "''"} | extra
    return "---\n" + "".join(f"{k}: {v}\n" for k, v in fields.items()) + "---\n" + body


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(letter, "newsletter_dir", lambda: tmp_path)
    return tmp_path


def add(root: Path, slug: str, text: str, where="starters") -> Path:
    path = root / where / slug / f"{slug}.md"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    (path.parent / f"{slug}-working.md").write_text("---\ncategory: '[[Working notes]]'\n---\nscript\n")
    return path


def write(path: Path, text: str):
    path.write_text(text)


def levels(text, kind: prose.Kind = "letter", phrases=()):
    return [(f.line, f.level) for f in prose.check_text(text, kind, list(phrases)) if f.line]


def test_slug_matches_beehiiv():
    assert letter.slugify("I'm trying something new") == "i-m-trying-something-new"
    assert letter.slugify("Logic or Generation? The question") == "logic-or-generation-the-question"


@needs_vale
@pytest.mark.parametrize(
    "line",
    [
        "I think the [MBA] was hard.",
        "[What did I drop?] A lot.",
        "> [!note] How this was made",
        "> [!tip] Intro material (delete when your intro is written)",
        "> [!note] Intro drafted by Claude",
        "> [!todo] finish this",
        "## Arranged from draft zero",
        "### Talk it through",
        "- *Why did the letter stop?*",
        "*From the record:*",
        "<!-- TODO: test:skip was added -->",
    ],
)
@pytest.mark.parametrize("kind", ["post", "letter"])
def test_leftovers_stop_it_and_name_the_line(line, kind):
    text = note(body=f"Fine.\n\n{line}\n\nFine.\n")
    want = text.split("\n").index(line) + 1
    assert (want, "error") in levels(text, kind)


@needs_vale
def test_ordinary_markdown_is_left_alone():
    body = (
        "See [a link](https://x.com) and [another][ref], ![alt](pic.jpg), a note[^1], [1], and ['a', 'b'].\n\n"
        "- [x] done\n- [ ] not done\n- *emphasis* here\n\n`rows[0]` and `[code]`\n\n"
        '```python\nx = ["a"]\n[y for y in x]  # -- \n```\n\n[ref]: https://x.com\n\n## So...\n'
    )
    assert levels(note(body=body)) == []


@needs_vale
def test_vault_links_and_callouts_stop_letters_but_not_posts():
    text = note(body="See [[another note]].\n\n> [!warning] Careful\n> really\n")
    assert [level for _, level in levels(text)] == ["error", "error"]
    assert levels(text, "post") == []


@needs_vale
def test_banned_phrases_and_dashes_are_warnings():
    text = note(body="A Load-Bearing wall.\n\nIt is \u2014 well.\n")
    assert [level for _, level in levels(text, phrases=["load-bearing"])] == ["warning", "warning"]


def test_banned_phrases_file(tmp_path):
    f = tmp_path / "b.txt"
    f.write_text("# comment\nload-bearing\n\n")
    assert prose.banned_phrases(f) == ["load-bearing"]
    assert prose.banned_phrases(tmp_path / "none") == []


def test_no_vale_is_an_error_not_a_pass(monkeypatch):
    monkeypatch.setattr(prose.shutil, "which", lambda _: None)
    with pytest.raises(prose.CheckError):
        prose.check_text(note(), "letter", [])


def test_structure():
    ok = prose.structure(note(body="word " * 400 + "right?\n\n-Jamal\n\nfooter\n"), "letter")
    assert ok == []
    bad = {f.message for f in prose.structure(note(status="outline", subtitle="", body="short\n"), "letter")}
    assert len(bad) == 5  # subtitle, status, length, sign-off, question


def test_word_count_stops_at_the_sign_off():
    assert prose.letter_words("one two\n\n-Jamal\n\nmany more words here\n") == 2


def test_long_paragraphs():
    long = "word " * 81
    body = f"short\n\n{long}\n\n" + "word " * 80 + f"\n\n- {long}\n\n> {long}\n\n```\n{long}\n```\n"
    (found,) = prose.long_paragraphs(body)
    assert (found.line, found.level) == (3, "warning")
    assert "81 words" in found.message


def test_long_paragraph_spans_lines_and_ends_the_note():
    half = "word " * 41
    assert [f.line for f in prose.long_paragraphs(f"## Heading\n{half}\n\n{half}\n{half}")] == [4]


def test_heading_does_not_hide_the_paragraph_under_it():
    assert [f.line for f in prose.long_paragraphs("## Heading\n" + "word " * 90)] == [2]


def test_html_and_lists_under_a_sentence_are_not_paragraphs():
    long = "word " * 90
    body = f"<blockquote>{long}</blockquote>\n\n<!-- a\n\n{long}\n-->\n\nShort intro:\n- {long}\n- {long}\n"
    assert prose.long_paragraphs(body) == []
    assert [f.line for f in prose.long_paragraphs(f"{long}\n- item\n")] == [1]


def test_link_addresses_are_not_words():
    assert prose.long_paragraphs("word " * 79 + "[here](https://example.com/a/b/c/d)") == []


@needs_vale
def test_long_paragraph_line_counts_the_frontmatter():
    text = note(body="Hi.\n\n" + "word " * 90 + "\n")
    line = next(f.line for f in prose.check_text(text, "post", []) if "Long paragraph" in f.message)
    assert text.split("\n")[line - 1].startswith("word word")


def test_find_letter(root):
    add(root, "been-quiet", note())
    add(root, "other", note("Other", status="outline"))
    assert letter.find_letter(None).title == "I've Been Quiet"
    assert letter.find_letter("other").path.stem == "other"
    assert letter.find_letter(str(root / "starters/other/other.md")).title == "Other"
    add(root, "third", note("Third"))
    assert runner.invoke(letter.app, ["check"]).exit_code == 2  # two drafts: it asks which


@needs_vale
def test_publish_copies_only_a_clean_letter(root, monkeypatch):
    copied, opened = [], []
    monkeypatch.setattr(letter, "copy_rich", lambda page, plain: copied.append(page) or True)
    monkeypatch.setattr(letter.webbrowser, "open", opened.append)
    path = add(root, "been-quiet", note(body="The [MBA] one.\n"))
    assert runner.invoke(letter.app, ["publish"]).exit_code == 1
    assert (copied, opened) == ([], [])
    path.write_text(note(body="## Hi\n\nA [link](https://x.com). ![me](a.jpg)\n\nOK?\n\n-Jamal\n"))
    result = runner.invoke(letter.app, ["publish"])
    assert result.exit_code == 0, result.output
    assert "<h2>Hi</h2>" in copied[0] and 'href="https://x.com"' in copied[0]
    assert "a.jpg" in result.output
    assert "status: draft" in path.read_text()  # only sync marks it sent


@pytest.mark.parametrize(
    ("href", "want"),
    [
        ("/blog/x/", "https://jamalhansen.com/blog/x/?T"),
        ("https://jamalhansen.com/blog/x/#end", "https://jamalhansen.com/blog/x/?T#end"),
        ("https://www.jamalhansen.com/s?q=1", "https://www.jamalhansen.com/s?q=1&T"),
        ("https://jamalhansen.com/?utm_source=other", "https://jamalhansen.com/?utm_source=other"),
        ("https://jamalhansen.beehiiv.com/", "https://jamalhansen.beehiiv.com/"),
        ("https://notjamalhansen.com/", "https://notjamalhansen.com/"),
        ("//cdn.example.com/a", "//cdn.example.com/a"),
        ("mailto:me@example.com", "mailto:me@example.com"),
        ("#section", "#section"),
    ],
)
def test_only_untagged_blog_links_get_tags(href, want):
    tags = "utm_source=newsletter&utm_medium=email&utm_campaign=been-quiet"
    assert letter.tag_link(href, "been-quiet") == want.replace("T", tags)


def test_render_tags_links_but_not_code_and_leaves_the_note_alone(root):
    body = "A **[post](/blog/x/)** and [ref][1].\n\n`[a](/blog/y/)`\n\n[1]: https://jamalhansen.com/blog/z/\n"
    path = add(root, "been-quiet", note(body=body))
    page, plain = letter.render(letter.find_letter("been-quiet"))
    assert page.count("utm_campaign=been-quiet") == 2
    assert "<code>[a](/blog/y/)</code>" in page
    assert plain == body and path.read_text().endswith(body)


def test_preview_escapes_the_title(root, monkeypatch):
    monkeypatch.setattr(letter.webbrowser, "open", lambda _: True)
    add(root, "x", note("Tom & Jerry", body="[a](/blog/y/)\n"))
    page = Path(runner.invoke(letter.app, ["preview"]).output.strip()).read_text()
    assert "Tom &amp; Jerry" in page
    assert 'href="https://jamalhansen.com/blog/y/"' in page  # opens, but does not count as a newsletter visit


def test_parse_sitemap():
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{SITE}/</loc><lastmod>2026-10-04</lastmod></url>"
        f"<url><loc>{SITE}/p/hi</loc><lastmod>2026-12-28</lastmod></url></urlset>"
    )
    assert letter.parse_sitemap(xml) == {f"{SITE}/p/hi": date(2026, 12, 28)}


def test_sync_files_a_sent_letter_once(root):
    path = add(root, "been-quiet", note())
    pages = {f"{SITE}/p/i-ve-been-quiet": date(2026, 12, 28)}
    assert len(letter.sync_letters(root, pages, True, write)) == 1
    assert path.exists()  # dry run
    letter.sync_letters(root, pages, False, write)
    folder = root / "issues" / "2026-12-28-been-quiet"
    text = (folder / "been-quiet.md").read_text()
    assert "status: published\npublished_date: 2026-12-28\n" in text
    assert f"canonical_url: {SITE}/p/i-ve-been-quiet\n" in text
    assert text.endswith("-Jamal\n") and (folder / "been-quiet-working.md").exists()
    assert not path.parent.exists()
    assert letter.sync_letters(root, pages, False, write) == []


def test_sync_reports_what_it_cannot_match(root):
    add(root, "been-quiet", note())
    pages = {f"{SITE}/p/new-title": date(2026, 12, 28), f"{SITE}/p/old-sql": date(2026, 2, 9)}
    out = letter.sync_letters(root, pages, False, write)
    assert len(out) == 1 and "new-title" in out[0]
    # Naming the page in the note settles it.
    path = root / "starters/been-quiet/been-quiet.md"
    path.write_text(note(canonical_url=f"{SITE}/p/new-title"))
    letter.sync_letters(root, pages, False, write)
    assert (root / "issues/2026-12-28-been-quiet/been-quiet.md").exists()


def test_sync_never_overwrites_an_issue(root):
    path = add(root, "been-quiet", note())
    (root / "issues" / "2026-12-28-been-quiet").mkdir(parents=True)
    before = path.read_text()
    out = letter.sync_letters(root, {f"{SITE}/p/i-ve-been-quiet": date(2026, 12, 28)}, False, write)
    assert out[0].startswith("LOOK") and path.read_text() == before


def test_sync_keeps_a_date_set_by_hand(root):
    path = add(root, "Issue 001", note(status="published", published_date="2026-03-02"), where=".")
    letter.sync_letters(root, {f"{SITE}/p/i-ve-been-quiet": date(2026, 9, 9)}, False, write)
    assert "published_date: 2026-03-02" in path.read_text() and "/p/i-ve-been-quiet" in path.read_text()


def test_sync_command_stops_on_an_empty_sitemap(root, monkeypatch):
    empty = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>'
    monkeypatch.setattr(letter, "fetch_url", lambda _: empty)
    assert runner.invoke(letter.app, ["sync"]).exit_code == 1


@needs_vale
def test_draft_check(tmp_path):
    f = tmp_path / "p.md"
    f.write_text("---\ntitle: T\ndescription: D\nstatus: draft\n---\nPlain words.\n")
    assert runner.invoke(draft_app, ["check", str(f)]).exit_code == 0
    f.write_text(f.read_text() + "\nThe [MBA] one.\n")
    assert runner.invoke(draft_app, ["check", str(f)]).exit_code == 1


def test_tidy_moves_working_files_of_published_notes_only(root):
    today = date(2026, 12, 24)
    sent = add(root, "sent", note(status="published", published_date="2026-12-24"))
    waiting = add(root, "later", note(status="published", published_date="2026-12-25"))
    undated = add(root, "undated", note(status="published"))
    draft = add(root, "draft", note())
    archive = root / "archive" / "working-files"
    assert len(tidy([root / "starters"], archive, today, dry_run=True)) == 1
    assert not archive.exists()
    assert len(tidy([root / "starters"], archive, today, dry_run=False)) == 1
    assert (archive / "sent-working.md").read_text().endswith("script\n") and sent.exists()
    assert not sent.with_name("sent-working.md").exists()
    assert all(p.with_name(f"{p.stem}-working.md").exists() for p in (waiting, undated, draft))


def test_tidy_never_overwrites(root):
    path = add(root, "sent", note(status="published", published_date="2026-12-01"))
    archive = root / "archive"
    archive.mkdir()
    (archive / "sent-working.md").write_text("older")
    assert tidy([root / "starters"], archive, date(2026, 12, 24), dry_run=False)[0].startswith("LOOK")
    assert (archive / "sent-working.md").read_text() == "older"
    assert path.with_name("sent-working.md").exists()

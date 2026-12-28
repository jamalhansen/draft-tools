from datetime import date, datetime, timedelta

import pytest
from local_first_common.obsidian import parse_frontmatter_text
from test_letter import needs_vale
from typer.testing import CliRunner

from draft_tools import letter, prose
from draft_tools.from_post import (
    OPENING,
    QUESTION,
    SPOKEN,
    _bundle_name,
    email_body,
    published_posts,
    spoken_for_letter,
    this_week,
)

runner = CliRunner()
SITE = "https://jamalhansen.com"
TODAY = datetime.now().astimezone().date()

BODY = """See [another](/blog/x/), [[Some Note|that note]], and [the end](#end). `[[code]]`
<!-- test:skip
over two lines -->

![A chart](chart.png)
![[shot one.jpg]]
<img src="/author.png">

```python
x = "[y](/not/a/link/)"  # <!-- kept -->
```

> [!note] Aside
> Out [there](https://example.com/a).

{{< newsletter >}}
{{< social-embed url="https://bsky.app/p/1" >}}
[ref]: /blog/y/
"""


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(letter, "newsletter_dir", lambda: tmp_path / "newsletter")
    monkeypatch.setattr(letter, "site_content", lambda: tmp_path / "site")
    (tmp_path / "newsletter").mkdir()
    return tmp_path


def post(vault, slug, days_ago=0, *, body="Words of the post.", where="posts/2026/12", **extra):
    fields = {
        "title": f'"{slug.replace("-", " ").title()}: a test"',
        "description": "About it.",
        "status": "published",
        "category": "'[[Blog Post]]'",
        "published_date": (TODAY - timedelta(days=days_ago)).isoformat(),
        "canonical_url": f"{SITE}/blog/{slug}/",
    } | extra
    path = vault / "blog" / where / slug / f"{slug}.md"
    path.parent.mkdir(parents=True)
    head = "".join(f"{k}: {v}\n" for k, v in fields.items())
    path.write_text(f"---\n{head}cover:\n  image: cover.jpg\n  alt: A [goose]\n---\n{body}\n")
    return path


def letter_path(vault, slug):
    return vault / "newsletter" / "starters" / f"letter-{slug}" / f"letter-{slug}.md"


def test_only_published_posts_of_the_last_seven_days(vault):
    post(vault, "new", 0)
    post(vault, "edge", 6, where="series/s/posts")
    post(vault, "old", 7)
    post(vault, "scheduled", -1)
    post(vault, "unwritten", 0, status="draft")
    post(vault, "a-series-page", 0, category="'[[Series Index]]'")
    (vault / "blog/posts/2026/12/new/promo.md").write_text((vault / "blog/posts/2026/12/new/new.md").read_text())
    (vault / "blog/posts/2026/12/new/new-working.md").write_text("---\nstatus: published\n---\n")
    posts = published_posts(vault / "blog", SITE)
    assert [p.slug for p in posts] == ["scheduled", "new", "edge", "old"]
    assert [p.slug for p in this_week(posts, TODAY)] == ["new", "edge"]


def test_newest_is_used_and_the_rest_are_named(vault):
    post(vault, "newer", 1)
    post(vault, "other", 3)
    result = runner.invoke(letter.app, ["from-post"])
    assert result.exit_code == 0, result.output
    assert "Left out: Other: a test" in result.output
    assert letter_path(vault, "newer").exists() and not letter_path(vault, "other").exists()


def test_the_note_is_a_letter_with_placeholders_only(vault):
    post(vault, "newer")
    assert runner.invoke(letter.app, ["from-post"]).exit_code == 0
    path = letter_path(vault, "newer")
    fm, body = parse_frontmatter_text(path.read_text())
    assert fm["title"] == "Newer: a test" and fm["subtitle"] == "About it."
    assert (fm["status"], fm["from_post"], fm["canonical_url"]) == ("draft", "newer", "")
    assert body.strip() == f"{OPENING}\n\n![[newer]]\n\n{QUESTION}\n\n-Jamal"
    sent = parse_frontmatter_text(letter.letter_text(letter.find_letter("newer")))[1]
    assert sent.strip() == (
        f"{OPENING}\n\n![A (goose)]({SITE}/blog/newer/cover.jpg)\n\nWords of the post.\n\n"
        f"[Read this on the site]({SITE}/blog/newer/)\n\n{QUESTION}\n\n-Jamal"
    )
    assert letter.find_letter("newer").path == path


def test_name_picks_an_older_post(vault):
    post(vault, "newer")
    post(vault, "much-older", 90)
    assert runner.invoke(letter.app, ["from-post", "much older"]).exit_code == 0
    assert letter_path(vault, "much-older").exists()


def test_no_match_no_week_and_two_matches_write_nothing(vault):
    post(vault, "old-one", 30)
    post(vault, "old-two", 40)
    for args in (["from-post"], ["from-post", "nothing"], ["from-post", "old"]):
        assert runner.invoke(letter.app, args).exit_code == 2
    assert not (vault / "newsletter" / "starters").exists()


def test_never_a_second_letter_for_a_post(vault):
    post(vault, "newer")
    assert runner.invoke(letter.app, ["from-post"]).exit_code == 0
    letter_path(vault, "newer").write_text(letter_path(vault, "newer").read_text() + "my words\n")
    assert runner.invoke(letter.app, ["from-post"]).exit_code == 1
    assert letter_path(vault, "newer").read_text().endswith("my words\n")
    # Still refused once sync has moved it to issues/.
    (vault / "newsletter" / "issues").mkdir()
    letter_path(vault, "newer").parent.rename(vault / "newsletter" / "issues" / "2026-12-28-letter-newer")
    assert runner.invoke(letter.app, ["from-post"]).exit_code == 1


def test_dry_run_writes_nothing(vault):
    post(vault, "newer")
    result = runner.invoke(letter.app, ["from-post", "--dry-run"])
    assert OPENING in result.output
    assert not (vault / "newsletter" / "starters").exists()


@needs_vale
@pytest.mark.parametrize("left", [OPENING, QUESTION])
def test_either_placeholder_stops_the_letter(vault, left):
    post(vault, "newer")
    runner.invoke(letter.app, ["from-post"])
    path = letter_path(vault, "newer")
    text = path.read_text()
    for placeholder in (OPENING, QUESTION):
        if placeholder != left:
            text = text.replace(placeholder, "My own words?")
    path.write_text(text)
    assert runner.invoke(letter.app, ["check"]).exit_code == 1
    path.write_text(text.replace(left, "Also mine?"))
    result = runner.invoke(letter.app, ["check"])
    assert result.exit_code == 0, result.output


def test_a_letter_carrying_a_post_has_no_length_target():
    head = "---\ntitle: T\nsubtitle: S\nstatus: draft\nfrom_post: t\n---\n"
    assert prose.structure(head + "word " * 900 + "right?\n\n-Jamal\n", "letter") == []


def test_email_body(vault):
    png = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + b"\0" * 9 + b"\x02" + b"\0" * 7
    path = post(vault, "p", body=BODY)
    (path.parent / "chart.png").write_bytes(png)
    (p,) = published_posts(vault / "blog", SITE)
    out = email_body(p, SITE)
    assert f"[another]({SITE}/blog/x/), that note, and [the end]({SITE}/blog/p/#end). `[[code]]`" in out
    assert f"![A chart]({SITE}/blog/p/chart.jpg)" in out  # the site ships an opaque PNG as JPEG
    assert f"![]({SITE}/blog/p/shot%20one.jpg)" in out
    assert f'<img src="{SITE}/author.png">' in out
    assert 'x = "[y](/not/a/link/)"  # <!-- kept -->' in out
    assert "> **Aside**\n> Out [there](https://example.com/a)." in out
    assert "[https://bsky.app/p/1](https://bsky.app/p/1)" in out
    assert f"[ref]: {SITE}/blog/y/" in out
    assert "test:skip" not in out and "newsletter >}}" not in out


def test_a_see_through_png_keeps_its_name(vault):
    path = post(vault, "p")
    (p,) = published_posts(vault / "blog", SITE)
    (path.parent / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + b"\0" * 9 + b"\x06" + b"\0" * 7)
    assert _bundle_name("a.png", p, None) == "a.png"
    assert _bundle_name("gone.png", p, None) == "gone.png"


def test_the_site_folder_says_what_an_image_is_called(vault):
    path = post(vault, "p", body="![a](old.png) ![b](new.png)")
    for name in ("old.png", "new.png"):
        (path.parent / name).write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + b"\0" * 9 + b"\x02" + b"\0" * 7)
    bundle = vault / "site" / "a-series" / "04-p"
    bundle.mkdir(parents=True)
    (bundle / "old.png").write_bytes(b"")  # published before PNGs became JPEGs
    (bundle / "new.jpg").write_bytes(b"")
    (p,) = published_posts(vault / "blog", SITE)
    assert email_body(p, SITE, vault / "site") == f"![a]({SITE}/blog/p/old.png) ![b]({SITE}/blog/p/new.jpg)"


def test_sync_files_the_letter_not_the_post(vault):
    source = post(vault, "newer")
    runner.invoke(letter.app, ["from-post"])
    before = source.read_text()
    pages = {"https://buttondown.com/wronginpublic/archive/newer-a-test/": date(2026, 12, 28)}
    out = letter.sync_letters(vault / "newsletter", pages, False, lambda path, text: path.write_text(text))
    assert len(out) == 1 and source.read_text() == before
    assert (vault / "newsletter/issues/2026-12-28-letter-newer/letter-newer.md").exists()


def test_findings_keep_the_notes_own_line_numbers():
    found = [
        prose.Finding(3, "warning", "a"),
        prose.Finding(7, "error", "b"),
        prose.Finding(8, "error", "b"),
        prose.Finding(40, "error", "c"),
    ]
    assert letter.note_lines(found, 5, 30) == [
        prose.Finding(3, "warning", "a"),
        prose.Finding(5, "error", "in the post: b"),
        prose.Finding(10, "error", "c"),
    ]
    assert letter.note_lines(found, 0, 0) == found


@needs_vale
def test_an_embed_that_is_not_a_published_post_stops_the_letter(vault):
    post(vault, "newer")
    runner.invoke(letter.app, ["from-post"])
    path = letter_path(vault, "newer")
    path.write_text(path.read_text().replace(OPENING, "Hi.").replace(QUESTION, "And you?"))
    assert runner.invoke(letter.app, ["check"]).exit_code == 0
    path.write_text(path.read_text().replace("![[newer]]", "![[gone]]"))
    assert letter.whole(path.read_text())[1:] == (0, 0)
    assert runner.invoke(letter.app, ["check"]).exit_code == 1


@needs_vale
def test_words_spoken_for_the_letter_are_offered_and_still_stop_it(vault):
    post(vault, "newer")
    said = "*Recorded 2026-12-28.*\n\nWork is busy.\nWhat would you try?"
    working = letter_path(vault, "newer").with_name("letter-newer-working.md")
    working.parent.mkdir(parents=True)
    working.write_text(f"---\nstatus: working\n---\n## For the letter\n\n{said}\n\n## Notes\n\nx\n")
    result = runner.invoke(letter.app, ["from-post"])
    assert result.exit_code == 0 and "what you said for this letter" in result.output
    body = parse_frontmatter_text(letter_path(vault, "newer").read_text())[1]
    assert (
        f"{OPENING}\n> {SPOKEN}\n> *Recorded 2026-12-28.*\n>\n> Work is busy.\n> What would you try?\n\n![[newer]]"
        in body
    )
    assert "## Notes" not in body
    letter_path(vault, "newer").write_text(letter_path(vault, "newer").read_text().replace(QUESTION, "And you?"))
    assert runner.invoke(letter.app, ["check"]).exit_code == 1  # the box is still there


def test_no_recording_no_box(vault):
    post(vault, "newer")
    assert spoken_for_letter(vault / "nowhere-working.md") == ""
    runner.invoke(letter.app, ["from-post"])
    assert SPOKEN not in letter_path(vault, "newer").read_text()

import pytest
from test_letter import needs_vale
from typer.testing import CliRunner

from draft_tools.cli import app
from draft_tools.revision import MAX_PAIRS, hedges, repeats, revision_notes

runner = CliRunner()
HEAD = "---\ntitle: T\ndescription: D\nstatus: draft\n---\n"
WORKING = """## Interview script

```text
Draft zero is mentioned here, with many words that do not count.
```

## Draft zero

*Recorded in the car. Verbatim.*

### Talk it through

**Question 1**

```
one two three four five
```

six seven eight nine ten

## Starter scaffold

these words are not spoken
"""


def note(tmp_path, body, name="p", head=HEAD):
    path = tmp_path / "blog" / name / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(head + body)
    return path


def length(path):
    return revision_notes(path, path.read_text())[0]


def test_cut_from_the_working_file_beside_the_note(tmp_path):
    path = note(tmp_path, "## Heading\n\none two [three](https://x.com/a/b)\n\n```\nnot counted\n```\n<!-- nor -->\n")
    (path.parent / "p-working.md").write_text(WORKING)
    assert length(path) == "Length: 3 words; spoken draft zero 10 (p-working.md): 70% cut"


def test_working_file_in_the_archive_and_a_longer_draft(tmp_path):
    path = note(tmp_path, "word " * 15, head=HEAD.replace("title: T", "title: T\nslug: the-slug"))
    archive = tmp_path / "archive" / "working-files"
    archive.mkdir(parents=True)
    (archive / "the-slug-working.md").write_text(WORKING)
    assert length(path).endswith("(the-slug-working.md): 50% longer than spoken")


@pytest.mark.parametrize("working", [None, "## Draft zero\n\n*Nothing yet.*\n\n### Talk it through\n"])
def test_no_spoken_draft_is_said_plainly(tmp_path, working):
    path = note(tmp_path, "one two\n")
    if working:
        (path.parent / "p-working.md").write_text(working)
    assert length(path) == "Length: 2 words; no spoken draft found"


def test_hedges_by_line_but_not_in_quotes_code_or_names_of_types():
    body = (
        "I think it is Kind of done, maybe.\n"
        'He said "I guess so" and \u201cprobably\u201d.\n'
        "> maybe quoted\n\n```\nprobably = 1\n```\n`maybe`\n"
        "What kind of tool is this sort of thing? I'm not really sure.\n"
    )
    assert hedges(body, 5) == [(6, ["I think", "Kind of", "maybe"]), (14, ["I'm not really sure"])]


def test_repeated_points_across_paragraphs():
    body = (
        "I keep my notes in a plain folder on my own machine.\n\n"
        "The weather was fine and the river ran high that week.\n\n"
        "Every night the backup copies that plain folder of notes from my machine.\n"
        "So the thing to do is one of the ways we have of doing it.\n\n"
        "That is one of the ways we have of doing the other thing.\n"
    )
    ((a, b),) = repeats(body, 2)
    assert (a.line, b.line) == (3, 7)


def test_a_shared_run_of_words_counts_and_the_same_paragraph_does_not():
    run = "The quick brown fox jumped over everything."
    assert repeats(f"{run} {run}\n") == []
    ((a, b),) = repeats(f"{run}\n\nLater, the quick brown fox jumped again.\n")
    assert (a.line, b.line) == (1, 3)


def test_repeats_are_capped():
    assert len(repeats("The quick brown fox jumped over everything.\n\n" * 9)) == MAX_PAIRS


@needs_vale
def test_draft_check_shows_the_notes_and_they_never_block(tmp_path):
    path = note(tmp_path, "Maybe this is fine.\n")
    result = runner.invoke(app, ["check", str(path)])
    assert result.exit_code == 0, result.output
    assert "no spoken draft found" in result.output and "line 6: Maybe" in result.output
    assert path.read_text() == HEAD + "Maybe this is fine.\n"

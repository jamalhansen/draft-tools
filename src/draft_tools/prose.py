"""Check a post or letter before it goes out: Vale for the wording, plain Python for the frontmatter.

Vale runs only the rules in vale/styles, plus Jamal's banned phrases read from the vault, so
there is one list of them. Every rule is a pattern match: the same text always gets the same answer.
Errors are things that must not be published. Warnings are for him to judge.
"""

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from local_first_common.config import get_setting
from local_first_common.obsidian import parse_frontmatter_text, split_frontmatter

from .outline import FENCE

TOOL = "draft-tools"
VALE_DIR = Path(__file__).parent / "vale"
BANNED = "~/vaults/Contexta/ops/banned-phrases.txt"
INLINE_CODE = re.compile(r"`[^`\n]+`")
SIGN_OFF = re.compile(r"^-\s?Jamal\b.*", re.MULTILINE)
WORDS_MIN, WORDS_MAX = 300, 700
PARAGRAPH_MAX = 80
WORD = re.compile(r"\w+(?:['\u2019]\w+)*")
LINK_TARGET = re.compile(r"\]\([^)\n]*\)")
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Lists, quotes, tables, images, footnotes, shortcodes and HTML are not running prose.
NOT_PROSE = re.compile(r"\s*(?:[-*+]\s|\d+[.)]\s|[<>|]|!\[|\[\^|\{\{)")

Kind = Literal["post", "letter"]


class CheckError(RuntimeError):
    """The check could not run, so nothing is known about the text."""


@dataclass(frozen=True)
class Finding:
    line: int  # 0 when it is about the whole note
    level: str  # "error" or "warning"
    message: str


def body_and_offset(text: str) -> tuple[str, int]:
    """The body, and how many lines come before it."""
    parts = split_frontmatter(text)
    body = parts[1] if parts else text
    return body, text[: len(text) - len(body)].count("\n")


def mask_code(body: str) -> str:
    """Blank out code, keeping every line where it is."""
    out: list[str] = []
    in_fence = False
    for line in body.split("\n"):
        if FENCE.match(line):
            in_fence = not in_fence
            out.append("")
        else:
            out.append("" if in_fence else INLINE_CODE.sub(lambda m: "x" * len(m[0]), line))
    return "\n".join(out)


def banned_phrases(path: Path) -> list[str]:
    if not path.exists():
        return []
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def run_vale(body: str, kind: Kind, phrases: list[str]) -> list[Finding]:
    vale = shutil.which("vale")
    if vale is None:
        raise CheckError("vale is not installed (brew install vale)")
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "vale"
        shutil.copytree(VALE_DIR, config)
        if phrases:
            rule = {
                "extends": "existence",
                "message": "Phrase you banned: '%s'",
                "level": "warning",
                "ignorecase": True,
                "tokens": [re.escape(p) for p in phrases],
            }
            # JSON is valid YAML, so no quoting rules to get wrong.
            (config / "styles" / "Jamal" / "Banned.yml").write_text(json.dumps(rule), encoding="utf-8")
        note = Path(tmp) / "note.md"
        note.write_text(mask_code(body), encoding="utf-8")
        done = subprocess.run(
            [vale, "--no-global", "--config", str(config / f"{kind}.ini"), "--output", "JSON", str(note)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    if done.returncode not in (0, 1):
        raise CheckError(f"vale failed: {(done.stderr or done.stdout).strip()}")
    try:
        alerts: dict[str, list[dict[str, Any]]] = json.loads(done.stdout or "{}")
    except json.JSONDecodeError as e:
        raise CheckError(f"vale printed something unexpected: {done.stdout[:200]}") from e
    return [Finding(int(a["Line"]), str(a["Severity"]), str(a["Message"])) for rows in alerts.values() for a in rows]


def letter_words(body: str) -> int:
    """Words in the letter itself: up to the sign-off, without code."""
    m = SIGN_OFF.search(body)
    return len(WORD.findall(mask_code(body[: m.start()] if m else body)))


def too_long(line: int, words: int) -> list[Finding]:
    if words <= PARAGRAPH_MAX:
        return []
    return [Finding(line, "warning", f"Long paragraph, {words} words; over {PARAGRAPH_MAX} is hard to read on a phone")]


def long_paragraphs(body: str) -> list[Finding]:
    """Paragraphs of prose over PARAGRAPH_MAX words, at the line each one starts on."""
    found: list[Finding] = []
    start, words, prose = 0, 0, False
    text = COMMENT.sub(lambda m: "\n" * m[0].count("\n"), mask_code(body))
    spaced = [*("" if line.startswith("#") else line for line in text.split("\n")), ""]
    for n, line in enumerate(spaced, 1):
        if line.strip():
            if NOT_PROSE.match(line):
                # A list or quote right under a sentence is its own block; judge the sentence alone.
                found += too_long(start, words) if prose else []
                start, words, prose = n, 0, False
            elif not start:
                start, prose = n, True
            words += len(WORD.findall(LINK_TARGET.sub("]", line)))
            continue
        found += too_long(start, words) if prose else []
        start, words, prose = 0, 0, False
    return found


def structure(text: str, kind: Kind) -> list[Finding]:
    fm, body = parse_frontmatter_text(text)
    found: list[Finding] = []

    def add(level: str, message: str) -> None:
        found.append(Finding(0, level, message))

    for key in ("title", "subtitle") if kind == "letter" else ("title", "description"):
        if not str(fm.get(key) or "").strip():
            add("warning" if key == "description" else "error", f"No {key} in the frontmatter")
    if str(fm.get("status") or "") in ("", "outline", "seed"):
        add("error", f"Status is {fm.get('status') or 'empty'}, so it has not been written yet")
    if not body.strip():
        add("error", "The note is empty")
    if kind == "letter":
        n = letter_words(body)
        # A letter that carries a blog post is as long as the post.
        if not fm.get("from_post") and not WORDS_MIN <= n <= WORDS_MAX:
            add("warning", f"{n} words; you aim for {WORDS_MIN} to {WORDS_MAX}")
        m = SIGN_OFF.search(body)
        if not m:
            add("warning", "No '-Jamal' sign-off")
        if "?" not in (body[: m.start()] if m else body)[-600:]:
            add("warning", "No question to reply to near the end")
    return found


def check_text(text: str, kind: Kind, phrases: list[str] | None = None) -> list[Finding]:
    if phrases is None:
        phrases = banned_phrases(Path(get_setting(TOOL, "banned_phrases", default=BANNED)).expanduser())
    body, offset = body_and_offset(text)
    wording = [
        Finding(f.line + offset, f.level, f.message) for f in [*run_vale(body, kind, phrases), *long_paragraphs(body)]
    ]
    return structure(text, kind) + sorted(set(wording), key=lambda f: (f.line, f.message))


def report(name: str, findings: list[Finding]) -> tuple[str, bool]:
    """The text to print, and whether anything blocks publishing."""
    errors = sum(f.level == "error" for f in findings)
    rows = [
        f"  {'STOP' if f.level == 'error' else 'look'}  {f'line {f.line}: ' if f.line else ''}{f.message}"
        for f in findings
    ]
    return "\n".join([*rows, f"{name}: {errors} to fix, {len(findings) - errors} to look at"]), errors > 0

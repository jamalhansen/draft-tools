"""What to look at when cutting a draft: length against the spoken draft, hedges, repeated points.

Plain pattern matching and word counting. It points at lines and never rewrites, and none of it
blocks publishing.
"""

import re
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path

from local_first_common.obsidian import parse_frontmatter_text

from .outline import parse_note
from .prose import COMMENT, LINK_TARGET, WORD, body_and_offset, mask_code
from .tidy import SUFFIX

SHARED_RUN = 5  # words in a row
RUN_CONTENT = 2  # of which this many must carry meaning, so "one of the things that" is not a repeat
SHARED_CONTENT = 4
OVERLAP = 0.6  # share of the shorter sentence's content words
MAX_PAIRS = 10

HEDGES = re.compile(
    r"\b(?:I think|I guess|I suppose|I(?:'|\u2019)m not (?:really |entirely )?sure|I don(?:'|\u2019)t necessarily know"
    r"|not necessarily|to some degree|in some cases|per se|maybe|probably|a little"
    # "what kind of" and "this sort of" name a type; they do not soften anything.
    r"|(?<!\ba )(?<!\ban )(?<!\bthe )(?<!\bthis )(?<!\bthat )(?<!\bwhat )(?<!\bsome )(?<!\bany )(?<!\bsame )"
    r"(?<!\bone )(?<!\bevery )(?<!\beach )(?<!\bno )(?<!\bwhich )(?<!\bdifferent )(?:kind|sort) of)\b",
    re.IGNORECASE,
)
QUOTED = re.compile(r"\"[^\"\n]*\"|\u201c[^\u201d\n]*\u201d")
SENTENCE_END = re.compile(r"(?<=[.!?])[\"'\u201d\u2019)*_]*\s+")
SKIPPED = re.compile(r"\s*(?:#|>|\||!\[|\{\{|<|\[\^)")
STOPWORDS = frozenset(
    re.findall(
        r"\w+",
        "a about after again all also am an and any are as at be because been before being but by can cannot could did "
        "do does doing don done for from get gets go going got had has have having he her here hers him his how i if in "
        "into is it its just know like lot make makes me might more most much my no not now of off on one only or other "
        "our out over really s same say see she should so some something such t than that the their them then there "
        "these they thing things think this those through to too up us very was way we well were what when where which "
        "while who why will with would yes yet you your re ve ll m d",
    )
)


@dataclass(frozen=True)
class Sentence:
    line: int
    paragraph: int
    text: str
    words: tuple[str, ...]
    content: frozenset[str]


def _prose(body: str) -> list[str]:
    """The body line by line with code, comments, quoted blocks, headings, tables and images blanked."""
    text = COMMENT.sub(lambda m: "\n" * m[0].count("\n"), mask_code(body))
    # mask_code leaves x's where inline code was; they are not words anyone repeated.
    return ["" if SKIPPED.match(line) else LINK_TARGET.sub("]", line) for line in text.split("\n")]


def hedges(body: str, offset: int = 0) -> list[tuple[int, list[str]]]:
    """(line, the hedges on it), outside code and anything in double quotes."""
    found: list[tuple[int, list[str]]] = []
    for n, line in enumerate(_prose(body), 1):
        hits = [m[0] for m in HEDGES.finditer(QUOTED.sub('""', line))]
        if hits:
            found.append((n + offset, hits))
    return found


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def sentences(body: str, offset: int = 0) -> list[Sentence]:
    found: list[Sentence] = []
    block: list[tuple[int, str]] = []
    paragraph = 0

    def flush() -> None:
        nonlocal paragraph
        joined = " ".join(line for _, line in block)
        start = 0
        for end in [*(m.start() for m in SENTENCE_END.finditer(joined)), len(joined)]:
            piece = joined[start:end]
            at = start + len(piece) - len(piece.lstrip())
            number, seen = block[0][0], 0
            for number, line in block:
                seen += len(line) + 1
                if at < seen:
                    break
            words = tuple(w.lower().replace("\u2019", "'") for w in WORD.findall(piece))
            if words:
                content = frozenset(_stem(w) for w in words if w.split("'")[0] not in STOPWORDS)
                found.append(Sentence(number, paragraph, piece.strip(), words, content))
            start = end
        block.clear()
        paragraph += 1

    for n, line in enumerate([*_prose(body), ""], 1):
        if line.strip():
            block.append((n + offset, line.strip()))
        elif block:
            flush()
    return found


def _runs(words: tuple[str, ...]) -> set[tuple[str, ...]]:
    runs = (words[i : i + SHARED_RUN] for i in range(len(words) - SHARED_RUN + 1))
    return {r for r in runs if sum(w.split("'")[0] not in STOPWORDS for w in r) >= RUN_CONTENT}


def repeats(body: str, offset: int = 0) -> list[tuple[Sentence, Sentence]]:
    """Sentences in different paragraphs that say nearly the same thing, closest first, at most MAX_PAIRS."""
    scored: list[tuple[float, Sentence, Sentence]] = []
    for a, b in combinations(sentences(body, offset), 2):
        if a.paragraph == b.paragraph:
            continue
        shared = len(a.content & b.content)
        shorter = min(len(a.content), len(b.content))
        overlap = shared / shorter if shorter else 0.0
        run = bool(_runs(a.words) & _runs(b.words))
        if run or (shared >= SHARED_CONTENT and overlap >= OVERLAP):
            scored.append((overlap + run, a, b))
    scored.sort(key=lambda s: (-s[0], s[1].line, s[2].line))
    return sorted(((a, b) for _, a, b in scored[:MAX_PAIRS]), key=lambda p: (p[0].line, p[1].line))


def working_file(note: Path, text: str) -> list[Path]:
    """Where the note's working file may be: beside it, or filed by `draft tidy` under archive/working-files."""
    slug = str(parse_frontmatter_text(text)[0].get("slug") or "")
    names = dict.fromkeys(f"{stem}{SUFFIX}" for stem in (note.stem, slug) if stem)
    note = note.resolve()
    folders = [note.parent, *(parent / "archive" / "working-files" for parent in note.parents)]
    return [folder / name for folder in folders for name in names if (folder / name).is_file()]


def spoken_words(working: Path) -> int:
    """Words under "## Draft zero", without its headings, question labels and the recording note."""
    count = 0
    for section in parse_note(working.read_text(encoding="utf-8")).body_sections:
        if not section.heading.lower().startswith("draft zero"):
            continue
        for line in COMMENT.sub("", section.text).split("\n"):
            line = line.strip()
            # Fence lines are dropped but not what is inside: pasted answers often arrive in a code box.
            if line.startswith(("#", ">", "```", "~~~")) or re.fullmatch(r"\*\*[^*]+\*\*|\*[^*].*\*", line):
                continue
            count += len(WORD.findall(line))
    return count


def draft_words(body: str) -> int:
    return sum(len(WORD.findall(line)) for line in _prose(body))


def revision_notes(note: Path, text: str) -> list[str]:
    body, offset = body_and_offset(text)
    words = draft_words(body)
    spoken = next(((path, n) for path in working_file(note, text) if (n := spoken_words(path))), None)
    if spoken:
        path, before = spoken
        change = round(100 * (before - words) / before)
        how = f"{change}% cut" if change >= 0 else f"{-change}% longer than spoken"
        out = [f"Length: {words} words; spoken draft zero {before} ({path.name}): {how}"]
    else:
        out = [f"Length: {words} words; no spoken draft found"]

    found = hedges(body, offset)
    out.append(f"Hedges: {sum(len(h) for _, h in found)}")
    out += [f"  line {line}: {', '.join(hits)}" for line, hits in found]

    pairs = repeats(body, offset)
    out.append(f"Repeated points: {len(pairs)}{' (closest only)' if len(pairs) == MAX_PAIRS else ''}")
    for a, b in pairs:
        out += [f"  line {a.line}: {a.text}", f"  line {b.line}: {b.text}", ""]
    return out[:-1] if pairs else out

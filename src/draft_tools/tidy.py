"""Once a post or letter is published, move its working file out of the way.

The working file holds the interview script and the recorded answers, so it is moved whole, never
trimmed or deleted.
"""

import shutil
from datetime import date
from pathlib import Path

from local_first_common.obsidian import parse_frontmatter

SUFFIX = "-working.md"


def is_published(note: Path, today: date) -> bool:
    fm = parse_frontmatter(note)
    try:
        day = date.fromisoformat(str(fm.get("published_date") or "")[:10])
    except ValueError:
        return False
    return fm.get("status") == "published" and day <= today


def tidy(folders: list[Path], archive: Path, today: date, *, dry_run: bool) -> list[str]:
    out: list[str] = []
    for working in sorted(w for folder in folders for w in folder.rglob(f"*{SUFFIX}")):
        note = working.with_name(working.name.removesuffix(SUFFIX) + ".md")
        if not note.exists() or not is_published(note, today):
            continue
        dest = archive / working.name
        if dest.exists():
            out.append(f"LOOK: {working.name} is already in {archive.name}/, so this one was left where it is")
            continue
        if not dry_run:
            archive.mkdir(parents=True, exist_ok=True)
            shutil.move(working, dest)
        out.append(f"{working.name} -> {archive.parent.name}/{archive.name}/")
    return out

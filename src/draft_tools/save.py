"""Write a note, keeping a copy of what it said before."""

import shutil
from datetime import datetime
from pathlib import Path

BACKUP_DIR = Path.home() / ".local" / "share" / "draft-tools" / "backups"


def save(note: Path, text: str) -> Path:
    dest = BACKUP_DIR / datetime.now().astimezone().strftime("%Y%m%d-%H%M%S") / note.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(note, dest)
    note.write_text(text, encoding="utf-8")
    return dest

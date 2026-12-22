"""Consistent SQLite backups (online backup API) with rotation, plus integrity checks."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from invterm.config import get_settings


def backup_database(db_path: Path | None = None, backup_dir: Path | None = None, keep: int | None = None) -> Path:
    s = get_settings()
    db_path = Path(db_path or s.db_path)
    backup_dir = Path(backup_dir or s.backup_dir)
    keep = keep if keep is not None else s.backup_keep
    backup_dir.mkdir(parents=True, exist_ok=True)
    if not db_path.exists():
        raise FileNotFoundError(f"database not found: {db_path}")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = backup_dir / f"invterm-{stamp}.db"
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    ok, msg = integrity_check(target)
    if not ok:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"backup failed integrity check: {msg}")
    backups = sorted(backup_dir.glob("invterm-*.db"))
    for old in backups[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
    return target


def integrity_check(db_path: Path) -> tuple[bool, str]:
    con = sqlite3.connect(db_path)
    try:
        res = con.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        con.close()
    return res == "ok", res


def restore_database(backup_file: Path, db_path: Path | None = None) -> Path:
    """Restore by copying a backup over the live db (after backing up the live db)."""
    s = get_settings()
    db_path = Path(db_path or s.db_path)
    ok, msg = integrity_check(backup_file)
    if not ok:
        raise RuntimeError(f"refusing to restore a corrupt backup: {msg}")
    if db_path.exists():
        backup_database(db_path)
    src = sqlite3.connect(backup_file)
    dst = sqlite3.connect(db_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return db_path

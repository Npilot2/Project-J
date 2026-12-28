#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Backup and restore utilities for Project J runtime data.

Included files: memory (j_memory.json), self-model (j_self.json), knowledge base (j_knowledge.json),
shared notes (j_notes.json), safety policy (j_policy.json), source list (j_sources.json),
persona (j_persona.json), and saved places (j_places.json).
Excluded files: j.env (contains secret tokens and must never be copied into backups).

Snapshots are stored in <data_dir>/backups/YYYY-MM-DD_HHMMSS/ and rotated to keep the
latest J_BACKUP_KEEP copies. Because J writes JSON files atomically (temporary file + rename),
backups never capture half-written files; corrupted JSON files are skipped and reported.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from j_paths import data_dir, data_path

# (default filename, environment variable override)
DATA_FILES = [
    ("j_memory.json", "J_MEMORY"), ("j_self.json", "J_SELF"), ("j_knowledge.json", "J_KNOWLEDGE"),
    ("j_notes.json", "J_NOTES"), ("j_policy.json", "J_POLICY"), ("j_sources.json", "J_SOURCES"),
    ("j_persona.json", "J_PERSONA"), ("j_places.json", "J_PLACES"), ("j_mind.json", "J_MIND"),
    ("j_mind_shell_backup.json", "J_MIND_SHELL_BACKUP"),
]


def backups_root() -> Path:
    return data_dir() / "backups"


def data_files() -> list[Path]:
    return [data_path(name, env) for name, env in DATA_FILES]


def make_backup(root: Path | None = None, files: list[Path] | None = None, keep: int = 14) -> tuple[Path | None, list[str]]:
    """Create a timestamped backup snapshot. Returns (backup_dir_or_None, notes)."""
    root = Path(root) if root else backups_root()
    notes: list[str] = []
    files = files if files is not None else data_files()
    stamp = time.strftime("%Y-%m-%d_%H%M%S")
    dest = root / stamp
    copied: list[str] = []
    for src in files:
        if not src.is_file():
            continue
        try:
            json.loads(src.read_text(encoding="utf-8"))  # skip corrupted JSON files
        except (OSError, ValueError):
            notes.append(f"{src.name}: file is corrupted or unreadable — skipped")
            continue
        dest.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(src, dest / src.name)
            copied.append(src.name)
        except OSError as exc:
            notes.append(f"{src.name}: failed to copy ({exc})")
    if not copied:
        return None, notes + ["nothing to back up"]
    (dest / "manifest.json").write_text(json.dumps({"created": stamp, "files": copied}, ensure_ascii=False), encoding="utf-8")
    rotate(root, keep)
    return dest, notes


def list_backups(root: Path | None = None) -> list[Path]:
    root = Path(root) if root else backups_root()
    if not root.is_dir():
        return []
    return sorted((p for p in root.iterdir() if p.is_dir() and (p / "manifest.json").exists()), key=lambda p: p.name)


def rotate(root: Path, keep: int) -> list[str]:
    removed: list[str] = []
    items = list_backups(root)
    for old in items[: max(0, len(items) - max(1, keep))]:
        shutil.rmtree(old, ignore_errors=True)
        removed.append(old.name)
    return removed


def latest_age_hours(root: Path | None = None) -> float | None:
    items = list_backups(root)
    if not items:
        return None
    return (time.time() - (items[-1] / "manifest.json").stat().st_mtime) / 3600


def restore(name: str, root: Path | None = None, files: list[Path] | None = None) -> list[str]:
    """Restore data files from a backup snapshot. Stop J Core first so it does not overwrite them."""
    root = Path(root) if root else backups_root()
    src_dir = root / name
    if not (src_dir / "manifest.json").exists():
        raise FileNotFoundError(f"backup {name!r} not found in {root}")
    targets = {p.name: p for p in (files if files is not None else data_files())}
    restored: list[str] = []
    for item in src_dir.iterdir():
        if item.name == "manifest.json" or item.name not in targets:
            continue
        target = targets[item.name]
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():  # preserve the previous file alongside as a safety copy
            shutil.copy2(target, target.with_name(target.name + ".before-restore"))
        tmp = target.with_name(target.name + ".tmp")
        shutil.copy2(item, tmp)
        os.replace(tmp, target)
        restored.append(item.name)
    return restored

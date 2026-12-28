#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Storage path resolution for Project J runtime data.

By default, data files are stored next to the source code. Setting J_DATA_DIR redirects
all runtime data (memory, self-model, knowledge base, shared notes, policy, sources,
backups, and logs) to that folder — e.g., outside OneDrive such as C:\\JData.
Individual files can be overridden with their dedicated environment variables
(J_MEMORY, J_SELF, J_KNOWLEDGE, J_NOTES, J_POLICY, J_SOURCES, J_PERSONA, J_PLACES).
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent
_WRITE_LOCK = threading.RLock()


def data_dir() -> Path:
    raw = os.environ.get("J_DATA_DIR", "").strip().strip('"')
    d = Path(raw) if raw else CODE_DIR
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return d


def data_path(name: str, env: str | None = None) -> Path:
    """Resolve a data file path: file-specific env override > J_DATA_DIR > source directory.
    Relative paths in env overrides (e.g. J_MEMORY=j_memory.json) always resolve under data_dir()."""
    if env:
        custom = os.environ.get(env, "").strip().strip('"')
        if custom:
            p = Path(custom)
            return p if p.is_absolute() else (data_dir() / p)
    return data_dir() / name


def logs_dir() -> Path:
    """Resolve J's logs directory: J_LOG_DIR (relative to data_dir() or absolute) > data_dir()/logs."""
    raw = os.environ.get("J_LOG_DIR", "").strip().strip('"')
    if raw:
        p = Path(raw)
        d = p if p.is_absolute() else (data_dir() / p)
    else:
        d = data_dir() / "logs"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return d


def atomic_write_json(path: Path, data, backup: bool = True, indent: int = 1) -> bool:
    """Atomically write JSON: create parent dirs, keep a valid .bak snapshot, write .tmp, and replace with retries."""
    path = Path(path)
    payload = json.dumps(data, ensure_ascii=False, indent=indent)
    with _WRITE_LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        if backup and path.is_file():
            try:
                json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                pass
            else:
                try:
                    shutil.copy2(path, path.with_suffix(".bak"))
                except OSError:
                    pass
        tmp = path.with_suffix(".tmp") if path.suffix != ".tmp" else path.with_name(path.name + ".tmp")
        wrote = False
        for attempt in range(3):
            try:
                tmp.write_text(payload, encoding="utf-8")
                wrote = True
                break
            except PermissionError:
                if attempt < 2:
                    time.sleep(0.05)
            except OSError:
                break
        if not wrote:
            return False
        for attempt in range(3):
            try:
                os.replace(tmp, path)
                return True
            except PermissionError:
                if attempt < 2:
                    time.sleep(0.05)
            except OSError:
                break
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False

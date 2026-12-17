"""Backup creation, rollback restore, and 30-day automatic cleanup for SyncInk Radio data."""

from __future__ import annotations

import os
import shutil
import sqlite3
import time
from typing import Any, Dict, List, Optional

from utils.logger import log

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATA_DIR = os.path.join(ROOT_DIR, "data")
DEFAULT_BACKUPS_DIR = os.path.join(DEFAULT_DATA_DIR, "backups")
DEFAULT_BACKUP_RETENTION_DAYS = 30

BACKUP_FILE_EXTENSIONS = (".bak", ".sql", ".tar.gz", ".tgz", ".zip")


def is_managed_backup_filename(filename: str) -> bool:
    """Return True strictly for SyncInk-managed backup files inside data/backups."""
    low = (filename or "").lower()
    if low.endswith(BACKUP_FILE_EXTENSIONS):
        return True
    if low.startswith("pre_update_commit_") and low.endswith(".txt"):
        return True
    return False


def cleanup_old_backups(
    backups_dir: Optional[str] = None,
    max_age_days: int = DEFAULT_BACKUP_RETENTION_DAYS,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Delete only backup files inside `backups_dir` older than `max_age_days`.
    Directories, symlinks, non-backup files, and files outside `backups_dir` are untouched.
    """
    target_dir = os.path.abspath(backups_dir or DEFAULT_BACKUPS_DIR)
    if not os.path.isdir(target_dir):
        return {"deleted": [], "kept": 0, "dir": target_dir}

    real_root = os.path.realpath(target_dir)
    days = max(1, int(max_age_days))
    ref_now = time.time() if now is None else float(now)
    cutoff = ref_now - (days * 86400.0)

    deleted: List[str] = []
    kept = 0

    with os.scandir(real_root) as entries:
        for entry in entries:
            try:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                real_item = os.path.realpath(entry.path)
                if os.path.commonpath([real_root, real_item]) != real_root:
                    continue
                if not is_managed_backup_filename(entry.name):
                    continue

                stat = entry.stat(follow_symlinks=False)
                if stat.st_mtime < cutoff:
                    os.remove(real_item)
                    deleted.append(entry.name)
                else:
                    kept += 1
            except OSError as exc:
                log.warning(f"[BackupCleanup] Could not process '{entry.name}': {exc}")

    if deleted:
        log.info(f"[BackupCleanup] Removed {len(deleted)} backup file(s) older than {days} days from {real_root}.")
    return {"deleted": deleted, "kept": kept, "dir": real_root}


def create_data_backup(
    data_dir: Optional[str] = None,
    backups_dir: Optional[str] = None,
    prev_commit: str = "",
    timestamp_label: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a clean pre-update backup of SQLite database and Audia AI JSON profiles."""
    d_dir = os.path.abspath(data_dir or DEFAULT_DATA_DIR)
    b_dir = os.path.abspath(backups_dir or os.path.join(d_dir, "backups"))
    os.makedirs(b_dir, exist_ok=True)

    ts = timestamp_label or time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    info: Dict[str, Any] = {
        "timestamp": ts,
        "backups_dir": b_dir,
        "db_backup": None,
        "json_backup": None,
        "commit_file": None,
        "prev_commit": prev_commit,
    }

    db_path = os.path.join(d_dir, "syncink_radio.db")
    if os.path.isfile(db_path):
        try:
            conn = sqlite3.connect(db_path, timeout=10.0)
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            finally:
                conn.close()
        except Exception:
            pass
        db_bak = os.path.join(b_dir, f"syncink_radio_{ts}.db.bak")
        shutil.copy2(db_path, db_bak)
        info["db_backup"] = db_bak

    prof_path = os.path.join(d_dir, "autoplay_preferences.json")
    if os.path.isfile(prof_path):
        prof_bak = os.path.join(b_dir, f"autoplay_preferences_{ts}.json.bak")
        shutil.copy2(prof_path, prof_bak)
        info["json_backup"] = prof_bak

    if prev_commit:
        commit_file = os.path.join(b_dir, f"pre_update_commit_{ts}.txt")
        with open(commit_file, "w", encoding="utf-8") as f:
            f.write(prev_commit.strip() + "\n")
        info["commit_file"] = commit_file

    return info


def restore_data_backup(backup_info: Dict[str, Any], data_dir: Optional[str] = None) -> bool:
    """Restore SQLite database and Audia AI JSON profiles from a pre-update backup."""
    d_dir = os.path.abspath(data_dir or DEFAULT_DATA_DIR)
    os.makedirs(d_dir, exist_ok=True)
    restored_any = False

    db_bak = backup_info.get("db_backup")
    if db_bak and os.path.isfile(db_bak):
        db_path = os.path.join(d_dir, "syncink_radio.db")
        for sidecar in (f"{db_path}-wal", f"{db_path}-shm", f"{db_path}-journal"):
            if os.path.exists(sidecar):
                try:
                    os.remove(sidecar)
                except OSError:
                    pass
        shutil.copy2(db_bak, db_path)
        restored_any = True

    json_bak = backup_info.get("json_backup")
    if json_bak and os.path.isfile(json_bak):
        prof_path = os.path.join(d_dir, "autoplay_preferences.json")
        shutil.copy2(json_bak, prof_path)
        restored_any = True

    return restored_any

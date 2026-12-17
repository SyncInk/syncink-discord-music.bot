import asyncio
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from cogs.updater import Updater
from scripts.termux_updater import (
    SignedReleaseUpdater,
    parse_semver_tag,
    sanitize_log_text,
)
from services.backup_service import cleanup_old_backups
from utils.tasks import TaskManager


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestBackupCleanupAndLegacyDisable(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="syncink_bak_test_")
        self.backups_dir = os.path.join(self.tmp, "data", "backups")
        os.makedirs(self.backups_dir, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_cleanup_deletes_only_old_backups_inside_backups_dir(self):
        now = time.time()
        old_ts = now - (31 * 86400)
        recent_ts = now - (5 * 86400)

        old_files = [
            os.path.join(self.backups_dir, "syncink_radio_old.db.bak"),
            os.path.join(self.backups_dir, "autoplay_preferences_old.json.bak"),
            os.path.join(self.backups_dir, "dump_old.sql"),
            os.path.join(self.backups_dir, "pre_update_commit_old.txt"),
        ]
        recent_files = [
            os.path.join(self.backups_dir, "syncink_radio_recent.db.bak"),
            os.path.join(self.backups_dir, "autoplay_preferences_recent.json.bak"),
        ]
        non_backup = os.path.join(self.backups_dir, "README.md")
        subdir = os.path.join(self.backups_dir, "nested_dir")
        outside_old = os.path.join(self.tmp, "data", "outside.db.bak")
        os.makedirs(subdir, exist_ok=True)

        for p in old_files + [non_backup, outside_old]:
            with open(p, "w", encoding="utf-8") as f:
                f.write("data")
            os.utime(p, (old_ts, old_ts))

        for p in recent_files:
            with open(p, "w", encoding="utf-8") as f:
                f.write("recent")
            os.utime(p, (recent_ts, recent_ts))

        res = cleanup_old_backups(self.backups_dir, max_age_days=30, now=now)
        self.assertEqual(len(res["deleted"]), 4)
        self.assertEqual(res["kept"], 2)

        for p in old_files:
            self.assertFalse(os.path.exists(p), f"Old backup should be deleted: {p}")
        for p in recent_files:
            self.assertTrue(os.path.exists(p), f"Recent backup must remain: {p}")
        self.assertTrue(os.path.exists(non_backup), "Non-backup file inside data/backups must NOT be deleted")
        self.assertTrue(os.path.isdir(subdir), "Subdirectory inside data/backups must NOT be deleted")
        self.assertTrue(os.path.exists(outside_old), "Sibling file outside data/backups must NOT be deleted")

    def test_02_startup_and_daily_task_manager_plus_privacy_text(self):
        old_file = os.path.join(self.backups_dir, "expired.db.bak")
        with open(old_file, "w", encoding="utf-8") as f:
            f.write("old")
        old_ts = time.time() - (35 * 86400)
        os.utime(old_file, (old_ts, old_ts))

        async def _verify_loop():
            tm = TaskManager()
            runs = []

            async def _job():
                res = cleanup_old_backups(self.backups_dir, max_age_days=30)
                runs.append(res)

            tm.start("backup_cleanup", _job, interval=86400)
            await asyncio.sleep(0.1)
            tm.cancel_all()
            self.assertGreaterEqual(len(runs), 1)
            self.assertEqual(runs[0]["deleted"], ["expired.db.bak"])

        asyncio.run(_verify_loop())

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, "static", "privacy.html"), "r", encoding="utf-8") as pf:
            priv_html = pf.read()
        self.assertIn("data/backups", priv_html)
        self.assertIn("30 days", priv_html)
        self.assertIn("every 24 hours", priv_html)

    def test_03_legacy_updater_disabled_and_start_sh_clean(self):
        bot = MagicMock()
        with patch.dict(os.environ, {"AUTO_UPDATE_ENABLED": "true", "AUTO_UPDATE_INTERVAL": "15"}):
            cog = Updater(bot)
        self.assertFalse(cog.auto_update_enabled)
        self.assertFalse(cog.auto_update_task.is_running())

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, "start.sh"), "r", encoding="utf-8") as sf:
            sh_txt = sf.read()
        self.assertNotIn("git pull", sh_txt)
        self.assertIn("data/update.lock", sh_txt)


class TestSignedReleaseUpdaterE2E(unittest.TestCase):
    def setUp(self):
        self.git_bin = shutil.which("git") or "git"
        self.ssh_kg = shutil.which("ssh-keygen") or "ssh-keygen"
        self.tmp = tempfile.mkdtemp(prefix="syncink_updater_e2e_")

        self.bare_repo = os.path.join(self.tmp, "origin.git")
        self.dev_repo = os.path.join(self.tmp, "dev_pc")
        self.phone_dir = os.path.join(self.tmp, "phone")
        self.phone_repo = os.path.join(self.phone_dir, "SyncInkRadio")
        self.ext_dir = os.path.join(self.tmp, "external_phone_config")
        os.makedirs(self.ext_dir, exist_ok=True)
        os.makedirs(self.phone_dir, exist_ok=True)

        # Generate owner SSH signing keypair & third-party rogue SSH keypair OUTSIDE repo
        self.owner_key = os.path.join(self.tmp, "owner_ed25519")
        subprocess.run([self.ssh_kg, "-t", "ed25519", "-N", "", "-C", "owner", "-f", self.owner_key], check=True, capture_output=True)
        self.owner_pub_external = os.path.join(self.ext_dir, "release_signing.pub")
        shutil.copy2(self.owner_key + ".pub", self.owner_pub_external)

        self.rogue_key = os.path.join(self.tmp, "rogue_ed25519")
        subprocess.run([self.ssh_kg, "-t", "ed25519", "-N", "", "-C", "rogue", "-f", self.rogue_key], check=True, capture_output=True)

        # Initialize bare remote + dev PC repo + Phone clone
        subprocess.run([self.git_bin, "init", "--bare", "--initial-branch=main", self.bare_repo], check=True, capture_output=True)
        subprocess.run([self.git_bin, "clone", self.bare_repo, self.dev_repo], check=True, capture_output=True)
        subprocess.run([self.git_bin, "-C", self.dev_repo, "checkout", "-B", "main"], check=True, capture_output=True)
        for cmd in (
            ["config", "user.name", "SyncInk Dev"],
            ["config", "user.email", "dev@syncink.site"],
            ["config", "gpg.format", "ssh"],
            ["config", "user.signingkey", self.owner_key + ".pub"],
            ["config", "gpg.ssh.program", self.ssh_kg],
        ):
            subprocess.run([self.git_bin, "-C", self.dev_repo, *cmd], check=True)

        self.port = _find_free_port()
        self.status_file = os.path.join(self.ext_dir, "bot_status_control.json")
        self._write_bot_control({"status": "operational", "is_online": True, "playing_streams": 0})

        # Create initial working release v2.6.0
        os.makedirs(os.path.join(self.dev_repo, "data", "backups"), exist_ok=True)
        self._commit_fake_bot(version_label="v2.6.0", mode="healthy")
        subprocess.run([self.git_bin, "-C", self.dev_repo, "push", "origin", "HEAD:main"], check=True, capture_output=True)
        self._create_signed_tag("v2.6.0")

        subprocess.run([self.git_bin, "clone", self.bare_repo, self.phone_repo], check=True, capture_output=True)
        subprocess.run([self.git_bin, "-C", self.phone_repo, "checkout", "--detach", "refs/tags/v2.6.0"], check=True, capture_output=True)

        # Seed local SQLite DB + Audia preferences on Phone (untracked)
        os.makedirs(os.path.join(self.phone_repo, "data"), exist_ok=True)
        self._seed_phone_data("PreReleaseUserData")

        self.state_file = os.path.join(self.ext_dir, "updater_state.json")
        self.log_file = os.path.join(self.ext_dir, "updater.log")
        self.updater = SignedReleaseUpdater(
            repo_dir=self.phone_repo,
            pubkey_path=self.owner_pub_external,
            state_file=self.state_file,
            log_file=self.log_file,
            health_url=f"http://127.0.0.1:{self.port}/api/status",
            poll_interval_sec=5.0,
            health_timeout_sec=3.0,
            music_poll_sec=0.1,
            skip_pip=True,
            start_cmd=[sys.executable, "fake_bot.py"],
        )

    def tearDown(self):
        self.updater.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _read_rel(self, filename: str) -> str:
        with open(os.path.join(self.phone_repo, filename), "r", encoding="utf-8") as rf:
            return rf.read().strip()

    def _write_bot_control(self, payload: dict):
        with open(self.status_file, "w", encoding="utf-8") as f:
            json.dump(payload, f)

    def _seed_phone_data(self, marker: str):
        db_path = os.path.join(self.phone_repo, "data", "syncink_radio.db")
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE IF NOT EXISTS user_notes (id INTEGER PRIMARY KEY, note TEXT)")
        conn.execute("DELETE FROM user_notes")
        conn.execute("INSERT INTO user_notes (note) VALUES (?)", (marker,))
        conn.commit()
        conn.close()
        with open(os.path.join(self.phone_repo, "data", "autoplay_preferences.json"), "w", encoding="utf-8") as jf:
            json.dump({"101": {"marker": marker}}, jf)

    def _read_phone_marker(self) -> tuple[str, str]:
        db_path = os.path.join(self.phone_repo, "data", "syncink_radio.db")
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT note FROM user_notes LIMIT 1").fetchone()
        conn.close()
        with open(os.path.join(self.phone_repo, "data", "autoplay_preferences.json"), "r", encoding="utf-8") as jf:
            j = json.load(jf)
        return row[0], j["101"]["marker"]

    def _commit_fake_bot(self, version_label: str, mode: str = "healthy"):
        bot_code = f'''
import json, os, signal, sqlite3, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer

MODE = {mode!r}
VERSION = {version_label!r}
CONTROL_FILE = {self.status_file!r}
DB_PATH = os.path.join(os.path.dirname(__file__), "data", "syncink_radio.db")
JSON_PATH = os.path.join(os.path.dirname(__file__), "data", "autoplay_preferences.json")

with open(os.path.join(os.path.dirname(__file__), "active_release.txt"), "w", encoding="utf-8") as vf:
    vf.write(VERSION)

if MODE == "crash_after_corrupt":
    conn = sqlite3.connect(DB_PATH)
    conn.execute("UPDATE user_notes SET note = 'CORRUPTED_BY_' || ?", (VERSION,))
    conn.commit()
    conn.close()
    with open(JSON_PATH, "w", encoding="utf-8") as jf:
        json.dump({{"101": {{"marker": f"CORRUPTED_BY_{{VERSION}}"}}}}, jf)
    sys.stderr.write("Simulated migration crash on " + VERSION + "\\n")
    sys.exit(2)

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if MODE == "unhealthy":
            body = json.dumps({{"status": "starting", "is_online": False, "playing_streams": 0}}).encode()
        else:
            with open(CONTROL_FILE, "r", encoding="utf-8") as cf:
                body = cf.read().encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass

srv = HTTPServer(("127.0.0.1", {self.port}), Handler)
signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
srv.serve_forever()
'''
        with open(os.path.join(self.dev_repo, "fake_bot.py"), "w", encoding="utf-8") as f:
            f.write(bot_code)
        with open(os.path.join(self.dev_repo, "release.txt"), "w", encoding="utf-8") as rf:
            rf.write(version_label)
        subprocess.run([self.git_bin, "-C", self.dev_repo, "add", "fake_bot.py", "release.txt"], check=True)
        subprocess.run([self.git_bin, "-C", self.dev_repo, "commit", "-m", f"Release {version_label}"], check=True, capture_output=True)

    def _create_signed_tag(self, tag: str, key_pub: str = None):
        extra = ["-c", f"user.signingkey={key_pub}"] if key_pub else []
        subprocess.run([self.git_bin, "-C", self.dev_repo, *extra, "tag", "-s", tag, "-m", f"Release {tag}"], check=True, capture_output=True)
        subprocess.run([self.git_bin, "-C", self.dev_repo, "push", "origin", "main", tag], check=True, capture_output=True)

    def test_01_security_and_log_sanitization(self):
        self.assertEqual(parse_semver_tag("v2.10.0") > parse_semver_tag("v2.9.0"), True)
        self.assertIsNone(parse_semver_tag("not-a-version"))

        # Reject public key stored inside repository
        inside_pub = os.path.join(self.phone_repo, "pub_inside.pub")
        shutil.copy2(self.owner_pub_external, inside_pub)
        with self.assertRaises(PermissionError):
            SignedReleaseUpdater(
                repo_dir=self.phone_repo,
                pubkey_path=inside_pub,
                state_file=self.state_file,
                log_file=self.log_file,
                skip_pip=True,
            )

        raw = (
            "DISCORD_TOKEN=secret_discord_12345 "
            "SPOTIFY_CLIENT_SECRET=sp_secret_987 "
            "postgres://u:supersecretpass@db.host:5432/app "
            "Authorization: Bearer abc.def.ghi "
            "-----BEGIN OPENSSH PRIVATE KEY-----\nTOPSECRET\n-----END OPENSSH PRIVATE KEY-----"
        )
        cleaned = sanitize_log_text(raw, extra_secrets=["supersecretpass"])
        for secret in ("secret_discord_12345", "sp_secret_987", "supersecretpass", "abc.def.ghi", "TOPSECRET"):
            self.assertNotIn(secret, cleaned)

    def test_02_signed_unsigned_music_wait_and_broken_rollbacks(self):
        # 1. Start initial v2.6.0 bot
        self.updater.start_bot()
        healthy, msg = self.updater.wait_for_healthy()
        self.assertTrue(healthy, msg)

        # 2. Push unannotated commit + unsigned tag v9.9.9 + rogue-key signed tag v9.9.8 -> all MUST be ignored
        self._commit_fake_bot("untagged_main", mode="healthy")
        subprocess.run([self.git_bin, "-C", self.dev_repo, "push", "origin", "main"], check=True, capture_output=True)
        subprocess.run([self.git_bin, "-C", self.dev_repo, "tag", "v9.9.9"], check=True)  # unsigned lightweight
        subprocess.run([self.git_bin, "-C", self.dev_repo, "push", "origin", "v9.9.9"], check=True, capture_output=True)
        self._create_signed_tag("v9.9.8", key_pub=self.rogue_key + ".pub")  # wrong key

        self.assertIsNone(self.updater.run_once())
        self.assertEqual(self._read_rel("release.txt"), "v2.6.0")

        # 3. Push valid signed release v2.6.1 WHILE music is playing -> waits until playing_streams reaches 0!
        self._commit_fake_bot("v2.6.1", mode="healthy")
        subprocess.run([self.git_bin, "-C", self.dev_repo, "push", "origin", "main"], check=True, capture_output=True)
        self._create_signed_tag("v2.6.1")

        self._write_bot_control({"status": "operational", "is_online": True, "playing_streams": 1, "active_voice": 1})
        results = []
        t = threading.Thread(target=lambda: results.append(self.updater.run_once()), daemon=True)
        t.start()
        time.sleep(0.5)
        self.assertTrue(t.is_alive(), "Updater must wait while music is playing!")
        self.assertEqual(self._read_rel("release.txt"), "v2.6.0")

        # Music finishes -> updater proceeds automatically and verifies v2.6.1
        self._write_bot_control({"status": "operational", "is_online": True, "playing_streams": 0, "active_voice": 0})
        t.join(timeout=15.0)
        self.assertEqual(results, [True])
        self.assertEqual(self._read_rel("release.txt"), "v2.6.1")
        self.assertEqual(self.updater.load_state()["current_tag"], "v2.6.1")

        # 4. Broken release A: v2.6.2 mutates DB/JSON then crashes on startup -> rolls back to v2.6.1 + restores data + blocks v2.6.2
        self._commit_fake_bot("v2.6.2", mode="crash_after_corrupt")
        subprocess.run([self.git_bin, "-C", self.dev_repo, "push", "origin", "main"], check=True, capture_output=True)
        self._create_signed_tag("v2.6.2")

        self.assertFalse(self.updater.run_once())
        self.assertEqual(self._read_rel("release.txt"), "v2.6.1")
        db_marker, json_marker = self._read_phone_marker()
        self.assertEqual(db_marker, "PreReleaseUserData")
        self.assertEqual(json_marker, "PreReleaseUserData")
        st_after_a = self.updater.load_state()
        self.assertIn("v2.6.2", st_after_a["blocked_tags"])
        # Broken release v2.6.2 is NOT retried on subsequent checks
        self.assertIsNone(self.updater.run_once())

        # 5. Broken release B: v2.6.3 stays alive but fails health check -> kills & rolls back to v2.6.1 + blocks v2.6.3
        self._commit_fake_bot("v2.6.3", mode="unhealthy")
        subprocess.run([self.git_bin, "-C", self.dev_repo, "push", "origin", "main"], check=True, capture_output=True)
        self._create_signed_tag("v2.6.3")

        self.assertFalse(self.updater.run_once())
        self.assertEqual(self._read_rel("release.txt"), "v2.6.1")
        self.assertIn("v2.6.3", self.updater.load_state()["blocked_tags"])
        self.assertIsNone(self.updater.run_once())

        # 6. Verify log file exists and never leaks secrets
        with open(self.log_file, "r", encoding="utf-8") as lf:
            log_text = lf.read()
        self.assertIn("Ignoring tag v9.9.9", log_text)
        self.assertIn("Ignoring tag v9.9.8", log_text)
        self.assertIn("Rolling back failed release v2.6.2", log_text)
        self.assertIn("Rolling back failed release v2.6.3", log_text)


if __name__ == "__main__":
    unittest.main()

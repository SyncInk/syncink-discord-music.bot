"""
External signed-release updater for SyncInk Radio (Termux / Linux).

Runs alongside the bot (or supervises it), polls GitHub for signed release tags
every 5 minutes, verifies tags against a public key stored OUTSIDE the repo,
waits until no music is playing, creates a 30-day managed data backup, updates
to the verified tag, installs requirements, restarts the bot, and automatically
rolls back & blocks the release if startup or the health check fails.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from logging.handlers import RotatingFileHandler
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from services.backup_service import cleanup_old_backups, create_data_backup, restore_data_backup

SEMVER_TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")

_SECRET_KV_RE = re.compile(
    r"(?i)((?:DISCORD_TOKEN|SPOTIFY_CLIENT_SECRET|SPOTIFY_TOKEN_ENCRYPTION_KEY|DISCORD_CLIENT_SECRET|"
    r"GEMINI_API_KEY|OPENAI_API_KEY|OPENROUTER_API_KEY|DATABASE_URL|BOT_TOKEN|API_KEY|PASSWORD|SECRET)\s*[=:]\s*)([^\s\"']+)"
)
_URL_CREDS_RE = re.compile(r"(postgres(?:ql)?://[^:]+:)([^@]+)(@)", re.IGNORECASE)
_QUERY_SECRET_RE = re.compile(r"([?&](?:sig|lsig|token|key|auth|signature|Authorization|Cookie|password)=)[^&\s]+", re.IGNORECASE)
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-+=]+")
_PEM_BLOCK_RE = re.compile(r"-----BEGIN [A-Z0-9 ]+PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]+PRIVATE KEY-----")


def sanitize_log_text(text: str, extra_secrets: Optional[List[str]] = None) -> str:
    """Redacts tokens, credentials, private keys, and URL secrets from log output."""
    if not text:
        return ""
    cleaned = str(text)
    cleaned = _PEM_BLOCK_RE.sub("[REDACTED_PRIVATE_KEY]", cleaned)
    cleaned = _URL_CREDS_RE.sub(r"\1***REDACTED***\3", cleaned)
    cleaned = _SECRET_KV_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    if extra_secrets:
        for secret in extra_secrets:
            if secret and len(secret) >= 6:
                cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def _collect_env_secrets() -> List[str]:
    keys = (
        "DISCORD_TOKEN",
        "DISCORD_CLIENT_SECRET",
        "SPOTIFY_CLIENT_SECRET",
        "SPOTIFY_TOKEN_ENCRYPTION_KEY",
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "DATABASE_URL",
    )
    vals: List[str] = []
    for k in keys:
        v = os.getenv(k, "").strip()
        if v and len(v) >= 6:
            vals.append(v)
    return vals


def build_updater_logger(log_file: str) -> logging.Logger:
    logger = logging.getLogger("SyncInkReleaseUpdater")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = False

    os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
    secret_vals = _collect_env_secrets()

    class _SanitizingFormatter(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            msg = super().format(record)
            return sanitize_log_text(msg, secret_vals)

    fmt = _SanitizingFormatter("%(asctime)s | %(levelname)-7s | %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = RotatingFileHandler(log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger


def parse_semver_tag(tag: str) -> Optional[Tuple[int, int, int, int, str]]:
    """Parse release tag into a comparable tuple; stable releases sort above prereleases."""
    m = SEMVER_TAG_RE.match((tag or "").strip())
    if not m:
        return None
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre = m.group(4) or ""
    is_stable = 1 if not pre else 0
    return (major, minor, patch, is_stable, pre)


def parse_public_key_to_allowed_signer(pubkey_path: str, principal: str = "syncink-release") -> str:
    """
    Validate external public key file and return a single `allowed_signers` entry.
    Supports either OpenSSH `.pub` (`ssh-ed25519 AAAA...`) or existing `allowed_signers`.
    """
    with open(pubkey_path, "r", encoding="utf-8") as f:
        lines = [ln.strip() for ln in f.read().splitlines() if ln.strip() and not ln.strip().startswith("#")]

    if not lines:
        raise ValueError(f"Public key file is empty: {pubkey_path}")

    line = lines[0]
    if "PRIVATE KEY" in line:
        raise ValueError("Refusing private key file where public key is required.")

    parts = line.split()
    if parts[0].startswith(("ssh-", "ecdsa-", "sk-")):
        if len(parts) < 2:
            raise ValueError(f"Malformed SSH public key line in {pubkey_path}")
        return f"{principal} {parts[0]} {parts[1]}\n"
    if len(parts) >= 3 and parts[1].startswith(("ssh-", "ecdsa-", "sk-")):
        return f"{parts[0]} {parts[1]} {parts[2]}\n"
    raise ValueError(f"Unsupported public key format in {pubkey_path}")


class SignedReleaseUpdater:
    def __init__(
        self,
        repo_dir: str,
        pubkey_path: str,
        state_file: str,
        log_file: str,
        health_url: str = "http://127.0.0.1:8888/api/status",
        remote: str = "origin",
        poll_interval_sec: float = 300.0,
        health_timeout_sec: float = 60.0,
        music_poll_sec: float = 10.0,
        idle_wait_timeout_sec: Optional[float] = None,
        pip_cmd: Optional[List[str]] = None,
        skip_pip: bool = False,
        start_cmd: Optional[List[str]] = None,
        external_only: bool = False,
        bot_cwd: Optional[str] = None,
        status_fetcher: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
        retention_days: int = 30,
    ):
        self.repo_dir = os.path.abspath(repo_dir)
        self.pubkey_path = os.path.abspath(os.path.expanduser(pubkey_path))
        self.state_file = os.path.abspath(os.path.expanduser(state_file))
        self.log_file = os.path.abspath(os.path.expanduser(log_file))
        self.log = build_updater_logger(self.log_file)

        self.health_url = health_url
        self.remote = remote
        self.poll_interval_sec = max(5.0, float(poll_interval_sec))
        self.health_timeout_sec = max(2.0, float(health_timeout_sec))
        self.music_poll_sec = max(0.05, float(music_poll_sec))
        self.idle_wait_timeout_sec = idle_wait_timeout_sec
        self.pip_cmd = pip_cmd or [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"]
        self.skip_pip = skip_pip
        self.start_cmd = start_cmd or [sys.executable, "main.py"]
        self.external_only = external_only
        self.bot_cwd = os.path.abspath(bot_cwd or self.repo_dir)
        self.retention_days = max(1, int(retention_days))

        self._status_fetcher = status_fetcher or self._default_fetch_status
        self.git_bin = shutil.which("git") or "git"
        self.ssh_keygen_bin = shutil.which("ssh-keygen") or "ssh-keygen"
        self.managed_proc: Optional[subprocess.Popen] = None
        self._stop_requested = False

        self.data_dir = os.path.join(self.repo_dir, "data")
        self.backups_dir = os.path.join(self.data_dir, "backups")
        self.pid_file = os.path.join(self.data_dir, "bot.pid")
        self.lock_file = os.path.join(self.data_dir, "update.lock")

        self.validate_external_pubkey()

    def validate_external_pubkey(self) -> str:
        """Verifies trusted public key exists outside the repository."""
        real_repo = os.path.realpath(self.repo_dir)
        real_pub = os.path.realpath(self.pubkey_path)
        if not os.path.isfile(real_pub):
            raise FileNotFoundError(f"Trusted release public key not found at: {self.pubkey_path}")
        try:
            if os.path.commonpath([real_repo, real_pub]) == real_repo:
                raise PermissionError(
                    f"Security error: public key '{self.pubkey_path}' must be stored OUTSIDE repo '{self.repo_dir}'."
                )
        except ValueError:
            pass
        return parse_public_key_to_allowed_signer(real_pub)

    def _run_git(self, args: List[str], timeout: float = 30.0) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        return subprocess.run(
            [self.git_bin, "-C", self.repo_dir, *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            env=env,
        )

    def load_state(self) -> Dict[str, Any]:
        if not os.path.isfile(self.state_file):
            return {"current_tag": None, "current_commit": None, "blocked_tags": {}}
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("current_tag", None)
                data.setdefault("current_commit", None)
                data.setdefault("blocked_tags", {})
                return data
        except Exception:
            pass
        return {"current_tag": None, "current_commit": None, "blocked_tags": {}}

    def save_state(self, state: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)

    def verify_tag_signature(self, tag: str) -> Tuple[bool, str]:
        """Cryptographically verifies an annotated release tag against the external public key."""
        t_res = self._run_git(["cat-file", "-t", f"refs/tags/{tag}"])
        if t_res.returncode != 0 or t_res.stdout.strip() != "tag":
            return False, f"Tag '{tag}' is not a signed annotated tag object."

        signer_line = self.validate_external_pubkey()
        principal = signer_line.split()[0]

        tmp_fd, tmp_allowed = tempfile.mkstemp(prefix="syncink_allowed_", text=True)
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as tf:
                tf.write(signer_line)

            v_res = self._run_git(
                [
                    "-c", "gpg.format=ssh",
                    "-c", f"gpg.ssh.program={self.ssh_keygen_bin}",
                    "-c", f"gpg.ssh.allowedSignersFile={tmp_allowed}",
                    "verify-tag",
                    tag,
                ],
                timeout=20.0,
            )
            combined = f"{v_res.stdout or ''}\n{v_res.stderr or ''}".strip()
            expected_phrase = f'good "git" signature for {principal}'.lower()
            if v_res.returncode == 0 and expected_phrase in combined.lower():
                return True, combined
            return False, combined or "Signature verification failed."
        finally:
            try:
                os.remove(tmp_allowed)
            except OSError:
                pass

    def _current_installed_version(self, state: Dict[str, Any]) -> Tuple[int, int, int, int, str]:
        cur_tag = state.get("current_tag")
        if cur_tag:
            parsed = parse_semver_tag(cur_tag)
            if parsed:
                return parsed
        desc = self._run_git(["describe", "--tags", "--exact-match", "HEAD"])
        if desc.returncode == 0:
            parsed = parse_semver_tag(desc.stdout.strip())
            if parsed:
                return parsed
        return (0, 0, 0, 1, "")

    def find_newest_verified_release(self) -> Optional[str]:
        """Fetches remote tags and returns the newest newer-than-current verified signed tag."""
        fetch_res = self._run_git(["fetch", "--tags", "--prune-tags", self.remote], timeout=30.0)
        if fetch_res.returncode != 0:
            self.log.warning(f"git fetch --tags failed: {fetch_res.stderr.strip()}")
            return None

        tags_res = self._run_git(["tag", "--list"])
        if tags_res.returncode != 0:
            return None

        state = self.load_state()
        current_ver = self._current_installed_version(state)
        blocked = set((state.get("blocked_tags") or {}).keys())

        candidates: List[Tuple[Tuple[int, int, int, int, str], str]] = []
        for raw_tag in tags_res.stdout.splitlines():
            tag = raw_tag.strip()
            if not tag:
                continue
            ver = parse_semver_tag(tag)
            if not ver:
                continue
            if ver <= current_ver:
                continue
            if tag in blocked:
                self.log.debug(f"Skipping previously failed release tag {tag}.")
                continue
            candidates.append((ver, tag))

        candidates.sort(key=lambda item: item[0], reverse=True)
        for _, tag in candidates:
            ok, detail = self.verify_tag_signature(tag)
            if ok:
                self.log.info(f"Verified newer signed release tag {tag}.")
                return tag
            self.log.warning(f"Ignoring tag {tag}: failed external key verification ({detail}).")
        return None

    @staticmethod
    def _default_fetch_status(url: str) -> Optional[Dict[str, Any]]:
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                if resp.status != 200:
                    return None
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return None

    def is_music_playing(self) -> Tuple[bool, int]:
        """Returns (is_playing, count) using /api/status telemetry."""
        data = self._status_fetcher(self.health_url)
        if not isinstance(data, dict):
            return False, 0
        if "playing_streams" in data:
            count = int(data.get("playing_streams") or 0)
            return count > 0, count
        count = int(data.get("active_voice") or 0)
        return count > 0, count

    def wait_until_no_music_playing(self, tag: str) -> bool:
        """Waits cleanly until no music is playing before applying `tag`."""
        start_wait = time.time()
        announced = False
        while not self._stop_requested:
            playing, count = self.is_music_playing()
            if not playing:
                if announced:
                    self.log.info(f"Playback ended; continuing update to {tag}.")
                return True
            if not announced:
                self.log.info(f"Waiting to apply {tag}: music currently active (streams={count}).")
                announced = True
            if self.idle_wait_timeout_sec is not None and (time.time() - start_wait) >= self.idle_wait_timeout_sec:
                self.log.info(f"Timed out waiting for playback to finish for {tag}; deferring to next check.")
                return False
            time.sleep(self.music_poll_sec)
        return False

    def _acquire_lock(self) -> None:
        os.makedirs(self.data_dir, exist_ok=True)
        with open(self.lock_file, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))

    def _release_lock(self) -> None:
        try:
            if os.path.isfile(self.lock_file):
                os.remove(self.lock_file)
        except OSError:
            pass

    @staticmethod
    def _pid_is_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        if sys.platform == "win32":
            res = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True)
            return f'"{pid}"' in (res.stdout or "")
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def _read_external_bot_pid(self) -> Optional[int]:
        if not os.path.isfile(self.pid_file):
            return None
        try:
            with open(self.pid_file, "r", encoding="utf-8") as f:
                pid = int(f.read().strip())
            if self._pid_is_alive(pid):
                return pid
        except Exception:
            pass
        return None

    def stop_bot(self) -> None:
        """Stops the managed or external bot process cleanly before updating."""
        if self.managed_proc is not None and self.managed_proc.poll() is None:
            self.log.info(f"Stopping supervised bot process (PID {self.managed_proc.pid})...")
            self.managed_proc.terminate()
            try:
                self.managed_proc.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                self.managed_proc.kill()
                self.managed_proc.wait(timeout=5.0)
            self.managed_proc = None
            return

        ext_pid = self._read_external_bot_pid()
        if ext_pid:
            self.log.info(f"Stopping external bot process (PID {ext_pid})...")
            try:
                os.kill(ext_pid, signal.SIGTERM)
            except OSError:
                return
            deadline = time.time() + 10.0
            while time.time() < deadline and self._pid_is_alive(ext_pid):
                time.sleep(0.25)
            if self._pid_is_alive(ext_pid):
                kill_sig = getattr(signal, "SIGKILL", signal.SIGTERM)
                try:
                    os.kill(ext_pid, kill_sig)
                except OSError:
                    pass

    def start_bot(self) -> None:
        """Starts the bot directly when supervising (external runners restart automatically once lock clears)."""
        if self.external_only:
            self.log.info("Update lock released; external runner will start the bot.")
            return
        self.log.info(f"Starting bot: {' '.join(self.start_cmd)}")
        self.managed_proc = subprocess.Popen(
            self.start_cmd,
            cwd=self.bot_cwd,
        )

    def wait_for_healthy(self) -> Tuple[bool, str]:
        """Verifies the restarted bot stays running and passes the health endpoint check."""
        deadline = time.time() + self.health_timeout_sec
        last_reason = "Health endpoint did not report ready within timeout."
        while time.time() < deadline:
            if self.managed_proc is not None:
                rc = self.managed_proc.poll()
                if rc is not None:
                    return False, f"Bot process exited during startup with exit code {rc}."

            data = self._status_fetcher(self.health_url)
            if isinstance(data, dict):
                st = str(data.get("status") or "").lower()
                online = data.get("is_online") is True
                if st in ("operational", "degraded") and online:
                    return True, f"Healthy (status={st})."
                last_reason = f"Bot responded with status={st or 'unknown'}, is_online={data.get('is_online')}."
            time.sleep(min(0.5, max(0.05, self.health_timeout_sec / 20.0)))
        return False, last_reason

    def install_requirements(self) -> Tuple[bool, str]:
        if self.skip_pip:
            return True, "pip skipped"
        req_file = os.path.join(self.repo_dir, "requirements.txt")
        if not os.path.isfile(req_file):
            return True, "no requirements.txt"
        self.log.info("Installing Python requirements...")
        res = subprocess.run(self.pip_cmd, cwd=self.repo_dir, capture_output=True, text=True, check=False)
        if res.returncode == 0:
            return True, "requirements installed"
        err = (res.stderr or res.stdout or "pip failed").strip()[-400:]
        return False, err

    def apply_release(self, tag: str) -> bool:
        """Executes backup -> checkout -> pip install -> restart -> health verify, rolling back on failure."""
        prev_res = self._run_git(["rev-parse", "HEAD"])
        prev_commit = prev_res.stdout.strip() if prev_res.returncode == 0 else ""
        if not prev_commit:
            self.log.error("Could not resolve current HEAD commit before update; aborting.")
            return False

        state = self.load_state()
        prev_tag = state.get("current_tag")

        # Clean backups >30 days and snapshot current DB & Audia profiles cleanly while bot stops
        cleanup_old_backups(self.backups_dir, max_age_days=self.retention_days)
        self._acquire_lock()
        backup_info: Dict[str, Any] = {}
        ok = False
        failure_reason = ""

        try:
            self.stop_bot()
            backup_info = create_data_backup(self.data_dir, self.backups_dir, prev_commit=prev_commit)
            self.log.info(f"Created pre-update backup (commit={prev_commit[:7]}).")

            co = self._run_git(["checkout", "--detach", f"refs/tags/{tag}"])
            if co.returncode != 0:
                failure_reason = f"git checkout failed: {co.stderr.strip()}"
            else:
                pip_ok, pip_msg = self.install_requirements()
                if not pip_ok:
                    failure_reason = f"requirements install failed: {pip_msg}"
                else:
                    ok = True
        finally:
            self._release_lock()

        if ok:
            self.start_bot()
            healthy, h_msg = self.wait_for_healthy()
            if healthy:
                new_commit = self._run_git(["rev-parse", "HEAD"]).stdout.strip()
                state["current_tag"] = tag
                state["current_commit"] = new_commit
                state["last_updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                self.save_state(state)
                self.log.info(f"Release {tag} active and verified ({h_msg}).")
                return True
            failure_reason = f"Post-update health check failed: {h_msg}"

        # Rollback on any failure & permanently block failing tag from retry
        self.log.error(f"Rolling back failed release {tag}: {failure_reason}")
        self._acquire_lock()
        try:
            self.stop_bot()
            self._run_git(["checkout", "--detach", prev_commit])
            if backup_info:
                restored = restore_data_backup(backup_info, self.data_dir)
                self.log.info(f"Data backup restore complete (restored={restored}).")
            blocked = dict(state.get("blocked_tags") or {})
            blocked[tag] = {
                "reason": sanitize_log_text(failure_reason),
                "failed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            state["blocked_tags"] = blocked
            state["current_tag"] = prev_tag
            state["current_commit"] = prev_commit
            self.save_state(state)
        finally:
            self._release_lock()

        self.start_bot()
        self.log.warning(f"Rollback finished to {prev_tag or prev_commit[:7]}; release {tag} blocked.")
        return False

    def run_once(self) -> Optional[bool]:
        """Checks once for a verified newer tag, waits for playback idle if found, and applies it."""
        tag = self.find_newest_verified_release()
        if not tag:
            return None
        if not self.wait_until_no_music_playing(tag):
            return False
        return self.apply_release(tag)

    def ensure_bot_running(self) -> None:
        if self.external_only:
            return
        ext_pid = self._read_external_bot_pid()
        if ext_pid:
            # An external start.sh process is running alongside us
            self.external_only = True
            self.log.info(f"Detected external bot process (PID {ext_pid}); coordinating updates alongside it.")
            return
        if self.managed_proc is None or self.managed_proc.poll() is not None:
            self.start_bot()

    def close(self) -> None:
        """Closes file handlers and stops any supervised child process."""
        if not self.external_only:
            self.stop_bot()
        for h in list(self.log.handlers):
            try:
                h.flush()
                h.close()
            except Exception:
                pass
        self.log.handlers.clear()

    def run_forever(self) -> None:
        self.log.info(
            f"Signed-release updater active (interval={int(self.poll_interval_sec)}s, remote={self.remote}, retention={self.retention_days}d)."
        )
        self.ensure_bot_running()
        try:
            while not self._stop_requested:
                try:
                    self.run_once()
                except Exception as exc:
                    self.log.error(f"Updater check cycle error: {exc}")

                sleep_until = time.time() + self.poll_interval_sec
                while not self._stop_requested and time.time() < sleep_until:
                    if not self.external_only and self.managed_proc is not None and self.managed_proc.poll() is not None:
                        self.log.warning("Supervised bot process exited unexpectedly; restarting...")
                        self.start_bot()
                    time.sleep(min(2.0, max(0.2, sleep_until - time.time())))
        finally:
            if not self.external_only and self.managed_proc is not None and self.managed_proc.poll() is None:
                self.stop_bot()


def main() -> int:
    parser = argparse.ArgumentParser(description="SyncInk Radio Signed-Release Updater")
    parser.add_argument("--repo-dir", default=ROOT_DIR)
    parser.add_argument(
        "--pubkey",
        default=os.getenv("SYNCINK_RELEASE_PUBKEY", "~/.config/syncink/release_signing.pub"),
    )
    parser.add_argument(
        "--state-file",
        default=os.getenv("SYNCINK_UPDATER_STATE", "~/.config/syncink/updater_state.json"),
    )
    parser.add_argument(
        "--log-file",
        default=os.getenv("SYNCINK_UPDATER_LOG", "~/.local/state/syncink/updater.log"),
    )
    parser.add_argument(
        "--health-url",
        default=f"http://127.0.0.1:{os.getenv('DASHBOARD_PORT') or os.getenv('PORT') or '8888'}/api/status",
    )
    parser.add_argument("--interval", type=float, default=300.0)
    parser.add_argument("--health-timeout", type=float, default=60.0)
    parser.add_argument("--skip-pip", action="store_true")
    parser.add_argument("--external-only", action="store_true")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    updater = SignedReleaseUpdater(
        repo_dir=args.repo_dir,
        pubkey_path=args.pubkey,
        state_file=args.state_file,
        log_file=args.log_file,
        health_url=args.health_url,
        poll_interval_sec=args.interval,
        health_timeout_sec=args.health_timeout,
        skip_pip=args.skip_pip,
        external_only=args.external_only,
    )

    def _handle_sig(signum, frame):
        updater._stop_requested = True

    signal.signal(signal.SIGINT, _handle_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_sig)

    if args.once:
        res = updater.run_once()
        return 0 if res is not False else 1
    updater.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

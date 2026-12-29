"""Resolve the desktop CLI and queue a fixed review request in one local conversation."""

from datetime import datetime, timezone
from itertools import count
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen


PROJECT = "vllm-project/vllm-gr"
REVIEWER = "candanzg"


class GitHubError(OSError):
    """Safe to log. Never include a credential, helper output or response body."""

    def __init__(self, message, retry_at=0):
        super().__init__(message)
        self.retry_at = retry_at


_retry_at = 0


def desktop_cli():
    # A global npm shim may point to a CLI that predates the queue command.
    explicit = os.environ.get("FEISHU_REVIEW_CODEX_EXE")
    candidates = [explicit] if explicit else []
    if not explicit:
        if os.name == "nt":
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "(Get-AppxPackage -Name OpenAI.Codex).InstallLocation"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
            )
            for path in result.stdout.decode(errors="replace").splitlines():
                candidates.append(Path(path.strip()) / "app" / "resources" / "codex.exe")
        candidates.append(shutil.which("codex.exe" if os.name == "nt" else "codex"))
    for path in candidates:
        if not path or not Path(path).is_file():
            continue
        help_text = subprocess.run(
            [path, "queue", "--help"], stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
        ).stdout
        if all(flag in help_text for flag in (b"--thread", b"--message", b"--resume")):
            return str(path)
    raise RuntimeError("未找到支持 queue 的桌面版 codex.exe，详见 README 的路径设置")


def _authorize(request):
    # Keep Git's response in memory only. Do not log helper output.
    query = f"protocol=https\nhost=github.com\nusername={REVIEWER}\n\n"
    try:
        result = subprocess.run(
            ["git", "-c", "credential.interactive=false", "credential", "fill"],
            input=query.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=15, env=dict(os.environ, GCM_INTERACTIVE="0", GIT_TERMINAL_PROMPT="0"),
        )
    except (OSError, subprocess.TimeoutExpired):
        raise GitHubError("无法调用 Git 凭据管理器") from None
    fields = dict(line.split(b"=", 1) for line in result.stdout.splitlines() if b"=" in line)
    if result.returncode or not fields.get(b"password"):
        raise GitHubError(f"Git 未提供 {REVIEWER} 的 GitHub 登录，请检查凭据管理器")
    if fields.get(b"username", b"").lower() != REVIEWER.encode():
        raise GitHubError(f"GitHub 登录与 {REVIEWER} 不匹配")
    # Do not forward the header on redirects.
    request.add_unredirected_header("Authorization", "Bearer " + fields[b"password"].decode("ascii"))


def github(path):
    global _retry_at
    if time.time() < _retry_at:
        raise GitHubError("GitHub API 限流", _retry_at)
    req = Request(
        f"https://api.github.com/repos/{PROJECT}/{path}",
        headers={"User-Agent": "FeishuGrReview", "Accept": "application/vnd.github+json"},
    )
    _authorize(req)
    try:
        with urlopen(req, timeout=15) as response:
            return json.load(response)
    except HTTPError as exc:
        if exc.code == 401:
            raise GitHubError(f"GitHub 登录失效，请检查 {REVIEWER} 的 Git 凭据") from None
        if exc.code == 429 or (exc.code == 403 and (
                exc.headers.get("X-RateLimit-Remaining") == "0" or "Retry-After" in exc.headers)):
            now = int(time.time())
            wait = exc.headers.get("Retry-After", "")
            reset = exc.headers.get("X-RateLimit-Reset", "")
            _retry_at = now + (int(wait) + 1 if wait.isdecimal() else 60)
            if exc.headers.get("X-RateLimit-Remaining") == "0" and reset.isdecimal():
                _retry_at = max(_retry_at, int(reset) + 1)
            raise GitHubError("GitHub API 限流", _retry_at) from None
        raise


def pull_head(number, *, require_open=True):
    """Only queue open PRs. A reviewed PR may already have been merged."""
    try:
        pr = github(f"pulls/{number}")
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if (pr["number"] != number or pr["base"]["repo"]["full_name"].lower() != PROJECT
            or (require_open and (pr["state"] != "open" or pr["draft"]))):
        return None
    sha = pr["head"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("GitHub 返回的提交 ID 不合法")
    return sha


def recent_by_reviewer(path, timestamp, since):
    separator = "&" if "?" in path else "?"
    for page in count(1):
        rows = github(f"{path}{separator}per_page=100&page={page}")
        for row in rows:
            if (row.get("user") or {}).get("login", "").lower() != REVIEWER:
                continue
            stamp = row.get(timestamp)
            if stamp and datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() >= since:
                yield row
        if len(rows) < 100:
            return


def reviewed_head(number, sha, since):
    """Return the version actually reviewed after dispatch, or None."""
    reviews = recent_by_reviewer(f"pulls/{number}/reviews", "submitted_at", since)
    versions = {
        r["commit_id"] for r in reviews
        if r.get("state") in {"COMMENTED", "APPROVED", "CHANGES_REQUESTED"}
        and r.get("commit_id")
    }
    if versions == {sha}:
        return sha
    # The desktop reviews a PR URL, so the author may have pushed while it waited.
    # An unrelated intermediate version must not complete the request.
    if versions:
        current = pull_head(number, require_open=False)
        if current in versions:
            return current
        if sha in versions:
            return sha
        if current != sha:
            return None
    # A plain /approve comment has no commit_id. Only accept it for the same head.
    stamp = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    comments = recent_by_reviewer(f"issues/{number}/comments?since={stamp}", "created_at", since)
    if any((c.get("body") or "").strip() == "/approve" for c in comments):
        if pull_head(number, require_open=False) == sha:
            return sha
    return None


def enqueue(exe, thread, number):
    message = f"review pr: https://github.com/{PROJECT}/pull/{number}"
    result = subprocess.run(
        [exe, "queue", "--thread", thread, "--message", message, "--resume"],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
    )
    if result.returncode:
        return "uncertain"
    # --resume can warn but still exit 0 after a successful enqueue. Never resend.
    if result.stderr.strip() or b"warning" in result.stdout.lower():
        return "queued_warning"
    return "queued"

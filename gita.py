#!/usr/bin/env python3
"""Gita - a small command-line helper for Git and Gitea.

Gita does not replace Git: it uses the installed git CLI and the Gitea REST
API behind the scenes. All user-facing messages are in English.
"""

from __future__ import annotations

import argparse
import fnmatch
import getpass
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

CONFIG_PATH = Path.home() / ".config" / "gita" / "config.json"

_SECRETS: set[str] = set()


class GitaError(Exception):
    """An error that is safe to show to the user."""


def remember_secret(secret: str | None) -> None:
    """Track secrets so they can be stripped from every error message."""
    if secret:
        _SECRETS.add(secret)


def sanitize(text: str) -> str:
    for secret in sorted(_SECRETS, key=len, reverse=True):
        text = text.replace(secret, "***")
    return text


COLOR_CODES = {
    "green": "\033[32m",
    "yellow": "\033[33m",
    "red": "\033[31m",
    "dim": "\033[2m",
}
RESET_CODE = "\033[0m"


def use_color(stream: Any) -> bool:
    """Decide whether to colorize output for the given stream."""
    setting = os.environ.get("GITA_COLOR", "auto").strip().lower()
    if setting in ("always", "1", "true", "yes"):
        return True
    if setting in ("never", "0", "false", "no"):
        return False
    if os.environ.get("NO_COLOR"):
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty() if isatty else False)


def paint(message: str, color: str, stream: Any) -> str:
    if not use_color(stream):
        return message
    return f"{COLOR_CODES[color]}{message}{RESET_CODE}"


def info(message: str) -> None:
    print(sanitize(message))


def success(message: str) -> None:
    print(paint(sanitize(message), "green", sys.stdout))


def hint(message: str) -> None:
    print(paint(sanitize(message), "dim", sys.stdout))


def warn(message: str) -> None:
    text = paint(f"Warning: {sanitize(message)}", "yellow", sys.stderr)
    print(text, file=sys.stderr)


def error(message: str) -> None:
    text = paint(f"Error: {sanitize(message)}", "red", sys.stderr)
    print(text, file=sys.stderr)


def get_config_path() -> Path:
    """Config location; can be overridden for tests or special setups."""
    override = os.environ.get("GITA_CONFIG")
    return Path(override) if override else CONFIG_PATH


def normalize_url(value: str) -> str:
    url = value.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise GitaError("The Gitea URL must start with http:// or https://.")
    if len(url) <= len("http://"):
        raise GitaError("The provided Gitea URL is incomplete.")
    return url


def validate_repo_name(name: str) -> str:
    name = name.strip()
    if not name or name in (".", ".."):
        raise GitaError("The repository name cannot be empty or a dot.")
    if any(ch.isspace() or ch in "/\\" for ch in name):
        raise GitaError(
            "The repository name cannot contain spaces or path separators."
        )
    if not all(ch.isalnum() or ch in "._-" for ch in name):
        raise GitaError(
            "The repository name may only contain letters, digits, dots, "
            "hyphens and underscores."
        )
    return name


def validate_github_user(value: str) -> str:
    """Validate a GitHub username (letters, digits and hyphens only)."""
    value = value.strip()
    if not value or not all(ch.isalnum() or ch == "-" for ch in value):
        raise GitaError(
            "The GitHub username may only contain letters, digits and hyphens."
        )
    return value


def validate_github_token(value: str) -> str:
    """Basic sanity check for a GitHub personal access token."""
    value = value.strip()
    if not value:
        raise GitaError("The GitHub token cannot be empty.")
    if any(ch.isspace() for ch in value):
        raise GitaError("The GitHub token cannot contain whitespace.")
    return value


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def load_config(path: Path | None = None) -> dict[str, str]:
    path = path or get_config_path()
    if not path.is_file():
        raise GitaError("Gita is not configured yet. Run: gita setup")
    try:
        with path.open("r", encoding="utf-8") as handle:
            config = json.load(handle)
    except (OSError, json.JSONDecodeError):
        raise GitaError(
            f"The configuration file is not readable: {path}. Run: gita setup"
        ) from None
    if not isinstance(config, dict):
        raise GitaError("The configuration has an invalid format. Run: gita setup")

    required = ("url", "owner", "ssh_host", "token")
    missing = [
        key
        for key in required
        if not isinstance(config.get(key), str) or not config[key]
    ]
    if missing:
        raise GitaError(
            "The configuration is missing: " + ", ".join(missing) + ". Run: gita setup"
        )
    remember_secret(config["token"])
    result = {
        "url": normalize_url(config["url"]),
        "owner": config["owner"],
        "ssh_host": config["ssh_host"],
        "token": config["token"],
    }
    github_user = config.get("github_user")
    if isinstance(github_user, str) and github_user.strip():
        result["github_user"] = validate_github_user(github_user)
    github_token = config.get("github_token")
    if isinstance(github_token, str) and github_token.strip():
        result["github_token"] = validate_github_token(github_token)
        remember_secret(result["github_token"])
    return result


def save_config(path: Path, config: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    content = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(content)
    except OSError as exc:
        raise GitaError(f"Could not save the configuration: {exc}") from None


# ---------------------------------------------------------------------------
# Persistent per-repo settings (survive local deletion / re-clone)
# ---------------------------------------------------------------------------

REPOS_CONFIG_PATH = Path.home() / ".config" / "gita" / "repos.json"
REPOS_CONFIG_ENV = "GITA_REPOS_CONFIG"
GITA_CONFIG_FILE = ".gita.json"
SAVED_DESTINATION_KEY = "destination"
SAVED_AUTO_GITIGNORE_KEY = "auto-gitignore"
SAVED_LAST_PUSH_KEY = "last_push"
LAST_PUSH_BRANCH_KEY = "gita.lastPushBranch"
LAST_PUSH_TARGETS_KEY = "gita.lastPushTargets"
LAST_PUSH_AT_KEY = "gita.lastPushAt"
_UNSET = object()


def get_repos_config_path() -> Path:
    """Location of saved per-repo settings; can be overridden for tests/setups."""
    override = os.environ.get(REPOS_CONFIG_ENV)
    return Path(override) if override else REPOS_CONFIG_PATH


def load_repos_config(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Read saved per-repo profiles. Missing/corrupt file yields an empty map."""
    path = path or get_repos_config_path()
    if not path.is_file():
        return {}
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        warn(f"Could not read saved repo settings at {path}; starting fresh.")
        return {}
    if not isinstance(data, dict):
        warn(f"Saved repo settings at {path} have an invalid format; starting fresh.")
        return {}
    return {
        str(name).strip().lower(): dict(entry)
        for name, entry in data.items()
        if isinstance(entry, dict)
    }


def save_repos_config(data: dict[str, dict[str, Any]], path: Path | None = None) -> None:
    path = path or get_repos_config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    content = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(content)
    except OSError as exc:
        raise GitaError(f"Could not save per-repo settings: {exc}") from None


def remember_repo_settings(
    *,
    key: str | None = None,
    destination: str | None | object = _UNSET,
    no_au_gitignore: bool | object = _UNSET,
    last_push: dict[str, str] | None | object = _UNSET,
) -> None:
    """Persist user flags and last-push metadata for a repository."""
    repo_key = (key or repo_settings_key()).strip().lower()
    if not repo_key or repo_key == ".":
        return
    data = load_repos_config()
    profile = dict(data.get(repo_key, {}))

    if destination is not _UNSET:
        if destination in ("gitea", "github"):
            profile[SAVED_DESTINATION_KEY] = destination
        else:
            profile.pop(SAVED_DESTINATION_KEY, None)
    if no_au_gitignore is not _UNSET:
        if no_au_gitignore:
            profile[SAVED_AUTO_GITIGNORE_KEY] = False
        else:
            profile.pop(SAVED_AUTO_GITIGNORE_KEY, None)
    if last_push is not _UNSET:
        if isinstance(last_push, dict) and last_push:
            profile[SAVED_LAST_PUSH_KEY] = dict(last_push)
        else:
            profile.pop(SAVED_LAST_PUSH_KEY, None)

    if profile:
        data[repo_key] = profile
    else:
        data.pop(repo_key, None)
    try:
        save_repos_config(data)
    except GitaError as exc:
        warn(str(exc))


def forget_repo_settings(name: str) -> bool:
    """Remove saved settings for a repository (called only once it is gone everywhere)."""
    key = name.strip().lower()
    if not key or key == ".":
        return False
    data = load_repos_config()
    if key not in data:
        return False
    data.pop(key)
    try:
        save_repos_config(data)
    except GitaError as exc:
        warn(str(exc))
        return False
    return True


def repo_settings_key(root: Path | None = None) -> str:
    """Stable, lowercase key for a repository, based on its origin URL or folder name."""
    root = root or repo_root()
    try:
        origin = require_origin(cwd=root)
    except GitaError:
        origin = ""
    if origin:
        try:
            return repo_name_from_url(origin).lower()
        except GitaError:
            pass
    return root.name.lower() or "unknown"


def _local_git_value(key: str, cwd: Path | None = None) -> str | None:
    result = git(["config", "--local", "--get", key], check=False, cwd=cwd)
    if result.returncode != 0:
        return None
    value = (result.stdout or "").strip()
    return value or None


def _looks_like_timestamp(value: str) -> bool:
    return len(value) >= 10 and value[4:5] == "-" and value[7:8] == "-"


def _local_settings_profile(cwd: Path | None = None) -> dict[str, Any]:
    """Build a saved profile from existing local-only git config values."""
    profile: dict[str, Any] = {}
    destination = _local_git_value(PUSH_RESTRICTION_KEY, cwd=cwd)
    if destination in ("gitea", "github"):
        profile[SAVED_DESTINATION_KEY] = destination
    no_au = _local_git_value(NO_AU_GITIGNORE_KEY, cwd=cwd)
    if no_au and no_au.lower() in ("true", "1", "yes", "on"):
        profile[SAVED_AUTO_GITIGNORE_KEY] = False
    branch = _local_git_value(LAST_PUSH_BRANCH_KEY, cwd=cwd) or ""
    targets = _local_git_value(LAST_PUSH_TARGETS_KEY, cwd=cwd) or ""
    at = _local_git_value(LAST_PUSH_AT_KEY, cwd=cwd) or ""
    if _looks_like_timestamp(at) and (branch or targets):
        profile[SAVED_LAST_PUSH_KEY] = {"branch": branch, "targets": targets, "at": at}
    return profile


def _local_branch_exists(name: str, cwd: Path | None = None) -> bool:
    result = git(["show-ref", "--verify", "--quiet", f"refs/heads/{name}"], check=False, cwd=cwd)
    return result.returncode == 0


def main_branch_name(root: Path | None = None) -> str:
    """Detect the repository's main branch (origin/HEAD, init.defaultBranch, main/master)."""
    head = git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], check=False, cwd=root)
    if head.returncode == 0:
        name = head.stdout.strip()
        prefix = "origin/"
        if name.startswith(prefix) and len(name) > len(prefix):
            branch = name[len(prefix) :]
            if _local_branch_exists(branch, cwd=root):
                return branch
    default = git(["config", "--get", "init.defaultBranch"], check=False, cwd=root)
    default_name = default.stdout.strip() if default.returncode == 0 else ""
    for candidate in (default_name, "main", "master"):
        if candidate and _local_branch_exists(candidate, cwd=root):
            return candidate
    sym = git(["symbolic-ref", "--short", "HEAD"], check=False, cwd=root)
    if sym.returncode == 0 and sym.stdout.strip():
        return sym.stdout.strip()
    return default_name or "main"


def flag_profile_from_file(data: dict[str, Any]) -> dict[str, Any]:
    """Keep only known, non-default flag values."""
    profile: dict[str, Any] = {}
    if data.get(SAVED_DESTINATION_KEY) in ("gitea", "github"):
        profile[SAVED_DESTINATION_KEY] = data[SAVED_DESTINATION_KEY]
    if data.get(SAVED_AUTO_GITIGNORE_KEY) is False:
        profile[SAVED_AUTO_GITIGNORE_KEY] = False
    return profile


def current_flag_profile() -> dict[str, Any]:
    """Build the tracked flag profile from the current local git config."""
    profile: dict[str, Any] = {}
    destination = get_push_restriction()
    if destination in ("gitea", "github"):
        profile[SAVED_DESTINATION_KEY] = destination
    if get_no_au_gitignore():
        profile[SAVED_AUTO_GITIGNORE_KEY] = False
    return profile


def ensure_main_branch_for_flags() -> str:
    """Flag changes are only allowed on the main branch (canonical .gita.json)."""
    root = repo_root()
    branch = main_branch_name(root)
    current = current_branch_name(allow_detached=True)
    if current != branch:
        switch = (
            f"gita branch switch {branch}"
            if _local_branch_exists(branch, cwd=root)
            else f"git switch --create {branch}"
        )
        raise GitaError(
            f"Flags can only be changed on the main branch '{branch}'. "
            f"Run: {switch}"
        )
    return branch


def read_main_flag_file(root: Path | None = None) -> dict[str, Any] | None:
    """Read flags from <main>:.gita.json, regardless of the currently checked out branch."""
    branch = main_branch_name(root)
    result = git(["show", f"{branch}:{GITA_CONFIG_FILE}"], check=False, cwd=root)
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout or "")
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return flag_profile_from_file(data)


def write_flag_file(profile: dict[str, Any], root: Path | None = None) -> tuple[bool, bool]:
    """Update/remove .gita.json in the working tree. Returns (changed, removed)."""
    root = root or repo_root()
    path = root / GITA_CONFIG_FILE
    clean = flag_profile_from_file(profile)
    if not clean:
        if path.exists():
            path.unlink()
            return True, True
        return False, False
    content = json.dumps(clean, indent=2, ensure_ascii=False) + "\n"
    try:
        existing = path.read_text(encoding="utf-8") if path.exists() else None
    except OSError:
        existing = None
    if existing == content:
        return False, False
    path.write_text(content, encoding="utf-8")
    return True, False


def flag_push_destinations(config: dict[str, str], primary: str, restriction: str) -> list[tuple[str, str]]:
    destinations: list[tuple[str, str]] = []
    if restriction in ("gitea", "both"):
        destinations.append(("Gitea", gitea_push_url(config, primary) if config else primary))
    if restriction in ("github", "both"):
        archive = configured_push_url(primary)
        github_user = config.get("github_user")
        if archive is None and github_user:
            try:
                archive = github_push_url(github_user, repo_name_from_url(primary))
            except GitaError:
                archive = None
        if archive:
            destinations.append(("GitHub", archive))
    return destinations


def commit_and_push_flag_file(
    profile: dict[str, Any], message: str, config_path: Path | None = None
) -> None:
    """Commit .gita.json alone on the main branch and push it to the allowed targets."""
    root = repo_root()
    changed, removed = write_flag_file(profile, root)
    if not changed:
        return
    tracked = git(["ls-files", "--error-unmatch", "--", GITA_CONFIG_FILE], check=False, cwd=root)
    if removed and tracked.returncode != 0:
        # An untracked local file was removed; there is nothing to commit or push.
        return
    branch = main_branch_name(root)
    if removed:
        git(["rm", "--quiet", "--", GITA_CONFIG_FILE], cwd=root)
    else:
        git(["add", "--", GITA_CONFIG_FILE], cwd=root)
    git(["commit", "-m", message, "--", GITA_CONFIG_FILE], cwd=root)
    success(f"Committed {GITA_CONFIG_FILE} on {branch}.")

    try:
        config = load_config(config_path)
    except GitaError:
        config = {}
    primary = require_origin(cwd=root)
    restriction = get_push_restriction() or "both"
    destinations = flag_push_destinations(config, primary, restriction)
    failures: list[str] = []
    for label, url in destinations:
        result = git(["push", url, branch], check=False, cwd=root)
        if result.returncode == 0:
            success(f"Pushed {GITA_CONFIG_FILE} commit to {label}: {url}")
        else:
            details = (result.stderr or result.stdout or "").strip()
            warn(f"Push to {label} failed: {details}")
            failures.append(label)
    if failures:
        raise GitaError(
            "Flag settings commit was not pushed to: "
            + ", ".join(failures)
            + ". Run 'gita push' to retry."
        )


def apply_saved_repo_settings(root: Path | None = None) -> None:
    """Restore flags from <main>:.gita.json (or saved profile) and last push from repos.json."""
    cwd = root or repo_root()
    key = repo_settings_key(cwd)
    data = load_repos_config()
    committed = read_main_flag_file(cwd)
    if isinstance(committed, dict):
        profile = dict(data.get(key, {}))
        changed = False
        for field in (SAVED_DESTINATION_KEY, SAVED_AUTO_GITIGNORE_KEY):
            if field in committed:
                if profile.get(field) != committed[field]:
                    profile[field] = committed[field]
                    changed = True
            elif field in profile:
                profile.pop(field)
                changed = True
        if changed:
            if profile:
                data[key] = profile
            else:
                data.pop(key, None)
            try:
                save_repos_config(data)
            except GitaError as exc:
                warn(str(exc))
        # .gita.json on the main branch is authoritative, including for local
        # config values left over from flags changed on another machine.
        set_push_restriction(committed.get(SAVED_DESTINATION_KEY), cwd=cwd)
        set_no_au_gitignore(committed.get(SAVED_AUTO_GITIGNORE_KEY) is False, cwd=cwd)
    elif key in data:
        profile = data[key]
    else:
        migrated = _local_settings_profile(cwd=cwd)
        if migrated:
            data[key] = migrated
            try:
                save_repos_config(data)
            except GitaError as exc:
                warn(str(exc))
        return

    destination = profile.get(SAVED_DESTINATION_KEY)
    if destination in ("gitea", "github") and _local_git_value(PUSH_RESTRICTION_KEY, cwd=cwd) is None:
        set_push_restriction(destination, cwd=cwd)
    if profile.get(SAVED_AUTO_GITIGNORE_KEY) is False and _local_git_value(NO_AU_GITIGNORE_KEY, cwd=cwd) is None:
        set_no_au_gitignore(True, cwd=cwd)

    last = profile.get(SAVED_LAST_PUSH_KEY)
    if isinstance(last, dict):
        for cfg_key, field in (
            (LAST_PUSH_BRANCH_KEY, "branch"),
            (LAST_PUSH_TARGETS_KEY, "targets"),
            (LAST_PUSH_AT_KEY, "at"),
        ):
            value = last.get(field)
            if isinstance(value, str) and value and _local_git_value(cfg_key, cwd=cwd) is None:
                git(["config", "--local", cfg_key, value], check=False, cwd=cwd)


def format_saved_profile(profile: dict[str, Any]) -> str:
    parts: list[str] = []
    destination = profile.get(SAVED_DESTINATION_KEY)
    if destination in ("gitea", "github"):
        parts.append(f"destination: {push_restriction_label(destination)}")
    if profile.get(SAVED_AUTO_GITIGNORE_KEY) is False:
        parts.append("auto-gitignore: disabled")
    last = profile.get(SAVED_LAST_PUSH_KEY)
    if isinstance(last, dict):
        targets = str(last.get("targets", "")).replace("+", ",")
        branch = str(last.get("branch", ""))
        at = str(last.get("at", ""))
        details = ", ".join(part for part in (targets, branch, at) if part)
        if details:
            parts.append(f"last push: {details}")
    return "; ".join(parts) or "(no non-default settings)"


# ---------------------------------------------------------------------------
# Gitea API
# ---------------------------------------------------------------------------


class GiteaClient:
    """Minimal Gitea REST API client with only the required operations."""

    def __init__(
        self,
        url: str,
        token: str,
        urlopen: Callable[..., Any] | None = None,
    ) -> None:
        self.base_url = normalize_url(url)
        self.token = token
        remember_secret(token)
        self._urlopen = urlopen or urllib.request.urlopen
        self._user: dict[str, Any] | None = None

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> Any:
        url = self.base_url + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Accept": "application/json",
            "Authorization": f"token {self.token}",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)

        try:
            with self._urlopen(request, timeout=15) as response:
                raw = response.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else None
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code == 404 and allow_404:
                return None
            raise self._http_error(code) from None
        except urllib.error.URLError as exc:
            detail = getattr(exc, "reason", exc)
            raise GitaError(
                "The Gitea server is unreachable. Check the URL, the network "
                f"and the token. Details: {detail}"
            ) from None
        except (TimeoutError, OSError) as exc:
            raise GitaError(f"The Gitea server is unreachable. Details: {exc}") from None
        except json.JSONDecodeError:
            raise GitaError("The Gitea server returned invalid JSON.") from None

    @staticmethod
    def _http_error(code: int) -> GitaError:
        if code in (401, 403):
            return GitaError(
                "Invalid or expired API token, or insufficient permissions "
                f"(HTTP {code}). Create a token at Settings → Applications → Generate Token."
            )
        return GitaError(f"The Gitea server returned an error (HTTP {code}).")

    def get_user(self) -> dict[str, Any]:
        if self._user is None:
            user = self._request("GET", "/api/v1/user")
            if not isinstance(user, dict) or not user.get("login"):
                raise GitaError("Gitea did not return any user information.")
            self._user = user
        return self._user

    def repo_exists(self, owner: str, repo: str) -> bool:
        quoted = urllib.parse.quote(f"{owner}/{repo}", safe="/")
        result = self._request("GET", f"/api/v1/repos/{quoted}", allow_404=True)
        return result is not None

    def create_repo(self, owner: str, repo: str, private: bool = False) -> Any:
        login = str(self.get_user().get("login", owner))
        if login.lower() == owner.lower():
            path = "/api/v1/user/repos"
        else:
            path = f"/api/v1/org/{urllib.parse.quote(owner, safe='')}/repos"
        return self._request(
            "POST",
            path,
            payload={
                "name": repo,
                "private": private,
                "auto_init": False,
                "description": "",
            },
        )

    def list_repos(self, owner: str) -> list[dict[str, Any]]:
        repos = self._request("GET", "/api/v1/user/repos?limit=100")
        if not isinstance(repos, list):
            return []
        return [
            repo
            for repo in repos
            if isinstance(repo, dict)
            and str(repo.get("owner", {}).get("login", "")).lower() == owner.lower()
        ]

    def delete_repo(self, owner: str, repo: str) -> None:
        quoted_owner = urllib.parse.quote(owner, safe="")
        quoted_repo = urllib.parse.quote(repo, safe="")
        self._request("DELETE", f"/api/v1/repos/{quoted_owner}/{quoted_repo}")


class GitHubClient:
    """Minimal GitHub REST API client for repo existence/create checks."""

    def __init__(
        self,
        user: str,
        token: str,
        urlopen: Callable[..., Any] | None = None,
    ) -> None:
        self.user = validate_github_user(user)
        self.token = validate_github_token(token)
        remember_secret(token)
        self.base_url = "https://api.github.com"
        self._urlopen = urlopen or urllib.request.urlopen

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> Any:
        url = self.base_url + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": "gita",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)

        try:
            with self._urlopen(request, timeout=15) as response:
                raw = response.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else None
        except urllib.error.HTTPError as exc:
            code = exc.code
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                body = ""
            exc.close()
            if code == 404 and allow_404:
                return None
            raise self._http_error(code, body) from None
        except urllib.error.URLError as exc:
            detail = getattr(exc, "reason", exc)
            raise GitaError(
                "GitHub is unreachable. Check the network/token. "
                f"Details: {detail}"
            ) from None
        except (TimeoutError, OSError) as exc:
            raise GitaError(f"GitHub is unreachable. Details: {exc}") from None
        except json.JSONDecodeError:
            raise GitaError("GitHub returned invalid JSON.") from None

    @staticmethod
    def _http_error(code: int, body: str = "") -> GitaError:
        if code in (401, 403):
            return GitaError(
                "Invalid or expired GitHub token, or insufficient permissions "
                f"(HTTP {code})."
            )
        if code == 422:
            return GitaError(
                f"GitHub rejected the repository request (HTTP 422). {body.strip()}"
            ).__class__(  # keep simple message
                f"GitHub rejected the repository request (HTTP 422)."
            ) if False else GitaError(
                f"GitHub rejected the repository request (HTTP 422)."
            )
        return GitaError(f"GitHub returned an error (HTTP {code}).")

    def repo_exists(self, owner: str, repo: str) -> bool:
        quoted = urllib.parse.quote(f"{owner}/{repo}", safe="/")
        result = self._request("GET", f"/repos/{quoted}", allow_404=True)
        return result is not None

    def create_repo(self, owner: str, repo: str, private: bool = False) -> Any:
        # Only user repos are supported (matches config.github_user).
        if owner.lower() != self.user.lower():
            raise GitaError(
                f"GitHub repo creation is only supported for the configured user ({self.user})."
            )
        try:
            return self._request(
                "POST",
                "/user/repos",
                payload={
                    "name": repo,
                    "private": private,
                    "auto_init": False,
                    "description": "",
                },
            )
        except GitaError as exc:
            # Idempotent if it already exists (race / partial state)
            if "422" in str(exc) and self.repo_exists(owner, repo):
                return None
            raise

    def delete_repo(self, owner: str, repo: str) -> None:
        if owner.lower() != self.user.lower():
            raise GitaError(
                f"GitHub repo deletion is only supported for the configured user ({self.user})."
            )
        quoted_owner = urllib.parse.quote(owner, safe="")
        quoted_repo = urllib.parse.quote(repo, safe="")
        self._request("DELETE", f"/repos/{quoted_owner}/{quoted_repo}")


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def git(
    args: list[str],
    *,
    check: bool = True,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    if shutil.which("git") is None:
        raise GitaError("Git is not installed or is not available on PATH.")
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise GitaError(f"Could not start git: {exc}") from None
    if check and result.returncode != 0:
        details = (result.stderr or result.stdout or "").strip()
        command = "git " + " ".join(args)
        raise GitaError(f"Git command failed ({command}).\n{details}")
    return result


def require_repo() -> None:
    result = git(["rev-parse", "--is-inside-work-tree"], check=False)
    if result.returncode != 0 or result.stdout.strip() != "true":
        raise GitaError("The current directory is not a Git repository. Run: gita init")
    apply_saved_repo_settings()


def require_origin(cwd: Path | None = None) -> str:
    result = git(["remote", "get-url", "origin"], check=False, cwd=cwd)
    if result.returncode != 0:
        raise GitaError(
            "There is no 'origin' remote. Run: gita init <repository_name>"
        )
    return result.stdout.strip()


def configure_git_ssh_rewrite(url: str, ssh_host: str) -> None:
    """Rewrite this Gitea's HTTP URLs to the SSH host alias in global git config.

    This makes git push/pull/clone use the SSH key instead of asking for a
    username/password, for every existing and future repository pointing at the
    configured Gitea web URL.
    """
    parsed = urllib.parse.urlsplit(url)
    netloc = parsed.netloc.lower()
    if parsed.scheme not in ("http", "https") or not netloc:
        return
    key = f"url.{ssh_host}:.insteadOf"
    prefixes = sorted({f"{scheme}://{netloc}/" for scheme in ("http", "https")})
    try:
        current = git(["config", "--global", "--get-all", key], check=False)
        present = {line.strip() for line in current.stdout.splitlines() if line.strip()}
        missing = [prefix for prefix in prefixes if prefix not in present]
        failed = False
        for prefix in missing:
            result = git(["config", "--global", "--add", key, prefix], check=False)
            if result.returncode != 0:
                failed = True
                details = (result.stderr or result.stdout or "").strip()
                warn(f"Could not configure git SSH rewrite for {prefix}: {details}")
        if missing and not failed:
            success(
                f"Git HTTP -> SSH rewrite configured: "
                f"{', '.join(prefixes)} -> {ssh_host}:"
            )
    except GitaError as exc:
        warn(f"Could not configure git SSH rewrite: {exc}")


PUSH_TARGETS = ("gitea", "github", "both")
PUSH_RESTRICTION_KEY = "gita.pushTarget"
NO_AU_GITIGNORE_KEY = "gita.noAuGitignore"
IGNORE_PATTERNS_FILE = Path(__file__).resolve().parent / "ignore_patterns.txt"
DEFAULT_AUTO_GITIGNORE_PATTERNS = [
    "__pycache__/",
    "*.py[cod]",
    "*$py.class",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    "*.egg-info/",
    "build/",
    "dist/",
    ".venv/",
    "venv/",
    ".DS_Store",
]
AUTO_GITIGNORE_HEADER = "# gita auto-ignore"


def load_auto_gitignore_patterns(path: Path | None = None) -> list[str]:
    """Load ignore patterns from a file (one per line, # comments allowed)."""
    path = path or IGNORE_PATTERNS_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return list(DEFAULT_AUTO_GITIGNORE_PATTERNS)

    patterns: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        patterns.append(line)
    return patterns or list(DEFAULT_AUTO_GITIGNORE_PATTERNS)


AUTO_GITIGNORE_PATTERNS = load_auto_gitignore_patterns()


def repo_root() -> Path:
    result = git(["rev-parse", "--show-toplevel"], check=False)
    if result.returncode != 0:
        return Path.cwd()
    root = (result.stdout or "").strip()
    return Path(root) if root else Path.cwd()


def ensure_auto_gitignore(root: Path | None = None) -> list[str]:
    """Ensure common junk patterns exist in .gitignore (append-only)."""
    root = root or repo_root()
    path = root / ".gitignore"
    try:
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError:
        return []

    lines = existing.splitlines()
    present = {line.strip() for line in lines if line.strip()}
    missing = [p for p in AUTO_GITIGNORE_PATTERNS if p not in present]
    if not missing:
        return []

    new_content = existing
    if new_content and not new_content.endswith("\n"):
        new_content += "\n"
    if AUTO_GITIGNORE_HEADER not in present:
        if new_content:
            new_content += "\n"
        new_content += AUTO_GITIGNORE_HEADER + "\n"
    new_content += "\n".join(missing) + "\n"
    path.write_text(new_content, encoding="utf-8")
    return missing


def _matches_auto_pattern(path: str, pattern: str) -> bool:
    normalized = path.replace("\\", "/")
    if pattern.endswith("/"):
        name = pattern.rstrip("/")
        parts = normalized.split("/")
        return any(fnmatch.fnmatch(part, name) for part in parts[:-1]) or fnmatch.fnmatch(
            parts[-1], name
        )
    return fnmatch.fnmatch(normalized, pattern) or fnmatch.fnmatch(Path(normalized).name, pattern)


def untrack_auto_ignored(root: Path | None = None) -> list[str]:
    """Untrack files that are already tracked but match auto-ignore patterns."""
    root = root or repo_root()
    result = git(["ls-files", "-z"], check=False, cwd=root)
    if result.returncode != 0:
        return []
    tracked = [p for p in (result.stdout or "").split("\0") if p]
    to_untrack = [
        p for p in tracked if any(_matches_auto_pattern(p, pat) for pat in AUTO_GITIGNORE_PATTERNS)
    ]
    if not to_untrack:
        return []
    git(["rm", "--cached", "--ignore-unmatch", "--", *to_untrack], check=False, cwd=root)
    return to_untrack


def repo_name_from_url(url: str) -> str:
    """Extract the repository name from a Git clone/push URL."""
    cleaned = url.strip()
    if "://" in cleaned:
        path = urllib.parse.urlparse(cleaned).path
    elif ":" in cleaned:
        path = cleaned.split(":", 1)[1]
    else:
        path = cleaned
    name = path.rstrip("/").rsplit("/", 1)[-1]
    if name.endswith(".git"):
        name = name[:-4]
    try:
        return validate_repo_name(name)
    except GitaError:
        raise GitaError(
            f"Could not determine the repository name from the origin URL: {url}"
        ) from None


def looks_like_git_url(value: str) -> bool:
    """Return True when the value looks like a full git URL instead of a repo name."""
    value = value.strip()
    return "://" in value or value.startswith("git@") or (":" in value and "/" in value)


def github_push_url(user: str, repo: str) -> str:
    """Build the SSH push URL for the optional GitHub archive."""
    return f"git@github.com:{user}/{repo}.git"


def configured_push_url(primary: str) -> str | None:
    """Prefer a push URL already configured on the 'origin' remote."""
    result = git(["config", "--get-all", "remote.origin.pushurl"], check=False)
    configured = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return next((url for url in configured if url != primary), None)


def push_restriction_label(value: str | None) -> str:
    if value == "gitea":
        return "Gitea only"
    if value == "github":
        return "GitHub only"
    return "no restriction (both allowed)"


def get_push_restriction() -> str | None:
    result = git(["config", "--local", "--get", PUSH_RESTRICTION_KEY], check=False)
    if result.returncode != 0:
        return None
    value = (result.stdout or "").strip().lower()
    return value if value in ("gitea", "github") else None


def set_push_restriction(value: str | None, *, cwd: Path | None = None) -> None:
    if value is None:
        git(["config", "--local", "--unset-all", PUSH_RESTRICTION_KEY], check=False, cwd=cwd)
        return
    git(["config", "--local", PUSH_RESTRICTION_KEY, value], cwd=cwd)


def get_no_au_gitignore() -> bool:
    result = git(["config", "--local", "--get", NO_AU_GITIGNORE_KEY], check=False)
    if result.returncode != 0:
        return False
    value = (result.stdout or "").strip().lower()
    return value in ("true", "1", "yes", "on")


def set_no_au_gitignore(enabled: bool | None, *, cwd: Path | None = None) -> None:
    if not enabled:
        git(["config", "--local", "--unset-all", NO_AU_GITIGNORE_KEY], check=False, cwd=cwd)
        return
    git(["config", "--local", NO_AU_GITIGNORE_KEY, "true"], cwd=cwd)


def choose_push_target(args: argparse.Namespace, restriction: str | None = None) -> str:
    """Ask where to push, unless --to was provided for non-interactive use."""
    selected = getattr(args, "to", None)
    if selected:
        return selected

    if restriction == "gitea":
        info("Where should the push go? (restricted: Gitea only)")
        info("  1) Gitea only")
        try:
            value = input("Choice [1]: ").strip()
        except EOFError:
            raise GitaError("Push target selection was interrupted.") from None
        choices = {"": "gitea", "1": "gitea"}
        if value not in choices:
            raise GitaError("Invalid choice. Enter 1 (this repository is restricted to Gitea).")
        return choices[value]

    if restriction == "github":
        info("Where should the push go? (restricted: GitHub only)")
        info("  1) GitHub only (archive)")
        try:
            value = input("Choice [1]: ").strip()
        except EOFError:
            raise GitaError("Push target selection was interrupted.") from None
        choices = {"": "github", "1": "github"}
        if value not in choices:
            raise GitaError("Invalid choice. Enter 1 (this repository is restricted to GitHub).")
        return choices[value]

    info("Where should the push go?")
    info("  1) Gitea only")
    info("  2) GitHub only (archive)")
    info("  3) Both")
    try:
        value = input("Choice [3]: ").strip()
    except EOFError:
        raise GitaError("Push target selection was interrupted.") from None

    choices = {"": "both", "1": "gitea", "2": "github", "3": "both"}
    if value not in choices:
        raise GitaError("Invalid choice. Enter 1, 2 or 3.")
    return choices[value]


def choose_init_target(args: argparse.Namespace, config: dict[str, str]) -> str:
    """Ask where to create the repo, unless --to was provided."""
    selected = getattr(args, "to", None)
    if selected:
        return selected

    has_github = bool(config.get("github_user") and config.get("github_token"))
    default = "3" if has_github else "1"
    default_label = "both" if has_github else "gitea"

    info("Where should the repository be created?")
    info("  1) Gitea only")
    info("  2) GitHub only")
    info("  3) Both (Gitea + GitHub)")
    try:
        value = input(f"Choice [{default}]: ").strip()
    except EOFError:
        raise GitaError("Target selection was interrupted.") from None

    choices = {"": default_label, "1": "gitea", "2": "github", "3": "both"}
    if value not in choices:
        raise GitaError("Invalid choice. Enter 1, 2 or 3.")
    return choices[value]


def ssh_remote(config: dict[str, str], repo: str) -> str:
    return f"{config['ssh_host']}:{config['owner']}/{repo}.git"


def gitea_push_url(config: dict[str, str], primary: str) -> str:
    """Return the Gitea push URL for the current repository.

    ``origin`` normally points at Gitea (repositories made by ``gita init`` or
    ``gita clone``). When it points elsewhere, for example at the GitHub
    archive, the Gitea remote is derived from the configured SSH host and owner
    instead of reusing the origin URL.
    """
    if "github.com" not in primary.lower():
        return primary
    return ssh_remote(config, repo_name_from_url(primary))


def ensure_origin(config: dict[str, str], repo: str, *, url: str | None = None) -> None:
    url = url or ssh_remote(config, repo)
    current = git(["remote", "get-url", "origin"], check=False)
    if current.returncode != 0:
        git(["remote", "add", "origin", url])
        success(f"Origin remote added: {url}")
    elif current.stdout.strip() != url:
        git(["remote", "set-url", "origin", url])
        success(f"Origin remote updated: {url}")
    else:
        success(f"Origin remote already points to: {url}")


# ---------------------------------------------------------------------------
# Branch helpers
# ---------------------------------------------------------------------------

BRANCH_ACTIONS = ("add", "remove", "switch", "list")


def list_local_branches() -> list[str]:
    result = git(["for-each-ref", "--format=%(refname:short)", "refs/heads"], check=False)
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def local_branch_exists(name: str) -> bool:
    result = git(["show-ref", "--verify", "--quiet", f"refs/heads/{name}"], check=False)
    return result.returncode == 0


def current_branch_name(*, allow_detached: bool = False) -> str:
    branch = git(["rev-parse", "--abbrev-ref", "HEAD"], check=False)
    if branch.returncode == 0:
        name = branch.stdout.strip()
    else:
        # unborn HEAD (fresh repo with no commits yet)
        sym = git(["symbolic-ref", "--short", "HEAD"], check=False)
        name = sym.stdout.strip() if sym.returncode == 0 else ""
    if not name:
        raise GitaError("Could not determine the current branch.")
    if name == "HEAD" and not allow_detached:
        raise GitaError("Cannot continue from a detached HEAD.")
    return name


def validate_branch_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise GitaError("Branch name cannot be empty.")
    if any(ch.isspace() for ch in name):
        raise GitaError("Branch name cannot contain whitespace.")
    result = git(["check-ref-format", "--branch", name], check=False)
    if result.returncode != 0:
        raise GitaError(f"Invalid branch name: {name}")
    return name


def choose_branch_action(args: argparse.Namespace) -> str:
    action = getattr(args, "action", None)
    if action in BRANCH_ACTIONS:
        return action
    # convenience forms: gita branch <name> --remove
    if getattr(args, "remove", False):
        return "remove"
    info("What should gita do with the branch?")
    info("  1) add")
    info("  2) remove")
    info("  3) switch")
    info("  4) list")
    try:
        value = input("Choice: ").strip().lower()
    except EOFError:
        raise GitaError("Branch action selection was interrupted.") from None
    choices = {
        "1": "add",
        "2": "remove",
        "3": "switch",
        "4": "list",
        "add": "add",
        "remove": "remove",
        "switch": "switch",
        "list": "list",
    }
    if value not in choices:
        raise GitaError("Invalid choice. Enter 1, 2, 3 or 4 (add/remove/switch/list).")
    return choices[value]


def prompt_branch_name(action: str) -> str:
    try:
        value = input(f"Branch name to {action}: ").strip()
    except EOFError:
        raise GitaError("Branch name input was interrupted.") from None
    return validate_branch_name(value)


def resolve_branch_name(args: argparse.Namespace, action: str) -> str:
    # Supported forms:
    #   gita branch add foo
    #   gita branch foo --remove
    #   gita branch foo          (action chosen interactively later? we handle earlier)
    name = getattr(args, "name", None)
    action_arg = getattr(args, "action", None)
    if action_arg in BRANCH_ACTIONS and name:
        return validate_branch_name(name)
    # if action was inferred (e.g. --remove) and first positional ended up in action
    if action_arg not in BRANCH_ACTIONS and action_arg:
        # action_arg is actually a branch name in this parse shape
        return validate_branch_name(action_arg)
    if name:
        return validate_branch_name(name)
    return prompt_branch_name(action)

def confirm_yes_no(prompt: str) -> bool:
    try:
        value = input(f"{prompt} [Yes/No]: ").strip().lower()
    except EOFError:
        raise GitaError("Confirmation input was interrupted.") from None
    if value in ("yes", "y"):
        return True
    if value in ("no", "n", ""):
        return False
    raise GitaError("Invalid choice. Please answer Yes or No.")


def collect_remote_push_urls(config: dict[str, str] | None = None) -> list[tuple[str, str]]:
    # Return remote push URLs (label, url) for branch delete targets.
    config = config or {}
    urls: list[tuple[str, str]] = []
    primary_res = git(["remote", "get-url", "origin"], check=False)
    primary_url = primary_res.stdout.strip() if primary_res.returncode == 0 else ""
    if not primary_url:
        return urls

    primary_label = "GitHub" if "github.com" in primary_url.lower() else "Gitea/origin"
    urls.append((primary_label, primary_url))
    if "github.com" in primary_url.lower() and config.get("ssh_host") and config.get("owner"):
        try:
            urls.append(("Gitea", ssh_remote(config, repo_name_from_url(primary_url))))
        except GitaError:
            pass

    archive = configured_push_url(primary_url)
    github_user = config.get("github_user")
    if archive:
        urls.append(("GitHub" if "github.com" in archive.lower() else "remote", archive))
    elif github_user:
        try:
            urls.append(("GitHub", github_push_url(github_user, repo_name_from_url(primary_url))))
        except GitaError:
            pass

    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for label, url in urls:
        if url and url not in seen:
            seen.add(url)
            out.append((label, url))
    return out



def choose_push_branch(args: argparse.Namespace) -> str:
    selected = getattr(args, "branch", None)
    if selected:
        name = validate_branch_name(selected)
        # allow unborn HEAD branch name (fresh repo, no commits yet)
        branches = list_local_branches()
        if branches and not local_branch_exists(name):
            raise GitaError(f"Branch does not exist locally: {name}")
        return name

    branches = list_local_branches()
    current = current_branch_name(allow_detached=True)
    default = "main" if ("main" in branches or not branches) else (current if current != "HEAD" and current in branches else (branches[0] if branches else "main"))

    if not branches:
        # unborn HEAD (fresh repo, no commits yet) - no local refs to list
        info(f"No local commits yet. Pushing current branch: {default}")
        return default

    info("Which branch should be pushed?")
    for i, name in enumerate(branches, start=1):
        marker = " (current)" if name == current else ""
        default_marker = " [default]" if name == default else ""
        info(f"  {i}) {name}{marker}{default_marker}")
    try:
        value = input(f"Choice [{default}]: ").strip()
    except EOFError:
        raise GitaError("Branch selection was interrupted.") from None

    if not value:
        chosen = default
    elif value.isdigit():
        idx = int(value)
        if idx < 1 or idx > len(branches):
            raise GitaError("Invalid branch choice.")
        chosen = branches[idx - 1]
    else:
        chosen = validate_branch_name(value)

    if not local_branch_exists(chosen):
        raise GitaError(f"Branch does not exist locally: {chosen}")
    return chosen


def open_in_vscode() -> None:
    if shutil.which("code") is None:
        warn("The 'code' command is not available, so the editor was not opened.")
        return
    try:
        result = subprocess.run(
            ["code", "."],
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        warn(f"Could not open Visual Studio Code: {exc}")
        return
    if result.returncode != 0:
        warn("Could not open Visual Studio Code.")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def prompt_required(
    label: str, hints: list[str], default: str | None = None
) -> str:
    """Ask for a value, showing where to find it on separate lines."""
    info(f"\n{label}")
    if default:
        hint(f"  Current: {default} (press Enter to keep it)")
    for line in hints:
        hint(f"  {line}")
    try:
        value = input("  > ").strip()
    except EOFError:
        raise GitaError("Input was interrupted.") from None
    if not value:
        if default:
            return default
        raise GitaError(f"{label} cannot be empty.")
    return value


def prompt_optional(label: str, hints: list[str]) -> str:
    """Ask for an optional value; Enter means 'skip'."""
    info(f"\n{label}")
    for line in hints:
        hint(f"  {line}")
    try:
        return input("  > ").strip()
    except EOFError:
        raise GitaError("Input was interrupted.") from None


def ask_github_user(current: str | None = None) -> str | None:
    """Prompt for the optional GitHub username, keeping the old one on Enter."""
    check = (
        "Check: press Enter to keep the current value."
        if current
        else "Check: press Enter to skip."
    )
    if current:
        hint(f"Current GitHub user: {current}")
    value = prompt_optional(
        "GitHub username (optional)",
        [
            "Where: your profile at github.com/<username>.",
            "Example: SilentDev",
            check,
        ],
    )
    if not value:
        return current
    return validate_github_user(value)


def ask_github_token(current: str | None = None) -> str | None:
    """Prompt for an optional GitHub token, keeping the old one on Enter."""
    if current:
        hint("Current GitHub token: configured (hidden).")
        hint("  Press Enter to keep it, or type a new token to replace it.")
        hint("  Type 'clear' to remove the saved token.")
    else:
        hint("  Where: GitHub -> Settings -> Developer settings -> Personal access tokens.")
        hint("  Needed for creating GitHub repos via gita init. Push can work over SSH without it.")
        hint("  Press Enter to skip.")
    try:
        value = getpass.getpass("GitHub API token (optional): ").strip()
    except (EOFError, KeyboardInterrupt):
        raise GitaError("Token input was interrupted.") from None
    if not value:
        return current
    if value.lower() == "clear":
        return None
    return validate_github_token(value)


def cmd_setup(args: argparse.Namespace, config_path: Path | None = None) -> None:
    path = config_path or get_config_path()

    if getattr(args, "github", False):
        config = load_config(path)
        github_user = ask_github_user(config.get("github_user"))
        if github_user:
            config["github_user"] = github_user
            github_token = ask_github_token(config.get("github_token"))
            if github_token:
                config["github_token"] = github_token
            else:
                config.pop("github_token", None)
        else:
            config.pop("github_user", None)
            config.pop("github_token", None)
        save_config(path, config)
        if github_user:
            msg = f"GitHub account saved: {github_user} ({path})."
            if config.get("github_token"):
                msg += " GitHub token saved."
            else:
                msg += " No GitHub token saved (repo creation via init will need one)."
            success(msg)
        else:
            info(f"No GitHub account configured ({path}).")
        return

    existing: dict[str, str] = {}
    if path.is_file():
        try:
            existing = load_config(path)
        except GitaError:
            warn(f"Existing configuration at {path} is invalid; starting fresh.")

    info("Enter your self-hosted Gitea details:")

    url = normalize_url(
        prompt_required(
            "Gitea web/API URL",
            [
                "Where: the address you open in your browser.",
                "Example: http://gitea.example.com:3000",
            ],
            existing.get("url"),
        )
    )
    owner = prompt_required(
        "Gitea user/owner",
        [
            "Where: Settings -> Profile in your Gitea.",
            "Example: SilentDev",
        ],
        existing.get("owner"),
    )
    ssh_host = prompt_required(
        "SSH host alias",
        [
            "Where: the word after 'Host ' in ~/.ssh/config (only that word).",
            "Example: gitea",
            "Check:  grep '^Host ' ~/.ssh/config",
        ],
        existing.get("ssh_host"),
    )

    info("\nGitea API token")
    current_token = existing.get("token")
    if current_token:
        hint("  Current Gitea token: configured (hidden).")
        hint("  Press Enter to keep it, or type a new token to replace it.")
    else:
        hint("  Where: Settings -> Applications -> Generate Token in your Gitea.")
    try:
        entered_token = getpass.getpass("  > ").strip()
    except (EOFError, KeyboardInterrupt):
        raise GitaError("Token input was interrupted.") from None
    token = entered_token or current_token or ""
    if not token:
        raise GitaError("The token cannot be empty.")
    remember_secret(token)

    client = GiteaClient(url, token)
    user = client.get_user()
    success(f"Connection verified: {user['login']} @ {url}")

    github_user = ask_github_user(existing.get("github_user"))
    config = {"url": url, "owner": owner, "ssh_host": ssh_host, "token": token}
    if github_user:
        config["github_user"] = github_user
        github_token = ask_github_token(existing.get("github_token"))
        if github_token:
            config["github_token"] = github_token
    save_config(path, config)
    success(f"Settings saved to {path} (owner-only permissions).")
    configure_git_ssh_rewrite(url, ssh_host)
    if github_user:
        msg = (
            f"GitHub account: {github_user} "
            f"(push URL: git@github.com:{github_user}/<repo>.git)."
        )
        if config.get("github_token"):
            msg += " GitHub token saved (init can create GitHub repos)."
        else:
            msg += " No GitHub token saved (add later with: gita setup --github)."
        success(msg)
    else:
        hint("GitHub account skipped. Add it later with: gita setup --github")


def github_repo_url(user: str, repo: str) -> str:
    return f"git@github.com:{user}/{repo}.git"


def ensure_github_repo(
    config: dict[str, str], repo: str, *, required: bool
) -> str | None:
    """Create/check a GitHub repo. Returns URL on success, None on handled skip/failure."""
    user = config.get("github_user")
    token = config.get("github_token")
    if not user:
        msg = "No GitHub account is configured. Add one with: gita setup --github"
        if required:
            raise GitaError(msg)
        warn(msg)
        return None
    if not token:
        msg = (
            f"GitHub user '{user}' is configured but no GitHub API token is saved. "
            "Add one with: gita setup --github (needed to create repos)."
        )
        if required:
            raise GitaError(msg)
        warn(msg)
        return None

    try:
        client = GitHubClient(user, token)
        if client.repo_exists(user, repo):
            info(f"Repository {repo} already exists on GitHub ({user}/{repo}); nothing was created or overwritten.")
        else:
            client.create_repo(user, repo, private=False)
            success(f"Repository created on GitHub: {user}/{repo} (public).")
        return github_repo_url(user, repo)
    except GitaError as exc:
        if required:
            raise
        warn(f"GitHub repo setup failed: {exc}")
        return None


def cmd_init(args: argparse.Namespace, config_path: Path | None = None) -> None:
    config = load_config(config_path)
    inside = git(["rev-parse", "--is-inside-work-tree"], check=False)
    if inside.returncode == 0 and inside.stdout.strip() == "true":
        raise GitaError(
            "gita init can only be used in a directory that is not yet a Git "
            "repository. Use an empty directory, or run gita push in an existing one."
        )

    repo = validate_repo_name(args.repository or Path.cwd().name)
    target = choose_init_target(args, config)

    gitea_ok = False
    github_url: str | None = None

    if target in ("gitea", "both"):
        client = GiteaClient(config["url"], config["token"])
        if client.repo_exists(config["owner"], repo):
            info(
                f"Repository {repo} already exists on Gitea ({config['owner']}/{repo}); "
                "nothing was created or overwritten."
            )
        else:
            try:
                client.create_repo(config["owner"], repo, private=False)
            except GitaError as exc:
                if "permission" in str(exc).lower():
                    raise GitaError(
                        "You do not have permission to create repositories on Gitea."
                    ) from None
                raise
            success(f"Repository created on Gitea: {config['owner']}/{repo} (public).")
        gitea_ok = True

    if target in ("github", "both"):
        github_url = ensure_github_repo(config, repo, required=(target == "github"))

    if not gitea_ok and github_url is None:
        raise GitaError("Repository was not created on any remote.")

    git(["init", "-b", "main"])
    success("Git repository initialized (main branch).")

    # Primary origin: Gitea when selected, otherwise GitHub.
    if gitea_ok:
        ensure_origin(config, repo)
    elif github_url:
        ensure_origin(config, repo, url=github_url)

    if target == "both" and github_url is None:
        warn("Gitea/local setup completed, but GitHub setup failed or was skipped.")

    apply_saved_repo_settings(repo_root())

    if args.code:
        open_in_vscode()


def record_last_push(branch: str, targets: list[str]) -> None:
    if not targets:
        return
    # local metadata for `gita stat` (also saved across local deletion / re-clone)
    target_text = ",".join(targets)
    git(["config", "--local", LAST_PUSH_BRANCH_KEY, branch], check=False)
    git(["config", "--local", LAST_PUSH_TARGETS_KEY, target_text], check=False)
    git(["config", "--local", LAST_PUSH_AT_KEY, ""], check=False)
    # store a simple timestamp without importing datetime in awkward ways
    ts = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S %Z"], text=True, capture_output=True, check=False)
    stamp = (ts.stdout or "").strip()
    if stamp:
        git(["config", "--local", LAST_PUSH_AT_KEY, stamp], check=False)
    remember_repo_settings(
        last_push={"branch": branch, "targets": target_text, "at": stamp}
    )


def read_last_push(cwd: Path | None = None) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, cfg in (
        ("branch", LAST_PUSH_BRANCH_KEY),
        ("targets", LAST_PUSH_TARGETS_KEY),
        ("at", LAST_PUSH_AT_KEY),
    ):
        res = git(["config", "--local", "--get", cfg], check=False, cwd=cwd)
        if res.returncode == 0:
            val = (res.stdout or "").strip()
            if val:
                out[key] = val
    return out


def classify_remote_label(url: str) -> str:
    lower = (url or "").lower()
    if "github.com" in lower:
        return "GitHub"
    return "Gitea"


def cmd_push(args: argparse.Namespace, config_path: Path | None = None) -> None:
    require_repo()
    config = load_config(config_path)
    primary = require_origin()
    restriction = get_push_restriction()
    selected_target = getattr(args, "to", None)
    if restriction == "gitea" and selected_target in ("github", "both"):
        raise GitaError(
            "This repository is restricted to Gitea only. "
            "Run 'gita flag clear' to remove the restriction."
        )
    if restriction == "github" and selected_target in ("gitea", "both"):
        raise GitaError(
            "This repository is restricted to GitHub only. "
            "Run 'gita flag clear' to remove the restriction."
        )

    branch_name = choose_push_branch(args)
    target = choose_push_target(args, restriction)

    if restriction == "gitea" and target in ("github", "both"):
        raise GitaError(
            "This repository is restricted to Gitea only. "
            "Run 'gita flag clear' to remove the restriction."
        )
    if restriction == "github" and target in ("gitea", "both"):
        raise GitaError(
            "This repository is restricted to GitHub only. "
            "Run 'gita flag clear' to remove the restriction."
        )

    github_user = config.get("github_user")
    archive: str | None = None
    if target in ("github", "both"):
        archive = configured_push_url(primary)
        if archive is None and github_user:
            archive = github_push_url(github_user, repo_name_from_url(primary))

    if target == "github" and archive is None:
        raise GitaError(
            "No GitHub account is configured. Add one with: gita setup --github"
        )
    if target == "both" and archive is None:
        warn(
            "No GitHub account configured; only Gitea will be updated. "
            "Add one with: gita setup --github"
        )

    current = current_branch_name(allow_detached=True)
    if current == "HEAD":
        raise GitaError("Cannot push from a detached HEAD.")

    if not getattr(args, "no_au_gitignore", False) and not get_no_au_gitignore():
        root = repo_root()
        ensure_auto_gitignore(root)
        removed_paths = untrack_auto_ignored(root)
        if removed_paths:
            warn(
                "Untracked ignored files: "
                + ", ".join(removed_paths[:5])
                + ("..." if len(removed_paths) > 5 else "")
            )

    if current == branch_name:
        git(["add", "-A"])
        staged = git(["diff", "--cached", "--quiet"], check=False).returncode != 0
        if staged:
            try:
                message = input("Commit message: ").strip()
            except EOFError:
                raise GitaError("Commit message input was interrupted.") from None
            if not message:
                raise GitaError("The commit message cannot be empty.")
            git(["commit", "-m", message])
            success("Commit created.")
        else:
            info("No changes to commit; pushing existing commits.")
    else:
        # allow pushing a named local branch even from unborn HEAD; block only true detached HEAD
        if not local_branch_exists(branch_name):
            raise GitaError(f"Branch does not exist locally: {branch_name}")
        info(
            f"Pushing local branch '{branch_name}' (current branch is '{current}'). "
            "No files will be staged or committed."
        )

    destinations: list[tuple[str, str]] = []
    if target in ("gitea", "both"):
        destinations.append(("Gitea", gitea_push_url(config, primary)))
    if target in ("github", "both") and archive:
        destinations.append(("GitHub", archive))

    failures: list[str] = []
    pushed: list[str] = []
    for label, url in destinations:
        result = git(["push", url, branch_name], check=False)
        if result.returncode == 0:
            success(f"Pushed to {label}: {url}")
            pushed.append(label)
        else:
            details = (result.stderr or result.stdout or "").strip()
            warn(f"Push to {label} failed: {details}")
            failures.append(label)

    if pushed:
        record_last_push(branch_name, pushed)

    if not failures and any(label == "Gitea" for label, _ in destinations):
        upstream = git(
            ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
            check=False,
        )
        # set upstream only when pushing the current branch
        if upstream.returncode != 0 and current == branch_name:
            git(["fetch", "origin", branch_name], check=False)
            git(
                ["branch", "--set-upstream-to", f"origin/{branch_name}", branch_name],
                check=False,
            )

    if failures:
        raise GitaError("Push failed for: " + ", ".join(failures))


def cmd_pull(_: argparse.Namespace, config_path: Path | None = None) -> None:
    require_repo()
    require_origin()
    result = git(["pull"])
    output = (result.stdout or "").strip()
    if output:
        info(output)
    else:
        info("Pull complete; there were no new changes.")


def cmd_commit(args: argparse.Namespace, config_path: Path | None = None) -> None:
    require_repo()
    message = args.message.strip()
    if not message:
        raise GitaError("The commit message cannot be empty.")
    git(["add", "-A"])
    result = git(["commit", "-m", message])
    output = (result.stdout or "").strip()
    if output:
        info(output)
    success("Commit created (push was not performed automatically).")


def cmd_flag(args: argparse.Namespace, config_path: Path | None = None) -> None:
    action = (getattr(args, "action", None) or "show").lower()
    value = (getattr(args, "value", None) or "").lower()

    if action == "saved":
        data = load_repos_config()
        if not data:
            info("No saved repo settings.")
            return
        info("Saved repo settings:")
        for name in sorted(data):
            info(f"  {name}: {format_saved_profile(data[name])}")
        return

    if action == "forget":
        if value:
            key = value.strip().lower()
        else:
            require_repo()
            key = repo_settings_key()
        if forget_repo_settings(key):
            success(f"Removed saved settings for: {key}")
        else:
            info(f"No saved settings for: {key}")
        return

    require_repo()

    destination_aliases = {
        "onlygitea": "gitea",
        "gitea": "gitea",
        "onlygithub": "github",
        "onlygit": "github",
        "github": "github",
        "git": "github",
        "both": None,
        "all": None,
        "clear": None,
        "none": None,
        "default": None,
    }

    def apply_changes(
        message: str,
        *,
        destination: str | None | object = _UNSET,
        no_au_gitignore: bool | object = _UNSET,
    ) -> None:
        ensure_main_branch_for_flags()
        if destination is not _UNSET:
            set_push_restriction(destination if destination in ("gitea", "github") else None)
        if no_au_gitignore is not _UNSET:
            set_no_au_gitignore(bool(no_au_gitignore))
        remember_repo_settings(destination=destination, no_au_gitignore=no_au_gitignore)
        commit_and_push_flag_file(current_flag_profile(), message, config_path=config_path)

    def apply_destination(chosen: str | None) -> None:
        apply_changes(
            f"gita: set destination to {push_restriction_label(chosen)}",
            destination=chosen,
        )

    def apply_auto_gitignore(no_au: bool) -> None:
        state = "disabled" if no_au else "enabled"
        apply_changes(f"gita: auto-gitignore {state}", no_au_gitignore=no_au)

    def show_flags() -> None:
        current = get_push_restriction()
        info(f"Destination: {push_restriction_label(current)}")
        no_au = get_no_au_gitignore()
        info(f"Plugin auto-gitignore: {'disabled' if no_au else 'enabled'}")
        profile = load_repos_config().get(repo_settings_key())
        if isinstance(profile, dict):
            last = profile.get(SAVED_LAST_PUSH_KEY)
            if isinstance(last, dict):
                parts = [
                    p.strip()
                    for p in str(last.get("targets", "")).replace("+", ",").split(",")
                    if p.strip()
                ]
                pretty = " + ".join(parts) if parts else "?"
                branch = last.get("branch") or "?"
                when = last.get("at") or ""
                msg = f"Last push: {pretty} (branch: {branch})"
                if when:
                    msg += f" at {when}"
                info(msg)
            hint("Saved profile: active (survives local deletion / re-clone)")
            if read_main_flag_file():
                hint(f"Flags synced from {GITA_CONFIG_FILE} on the main branch")

    if action in ("show", "status"):
        show_flags()
        return

    if action == "destination":
        if not value:
            current = get_push_restriction()
            info(f"Destination: {push_restriction_label(current)}")
            return
        if value not in destination_aliases:
            raise GitaError("Usage: gita flag destination onlygitea|onlygit|both")
        chosen = destination_aliases[value]
        apply_destination(chosen)
        if chosen is None:
            success("Destination set to both.")
        else:
            success(f"Destination set to {push_restriction_label(chosen)}.")
        return

    if action == "plugin":
        plugin = value
        option = (getattr(args, "extra", None) or "").lower()
        if plugin in ("auto-gitignore", "auto_gitignore", "autogitignore", "gitignore"):
            if option in ("", "on", "enable", "enabled", "true", "1", "yes"):
                apply_auto_gitignore(False)
            elif option in ("off", "disable", "disabled", "false", "0", "no"):
                apply_auto_gitignore(True)
            elif option == "toggle":
                apply_auto_gitignore(not get_no_au_gitignore())
            else:
                raise GitaError("Usage: gita flag plugin auto-gitignore [on|off]")
            no_au = get_no_au_gitignore()
            success(f"Plugin auto-gitignore: {'disabled' if no_au else 'enabled'}.")
            return
        if not plugin:
            raise GitaError("Usage: gita flag plugin auto-gitignore [on|off]")
        raise GitaError(f"Unknown plugin: {plugin}. Available: auto-gitignore")

    # Backward-compatible shortcuts
    if action in ("clear", "unset"):
        apply_destination(None)
        success("Destination set to both.")
        return
    if action == "set" and value in destination_aliases:
        chosen = destination_aliases[value]
        apply_destination(chosen)
        if chosen is None:
            success("Destination set to both.")
        else:
            success(f"Destination set to {push_restriction_label(chosen)}.")
        return
    if action in destination_aliases and not value:
        chosen = destination_aliases[action]
        apply_destination(chosen)
        if chosen is None:
            success("Destination set to both.")
        else:
            success(f"Destination set to {push_restriction_label(chosen)}.")
        return
    if action in ("no-au-gitignore", "no_au_gitignore", "noautogitignore"):
        if value in ("", "on", "enable", "enabled", "true", "1", "yes", "off", "disable", "disabled", "false", "0", "no", "clear", "unset"):
            if value in ("off", "disable", "disabled", "false", "0", "no", "clear", "unset"):
                apply_auto_gitignore(False)
            else:
                # "gita flag no-au-gitignore" used to mean "disable it" - keep that meaning
                apply_auto_gitignore(True)
            no_au = get_no_au_gitignore()
            success(f"Plugin auto-gitignore: {'disabled' if no_au else 'enabled'}.")
            return
        raise GitaError("Usage: gita flag plugin auto-gitignore [on|off]")

    raise GitaError(
        "Usage: gita flag destination <onlygitea|onlygithub|both> | "
        "gita flag plugin auto-gitignore [on|off] | gita flag show | "
        "gita flag saved | gita flag forget [NAME]"
    )


def cmd_branch(args: argparse.Namespace, config_path: Path | None = None) -> None:
    config = load_config(config_path)
    require_repo()
    action = choose_branch_action(args)

    if action == "list":
        branches = list_local_branches()
        if not branches:
            info("No local branches found.")
            return
        current = current_branch_name(allow_detached=True)
        for name in branches:
            marker = "*" if name == current else " "
            suffix = " (current)" if name == current else ""
            info(f"{marker} {name}{suffix}")
        return

    name = resolve_branch_name(args, action)

    if action == "add":
        if local_branch_exists(name):
            raise GitaError(f"Branch already exists: {name}")
        git(["branch", name])
        success(f"Branch created: {name} (not switched)")
        return

    if action == "switch":
        if not local_branch_exists(name):
            raise GitaError(f"Branch does not exist: {name}")
        git(["switch", name])
        success(f"Switched to branch: {name}")
        return

    # remove (local + remotes)
    if name == "main":
        raise GitaError("The 'main' branch cannot be removed.")
    current = current_branch_name(allow_detached=True)
    if current == name:
        raise GitaError(f"Cannot remove the current branch: {name}")

    local_exists = local_branch_exists(name)
    remote_targets = collect_remote_push_urls(config)
    if not local_exists and not remote_targets:
        raise GitaError(f"Branch does not exist: {name}")

    if not confirm_yes_no(f"Remove branch '{name}' everywhere (local + remotes)?"):
        info("Branch removal cancelled.")
        return

    failures: list[str] = []
    deleted_any = False

    for label, url in remote_targets:
        result = git(["push", url, "--delete", name], check=False)
        if result.returncode == 0:
            success(f"Deleted remote branch on {label}: {name}")
            deleted_any = True
            continue
        details = (result.stderr or result.stdout or "").strip()
        lower = details.lower()
        if "remote ref does not exist" in lower or "couldn't find remote ref" in lower or "not found" in lower:
            info(f"Remote branch not found on {label}: {name}")
        else:
            warn(f"Could not delete remote branch on {label}: {details}")
            failures.append(label)

    if local_exists:
        result = git(["branch", "-D", name], check=False)
        if result.returncode == 0:
            success(f"Branch removed locally: {name}")
            deleted_any = True
        else:
            details = (result.stderr or result.stdout or "").strip()
            warn(f"Could not delete local branch: {details}")
            failures.append("local")

    if failures:
        raise GitaError("Branch removal failed for: " + ", ".join(failures))
    if not deleted_any and not local_exists:
        raise GitaError(f"Branch does not exist: {name}")


def repo_status_data(root: Path | None = None) -> dict[str, Any]:
    cwd = root or Path.cwd()
    result = git(["status", "--porcelain", "-uall"], cwd=cwd)
    files: list[str] = []
    for line in (result.stdout or "").splitlines():
        if len(line) < 4:
            continue
        name = line[3:]
        if " -> " in name:
            name = name.split(" -> ", 1)[1]
        files.append(name)

    branch_result = git(["rev-parse", "--abbrev-ref", "HEAD"], check=False, cwd=cwd)
    branch = (branch_result.stdout or "").strip() if branch_result.returncode == 0 else "?"

    commit_result = git(
        ["log", "-1", "--date=short", "--pretty=format:%s%n%ad"],
        check=False,
        cwd=cwd,
    )
    last_commit = ""
    if commit_result.returncode == 0:
        lines = (commit_result.stdout or "").splitlines()
        if len(lines) >= 2 and lines[0].strip():
            last_commit = f"{lines[0].strip()} ({lines[1].strip()})"

    last_push = read_last_push(cwd=cwd)
    upstream = ""
    if not last_push:
        upstream_result = git(
            ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
            check=False,
            cwd=cwd,
        )
        if upstream_result.returncode == 0:
            upstream = (upstream_result.stdout or "").strip()

    return {
        "branch": branch,
        "files": files,
        "clean": len(files) == 0,
        "last_commit": last_commit,
        "last_push": last_push,
        "upstream": upstream,
    }


def cmd_status(_: argparse.Namespace, config_path: Path | None = None) -> None:
    require_repo()
    data = repo_status_data(repo_root())
    files = data["files"]
    info("\n".join(files) if files else "Working tree clean.")

    if data["last_commit"]:
        info(f"\nLast commit: {data['last_commit']}")

    # Last push info (recorded by gita push)
    last = data["last_push"]
    if last:
        targets = last.get("targets", "?")
        # normalize display
        parts = [p.strip() for p in targets.replace("+", ",").split(",") if p.strip()]
        pretty_targets = " + ".join(parts) if parts else targets
        branch = last.get("branch", "?")
        when = last.get("at")
        msg = f"\nLast push: {pretty_targets} (branch: {branch})"
        if when:
            msg += f" at {when}"
        info(msg)
    else:
        # Fallback: show upstream branch if known
        if data["upstream"]:
            info(f"\nLast push: unknown (upstream: {data['upstream']})")
        else:
            info("\nLast push: unknown (no gita push recorded yet)")

    info(f"\nDestination: {push_restriction_label(get_push_restriction())}")


def cmd_clone(args: argparse.Namespace, config_path: Path | None = None) -> None:
    source = args.repository.strip()
    if looks_like_git_url(source):
        repo = repo_name_from_url(source)
        remote = source
    else:
        config = load_config(config_path)
        repo = validate_repo_name(source)
        remote = ssh_remote(config, repo)

    target = Path(repo)
    if target.exists():
        raise GitaError(f"Directory {target} already exists; nothing will be overwritten.")
    git(["clone", remote, str(target)])
    success(f"Repository cloned: {target}")
    apply_saved_repo_settings(target)


def _is_git_repo(path: Path) -> bool:
    result = git(["rev-parse", "--is-inside-work-tree"], check=False, cwd=path)
    return result.returncode == 0 and result.stdout.strip() == "true"


def collect_project_repos(base_dir: Path) -> list[Path]:
    repos: list[Path] = []
    try:
        entries = sorted(base_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        raise GitaError(f"Could not read directory {base_dir}: {exc}") from None
    for entry in entries:
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if _is_git_repo(entry):
            repos.append(entry)
    return repos


def _format_push_hint(data: dict[str, Any]) -> str:
    last = data.get("last_push") or {}
    if last:
        targets = last.get("targets", "?")
        parts = [p.strip() for p in targets.replace("+", ",").split(",") if p.strip()]
        pretty = " + ".join(parts) if parts else targets
        branch = last.get("branch", "?")
        when = last.get("at")
        suffix = f", {when}" if when else ""
        return f"last push: {pretty} ({branch}{suffix})"
    upstream = data.get("upstream") or ""
    if upstream:
        return f"upstream: {upstream}"
    return "last push: unknown"


def cmd_full_check(args: argparse.Namespace, config_path: Path | None = None) -> None:
    base_arg = getattr(args, "path", None)
    if base_arg:
        base_dir = Path(base_arg).expanduser().resolve()
    else:
        default = Path.home() / "Projects"
        base_dir = default if default.is_dir() else Path.cwd()
    if not base_dir.is_dir():
        raise GitaError(f"Directory not found: {base_dir}")

    repos = collect_project_repos(base_dir)
    if not repos:
        info(f"No Git repositories found in: {base_dir}")
        return

    info(f"Checking {len(repos)} repositories in: {base_dir}\n")

    clean: list[tuple[Path, dict[str, Any]]] = []
    dirty: list[tuple[Path, dict[str, Any]]] = []
    failed: list[tuple[Path, str]] = []

    for repo in repos:
        try:
            data = repo_status_data(repo)
        except Exception as exc:  # show per-repo failure, continue scan
            failed.append((repo, sanitize(str(exc))))
            continue
        (clean if data["clean"] else dirty).append((repo, data))

    if clean:
        info("Clean:")
        for repo, data in clean:
            branch = data.get("branch", "?")
            print(paint(f"  [OK] {repo.name}", "green", sys.stdout) + f"  ({branch})")
        print()

    if dirty:
        info("Changed:")
        for i, (repo, data) in enumerate(dirty, start=1):
            branch = data.get("branch", "?")
            files = data["files"]
            print(paint(f"  [!!] {i}) {repo.name}", "yellow", sys.stdout) + f"  ({branch}, {len(files)} changed)")
            for name in files[:20]:
                print(f"       - {name}")
            if len(files) > 20:
                print(f"       ... and {len(files) - 20} more")
            print(f"       {_format_push_hint(data)}")
        print()

    if failed:
        info("Errors:")
        for repo, message in failed:
            print(paint(f"  [XX] {repo.name}", "red", sys.stdout) + f"  {message}")
        print()

    info(
        f"Summary: {len(clean)} clean, {len(dirty)} changed, {len(failed)} errors."
    )

    if not dirty:
        return

    print()
    info("Push options for changed repositories:")
    info("  Enter a number to push that repo")
    info("  'a' to go through all changed repos")
    info("  Enter to skip")
    try:
        choice = input("Choice: ").strip().lower()
    except EOFError:
        info("\nNo push selected.")
        return

    if not choice:
        info("No push selected.")
        return

    selected: list[tuple[Path, dict[str, Any]]] = []
    if choice == "a":
        selected = list(dirty)
    elif choice.isdigit():
        idx = int(choice) - 1
        # number refers to changed repos list in display order (1-based)
        if idx < 0 or idx >= len(dirty):
            raise GitaError("Invalid selection.")
        selected = [dirty[idx]]
    else:
        # allow repo name
        match = [(p, d) for p, d in dirty if p.name.lower() == choice]
        if not match:
            raise GitaError("Invalid selection. Use a number, repo name, 'a', or Enter.")
        selected = match

    original_cwd = Path.cwd()
    for repo, _data in selected:
        print()
        info(f"=== Push: {repo.name} ===")
        try:
            os.chdir(repo)
            push_args = argparse.Namespace(to=None, no_au_gitignore=False, branch=None)
            cmd_push(push_args, config_path=config_path)
        except GitaError as exc:
            error(str(exc))
        except (KeyboardInterrupt, EOFError):
            error("Push cancelled.")
            break
        finally:
            os.chdir(original_cwd)


def cmd_list(_: argparse.Namespace, config_path: Path | None = None) -> None:
    config = load_config(config_path)
    client = GiteaClient(config["url"], config["token"])
    repos = client.list_repos(config["owner"])
    if not repos:
        info("No repositories on Gitea for the configured owner.")
        return
    info(f"Repositories ({config['owner']}):")
    for repo in sorted(repos, key=lambda item: str(item.get("name", "")).lower()):
        name = repo.get("name", "?")
        visibility = "private" if repo.get("private", False) else "public"
        info(f"  {name:<32} {visibility}")


def choose_delete_target() -> str:
    info("Where should the repository be deleted from?")
    info("  1) Gitea only")
    info("  2) GitHub only")
    info("  3) Both")
    try:
        value = input("Choice: ").strip()
    except EOFError:
        raise GitaError("Delete target selection was interrupted.") from None

    choices = {"1": "gitea", "2": "github", "3": "both"}
    if value not in choices:
        raise GitaError("Invalid choice. Enter 1, 2 or 3.")
    return choices[value]


def confirm_delete(prompt: str) -> bool:
    try:
        value = input(f"{prompt} [yes/no]: ").strip().lower()
    except EOFError:
        raise GitaError("Delete confirmation was interrupted.") from None
    if value == "yes":
        return True
    if value == "no":
        return False
    raise GitaError("Invalid answer. Type yes or no.")


def cmd_delete(args: argparse.Namespace, config_path: Path | None = None) -> None:
    config = load_config(config_path)
    target = choose_delete_target()

    repo_arg = getattr(args, "repository", None)
    if repo_arg:
        repo = validate_repo_name(repo_arg)
    else:
        try:
            value = input("Repository name to delete: ").strip()
        except EOFError:
            raise GitaError("Repository name input was interrupted.") from None
        repo = validate_repo_name(value)

    targets: list[str] = []
    if target in ("gitea", "both"):
        targets.append(f"Gitea ({config['owner']}/{repo})")
    if target in ("github", "both"):
        github_user = config.get("github_user")
        github_token = config.get("github_token")
        if not github_user:
            raise GitaError(
                "No GitHub account is configured. Add one with: gita setup --github"
            )
        if not github_token:
            raise GitaError(
                f"GitHub user '{github_user}' is configured but no GitHub API token is saved. "
                "Add one with: gita setup --github"
            )
        targets.append(f"GitHub ({github_user}/{repo})")

    where = " and ".join(targets)
    if not confirm_delete(f"Are you sure you want to delete {where}? Type yes or no"):
        info("Delete cancelled.")
        return

    failures: list[str] = []
    deleted: list[str] = []

    if target in ("gitea", "both"):
        try:
            client = GiteaClient(config["url"], config["token"])
            client.delete_repo(config["owner"], repo)
            success(f"Deleted from Gitea: {config['owner']}/{repo}")
            deleted.append("Gitea")
        except GitaError as exc:
            failures.append(f"Gitea: {exc}")

    if target in ("github", "both"):
        github_user = config.get("github_user", "")
        github_token = config.get("github_token", "")
        try:
            client = GitHubClient(github_user, github_token)
            client.delete_repo(github_user, repo)
            success(f"Deleted from GitHub: {github_user}/{repo}")
            deleted.append("GitHub")
        except GitaError as exc:
            failures.append(f"GitHub: {exc}")

    if failures and deleted:
        warn("Deleted from: " + ", ".join(deleted))
    if failures:
        raise GitaError("Delete failed: " + " | ".join(failures))

    # Keep saved settings while the repo still exists on any configured remote.
    applicable = {"Gitea"}
    if config.get("github_user") and config.get("github_token"):
        applicable.add("GitHub")
    if applicable.issubset(set(deleted)) and forget_repo_settings(repo):
        info(f"Removed saved settings for repo: {repo.lower()}")


def cmd_git_delete(args: argparse.Namespace, config_path: Path | None = None) -> None:
    require_repo()
    root = repo_root()
    git_dir = root / ".git"
    if not git_dir.exists():
        raise GitaError("No .git directory found in this repository.")

    if not confirm_delete(
        f"Are you sure you want to delete local git data in {root} (.git)? Type yes or no"
    ):
        info("Delete cancelled.")
        return

    try:
        shutil.rmtree(git_dir)
    except OSError as exc:
        raise GitaError(f"Could not delete .git directory: {exc}") from None

    success(f"Deleted local git data: {git_dir}")
    info("This project is no longer a Git repository.")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class GitaArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise GitaError("Invalid command or arguments. Usage: gita --help") from None


def build_parser() -> argparse.ArgumentParser:
    parser = GitaArgumentParser(
        prog="gita",
        description="A small command-line helper for Git and Gitea.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    setup_parser = subparsers.add_parser(
        "setup",
        help="Configure Gita (Gitea URL, owner, SSH alias, token, optional GitHub user)",
    )
    setup_parser.add_argument(
        "--github",
        action="store_true",
        help="Add or update the optional GitHub username",
    )
    init_parser = subparsers.add_parser(
        "init", help="Create a new project locally and on Gitea/GitHub"
    )
    init_parser.add_argument(
        "repository", nargs="?", help="Repository name (default: directory name)"
    )
    init_parser.add_argument(
        "--code", action="store_true", help="Open the project in VS Code"
    )
    init_parser.add_argument(
        "--to",
        choices=PUSH_TARGETS,
        help="Create target (default: ask interactively): gitea, github or both",
    )
    push_parser = subparsers.add_parser(
        "push", help="Commit changes and choose where to push"
    )
    push_parser.add_argument(
        "--to",
        choices=PUSH_TARGETS,
        help="Push target (default: ask interactively): gitea, github or both",
    )
    push_parser.add_argument(
        "--no-au-gitignore",
        action="store_true",
        help="Skip automatic .gitignore updates and untracking for this push",
    )
    subparsers.add_parser("pull", help="Pull changes from origin")
    commit_parser = subparsers.add_parser("commit", help="Commit without pushing")
    commit_parser.add_argument("message", help="Commit message (in quotes)")
    subparsers.add_parser("stat", help="List changed files and show the last commit")
    clone_parser = subparsers.add_parser(
        "clone", help="Clone a repository by name (SSH) or by a full git URL"
    )
    clone_parser.add_argument(
        "repository", help="Repository name on Gitea, or a full HTTPS/SSH git URL"
    )
    full_check_parser = subparsers.add_parser(
        "full-check",
        help="Check all project repos and optionally push changed ones",
    )
    full_check_parser.add_argument(
        "path",
        nargs="?",
        help="Directory containing project repos (default: ~/Projects if present, else current dir)",
    )
    subparsers.add_parser("list", help="List repositories on Gitea")
    delete_parser = subparsers.add_parser(
        "delete", help="Delete a repository from Gitea/GitHub (remote only)"
    )
    delete_parser.add_argument(
        "repository", nargs="?", help="Repository name to delete"
    )
    git_delete_parser = subparsers.add_parser(
        "git-delete", help="Delete local .git folder (makes project non-git)"
    )
    git_delete_parser.add_argument(
        "path",
        nargs="?",
        help="Unused (for safety). Run inside the repo to delete its .git folder",
    )

    flag_parser = subparsers.add_parser(
        "flag", help="Show or set per-repo push settings (destination, plugins, saved profiles)"
    )
    flag_parser.add_argument(
        "action",
        nargs="?",
        help="Action: show, destination, plugin, saved, forget",
    )
    flag_parser.add_argument(
        "value",
        nargs="?",
        help="Value: destination target (onlygitea/onlygithub/both), plugin name (auto-gitignore), or repo name for forget",
    )
    flag_parser.add_argument(
        "extra",
        nargs="?",
        help="Optional plugin option (on/off)",
    )

    branch_parser = subparsers.add_parser(
        "branch", help="Manage local branches (add/remove/switch/list)"
    )
    branch_parser.add_argument(
        "action",
        nargs="?",
        help="Action: add, remove, switch or list (or a branch name when used with --remove)",
    )
    branch_parser.add_argument("name", nargs="?", help="Branch name")
    branch_parser.add_argument(
        "--remove", action="store_true", help="Remove the named branch"
    )

    help_parser = subparsers.add_parser("help", help="Show this help message and exit")
    help_parser.add_argument("topic", nargs="?", help="Command to show help for")
    return parser


COMMANDS = {
    "setup": cmd_setup,
    "init": cmd_init,
    "push": cmd_push,
    "pull": cmd_pull,
    "commit": cmd_commit,
    "stat": cmd_status,
    "clone": cmd_clone,
    "full-check": cmd_full_check,
    "list": cmd_list,
    "delete": cmd_delete,
    "git-delete": cmd_git_delete,
    "branch": cmd_branch,
    "flag": cmd_flag,
}


def print_command_help(parser: argparse.ArgumentParser, topic: str) -> None:
    subparsers_action = next(
        (a for a in parser._actions if isinstance(a, argparse._SubParsersAction)),
        None,
    )
    if subparsers_action is None:
        parser.print_help()
        return
    name = {"status": "stat"}.get(topic, topic)
    sub = subparsers_action.choices.get(name)
    if sub is None:
        raise GitaError(f"Unknown command: {topic}. Run: gita help")
    sub.print_help()


def main(argv: list[str] | None = None) -> int:
    try:
        parser = build_parser()
        arguments = list(sys.argv[1:] if argv is None else argv)
        if arguments and arguments[0] == "status":
            arguments[0] = "stat"  # legacy alias, hidden from help
        args = parser.parse_args(arguments)
        if args.command == "help":
            topic = getattr(args, "topic", None)
            if topic:
                print_command_help(parser, topic)
            else:
                parser.print_help()
            return 0
        COMMANDS[args.command](args)
        return 0
    except GitaError as exc:
        error(str(exc))
        return 1
    except (KeyboardInterrupt, EOFError):
        error("Operation cancelled.")
        return 130
    except Exception as exc:  # always show a friendly message instead of a traceback
        error(f"Unexpected error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

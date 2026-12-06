#!/usr/bin/env python3
"""Gita - a small command-line helper for Git and Gitea.

Gita does not replace Git: it uses the installed git CLI and the Gitea REST
API behind the scenes. All user-facing messages are in English.
"""

from __future__ import annotations

import argparse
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


def require_origin() -> str:
    result = git(["remote", "get-url", "origin"], check=False)
    if result.returncode != 0:
        raise GitaError(
            "There is no 'origin' remote. Run: gita init <repository_name>"
        )
    return result.stdout.strip()


PUSH_TARGETS = ("gitea", "github", "both")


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


def github_push_url(user: str, repo: str) -> str:
    """Build the SSH push URL for the optional GitHub archive."""
    return f"git@github.com:{user}/{repo}.git"


def configured_push_url(primary: str) -> str | None:
    """Prefer a push URL already configured on the 'origin' remote."""
    result = git(["config", "--get-all", "remote.origin.pushurl"], check=False)
    configured = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return next((url for url in configured if url != primary), None)


def choose_push_target(args: argparse.Namespace) -> str:
    """Ask where to push, unless --to was provided for non-interactive use."""
    selected = getattr(args, "to", None)
    if selected:
        return selected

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


def prompt_required(label: str, hints: list[str]) -> str:
    """Ask for a value, showing where to find it on separate lines."""
    info(f"\n{label}")
    for line in hints:
        hint(f"  {line}")
    try:
        value = input("  > ").strip()
    except EOFError:
        raise GitaError("Input was interrupted.") from None
    if not value:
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

    info("Enter your self-hosted Gitea details:")

    url = normalize_url(
        prompt_required(
            "Gitea web/API URL",
            [
                "Where: the address you open in your browser.",
                "Example: http://gitea.example.com:3000",
            ],
        )
    )
    owner = prompt_required(
        "Gitea user/owner",
        [
            "Where: Settings -> Profile in your Gitea.",
            "Example: SilentDev",
        ],
    )
    ssh_host = prompt_required(
        "SSH host alias",
        [
            "Where: the word after 'Host ' in ~/.ssh/config (only that word).",
            "Example: gitea",
            "Check:  grep '^Host ' ~/.ssh/config",
        ],
    )

    info("\nGitea API token")
    hint("  Where: Settings -> Applications -> Generate Token in your Gitea.")
    try:
        token = getpass.getpass("  > ").strip()
    except (EOFError, KeyboardInterrupt):
        raise GitaError("Token input was interrupted.") from None
    if not token:
        raise GitaError("The token cannot be empty.")

    client = GiteaClient(url, token)
    user = client.get_user()
    success(f"Connection verified: {user['login']} @ {url}")

    github_user = ask_github_user()
    config = {"url": url, "owner": owner, "ssh_host": ssh_host, "token": token}
    if github_user:
        config["github_user"] = github_user
        github_token = ask_github_token()
        if github_token:
            config["github_token"] = github_token
    save_config(path, config)
    success(f"Settings saved to {path} (owner-only permissions).")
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

    if args.code:
        open_in_vscode()


def cmd_push(args: argparse.Namespace, config_path: Path | None = None) -> None:
    require_repo()
    config = load_config(config_path)
    primary = require_origin()
    target = choose_push_target(args)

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

    branch = git(["rev-parse", "--abbrev-ref", "HEAD"])
    branch_name = branch.stdout.strip()
    if not branch_name or branch_name == "HEAD":
        raise GitaError("Cannot push from a detached HEAD.")

    destinations: list[tuple[str, str]] = []
    if target in ("gitea", "both"):
        destinations.append(("Gitea", primary))
    if target in ("github", "both") and archive:
        destinations.append(("GitHub", archive))

    failures: list[str] = []
    for label, url in destinations:
        result = git(["push", url, branch_name], check=False)
        if result.returncode == 0:
            success(f"Pushed to {label}: {url}")
        else:
            details = (result.stderr or result.stdout or "").strip()
            warn(f"Push to {label} failed: {details}")
            failures.append(label)

    if not failures and any(label == "Gitea" for label, _ in destinations):
        upstream = git(
            ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
            check=False,
        )
        if upstream.returncode != 0:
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


def cmd_status(_: argparse.Namespace, config_path: Path | None = None) -> None:
    require_repo()
    result = git(["status", "--porcelain", "-uall"])
    files: list[str] = []
    for line in (result.stdout or "").splitlines():
        if len(line) < 4:
            continue
        name = line[3:]
        if " -> " in name:
            name = name.split(" -> ", 1)[1]
        files.append(name)
    info("\n".join(files) if files else "Working tree clean.")

    commit = git(
        ["log", "-1", "--date=short", "--pretty=format:%s%n%ad"],
        check=False,
    )
    if commit.returncode == 0:
        lines = (commit.stdout or "").splitlines()
        if len(lines) >= 2 and lines[0].strip():
            info(f"\nLast commit: {lines[0].strip()} ({lines[1].strip()})")


def cmd_clone(args: argparse.Namespace, config_path: Path | None = None) -> None:
    config = load_config(config_path)
    repo = validate_repo_name(args.repository)
    target = Path(repo)
    if target.exists():
        raise GitaError(f"Directory {target} already exists; nothing will be overwritten.")
    git(["clone", ssh_remote(config, repo), str(target)])
    success(f"Repository cloned: {target}")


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
    subparsers.add_parser("pull", help="Pull changes from origin")
    commit_parser = subparsers.add_parser("commit", help="Commit without pushing")
    commit_parser.add_argument("message", help="Commit message (in quotes)")
    subparsers.add_parser("stat", help="List changed files and show the last commit")
    clone_parser = subparsers.add_parser("clone", help="Clone a repository over SSH")
    clone_parser.add_argument("repository", help="Repository name on Gitea")
    subparsers.add_parser("list", help="List repositories on Gitea")
    subparsers.add_parser("help", help="Show this help message and exit")
    return parser


COMMANDS = {
    "setup": cmd_setup,
    "init": cmd_init,
    "push": cmd_push,
    "pull": cmd_pull,
    "commit": cmd_commit,
    "stat": cmd_status,
    "clone": cmd_clone,
    "list": cmd_list,
}


def main(argv: list[str] | None = None) -> int:
    try:
        parser = build_parser()
        arguments = list(sys.argv[1:] if argv is None else argv)
        if arguments and arguments[0] == "status":
            arguments[0] = "stat"  # legacy alias, hidden from help
        args = parser.parse_args(arguments)
        if args.command == "help":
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

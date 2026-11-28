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


def info(message: str) -> None:
    print(sanitize(message))


def warn(message: str) -> None:
    print(f"Warning: {sanitize(message)}", file=sys.stderr)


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
    return {
        "url": normalize_url(config["url"]),
        "owner": config["owner"],
        "ssh_host": config["ssh_host"],
        "token": config["token"],
    }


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


def push_urls() -> tuple[str, str | None]:
    """Resolve the two push destinations configured on the 'origin' remote.

    The fetch URL is the primary (Gitea) destination; any additional push URL
    is treated as the secondary archive (GitHub).
    """
    primary = require_origin()
    result = git(["config", "--get-all", "remote.origin.pushurl"], check=False)
    configured = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    archive = next((url for url in configured if url != primary), None)
    return primary, archive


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


def ssh_remote(config: dict[str, str], repo: str) -> str:
    return f"{config['ssh_host']}:{config['owner']}/{repo}.git"


def ensure_origin(config: dict[str, str], repo: str) -> None:
    url = ssh_remote(config, repo)
    current = git(["remote", "get-url", "origin"], check=False)
    if current.returncode != 0:
        git(["remote", "add", "origin", url])
        info(f"Origin remote added: {url}")
    elif current.stdout.strip() != url:
        git(["remote", "set-url", "origin", url])
        info(f"Origin remote updated: {url}")
    else:
        info(f"Origin remote already points to: {url}")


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
        info(f"  {line}")
    try:
        value = input("  > ").strip()
    except EOFError:
        raise GitaError("Input was interrupted.") from None
    if not value:
        raise GitaError(f"{label} cannot be empty.")
    return value


def cmd_setup(_: argparse.Namespace, config_path: Path | None = None) -> None:
    path = config_path or get_config_path()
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
    info("  Where: Settings -> Applications -> Generate Token in your Gitea.")
    try:
        token = getpass.getpass("  > ").strip()
    except (EOFError, KeyboardInterrupt):
        raise GitaError("Token input was interrupted.") from None
    if not token:
        raise GitaError("The token cannot be empty.")

    client = GiteaClient(url, token)
    user = client.get_user()
    info(f"Connection verified: {user['login']} @ {url}")

    config = {"url": url, "owner": owner, "ssh_host": ssh_host, "token": token}
    save_config(path, config)
    info(f"Settings saved to {path} (owner-only permissions).")


def cmd_init(args: argparse.Namespace, config_path: Path | None = None) -> None:
    config = load_config(config_path)
    repo = validate_repo_name(args.repository or Path.cwd().name)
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
        info(f"Repository created: {config['owner']}/{repo} (public).")

    inside = git(["rev-parse", "--is-inside-work-tree"], check=False)
    if inside.returncode == 0 and inside.stdout.strip() == "true":
        root = Path(git(["rev-parse", "--show-toplevel"]).stdout.strip()).resolve()
        if root != Path.cwd().resolve():
            raise GitaError(
                "The current directory is inside another Git repository. "
                "Run this command from the repository root."
            )
        info("The local directory is already a Git repository; skipping initialization.")
    else:
        git(["init", "-b", "main"])
        info("Git repository initialized (main branch).")

    ensure_origin(config, repo)
    if args.code:
        open_in_vscode()


def cmd_push(args: argparse.Namespace, config_path: Path | None = None) -> None:
    require_repo()
    primary, archive = push_urls()
    target = choose_push_target(args)

    if target == "github" and archive is None:
        raise GitaError(
            "No GitHub push URL is configured for this repository. "
            "Add one with: git remote set-url --add --push origin <github-url>"
        )
    if target == "both" and archive is None:
        warn("No GitHub push URL configured; only Gitea will be updated.")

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
        info("Commit created.")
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
            info(f"Pushed to {label}: {url}")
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
    info("Commit created (push was not performed automatically).")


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
            info(f"Last commit: {lines[0].strip()} ({lines[1].strip()})")


def cmd_clone(args: argparse.Namespace, config_path: Path | None = None) -> None:
    config = load_config(config_path)
    repo = validate_repo_name(args.repository)
    target = Path(repo)
    if target.exists():
        raise GitaError(f"Directory {target} already exists; nothing will be overwritten.")
    git(["clone", ssh_remote(config, repo), str(target)])
    info(f"Repository cloned: {target}")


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

    subparsers.add_parser(
        "setup", help="Configure Gita (Gitea URL, owner, SSH alias, token)"
    )
    init_parser = subparsers.add_parser(
        "init", help="Create a new project locally and on Gitea"
    )
    init_parser.add_argument(
        "repository", nargs="?", help="Repository name (default: directory name)"
    )
    init_parser.add_argument(
        "--code", action="store_true", help="Open the project in VS Code"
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
        print(f"Error: {sanitize(str(exc))}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("Error: Operation cancelled.", file=sys.stderr)
        return 130
    except Exception as exc:  # always show a friendly message instead of a traceback
        print(f"Error: Unexpected error: {sanitize(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

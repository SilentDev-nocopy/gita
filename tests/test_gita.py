"""Automated tests for the Gita commands (no network and no real git)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gita


def completed(args: list[str], rc: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args, rc, out, err)


def make_git(
    *,
    repo: bool = True,
    root: Path | None = None,
    remote_url: str | None = None,
    pushurls: list[str] | None = None,
    staged: bool = True,
    upstream: bool = False,
    status_files: list[str] | None = None,
    last_commit: tuple[str, str] | None = None,
    branches: list[str] | None = None,
    current_branch: str = "main",
    tracked_files: list[str] | None = None,
):
    calls: list[list[str]] = []
    local_branches = list(branches) if branches is not None else ["main"]

    def fake(args, check: bool = True, cwd=None):
        calls.append(list(args))
        if args[:2] == ["rev-parse", "--is-inside-work-tree"]:
            return completed(args, 0 if repo else 128, "true\n" if repo else "")
        if args[:2] == ["rev-parse", "--show-toplevel"]:
            return completed(args, 0, f"{root or Path.cwd()}\n")
        if args[:2] == ["ls-files", "-z"]:
            return completed(args, 0, "\0".join(tracked_files or []))
        if args[:2] == ["remote", "get-url"]:
            if remote_url is None:
                return completed(args, 2, "", "no such remote\n")
            return completed(args, 0, remote_url + "\n")
        if args[:3] == ["config", "--get-all", "remote.origin.pushurl"]:
            return completed(args, 0, "".join(f"{u}\n" for u in (pushurls or [])))
        if args[:2] == ["status", "--porcelain"]:
            files = status_files if status_files is not None else [
                " M language_syntax.txt",
                "?? vscode_syntax_coloring.txt",
            ]
            return completed(args, 0, "".join(f"{line}\n" for line in files))
        if args[:1] == ["log"]:
            if last_commit is None:
                return completed(args, 128, "", "no commits yet\n")
            return completed(args, 0, f"{last_commit[0]}\n{last_commit[1]}\n")
        if args[0] == "diff" and "--quiet" in args:
            return completed(args, 1 if staged else 0)
        if "@{upstream}" in args:
            return completed(args, 0 if upstream else 128, "origin/main\n" if upstream else "")
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return completed(args, 0, f"{current_branch}\n")
        if args[:3] == ["for-each-ref", "--format=%(refname:short)", "refs/heads"]:
            return completed(args, 0, "".join(f"{b}\n" for b in local_branches))
        if args[:2] == ["show-ref", "--verify"]:
            ref = args[-1] if args else ""
            name = ref.replace("refs/heads/", "")
            return completed(args, 0 if name in local_branches else 1)
        if args[:3] == ["check-ref-format", "--branch"]:
            name = args[3] if len(args) > 3 else ""
            bad = not name or any(ch.isspace() for ch in name) or ".." in name or name.startswith("-")
            return completed(args, 1 if bad else 0)
        if args[0] == "clone":
            (Path.cwd() / args[-1]).mkdir(parents=True, exist_ok=True)
        return completed(args, 0, "done\n")

    return fake, calls


def make_stateful_git(
    *,
    remote_url: str = "gitea:SilentDev/Repo.git",
    staged: bool = False,
    upstream: bool = True,
    status_files: list[str] | None = None,
    last_commit: tuple[str, str] | None = ("Initial release", "2026-12-28"),
    current_branch: str = "main",
    branches: list[str] | None = None,
):
    """Git fake with an in-memory local config, so local deletion can be simulated."""
    calls: list[list[str]] = []
    local_config: dict[str, str] = {}
    local_branches = list(branches) if branches is not None else ["main"]

    def fake(args, check: bool = True, cwd=None):
        calls.append(list(args))
        if args[:2] == ["rev-parse", "--is-inside-work-tree"]:
            return completed(args, 0, "true\n")
        if args[:2] == ["rev-parse", "--show-toplevel"]:
            return completed(args, 0, f"{cwd or Path.cwd()}\n")
        if args[:3] == ["remote", "get-url", "origin"]:
            return completed(args, 0, remote_url + "\n")
        if args[:4] == ["config", "--get-all", "remote.origin.pushurl"]:
            return completed(args, 0, "")
        if args[:3] == ["config", "--local", "--get"]:
            key = args[3]
            return completed(args, 0, local_config[key] + "\n") if key in local_config else completed(args, 1, "")
        if args[:3] == ["config", "--local", "--unset-all"]:
            local_config.pop(args[3], None)
            return completed(args, 0, "")
        if args[:2] == ["config", "--local"] and len(args) == 4:
            local_config[args[2]] = args[3]
            return completed(args, 0, "")
        if args[:2] == ["status", "--porcelain"]:
            return completed(args, 0, "".join(f"{line}\n" for line in (status_files or [])))
        if args[:1] == ["log"]:
            if last_commit is None:
                return completed(args, 128, "", "no commits yet\n")
            return completed(args, 0, f"{last_commit[0]}\n{last_commit[1]}\n")
        if args[0] == "diff" and "--quiet" in args:
            return completed(args, 1 if staged else 0)
        if "@{upstream}" in args:
            return completed(args, 0 if upstream else 128, "origin/main\n" if upstream else "")
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return completed(args, 0, f"{current_branch}\n")
        if args[:3] == ["for-each-ref", "--format=%(refname:short)", "refs/heads"]:
            return completed(args, 0, "".join(f"{b}\n" for b in local_branches))
        if args[:2] == ["show-ref", "--verify"]:
            name = args[-1].replace("refs/heads/", "")
            return completed(args, 0 if name in local_branches else 1)
        return completed(args, 0, "done\n")

    return fake, calls, local_config


def make_flag_file_git(
    *,
    remote_url: str = "gitea:SilentDev/Repo.git",
    main_branch: str = "main",
    current_branch: str = "main",
    local_branches: list[str] | None = None,
    committed_flags: dict | None = None,
    pushurls: list[str] | None = None,
):
    """Git fake that models .gita.json committed on the main branch."""
    calls: list[list[str]] = []
    local_config: dict[str, str] = {}
    state: dict[str, object] = {
        "committed": committed_flags,
        "pushes": [],
        "commits": [],
        "current_branch": current_branch,
    }
    branches = list(local_branches) if local_branches is not None else [main_branch]

    def fake(args, check: bool = True, cwd=None):
        calls.append(list(args))
        active = state["current_branch"]
        if args[:2] == ["rev-parse", "--is-inside-work-tree"]:
            return completed(args, 0, "true\n")
        if args[:2] == ["rev-parse", "--show-toplevel"]:
            return completed(args, 0, f"{cwd or Path.cwd()}\n")
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return completed(args, 0, f"{active}\n")
        if args[:2] == ["symbolic-ref", "--short"]:
            ref = args[2]
            if ref == "refs/remotes/origin/HEAD":
                return completed(args, 0, f"origin/{main_branch}\n")
            return completed(args, 0, f"{active}\n")
        if args[:2] == ["config", "--get"] and len(args) == 3:
            return completed(args, 1, "")
        if args[:3] == ["remote", "get-url", "origin"]:
            return completed(args, 0, remote_url + "\n")
        if args[:4] == ["config", "--get-all", "remote.origin.pushurl"]:
            return completed(args, 0, "".join(f"{u}\n" for u in (pushurls or [])))
        if args[:3] == ["config", "--local", "--get"]:
            key = args[3]
            return completed(args, 0, local_config[key] + "\n") if key in local_config else completed(args, 1, "")
        if args[:3] == ["config", "--local", "--unset-all"]:
            local_config.pop(args[3], None)
            return completed(args, 0, "")
        if args[:2] == ["config", "--local"] and len(args) == 4:
            local_config[args[2]] = args[3]
            return completed(args, 0, "")
        if args[:2] == ["show-ref", "--verify"]:
            name = args[-1].replace("refs/heads/", "")
            return completed(args, 0 if name in branches else 1)
        if args[:1] == ["show"]:
            spec = args[1]
            if spec == f"{main_branch}:{gita.GITA_CONFIG_FILE}" and state["committed"] is not None:
                return completed(args, 0, json.dumps(state["committed"]) + "\n")
            return completed(args, 128, "", "fatal: path does not exist\n")
        if args[:2] == ["ls-files", "--error-unmatch"]:
            return completed(args, 0 if state["committed"] is not None else 1)
        if args[0] == "commit":
            path = Path.cwd() / gita.GITA_CONFIG_FILE
            if path.is_file():
                state["committed"] = json.loads(path.read_text(encoding="utf-8"))
            else:
                state["committed"] = None
            state["commits"].append(list(args))
            return completed(args, 0, "[main abc1234] gita: flags\n")
        if args[0] == "push":
            state["pushes"].append(list(args))
            return completed(args, 0, "done\n")
        if args[:2] == ["status", "--porcelain"]:
            return completed(args, 0, "")
        if args[:1] == ["log"]:
            return completed(args, 0, "Initial\n2026-12-30\n")
        if args[0] == "diff" and "--quiet" in args:
            return completed(args, 0)
        if "@{upstream}" in args:
            return completed(args, 0, f"origin/{main_branch}\n")
        if args[:3] == ["for-each-ref", "--format=%(refname:short)", "refs/heads"]:
            return completed(args, 0, "".join(f"{b}\n" for b in branches))
        return completed(args, 0, "done\n")

    return fake, calls, local_config, state


class FakeResponse:
    def __init__(self, payload) -> None:
        self.payload = payload

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args) -> bool:
        return False


class DummyResponse:
    def __init__(self, status: int, payload: object = None) -> None:
        self.status = status
        self.payload = payload

    def read(self) -> bytes:
        if self.payload is None:
            return b""
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args) -> bool:
        return False


class GitaTestCase(unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.config_path = self.base / "config.json"
        self.repos_path = self.base / "repos.json"
        env = patch.dict(
            os.environ,
            {"GITA_CONFIG": str(self.config_path), "GITA_REPOS_CONFIG": str(self.repos_path)},
        )
        env.start()
        self.addCleanup(env.stop)

        self.workdir = self.base / "work"
        self.workdir.mkdir()
        previous = Path.cwd()
        os.chdir(self.workdir)
        self.addCleanup(lambda: os.chdir(previous))

        previous_secrets = set(gita._SECRETS)
        gita._SECRETS.clear()
        self.addCleanup(lambda: (gita._SECRETS.clear(), gita._SECRETS.update(previous_secrets)))

        self.ssh_rewrite_patch = patch.object(gita, "configure_git_ssh_rewrite")
        self.ssh_rewrite = self.ssh_rewrite_patch.start()
        self.addCleanup(self.ssh_rewrite_patch.stop)

        self.config = {
            "url": "http://gitea.test/",
            "owner": "SilentDev",
            "ssh_host": "gitea",
            "token": "secret-token-123",
        }

    def write_config(self, **overrides: str) -> None:
        gita.save_config(self.config_path, {**self.config, **overrides})

    def run_cli(self, argv: list[str]):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = gita.main(argv)
        return code, out.getvalue(), err.getvalue()


class SetupTests(GitaTestCase):
    def test_setup_saves_config_and_hides_token(self) -> None:
        with (
            patch(
                "builtins.input",
                side_effect=["http://gitea.test", "Alice", "home-gitea", ""],
            ),
            patch("getpass.getpass", return_value="super-secret") as getpass_mock,
            patch.object(gita.GiteaClient, "get_user", return_value={"login": "Alice"}),
        ):
            code, out, err = self.run_cli(["setup"])

        self.assertEqual(code, 0, err)
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(config["url"], "http://gitea.test")
        self.assertEqual(config["owner"], "Alice")
        self.assertEqual(config["ssh_host"], "home-gitea")
        self.assertEqual(config["token"], "super-secret")
        self.assertEqual(self.config_path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("super-secret", out + err)
        self.assertIn("Where: the address you open in your browser.", out)
        self.assertIn("Where: Settings -> Profile in your Gitea.", out)
        self.assertIn("Where: the word after 'Host ' in ~/.ssh/config", out)
        self.assertIn("Check:  grep '^Host ' ~/.ssh/config", out)
        self.assertIn("Settings -> Applications -> Generate Token", out)
        self.assertEqual(getpass_mock.call_args.args[0], "  > ")
        self.assertNotIn("github_user", config)
        self.assertIn("GitHub account skipped", out)
        self.assertIn("gita setup --github", out)
        self.ssh_rewrite.assert_called_once_with("http://gitea.test", "home-gitea")

    def test_setup_keeps_existing_gitea_values_on_empty_input(self) -> None:
        self.write_config(
            url="http://gitea.test",
            owner="Alice",
            ssh_host="home-gitea",
            token="saved-token-123",
            github_user="Octocat",
            github_token="gh-token-789",
        )
        original = json.loads(self.config_path.read_text(encoding="utf-8"))
        with (
            patch("builtins.input", side_effect=["", "", "", "", ""]),
            patch("getpass.getpass", return_value=""),
            patch("gita.GiteaClient", autospec=True) as client_mock,
        ):
            client_mock.return_value.get_user.return_value = {"login": "Alice"}
            code, out, err = self.run_cli(["setup"])

        self.assertEqual(code, 0, err)
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(config, original)
        client_mock.assert_called_once_with("http://gitea.test", "saved-token-123")
        self.assertIn("Current Gitea token: configured (hidden).", out)
        self.assertIn("Press Enter to keep it", out)
        self.assertNotIn("saved-token-123", out + err)
        self.ssh_rewrite.assert_called_once_with("http://gitea.test", "home-gitea")

    def test_setup_replaces_gitea_token_when_new_one_entered(self) -> None:
        self.write_config(token="old-token-123")
        with (
            patch("builtins.input", side_effect=["", "", "", ""]),
            patch("getpass.getpass", return_value="new-token-456"),
            patch("gita.GiteaClient", autospec=True) as client_mock,
        ):
            client_mock.return_value.get_user.return_value = {"login": "SilentDev"}
            code, _, err = self.run_cli(["setup"])

        self.assertEqual(code, 0, err)
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(config["token"], "new-token-456")
        client_mock.assert_called_once_with("http://gitea.test", "new-token-456")

    def test_setup_can_store_github_username(self) -> None:
        with (
            patch(
                "builtins.input",
                side_effect=["http://gitea.test", "Alice", "home-gitea", "Octocat"],
            ),
            patch("getpass.getpass", side_effect=["super-secret", "gh-token-123"]),
            patch.object(gita.GiteaClient, "get_user", return_value={"login": "Alice"}),
        ):
            code, out, err = self.run_cli(["setup"])

        self.assertEqual(code, 0, err)
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(config["github_user"], "Octocat")
        self.assertEqual(config["github_token"], "gh-token-123")
        self.assertIn("git@github.com:Octocat/<repo>.git", out)

    def test_setup_github_adds_user_without_touching_gitea_settings(self) -> None:
        self.write_config(url="http://gitea.test")
        original = json.loads(self.config_path.read_text(encoding="utf-8"))
        with (
            patch("builtins.input", side_effect=["Octocat"]),
            patch("getpass.getpass", return_value=""),
            patch.object(
                gita.GiteaClient, "get_user", side_effect=AssertionError("no network")
            ),
        ):
            code, out, err = self.run_cli(["setup", "--github"])

        self.assertEqual(code, 0, err)
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(config["github_user"], "Octocat")
        self.assertNotIn("github_token", config)
        for key in ("url", "owner", "ssh_host", "token"):
            self.assertEqual(config[key], original[key])
        self.assertIn("GitHub account saved", out)

    def test_setup_github_keeps_existing_user_on_empty_input(self) -> None:
        self.write_config(github_user="OldUser", github_token="old-token")
        with patch("builtins.input", side_effect=[""]), patch("getpass.getpass", return_value=""):
            code, out, err = self.run_cli(["setup", "--github"])

        self.assertEqual(code, 0, err)
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(config["github_user"], "OldUser")
        self.assertEqual(config["github_token"], "old-token")
        self.assertIn("Current GitHub user: OldUser", out)

    def test_setup_github_rejects_invalid_username(self) -> None:
        self.write_config()
        with patch("builtins.input", side_effect=["bad user"]):
            code, _, err = self.run_cli(["setup", "--github"])

        self.assertEqual(code, 1)
        self.assertIn("GitHub username", err)

    def test_setup_uses_custom_values_and_rejects_bad_url(self) -> None:
        with (
            patch("builtins.input", side_effect=["ftp://gitea.example"]),
            patch("getpass.getpass", return_value="token"),
        ):
            code, _, err = self.run_cli(["setup"])
        self.assertEqual(code, 1)
        self.assertIn("http://", err)
        self.assertFalse(self.config_path.exists())

    def test_setup_rejects_empty_values(self) -> None:
        with patch("builtins.input", side_effect=[""]), patch(
            "getpass.getpass", return_value="token"
        ):
            code, _, err = self.run_cli(["setup"])
        self.assertEqual(code, 1)
        self.assertIn("cannot be empty", err)
        self.assertFalse(self.config_path.exists())

    def test_missing_config_gives_setup_hint(self) -> None:
        code, _, err = self.run_cli(["list"])
        self.assertEqual(code, 1)
        self.assertIn("gita setup", err)


class GitSshRewriteTests(unittest.TestCase):
    def test_adds_global_insteadof_for_both_schemes(self) -> None:
        calls: list[list[str]] = []

        def fake(args, check: bool = True, cwd=None):
            calls.append(list(args))
            if args[:3] == ["config", "--global", "--get-all"]:
                return completed(args, 1, "", "")
            return completed(args, 0, "")

        with patch.object(gita, "git", side_effect=fake):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                gita.configure_git_ssh_rewrite("http://192.168.1.85:30008", "gitea")

        self.assertEqual(
            calls,
            [
                ["config", "--global", "--get-all", "url.gitea:.insteadOf"],
                [
                    "config",
                    "--global",
                    "--add",
                    "url.gitea:.insteadOf",
                    "http://192.168.1.85:30008/",
                ],
                [
                    "config",
                    "--global",
                    "--add",
                    "url.gitea:.insteadOf",
                    "https://192.168.1.85:30008/",
                ],
            ],
        )
        self.assertIn("http://192.168.1.85:30008/", out.getvalue())
        self.assertIn("gitea:", out.getvalue())
        self.assertEqual(err.getvalue(), "")

    def test_existing_rule_is_not_duplicated(self) -> None:
        calls: list[list[str]] = []
        existing = "http://gitea.test/\nhttps://gitea.test/\n"

        def fake(args, check: bool = True, cwd=None):
            calls.append(list(args))
            return completed(args, 0, existing if "--get-all" in args else "")

        with patch.object(gita, "git", side_effect=fake):
            out, _ = io.StringIO(), io.StringIO()
            with redirect_stdout(out):
                gita.configure_git_ssh_rewrite("http://gitea.test", "gitea")

        self.assertEqual(calls, [["config", "--global", "--get-all", "url.gitea:.insteadOf"]])
        self.assertEqual(out.getvalue(), "")

    def test_warns_when_git_config_fails(self) -> None:
        def fake(args, check: bool = True, cwd=None):
            if "--get-all" in args:
                return completed(args, 1, "", "")
            return completed(args, 1, "", "permission denied\n")

        with patch.object(gita, "git", side_effect=fake):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                gita.configure_git_ssh_rewrite("http://gitea.test", "gitea")

        self.assertIn("Could not configure git SSH rewrite", err.getvalue())
        self.assertIn("permission denied", err.getvalue())
        self.assertEqual(out.getvalue(), "")


class BranchTests(GitaTestCase):
    def test_branch_list_shows_current_marker(self) -> None:
        self.write_config()
        fake, calls = make_git(repo=True, branches=["main", "dev"], current_branch="dev")
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["branch", "list"])

        self.assertEqual(code, 0, err)
        self.assertIn("* dev (current)", out)
        self.assertIn("  main", out)
        self.assertFalse(any(c[:2] == ["branch", "dev"] for c in calls))

    def test_branch_list_via_interactive_choice(self) -> None:
        self.write_config()
        fake, _ = make_git(repo=True, branches=["main"], current_branch="main")
        with patch.object(gita, "git", side_effect=fake), patch("builtins.input", side_effect=["4"]):
            code, out, err = self.run_cli(["branch"])

        self.assertEqual(code, 0, err)
        self.assertIn("* main (current)", out)

    def test_branch_list_without_local_branches(self) -> None:
        self.write_config()
        fake, _ = make_git(repo=True, branches=[], current_branch="main")
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["branch", "list"])

        self.assertEqual(code, 0, err)
        self.assertIn("No local branches found.", out)

    def test_branch_add_creates_without_switch(self) -> None:
        self.write_config()
        fake, calls = make_git(repo=True, branches=["main"], current_branch="main")
        with patch.object(gita, "git", side_effect=fake), patch("builtins.input", side_effect=["1", "feature-x"]):
            code, out, err = self.run_cli(["branch"])
        self.assertEqual(code, 0, err)
        self.assertIn(["branch", "feature-x"], calls)
        self.assertFalse(any(c[:2] == ["switch", "feature-x"] for c in calls))
        self.assertIn("not switched", out)

    def test_branch_add_rejects_existing(self) -> None:
        self.write_config()
        fake, calls = make_git(repo=True, branches=["main", "dev"], current_branch="main")
        with patch.object(gita, "git", side_effect=fake), patch("builtins.input", side_effect=["1", "dev"]):
            code, _, err = self.run_cli(["branch"])
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertFalse(any(c[:2] == ["branch", "dev"] for c in calls))

    def test_branch_switch(self) -> None:
        self.write_config()
        fake, calls = make_git(repo=True, branches=["main", "dev"], current_branch="main")
        with patch.object(gita, "git", side_effect=fake), patch("builtins.input", side_effect=["3", "dev"]):
            code, out, err = self.run_cli(["branch"])
        self.assertEqual(code, 0, err)
        self.assertIn(["switch", "dev"], calls)

    def test_branch_remove_refuses_main_and_current(self) -> None:
        self.write_config()
        fake, _ = make_git(repo=True, branches=["main", "dev"], current_branch="dev")
        with patch.object(gita, "git", side_effect=fake):
            code, _, err = self.run_cli(["branch", "remove", "main"])
        self.assertEqual(code, 1)
        self.assertIn("cannot be removed", err)

        fake2, _ = make_git(repo=True, branches=["main", "dev"], current_branch="dev")
        with patch.object(gita, "git", side_effect=fake2):
            code, _, err = self.run_cli(["branch", "remove", "dev"])
        self.assertEqual(code, 1)
        self.assertIn("current branch", err)

    def test_branch_remove_and_remove_flag_form(self) -> None:
        self.write_config()
        fake, calls = make_git(repo=True, branches=["main", "feature-x"], current_branch="main", remote_url="gitea:SilentDev/Repo.git")
        with patch.object(gita, "git", side_effect=fake), patch("builtins.input", side_effect=["Yes"]):
            code, out, err = self.run_cli(["branch", "feature-x", "--remove"])
        self.assertEqual(code, 0, err)
        self.assertIn(["branch", "-D", "feature-x"], calls)
        self.assertIn(["push", "gitea:SilentDev/Repo.git", "--delete", "feature-x"], calls)
        self.assertIn("Branch removed locally", out)

    def test_branch_remove_cancelled_on_no(self) -> None:
        self.write_config()
        fake, calls = make_git(repo=True, branches=["main", "feature-x"], current_branch="main", remote_url="gitea:SilentDev/Repo.git")
        with patch.object(gita, "git", side_effect=fake), patch("builtins.input", side_effect=["No"]):
            code, out, err = self.run_cli(["branch", "remove", "feature-x"])
        self.assertEqual(code, 0, err)
        self.assertIn("cancelled", out.lower())
        self.assertFalse(any(c[:1] == ["push"] and "--delete" in c for c in calls))
        self.assertFalse(any(c[:2] == ["branch", "-D"] for c in calls))

    def test_push_default_enter_selects_main(self) -> None:
        self.write_config(github_user="SilentDev")
        fake, calls = make_git(repo=True, remote_url="gitea:SilentDev/Repo.git", branches=["main", "dev"], current_branch="dev", staged=False, upstream=True)
        # branch choice Enter => main (default), target 1
        with patch.object(gita, "git", side_effect=fake), patch("builtins.input", side_effect=["", "1"]):
            code, out, err = self.run_cli(["push"])
        self.assertEqual(code, 0, err)
        self.assertIn(["push", "gitea:SilentDev/Repo.git", "main"], calls)
        self.assertIn("No files will be staged or committed", out)


class HelpTests(GitaTestCase):
    def test_help_command_matches_help_flag(self) -> None:
        flag_out, flag_err = io.StringIO(), io.StringIO()
        with redirect_stdout(flag_out), redirect_stderr(flag_err):
            with self.assertRaises(SystemExit) as caught:
                gita.main(["--help"])
        self.assertEqual(caught.exception.code, 0)

        code, command_out, command_err = self.run_cli(["help"])
        self.assertEqual(code, 0)
        self.assertEqual(command_err, "")
        self.assertEqual(command_out, flag_out.getvalue())


class InitTests(GitaTestCase):
    def test_init_creates_repo_and_sets_ssh_origin(self) -> None:
        self.write_config()
        fake, calls = make_git(repo=False)
        with (
            patch.object(gita, "git", side_effect=fake),
            patch.object(gita.GiteaClient, "repo_exists", return_value=False),
            patch.object(gita.GiteaClient, "create_repo", return_value={}) as create,
        ):
            code, out, err = self.run_cli(["init", "Veroxin", "--to", "gitea"])

        self.assertEqual(code, 0, err)
        create.assert_called_once_with("SilentDev", "Veroxin", private=False)
        self.assertIn(["init", "-b", "main"], calls)
        self.assertIn(["remote", "add", "origin", "gitea:SilentDev/Veroxin.git"], calls)
        self.assertIn("public", out)

    def test_init_does_not_recreate_existing_remote_repo(self) -> None:
        self.write_config()
        fake, calls = make_git(repo=False)
        with (
            patch.object(gita, "git", side_effect=fake),
            patch.object(gita.GiteaClient, "repo_exists", return_value=True),
            patch.object(gita.GiteaClient, "create_repo") as create,
        ):
            code, out, err = self.run_cli(["init", "Veroxin", "--to", "gitea"])

        self.assertEqual(code, 0, err)
        create.assert_not_called()
        self.assertIn("already exists", out)
        self.assertIn(["remote", "add", "origin", "gitea:SilentDev/Veroxin.git"], calls)

    def test_init_updates_existing_origin(self) -> None:
        self.write_config()
        fake, calls = make_git(repo=False, remote_url="git@gitea:Other/Veroxin.git")
        with (
            patch.object(gita, "git", side_effect=fake),
            patch.object(gita.GiteaClient, "repo_exists", return_value=True),
        ):
            code, _, err = self.run_cli(["init", "Veroxin", "--to", "gitea"])
        self.assertEqual(code, 0, err)
        self.assertNotIn("remote add", " ".join(" ".join(c) for c in calls))
        self.assertIn(
            ["remote", "set-url", "origin", "gitea:SilentDev/Veroxin.git"], calls
        )

    def test_init_refuses_to_run_inside_existing_repo_before_api_calls(self) -> None:
        self.write_config()
        fake, calls = make_git(root=self.base / "other")
        with (
            patch.object(gita, "git", side_effect=fake),
            patch.object(gita.GiteaClient, "repo_exists", return_value=True) as exists,
            patch.object(gita.GiteaClient, "create_repo") as create,
        ):
            code, _, err = self.run_cli(["init", "Veroxin"])

        self.assertEqual(code, 1)
        self.assertIn("not yet a Git repository", err)
        exists.assert_not_called()
        create.assert_not_called()
        self.assertNotIn(["init", "-b", "main"], calls)
        self.assertFalse(any(c and c[0] == "remote" for c in calls))


class PushTests(GitaTestCase):
    PRIMARY = "gitea:SilentDev/Repo.git"
    ARCHIVE = "git@github.com:SilentDev/Repo.git"

    def fake_both(self, **kwargs):
        self.write_config(github_user="SilentDev")
        return make_git(remote_url=self.PRIMARY, **kwargs)

    @staticmethod
    def push_inputs(*extra: str) -> list[str]:
        # first input is the branch selection (Enter => default main)
        return ["", *extra]

    def test_push_asks_target_commits_and_pushes_to_both(self) -> None:
        self.write_config()
        fake, calls = self.fake_both(staged=True, upstream=False)
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=self.push_inputs("3", "New feature")
        ):
            code, _, err = self.run_cli(["push"])
        self.assertEqual(code, 0, err)
        self.assertIn(["add", "-A"], calls)
        self.assertIn(["commit", "-m", "New feature"], calls)
        self.assertIn(["push", self.PRIMARY, "main"], calls)
        self.assertIn(["push", self.ARCHIVE, "main"], calls)
        self.assertIn(["branch", "--set-upstream-to", "origin/main", "main"], calls)

    def test_push_gitea_only_does_not_touch_github(self) -> None:
        self.write_config()
        fake, calls = self.fake_both(staged=False, upstream=True)
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=self.push_inputs("1")
        ):
            code, _, err = self.run_cli(["push"])
        self.assertEqual(code, 0, err)
        self.assertIn(["push", self.PRIMARY, "main"], calls)
        self.assertNotIn(["push", self.ARCHIVE, "main"], calls)

    def test_push_gitea_uses_configured_host_when_origin_is_github(self) -> None:
        self.write_config()
        github_origin = "https://github.com/SilentDev/Repo.git"
        fake, calls = make_git(
            remote_url=github_origin, staged=False, upstream=True
        )
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=self.push_inputs()
        ):
            code, _, err = self.run_cli(["push", "--to", "gitea"])
        self.assertEqual(code, 0, err)
        self.assertIn(["push", self.PRIMARY, "main"], calls)
        self.assertNotIn(["push", github_origin, "main"], calls)

    def test_push_both_from_github_origin_targets_both_hosts(self) -> None:
        self.write_config(github_user="SilentDev")
        github_origin = "https://github.com/SilentDev/Repo.git"
        fake, calls = make_git(
            remote_url=github_origin, staged=False, upstream=True
        )
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=self.push_inputs()
        ):
            code, _, err = self.run_cli(["push", "--to", "both"])
        self.assertEqual(code, 0, err)
        self.assertIn(["push", self.PRIMARY, "main"], calls)
        self.assertIn(["push", self.ARCHIVE, "main"], calls)
        self.assertNotIn(["push", github_origin, "main"], calls)

    def test_remote_push_urls_include_gitea_when_origin_is_github(self) -> None:
        self.write_config()
        fake, _ = make_git(remote_url="https://github.com/SilentDev/Repo.git")
        with patch.object(gita, "git", side_effect=fake):
            urls = gita.collect_remote_push_urls(self.config)
        self.assertIn(("Gitea", self.PRIMARY), urls)

    def test_push_github_only_via_flag(self) -> None:
        self.write_config()
        fake, calls = self.fake_both(staged=False, upstream=True)
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=self.push_inputs()
        ):
            code, _, err = self.run_cli(["push", "--to", "github"])
        self.assertEqual(code, 0, err)
        self.assertIn(["push", self.ARCHIVE, "main"], calls)
        self.assertNotIn(["push", self.PRIMARY, "main"], calls)

    def test_push_both_without_changes_still_pushes_existing_commits(self) -> None:
        self.write_config()
        fake, calls = self.fake_both(staged=False, upstream=True)
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=self.push_inputs()
        ):
            code, out, err = self.run_cli(["push", "--to", "both"])
        self.assertEqual(code, 0, err)
        self.assertIn("No changes to commit", out)
        self.assertFalse(any(c and c[0] == "commit" for c in calls))
        self.assertIn(["push", self.PRIMARY, "main"], calls)
        self.assertIn(["push", self.ARCHIVE, "main"], calls)

    def test_configured_pushurl_takes_precedence_over_github_user(self) -> None:
        custom = "https://github.com/SilentDev-nocopy/gita.git"
        self.write_config(github_user="WrongUser")
        fake, calls = make_git(
            remote_url=self.PRIMARY,
            pushurls=[self.PRIMARY, custom],
            staged=False,
            upstream=True,
        )
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=self.push_inputs()
        ):
            code, _, err = self.run_cli(["push", "--to", "github"])

        self.assertEqual(code, 0, err)
        self.assertIn(["push", custom, "main"], calls)
        self.assertNotIn(["push", "git@github.com:WrongUser/Repo.git", "main"], calls)

    def test_push_github_without_account_fails_with_setup_hint(self) -> None:
        self.write_config()
        fake, calls = make_git(
            remote_url=self.PRIMARY, staged=True, upstream=False
        )
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=self.push_inputs("2")
        ):
            code, _, err = self.run_cli(["push"])

        self.assertEqual(code, 1)
        self.assertIn("No GitHub account is configured", err)
        self.assertIn("gita setup --github", err)
        self.assertFalse(any(c and c[0] == "commit" for c in calls))
        self.assertFalse(any(c and c[0] == "push" for c in calls))

    def test_flag_set_show_and_clear(self) -> None:
        self.write_config()
        fake, calls = make_git(remote_url="gitea:SilentDev/Repo.git")

        def fake_side(args, check: bool = True, cwd=None):
            if args[:4] == ["config", "--local", "--get", "gita.pushTarget"]:
                for call in reversed(calls):
                    if call[:3] == ["config", "--local", "gita.pushTarget"] and len(call) == 4:
                        return completed(args, 0, call[3] + "\n")
                    if call[:4] == ["config", "--local", "--unset-all", "gita.pushTarget"]:
                        return completed(args, 1, "")
                return completed(args, 1, "")
            if args[:4] == ["config", "--local", "--get", "gita.noAuGitignore"]:
                return completed(args, 1, "")
            return fake(args, check=check, cwd=cwd)

        with patch.object(gita, "git", side_effect=fake_side):
            code, out, err = self.run_cli(["flag", "destination", "onlygitea"])
            self.assertEqual(code, 0, err)
            self.assertIn("gitea only", out.lower())

            code, out, err = self.run_cli(["flag", "show"])
            self.assertEqual(code, 0, err)
            self.assertIn("destination:", out.lower())
            self.assertIn("gitea only", out.lower())

            code, out, err = self.run_cli(["flag", "destination", "both"])
            self.assertEqual(code, 0, err)
            self.assertIn("both", out.lower())

            code, out, err = self.run_cli(["flag", "show"])
            self.assertEqual(code, 0, err)
            self.assertIn("no restriction", out.lower())

    def test_push_onlygitea_restricts_menu_and_default(self) -> None:
        self.write_config(github_user="SilentDev")
        fake, calls = make_git(remote_url="gitea:SilentDev/Repo.git", staged=False, upstream=True)

        def fake_side(args, check: bool = True, cwd=None):
            if args[:4] == ["config", "--local", "--get", "gita.pushTarget"]:
                return completed(args, 0, "gitea\n")
            return fake(args, check=check, cwd=cwd)

        with patch.object(gita, "git", side_effect=fake_side), patch("builtins.input", side_effect=self.push_inputs("")):
            code, out, err = self.run_cli(["push"])
        self.assertEqual(code, 0, err)
        self.assertIn("restricted: Gitea only", out)
        self.assertNotIn("2) GitHub only", out)
        self.assertIn(["push", "gitea:SilentDev/Repo.git", "main"], calls)
        self.assertFalse(any(c[:2] == ["push", "git@github.com:SilentDev/Repo.git"] for c in calls))

    def test_push_onlygitea_rejects_github_target(self) -> None:
        self.write_config(github_user="SilentDev")
        fake, calls = make_git(remote_url="gitea:SilentDev/Repo.git", staged=True, upstream=True)

        def fake_side(args, check: bool = True, cwd=None):
            if args[:4] == ["config", "--local", "--get", "gita.pushTarget"]:
                return completed(args, 0, "gitea\n")
            return fake(args, check=check, cwd=cwd)

        with patch.object(gita, "git", side_effect=fake_side):
            code, _, err = self.run_cli(["push", "--to", "github"])
        self.assertEqual(code, 1)
        self.assertIn("restricted to Gitea only", err)
        self.assertFalse(any(c and c[0] == "push" for c in calls))
        self.assertFalse(any(c and c[0] == "commit" for c in calls))

    def test_push_onlygithub_rejects_both_target(self) -> None:
        self.write_config(github_user="SilentDev")
        fake, calls = make_git(remote_url="gitea:SilentDev/Repo.git", staged=True, upstream=True)

        def fake_side(args, check: bool = True, cwd=None):
            if args[:4] == ["config", "--local", "--get", "gita.pushTarget"]:
                return completed(args, 0, "github\n")
            return fake(args, check=check, cwd=cwd)

        with patch.object(gita, "git", side_effect=fake_side):
            code, _, err = self.run_cli(["push", "--to", "both"])
        self.assertEqual(code, 1)
        self.assertIn("restricted to GitHub only", err)
        self.assertFalse(any(c and c[0] == "push" for c in calls))

    def test_push_both_without_account_warns_and_uses_gitea(self) -> None:
        self.write_config()
        fake, calls = make_git(remote_url=self.PRIMARY, staged=False, upstream=True)
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=self.push_inputs()
        ):
            code, _, err = self.run_cli(["push", "--to", "both"])

        self.assertEqual(code, 0, err)
        self.assertIn("No GitHub account configured", err)
        self.assertIn("gita setup --github", err)
        self.assertIn(["push", self.PRIMARY, "main"], calls)
        self.assertNotIn(["push", self.ARCHIVE, "main"], calls)

    def test_push_rejects_invalid_choice(self) -> None:
        self.write_config()
        fake, _ = self.fake_both(staged=False, upstream=True)
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=self.push_inputs("9")
        ):
            code, _, err = self.run_cli(["push"])
        self.assertEqual(code, 1)
        self.assertIn("Invalid choice", err)

    def test_failed_target_does_not_block_the_other_one(self) -> None:
        self.write_config()
        fake, calls = self.fake_both(staged=False, upstream=True)

        def failing(args, check: bool = True, cwd=None):
            if args[:1] == ["push"] and args[1] == self.PRIMARY:
                return completed(args, 1, "", "permission denied")
            return fake(args, check=check, cwd=cwd)

        with patch.object(gita, "git", side_effect=failing), patch(
            "builtins.input", side_effect=self.push_inputs()
        ):
            code, _, err = self.run_cli(["push", "--to", "both"])
        self.assertEqual(code, 1)
        self.assertIn("Push failed for: Gitea", err)
        self.assertIn(["push", self.ARCHIVE, "main"], calls)

    def test_push_without_origin_fails_clearly(self) -> None:
        self.write_config()
        fake, _ = make_git(remote_url=None)
        with patch.object(gita, "git", side_effect=fake):
            code, _, err = self.run_cli(["push", "--to", "gitea"])
        self.assertEqual(code, 1)
        self.assertIn("There is no 'origin' remote", err)


class BasicCommandTests(GitaTestCase):
    def test_commit_does_not_push(self) -> None:
        self.write_config()
        fake, calls = make_git()
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["commit", "Initial commit"])
        self.assertEqual(code, 0, err)
        self.assertIn(["commit", "-m", "Initial commit"], calls)
        self.assertFalse(any(c and c[0] == "push" for c in calls))
        self.assertIn("push", out)

    def test_stat_lists_file_names_and_last_commit(self) -> None:
        self.write_config()
        fake, calls = make_git(
            remote_url="gitea:SilentDev/Repo.git",
            upstream=True,
            last_commit=("Make setup hints easier to read", "2026-11-28"),
        )
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["stat"])
        self.assertEqual(code, 0, err)
        self.assertIn(["status", "--porcelain", "-uall"], calls)
        self.assertIn("language_syntax.txt", out)
        self.assertIn("vscode_syntax_coloring.txt", out)
        self.assertIn("Last commit: Make setup hints easier to read (2026-11-28)", out)
        self.assertIn("\n\nLast commit:", out)
        self.assertNotIn("On branch", out)
        self.assertNotIn("up to date", out)
        self.assertNotIn("Changes not staged", out)
        self.assertNotIn(" M ", out)
        self.assertNotIn("??", out)

    def test_stat_with_clean_tree(self) -> None:
        self.write_config()
        fake, _ = make_git(status_files=[], last_commit=("Initial release", "2026-11-27"))
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["stat"])
        self.assertEqual(code, 0, err)
        self.assertIn("Working tree clean.", out)
        self.assertIn("Last commit: Initial release (2026-11-27)", out)

    def test_stat_without_commits_skips_last_commit_line(self) -> None:
        self.write_config()
        fake, _ = make_git()
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["stat"])
        self.assertEqual(code, 0, err)
        self.assertNotIn("Last commit:", out)

    def test_stat_hides_renamed_source_path(self) -> None:
        self.write_config()
        fake, _ = make_git(status_files=["R  old_name.txt -> new_name.txt"])
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["stat"])
        self.assertEqual(code, 0, err)
        self.assertIn("new_name.txt", out)
        self.assertNotIn("old_name.txt", out)

    def test_status_alias_still_works(self) -> None:
        self.write_config()
        fake, calls = make_git(remote_url="gitea:SilentDev/Repo.git", upstream=True)
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["status"])
            self.assertEqual(code, 0, err)
            self.assertIn("language_syntax.txt", out)
            self.assertIn(["status", "--porcelain", "-uall"], calls)

            code, _, err = self.run_cli(["pull"])
            self.assertEqual(code, 0, err)
            self.assertIn(["pull"], calls)

    def test_status_is_hidden_from_help(self) -> None:
        self.write_config()
        code, out, err = self.run_cli(["help"])
        self.assertEqual(code, 0, err)
        self.assertIn("stat", out)
        self.assertNotIn("  status", out)

    def test_not_a_git_repo_error(self) -> None:
        self.write_config()
        fake, _ = make_git(repo=False)
        with patch.object(gita, "git", side_effect=fake):
            code, _, err = self.run_cli(["stat"])
        self.assertEqual(code, 1)
        self.assertIn("not a Git repository", err)

    def test_git_missing_error(self) -> None:
        self.write_config()
        with patch.object(gita.shutil, "which", return_value=None):
            code, _, err = self.run_cli(["stat"])
        self.assertEqual(code, 1)
        self.assertIn("Git is not installed", err)


class GitignorePatternTests(unittest.TestCase):
    def test_load_patterns_ignores_comments_and_blanks(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "ignore_patterns.txt"
        path.write_text("# comment\n\n__pycache__/\n*.log\n  # inline? no, treated as comment line\n", encoding="utf-8")
        self.assertEqual(gita.load_auto_gitignore_patterns(path), ["__pycache__/", "*.log"])

    def test_load_patterns_falls_back_when_missing(self) -> None:
        missing = Path("/tmp/opencode/definitely-missing-ignore-patterns.txt")
        patterns = gita.load_auto_gitignore_patterns(missing)
        self.assertEqual(patterns, gita.DEFAULT_AUTO_GITIGNORE_PATTERNS)
        self.assertIn("__pycache__/", patterns)


class GitignoreTests(GitaTestCase):
    def test_push_creates_gitignore_and_untracks_cached_junk(self) -> None:
        self.write_config(github_user="SilentDev")
        fake, calls = make_git(
            remote_url="gitea:SilentDev/Repo.git",
            staged=False,
            upstream=True,
            tracked_files=["__pycache__/gita.cpython-315.pyc", "main.py"],
        )
        with patch.object(gita, "git", side_effect=fake), patch("builtins.input", side_effect=[""]):
            code, out, err = self.run_cli(["push", "--to", "gitea"])

        self.assertEqual(code, 0, err)
        gi = (self.workdir / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("__pycache__/", gi)
        self.assertIn("*.py[cod]", gi)
        self.assertTrue(any(c[:2] == ["rm", "--cached"] and "__pycache__/gita.cpython-315.pyc" in c for c in calls))
        self.assertFalse(any(c[:2] == ["rm", "--cached"] and "main.py" in c for c in calls))
        self.assertNotIn("Updated .gitignore", out)

    def test_push_does_not_duplicate_gitignore_rules(self) -> None:
        self.write_config(github_user="SilentDev")
        (self.workdir / ".gitignore").write_text(
            "# gita auto-ignore\n" + "\n".join(gita.AUTO_GITIGNORE_PATTERNS) + "\n",
            encoding="utf-8",
        )
        fake, calls = make_git(remote_url="gitea:SilentDev/Repo.git", staged=False, upstream=True)
        with patch.object(gita, "git", side_effect=fake), patch("builtins.input", side_effect=[""]):
            code, out, err = self.run_cli(["push", "--to", "gitea"])

        self.assertEqual(code, 0, err)
        gi = (self.workdir / ".gitignore").read_text(encoding="utf-8")
        self.assertEqual(gi.count("__pycache__/"), 1)
        self.assertNotIn("Updated .gitignore", out)

    def test_push_no_au_gitignore_skips_auto_ignore(self) -> None:
        self.write_config(github_user="SilentDev")
        fake, calls = make_git(
            remote_url="gitea:SilentDev/Repo.git",
            staged=False,
            upstream=True,
            tracked_files=["__pycache__/gita.cpython-315.pyc", "main.py"],
        )
        with patch.object(gita, "git", side_effect=fake), patch("builtins.input", side_effect=[""]):
            code, out, err = self.run_cli(["push", "--to", "gitea", "--no-au-gitignore"])

        self.assertEqual(code, 0, err)
        self.assertFalse((self.workdir / ".gitignore").exists())
        self.assertFalse(any(c[:2] == ["rm", "--cached"] for c in calls))
        self.assertIn(["push", "gitea:SilentDev/Repo.git", "main"], calls)

    def test_flag_plugin_auto_gitignore_persists_and_skips_push(self) -> None:
        self.write_config(github_user="SilentDev")
        fake, calls = make_git(
            remote_url="gitea:SilentDev/Repo.git",
            staged=False,
            upstream=True,
            tracked_files=["__pycache__/gita.cpython-315.pyc", "main.py"],
        )

        def fake_side(args, check: bool = True, cwd=None):
            if args[:4] == ["config", "--local", "--get", "gita.noAuGitignore"]:
                for call in reversed(calls):
                    if call[:3] == ["config", "--local", "gita.noAuGitignore"] and len(call) == 4:
                        return completed(args, 0, call[3] + "\n")
                    if call[:4] == ["config", "--local", "--unset-all", "gita.noAuGitignore"]:
                        return completed(args, 1, "")
                return completed(args, 1, "")
            return fake(args, check=check, cwd=cwd)

        with patch.object(gita, "git", side_effect=fake_side):
            code, out, err = self.run_cli(["flag", "plugin", "auto-gitignore", "off"])
            self.assertEqual(code, 0, err)
            self.assertIn("disabled", out.lower())

            code, out, err = self.run_cli(["flag", "show"])
            self.assertEqual(code, 0, err)
            self.assertIn("plugin auto-gitignore: disabled", out.lower())

            with patch("builtins.input", side_effect=[""]):
                code, out, err = self.run_cli(["push", "--to", "gitea"])
            self.assertEqual(code, 0, err)
            self.assertFalse((self.workdir / ".gitignore").exists())
            self.assertFalse(any(c[:2] == ["rm", "--cached"] for c in calls))

            code, out, err = self.run_cli(["flag", "plugin", "auto-gitignore", "on"])
            self.assertEqual(code, 0, err)
            self.assertIn("enabled", out.lower())


class CloneAndListTests(GitaTestCase):
    def test_clone_uses_ssh_url_and_refuses_existing_directory(self) -> None:
        self.write_config()
        fake, calls = make_git(repo=False)
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["clone", "Resiris"])
        self.assertEqual(code, 0, err)
        self.assertIn(["clone", "gitea:SilentDev/Resiris.git", "Resiris"], calls)
        self.assertIn("cloned", out)

        with patch.object(gita, "git", side_effect=fake):
            code, _, err = self.run_cli(["clone", "Resiris"])
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)

    def test_clone_accepts_full_https_url_without_config(self) -> None:
        fake, calls = make_git(repo=False)
        with (
            patch.object(gita, "git", side_effect=fake),
            patch.object(gita, "load_config", side_effect=AssertionError("config should not be required")),
        ):
            code, out, err = self.run_cli(["clone", "https://github.com/Someone/CoolRepo.git"])
        self.assertEqual(code, 0, err)
        self.assertIn(["clone", "https://github.com/Someone/CoolRepo.git", "CoolRepo"], calls)
        self.assertIn("cloned", out)

    def test_clone_accepts_full_ssh_url(self) -> None:
        fake, calls = make_git(repo=False)
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["clone", "git@github.com:Someone/CoolRepo.git"])
        self.assertEqual(code, 0, err)
        self.assertIn(["clone", "git@github.com:Someone/CoolRepo.git", "CoolRepo"], calls)

    def test_list_shows_names_and_visibility(self) -> None:
        self.write_config()
        repos = [
            {"name": "Veroxin", "private": False, "owner": {"login": "SilentDev"}},
            {"name": "Secret", "private": True, "owner": {"login": "SilentDev"}},
            {"name": "Other", "private": False, "owner": {"login": "Someone"}},
        ]
        def fake_request(self, method, path, payload=None, allow_404=False):
            if path.startswith("/api/v1/user/repos"):
                return repos
            return None

        with patch.object(gita.GiteaClient, "_request", fake_request):
            code, out, err = self.run_cli(["list"])
        self.assertEqual(code, 0, err)
        self.assertIn("Veroxin", out)
        self.assertIn("public", out)
        self.assertIn("Secret", out)
        self.assertIn("private", out)
        self.assertNotIn("Other", out)


class GiteaApiTests(GitaTestCase):
    def test_repo_exists_and_create_endpoints(self) -> None:
        requests: list[tuple[str, str, dict]] = []

        def fake_urlopen(request, timeout=None):
            path = urllib.parse.urlparse(request.full_url).path
            method = request.method
            payload = json.loads(request.data) if request.data else {}
            requests.append((method, path, payload))

            if path == "/api/v1/repos/SilentDev/Veroxin":
                raise urllib.error.HTTPError(
                    request.full_url, 404, "Not Found", {}, io.BytesIO(b"")
                )
            if path == "/api/v1/user":
                return FakeResponse({"login": "SilentDev"})
            return FakeResponse({"name": "Veroxin"})

        client = gita.GiteaClient("http://gitea.test/", "token", urlopen=fake_urlopen)
        self.assertFalse(client.repo_exists("SilentDev", "Veroxin"))
        client.create_repo("SilentDev", "Veroxin")

        self.assertIn(("GET", "/api/v1/repos/SilentDev/Veroxin", {}), requests)
        create = [item for item in requests if item[0] == "POST"]
        self.assertEqual(len(create), 1)
        self.assertEqual(create[0][1], "/api/v1/user/repos")
        self.assertEqual(create[0][2]["name"], "Veroxin")
        self.assertFalse(create[0][2]["private"])
        self.assertFalse(create[0][2]["auto_init"])

    def test_create_repo_in_organization(self) -> None:
        paths: list[str] = []

        def fake_urlopen(request, timeout=None):
            paths.append(urllib.parse.urlparse(request.full_url).path)
            if request.method == "GET":
                return FakeResponse({"login": "SilentDev"})
            return FakeResponse({"name": "NewRepo"})

        client = gita.GiteaClient("http://gitea.test", "token", urlopen=fake_urlopen)
        client.create_repo("MyOrg", "NewRepo")
        self.assertIn("/api/v1/org/MyOrg/repos", paths)

    def test_token_and_network_errors_are_english(self) -> None:
        def unauthorized(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url, 401, "Unauthorized", {}, io.BytesIO(b"")
            )

        client = gita.GiteaClient("http://gitea.test", "token", urlopen=unauthorized)
        with self.assertRaises(gita.GitaError) as caught:
            client.get_user()
        self.assertIn("token", str(caught.exception).lower())

        def offline(request, timeout=None):
            raise urllib.error.URLError("connection refused")

        client = gita.GiteaClient("http://gitea.test", "token", urlopen=offline)
        with self.assertRaises(gita.GitaError) as caught:
            client.get_user()
        self.assertIn("unreachable", str(caught.exception))


class ColorTests(GitaTestCase):
    def test_auto_mode_has_no_ansi_codes_when_redirected(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.dict(os.environ, {"GITA_COLOR": "auto", "NO_COLOR": ""}),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            gita.success("done")
            gita.hint("tip")
            gita.warn("careful")
            gita.error("bad")

        self.assertEqual(out.getvalue(), "done\ntip\n")
        self.assertEqual(err.getvalue(), "Warning: careful\nError: bad\n")

    def test_always_mode_colorizes_by_role(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {"GITA_COLOR": "always"}):
            with redirect_stdout(out):
                gita.success("done")
                gita.hint("tip")
            with redirect_stderr(err):
                gita.warn("careful")
                gita.error("bad")

        self.assertIn("\033[32mdone\033[0m", out.getvalue())
        self.assertIn("\033[2mtip\033[0m", out.getvalue())
        self.assertIn("\033[33mWarning: careful\033[0m", err.getvalue())
        self.assertIn("\033[31mError: bad\033[0m", err.getvalue())

    def test_no_color_wins_over_tty(self) -> None:
        out = io.StringIO()
        with (
            patch.dict(os.environ, {"GITA_COLOR": "auto", "NO_COLOR": "1"}),
            patch.object(sys.stdout, "isatty", return_value=True),
            redirect_stdout(out),
        ):
            gita.success("done")
        self.assertEqual(out.getvalue(), "done\n")

    def test_secrets_are_masked_before_coloring(self) -> None:
        out = io.StringIO()
        gita.remember_secret("topsecret")
        with (
            patch.dict(os.environ, {"GITA_COLOR": "always"}),
            redirect_stdout(out),
        ):
            gita.success("token topsecret")
        self.assertNotIn("topsecret", out.getvalue())
        self.assertIn("\033[32mtoken ***\033[0m", out.getvalue())

    def test_cli_error_is_red_with_forced_color(self) -> None:
        self.write_config()
        fake, _ = make_git(repo=False)
        with (
            patch.dict(os.environ, {"GITA_COLOR": "always"}),
            patch.object(gita, "git", side_effect=fake),
        ):
            code, _, err = self.run_cli(["stat"])

        self.assertEqual(code, 1)
        self.assertIn("\033[31mError: The current directory is not a Git repository", err)


class DeleteTests(GitaTestCase):
    def test_delete_gitea_success(self) -> None:
        self.write_config()
        requests = []

        def fake_urlopen(request, timeout=15):
            requests.append((request.method, request.full_url, request.data))
            return DummyResponse(200, None)

        with patch("urllib.request.urlopen", side_effect=fake_urlopen), patch(
            "builtins.input", side_effect=["1", "myrepo", "yes"]
        ):
            code, out, err = self.run_cli(["delete"])

        self.assertEqual(code, 0, err)
        self.assertIn("Deleted from Gitea: SilentDev/myrepo", out)
        self.assertEqual(requests[0][0], "DELETE")
        self.assertIn("/api/v1/repos/SilentDev/myrepo", requests[0][1])

    def test_delete_cancelled_on_no(self) -> None:
        self.write_config()
        called = []

        def fake_urlopen(request, timeout=15):
            called.append(request.full_url)
            return DummyResponse(200, None)

        with patch("urllib.request.urlopen", side_effect=fake_urlopen), patch(
            "builtins.input", side_effect=["1", "myrepo", "no"]
        ):
            code, out, err = self.run_cli(["delete"])

        self.assertEqual(code, 0, err)
        self.assertIn("Delete cancelled", out)
        self.assertEqual(called, [])

    def test_delete_invalid_choice_has_no_default(self) -> None:
        self.write_config()
        with patch("builtins.input", side_effect=[""]):
            code, _, err = self.run_cli(["delete"])
        self.assertEqual(code, 1)
        self.assertIn("Invalid choice", err)

    def test_delete_invalid_confirmation_rejected(self) -> None:
        self.write_config()
        with patch("urllib.request.urlopen") as fake_urlopen, patch(
            "builtins.input", side_effect=["1", "myrepo", "y"]
        ):
            code, _, err = self.run_cli(["delete"])
        self.assertEqual(code, 1)
        self.assertIn("Type yes or no", err)
        fake_urlopen.assert_not_called()

    def test_delete_github_requires_saved_token(self) -> None:
        self.write_config(github_user="SilentDev")
        with patch("builtins.input", side_effect=["2", "myrepo"]):
            code, _, err = self.run_cli(["delete"])
        self.assertEqual(code, 1)
        self.assertIn("no GitHub API token is saved", err)

    def test_delete_github_success(self) -> None:
        self.write_config(github_user="SilentDev", github_token="ghp_testtoken123456")
        requests = []

        def fake_urlopen(request, timeout=15):
            requests.append((request.method, request.full_url))
            return DummyResponse(204, None)

        with patch("urllib.request.urlopen", side_effect=fake_urlopen), patch(
            "builtins.input", side_effect=["2", "myrepo", "yes"]
        ):
            code, out, err = self.run_cli(["delete"])

        self.assertEqual(code, 0, err)
        self.assertIn("Deleted from GitHub: SilentDev/myrepo", out)
        self.assertEqual(requests[0][0], "DELETE")
        self.assertIn("https://api.github.com/repos/SilentDev/myrepo", requests[0][1])

    def test_git_delete_removes_local_git_dir(self) -> None:
        fake, _ = make_git(repo=True)
        git_dir = self.workdir / ".git"
        git_dir.mkdir()
        (git_dir / "config").write_text("x", encoding="utf-8")
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=["yes"]
        ):
            code, out, err = self.run_cli(["git-delete"])
        self.assertEqual(code, 0, err)
        self.assertFalse(git_dir.exists())
        self.assertIn("Deleted local git data", out)

    def test_git_delete_cancelled(self) -> None:
        fake, _ = make_git(repo=True)
        git_dir = self.workdir / ".git"
        git_dir.mkdir()
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=["no"]
        ):
            code, out, err = self.run_cli(["git-delete"])
        self.assertEqual(code, 0, err)
        self.assertTrue(git_dir.exists())
        self.assertIn("Delete cancelled", out)


class UrlHelperTests(unittest.TestCase):
    def test_repo_name_from_scp_and_https_urls(self) -> None:
        self.assertEqual(gita.repo_name_from_url("gitea:Owner/Repo.git"), "Repo")
        self.assertEqual(gita.repo_name_from_url("git@gitea:Owner/Repo"), "Repo")
        self.assertEqual(
            gita.repo_name_from_url("https://gitea.test/Owner/Repo.git"), "Repo"
        )

    def test_repo_name_from_bad_url_fails_clearly(self) -> None:
        with self.assertRaises(gita.GitaError) as caught:
            gita.repo_name_from_url("gitea:")
        self.assertIn("Could not determine the repository name", str(caught.exception))

    def test_github_push_url(self) -> None:
        self.assertEqual(
            gita.github_push_url("Octocat", "Repo"), "git@github.com:Octocat/Repo.git"
        )


class SavedRepoSettingsTests(GitaTestCase):
    """Per-repo flags and last-push info survive local deletion / re-clone."""

    def test_flags_and_last_push_survive_local_delete_and_reclone(self) -> None:
        self.write_config()
        fake, calls, local_config = make_stateful_git(staged=True)
        with patch.object(gita, "git", side_effect=fake):
            code, _, err = self.run_cli(["flag", "destination", "onlygitea"])
            self.assertEqual(code, 0, err)
            code, _, err = self.run_cli(["flag", "plugin", "auto-gitignore", "off"])
            self.assertEqual(code, 0, err)

            profile = json.loads(self.repos_path.read_text(encoding="utf-8"))["repo"]
            self.assertEqual(profile["destination"], "gitea")
            self.assertIs(profile["auto-gitignore"], False)
            self.assertNotIn("last_push", profile)

            with patch("builtins.input", side_effect=["", "Initial commit"]):
                code, _, err = self.run_cli(["push", "--to", "gitea"])
            self.assertEqual(code, 0, err)

            profile = json.loads(self.repos_path.read_text(encoding="utf-8"))["repo"]
            self.assertEqual(profile["destination"], "gitea")
            self.assertIs(profile["auto-gitignore"], False)
            self.assertEqual(profile["last_push"]["branch"], "main")
            self.assertEqual(profile["last_push"]["targets"], "Gitea")
            self.assertIn("-", profile["last_push"]["at"])

            # Simulate local deletion of the repo (all local git config is gone).
            local_config.clear()
            code, out, err = self.run_cli(["clone", "Repo"])
            self.assertEqual(code, 0, err)
            self.assertEqual(local_config["gita.pushTarget"], "gitea")
            self.assertEqual(local_config["gita.noAuGitignore"], "true")
            self.assertEqual(local_config["gita.lastPushTargets"], "Gitea")

            code, out, err = self.run_cli(["stat"])
            self.assertEqual(code, 0, err)
            self.assertIn("Last push: Gitea (branch: main)", out)
            self.assertIn("Destination: Gitea only", out)

            code, out, err = self.run_cli(["flag", "show"])
            self.assertEqual(code, 0, err)
            self.assertIn("Destination: Gitea only", out)
            self.assertIn("Plugin auto-gitignore: disabled", out)
            self.assertIn("Last push: Gitea (branch: main)", out)

            # Restriction is enforced again without re-setting the flag.
            code, _, err = self.run_cli(["push", "--to", "github"])
            self.assertEqual(code, 1)
            self.assertIn("restricted to Gitea only", err)

    def test_saved_settings_restore_on_any_gita_command(self) -> None:
        self.write_config()
        fake, _, local_config = make_stateful_git()
        with patch.object(gita, "git", side_effect=fake):
            code, _, err = self.run_cli(["flag", "destination", "onlygit"])
            self.assertEqual(code, 0, err)
            local_config.clear()

            code, out, err = self.run_cli(["stat"])
            self.assertEqual(code, 0, err)
            self.assertIn("Destination: GitHub only", out)
            self.assertEqual(local_config["gita.pushTarget"], "github")

    def test_default_flag_values_clear_saved_profile(self) -> None:
        self.write_config()
        fake, _, _ = make_stateful_git()
        with patch.object(gita, "git", side_effect=fake):
            self.run_cli(["flag", "destination", "onlygitea"])
            self.run_cli(["flag", "plugin", "auto-gitignore", "off"])
            self.assertIn("repo", json.loads(self.repos_path.read_text(encoding="utf-8")))

            code, _, err = self.run_cli(["flag", "destination", "both"])
            self.assertEqual(code, 0, err)
            code, _, err = self.run_cli(["flag", "plugin", "auto-gitignore", "on"])
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(self.repos_path.read_text(encoding="utf-8")), {})

    def test_existing_local_only_settings_are_migrated_once(self) -> None:
        self.write_config()
        fake, _, local_config = make_stateful_git()
        local_config.update(
            {
                "gita.pushTarget": "gitea",
                "gita.noAuGitignore": "true",
                "gita.lastPushBranch": "main",
                "gita.lastPushTargets": "Gitea,GitHub",
                "gita.lastPushAt": "2026-12-29 10:00:00 CET",
            }
        )
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["stat"])
            self.assertEqual(code, 0, err)
            self.assertIn("Last push: Gitea + GitHub (branch: main)", out)
            self.assertIn("Destination: Gitea only", out)
            profile = json.loads(self.repos_path.read_text(encoding="utf-8"))["repo"]
            self.assertEqual(profile["destination"], "gitea")
            self.assertIs(profile["auto-gitignore"], False)
            self.assertEqual(profile["last_push"]["at"], "2026-12-29 10:00:00 CET")

            local_config.clear()
            code, out, err = self.run_cli(["stat"])
            self.assertEqual(code, 0, err)
            self.assertIn("Last push: Gitea + GitHub (branch: main)", out)
            self.assertEqual(local_config["gita.pushTarget"], "gitea")

    def test_git_delete_keeps_profile_and_remote_delete_removes_it_when_gone(self) -> None:
        self.write_config()
        fake, _, local_config = make_stateful_git()
        with patch.object(gita, "git", side_effect=fake):
            self.run_cli(["flag", "destination", "onlygitea"])

        git_dir = self.workdir / ".git"
        git_dir.mkdir()
        (git_dir / "config").write_text("x", encoding="utf-8")
        with patch.object(gita, "git", side_effect=fake), patch(
            "builtins.input", side_effect=["yes"]
        ):
            code, out, err = self.run_cli(["git-delete"])
        self.assertEqual(code, 0, err)
        self.assertIn("repo", json.loads(self.repos_path.read_text(encoding="utf-8")))

        def fake_urlopen(request, timeout=15):
            return DummyResponse(200, None)

        with patch("urllib.request.urlopen", side_effect=fake_urlopen), patch(
            "builtins.input", side_effect=["1", "repo", "yes"]
        ):
            code, out, err = self.run_cli(["delete"])
        self.assertEqual(code, 0, err)
        self.assertIn("Removed saved settings for repo: repo", out)
        self.assertEqual(json.loads(self.repos_path.read_text(encoding="utf-8")), {})

    def test_delete_keeps_profile_while_github_copy_still_exists(self) -> None:
        self.write_config(github_user="SilentDev", github_token="ghp_testtoken123456")
        fake, _, _ = make_stateful_git()
        with patch.object(gita, "git", side_effect=fake):
            self.run_cli(["flag", "destination", "onlygitea"])

        def fake_urlopen(request, timeout=15):
            return DummyResponse(200, None)

        # Only Gitea is deleted; GitHub copy may still exist -> keep profile.
        with patch("urllib.request.urlopen", side_effect=fake_urlopen), patch(
            "builtins.input", side_effect=["1", "repo", "yes"]
        ):
            code, _, err = self.run_cli(["delete"])
        self.assertEqual(code, 0, err)
        self.assertIn("repo", json.loads(self.repos_path.read_text(encoding="utf-8")))

        # Both targets deleted -> remove profile.
        with patch("urllib.request.urlopen", side_effect=fake_urlopen), patch(
            "builtins.input", side_effect=["3", "repo", "yes"]
        ):
            code, _, err = self.run_cli(["delete"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(self.repos_path.read_text(encoding="utf-8")), {})

    def test_flag_saved_and_forget(self) -> None:
        self.write_config()
        fake, _, _ = make_stateful_git()
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["flag", "saved"])
            self.assertEqual(code, 0, err)
            self.assertIn("No saved repo settings", out)

            self.run_cli(["flag", "destination", "onlygitea"])
            code, out, err = self.run_cli(["flag", "saved"])
            self.assertEqual(code, 0, err)
            self.assertIn("repo: destination: Gitea only", out)

            code, out, err = self.run_cli(["flag", "forget", "repo"])
            self.assertEqual(code, 0, err)
            self.assertIn("Removed saved settings for: repo", out)
            code, out, err = self.run_cli(["flag", "saved"])
            self.assertEqual(code, 0, err)
            self.assertIn("No saved repo settings", out)

    def test_repos_file_has_owner_only_permissions(self) -> None:
        self.write_config()
        fake, _, _ = make_stateful_git()
        with patch.object(gita, "git", side_effect=fake):
            self.run_cli(["flag", "destination", "onlygitea"])
        self.assertEqual(self.repos_path.stat().st_mode & 0o777, 0o600)

    def test_setup_keeps_saved_repo_profiles(self) -> None:
        self.write_config()
        fake, _, _ = make_stateful_git()
        with patch.object(gita, "git", side_effect=fake):
            self.run_cli(["flag", "destination", "onlygitea"])
        before = self.repos_path.read_text(encoding="utf-8")

        with (
            patch("builtins.input", side_effect=["", "", "", ""]),
            patch("getpass.getpass", return_value=""),
            patch.object(gita.GiteaClient, "get_user", return_value={"login": "SilentDev"}),
        ):
            code, _, err = self.run_cli(["setup"])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.repos_path.read_text(encoding="utf-8"), before)


class MainBranchFlagFileTests(GitaTestCase):
    """Flags live in a tracked .gita.json on the main branch and sync via remotes."""

    def test_flag_commits_and_pushes_gita_json_on_main(self) -> None:
        self.write_config()
        fake, _, local_config, state = make_flag_file_git()
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["flag", "destination", "onlygitea"])
            self.assertEqual(code, 0, err)
            self.assertIn("Committed .gita.json on main", out)
            self.assertIn("Pushed .gita.json commit to Gitea", out)

            path = self.workdir / gita.GITA_CONFIG_FILE
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"destination": "gitea"})
            self.assertEqual(state["committed"], {"destination": "gitea"})
            self.assertEqual(len(state["commits"]), 1)
            self.assertEqual(state["commits"][0][-2:], ["--", ".gita.json"])
            self.assertEqual(state["pushes"], [["push", "gitea:SilentDev/Repo.git", "main"]])

            profile = json.loads(self.repos_path.read_text(encoding="utf-8"))["repo"]
            self.assertEqual(profile["destination"], "gitea")
            self.assertNotIn("last_push", profile)
            self.assertNotIn("gita.lastPushTargets", local_config)

            code, _, err = self.run_cli(["flag", "plugin", "auto-gitignore", "off"])
            self.assertEqual(code, 0, err)
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"destination": "gitea", "auto-gitignore": False},
            )

    def test_flag_changes_rejected_on_other_branch(self) -> None:
        self.write_config()
        fake, _, _, state = make_flag_file_git(local_branches=["main", "feature"])
        state["current_branch"] = "feature"
        with patch.object(gita, "git", side_effect=fake):
            code, _, err = self.run_cli(["flag", "destination", "onlygitea"])
            self.assertEqual(code, 1)
            self.assertIn("only be changed on the main branch 'main'", err)
            self.assertIn("gita branch switch main", err)
            self.assertFalse((self.workdir / gita.GITA_CONFIG_FILE).exists())
            self.assertEqual(state["commits"], [])
            self.assertEqual(state["pushes"], [])
            self.assertEqual(gita.load_repos_config(), {})

    def test_flags_read_from_main_file_on_feature_branch(self) -> None:
        self.write_config()
        fake, _, local_config, state = make_flag_file_git(
            committed_flags={"destination": "gitea", "auto-gitignore": False},
            local_branches=["main", "feature"],
        )
        state["current_branch"] = "feature"
        self.repos_path.write_text(
            json.dumps(
                {
                    "repo": {
                        "last_push": {
                            "branch": "main",
                            "targets": "Gitea",
                            "at": "2026-12-30 10:00:00 CET",
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["stat"])
            self.assertEqual(code, 0, err)
            self.assertIn("Destination: Gitea only", out)
            self.assertIn("Last push: Gitea (branch: main)", out)
            self.assertEqual(local_config["gita.pushTarget"], "gitea")
            self.assertEqual(local_config["gita.noAuGitignore"], "true")

            profile = json.loads(self.repos_path.read_text(encoding="utf-8"))["repo"]
            self.assertEqual(profile["destination"], "gitea")
            self.assertIs(profile["auto-gitignore"], False)
            self.assertEqual(profile["last_push"]["branch"], "main")

            code, out, err = self.run_cli(["flag", "show"])
            self.assertEqual(code, 0, err)
            self.assertIn("Flags synced from .gita.json on the main branch", out)

    def test_default_flags_remove_gita_json_and_push(self) -> None:
        self.write_config(github_user="SilentDev")
        fake, calls, _, state = make_flag_file_git(
            pushurls=["git@github.com:SilentDev/Repo.git"]
        )
        with patch.object(gita, "git", side_effect=fake):
            code, _, err = self.run_cli(["flag", "destination", "onlygitea"])
            self.assertEqual(code, 0, err)

            code, out, err = self.run_cli(["flag", "destination", "both"])
            self.assertEqual(code, 0, err)
            self.assertFalse((self.workdir / gita.GITA_CONFIG_FILE).exists())
            self.assertIsNone(state["committed"])
            self.assertIn("rm --quiet -- .gita.json", calls_flat(calls))
            self.assertEqual(
                state["pushes"][-2:],
                [
                    ["push", "gitea:SilentDev/Repo.git", "main"],
                    ["push", "git@github.com:SilentDev/Repo.git", "main"],
                ],
            )
            self.assertEqual(json.loads(self.repos_path.read_text(encoding="utf-8")), {})

    def test_main_branch_detected_from_origin_head_master(self) -> None:
        self.write_config()
        fake, _, _, state = make_flag_file_git(
            main_branch="master",
            current_branch="master",
            local_branches=["master", "feature"],
        )
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["flag", "plugin", "auto-gitignore", "off"])
            self.assertEqual(code, 0, err)
            self.assertIn("Committed .gita.json on master", out)
            self.assertEqual(state["pushes"], [["push", "gitea:SilentDev/Repo.git", "master"]])

            state["current_branch"] = "feature"
            code, _, err = self.run_cli(["flag", "destination", "onlygitea"])
            self.assertEqual(code, 1)
            self.assertIn("main branch 'master'", err)
            self.assertIn("gita branch switch master", err)

    def test_main_file_overrides_stale_local_config(self) -> None:
        self.write_config()
        fake, _, local_config, state = make_flag_file_git(
            committed_flags={"auto-gitignore": False}
        )
        local_config.update({"gita.pushTarget": "gitea", "gita.noAuGitignore": "true"})
        self.repos_path.write_text(
            json.dumps({"repo": {"destination": "gitea", "auto-gitignore": False}}),
            encoding="utf-8",
        )
        with patch.object(gita, "git", side_effect=fake):
            code, out, err = self.run_cli(["stat"])
            self.assertEqual(code, 0, err)
            self.assertIn("Destination: no restriction (both allowed)", out)
            self.assertNotIn("gita.pushTarget", local_config)
            code, out, err = self.run_cli(["flag", "show"])
            self.assertEqual(code, 0, err)
            self.assertIn("Plugin auto-gitignore: disabled", out)
            self.assertEqual(local_config["gita.noAuGitignore"], "true")
            profile = json.loads(self.repos_path.read_text(encoding="utf-8"))["repo"]
            self.assertNotIn("destination", profile)
            self.assertIs(profile["auto-gitignore"], False)

    def test_flag_commit_does_not_overwrite_last_push(self) -> None:
        self.write_config()
        fake, calls, local_config, _ = make_flag_file_git()
        last_push = {
            "branch": "main",
            "targets": "Gitea",
            "at": "2026-12-30 10:00:00 CET",
        }
        self.repos_path.write_text(
            json.dumps({"repo": {"last_push": last_push}}), encoding="utf-8"
        )
        with patch.object(gita, "git", side_effect=fake):
            code, _, err = self.run_cli(["flag", "destination", "onlygitea"])
            self.assertEqual(code, 0, err)
            self.assertEqual(
                json.loads(self.repos_path.read_text(encoding="utf-8"))["repo"]["last_push"],
                last_push,
            )
            self.assertEqual(local_config["gita.lastPushAt"], last_push["at"])
            self.assertFalse(
                any(
                    c[:3] == ["config", "--local", "gita.lastPushAt"]
                    and len(c) == 4
                    and c[3] != last_push["at"]
                    for c in calls
                )
            )


def calls_flat(calls: list[list[str]]) -> list[str]:
    return [" ".join(call) for call in calls]


if __name__ == "__main__":
    unittest.main()

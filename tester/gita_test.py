#!/usr/bin/env python3
"""Standalone live end-to-end test for gita (REAL remotes).

On failure, attempts to delete the created test repo everywhere (Gitea, GitHub, local run dir).
"""

from __future__ import annotations

import json
import secrets
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


class StepError(RuntimeError):
    pass


def run(cmd: list[str], *, cwd: Path, input_text: str | None = None) -> None:
    print(f"\n$ (cwd={cwd})")
    print("$ " + " ".join(cmd))
    p = subprocess.run(cmd, cwd=cwd, input=input_text, text=True)
    if p.returncode != 0:
        raise StepError(f"exit code {p.returncode}: {' '.join(cmd)}")


def load_config() -> dict:
    path = Path.home() / ".config" / "gita" / "config.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[cleanup] Could not load gita config ({path}): {e}")
        return {}


def http_delete(url: str, headers: dict[str, str]) -> tuple[bool, str]:
    req = urllib.request.Request(url, headers=headers, method="DELETE")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return True, f"HTTP {resp.status}"
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        if e.code == 404:
            return True, f"not found (already gone) HTTP {e.code}"
        return False, f"HTTP {e.code} {body}".strip()
    except Exception as e:
        return False, str(e)


def cleanup_everywhere(repo_name: str, workdir: Path, repo_dir: Path) -> None:
    print("\n=== CLEANUP (failure) - deleting test repo everywhere ===")
    # Safety guard: only delete repos that look like our test repos
    if not repo_name.startswith("gita-live-test-"):
        print(f"[cleanup] Refusing to delete unexpected repo name: {repo_name}")
    else:
        config = load_config()
        owner = str(config.get("owner", "")).strip()
        gitea_url = str(config.get("url", "")).rstrip("/").strip()
        gitea_token = str(config.get("token", "")).strip()
        github_user = str(config.get("github_user", "")).strip()
        github_token = str(config.get("github_token", "")).strip()

        # Gitea repo delete
        if gitea_url and owner and gitea_token:
            api = gitea_url + "/api/v1/repos/" + urllib.parse.quote(f"{owner}/{repo_name}", safe="/")
            ok, msg = http_delete(api, {
                "Authorization": f"token {gitea_token}",
                "Accept": "application/json",
                "User-Agent": "gita-live-test",
            })
            print(f"[cleanup] Gitea delete {owner}/{repo_name}: {'OK' if ok else 'FAILED'} ({msg})")
        else:
            print("[cleanup] Gitea delete skipped (missing config url/owner/token).")

        # GitHub repo delete
        if github_user and github_token:
            api = "https://api.github.com/repos/" + urllib.parse.quote(f"{github_user}/{repo_name}", safe="/")
            ok, msg = http_delete(api, {
                "Authorization": f"Bearer {github_token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "gita-live-test",
                "X-GitHub-Api-Version": "2022-11-28",
            })
            print(f"[cleanup] GitHub delete {github_user}/{repo_name}: {'OK' if ok else 'FAILED'} ({msg})")
            if not ok and "403" in msg:
                print("[cleanup] Note: GitHub repo deletion needs token permission to delete repos (classic PAT: delete_repo; fine-grained: Administration delete permission).")
        else:
            print("[cleanup] GitHub delete skipped (missing github_user/github_token).")

    # Local cleanup
    for path in (repo_dir, workdir):
        try:
            if path.exists():
                shutil.rmtree(path)
                print(f"[cleanup] Removed local path: {path}")
        except Exception as e:
            print(f"[cleanup] Failed to remove local path {path}: {e}")


def main() -> int:
    gita = shutil.which("gita") or "gita"
    suffix = secrets.token_hex(4)
    repo_name = f"gita-live-test-{suffix}"   # no spaces
    branch_name = f"test-branch-{suffix}"

    # No /tmp: keep runs inside the tester project folder
    base = Path(__file__).resolve().parent / "runs"
    base.mkdir(parents=True, exist_ok=True)
    workdir = base / f"run-{suffix}"
    repo_dir = workdir / repo_name
    repo_dir.mkdir(parents=True)

    print("=== GITA LIVE TEST ===")
    print(f"gita:      {gita}")
    print(f"workdir:   {workdir}")
    print(f"repo dir:  {repo_dir}")
    print(f"repo name: {repo_name}")
    print(f"branch:    {branch_name}")
    print("NOTE: uses REAL config (~/.config/gita/config.json) and creates REAL repos on Gitea+GitHub.")

    try:
        # 1) random file
        txt = repo_dir / f"random-{suffix}.txt"
        content_v1 = f"hello from gita live test\nid={suffix}\nversion=1\n"
        txt.write_text(content_v1, encoding="utf-8")
        print(f"\nCreated file: {txt}")
        print("--- file content v1 ---")
        print(content_v1, end="")

        # 2) init on both GitHub + Gitea
        run([gita, "init", repo_name, "--to", "both"], cwd=repo_dir)

        # 3) push main.
        # Fresh repo has no commits/branch refs yet: gita does NOT show branch selection menu,
        # it only asks for commit message (target is fixed by --to).
        run([gita, "push", "--to", "both"], cwd=repo_dir, input_text="initial live test commit\n")

        # 4) create branch (does NOT auto-switch) then switch to it
        run([gita, "branch", "add", branch_name], cwd=repo_dir)
        run([gita, "branch", "switch", branch_name], cwd=repo_dir)

        # 5) modify file and push only that branch (we are on that branch now)
        content_v2 = content_v1 + f"version=2 branch={branch_name}\n"
        txt.write_text(content_v2, encoding="utf-8")
        print(f"\nModified file: {txt}")
        print("--- file content v2 ---")
        print(content_v2, end="")

        # Branches now exist, so push prompts: branch selection -> branch_name, then commit message.
        run(
            [gita, "push", "--to", "both"],
            cwd=repo_dir,
            input_text=f"{branch_name}\nbranch update commit\n",
        )

        # 6) switch back to main and remove the test branch everywhere (remove asks Yes/No)
        run([gita, "branch", "switch", "main"], cwd=repo_dir)
        run([gita, "branch", "remove", branch_name], cwd=repo_dir, input_text="Yes\n")

        # final state
        run(["git", "status"], cwd=repo_dir)
        run(["git", "branch", "--list"], cwd=repo_dir)
        run(["git", "log", "--oneline", "--decorate", "-n", "5"], cwd=repo_dir)

        print("\n=== DONE (live test finished successfully) ===")
        print(f"Local test folder kept at: {repo_dir}")
        print(f"Remote repos were created/pushed for real (Gitea + GitHub): {repo_name}")
        print(f"Branch '{branch_name}' was removed locally and delete was pushed to remotes.")
        return 0

    except StepError as e:
        print(f"\n[FAILED] {e}")
        cleanup_everywhere(repo_name, workdir, repo_dir)
        return 1
    except KeyboardInterrupt:
        print("\n[Interrupted]")
        cleanup_everywhere(repo_name, workdir, repo_dir)
        return 130
    except Exception as e:
        print(f"\n[ERROR] {e}")
        cleanup_everywhere(repo_name, workdir, repo_dir)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

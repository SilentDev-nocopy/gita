# Configuration and files

## Config file

Default path: `~/.config/gita/config.json` (override with `GITA_CONFIG`).

Typical keys:

```json
{
  "url": "http://gitea.example.com:3000",
  "owner": "YourGiteaUser",
  "ssh_host": "gitea",
  "token": "...gitea token...",
  "github_user": "YourGitHubUser",
  "github_token": "...github token..."
}
```

- `url`, `owner`, `ssh_host`, `token` are required for normal Gitea operations.
- `github_user` is used to derive GitHub SSH URLs (`git@github.com:<user>/<repo>.git`).
- `github_token` is optional but required for GitHub API operations done by gita.
- File is written with owner-only permissions (`0600`).
- Re-running `gita setup` and pressing Enter keeps the existing values, including
  the Gitea token.

## Global Git SSH rewrite (`insteadOf`)

`gita setup` adds a global `git config` rule derived from `url` and `ssh_host`:

```ini
[url "gitea:"]
    insteadOf = http://gitea.example.com:3000/
    insteadOf = https://gitea.example.com:3000/
```

This makes plain `git push` / `git pull` / `git clone` use the SSH host alias
(and your SSH key) whenever a remote points at that Gitea web URL, so no
username/password prompt appears. It applies to every existing and future
repository, is idempotent across repeated `gita setup` runs, and does not affect
other Git hosts.

Check the current rules with:

```bash
git config --global --get-all url.gitea:.insteadOf
```

## Gitea token

Create in Gitea: **Settings → Applications → Generate Token**.

The token must be able to:
- read the current user (connection check during `gita setup`)
- list/create repositories as needed by `gita init` / `gita list`

If Gitea returns 401/403, the token is invalid, expired, or missing permissions.

## GitHub token permissions

Gita uses the GitHub API token **only** for API operations:
- `gita init` when target includes GitHub: check/create repository
- `gita delete` when target includes GitHub: delete repository

Gita does **not** use the GitHub API token for:
- `git push` / `git pull` / `git clone` over SSH (those use your SSH key)
- deriving the GitHub SSH push URL (uses `github_user`)

### Recommended: Classic Personal Access Token

Create at: GitHub → **Settings → Developer settings → Personal access tokens → Tokens (classic)**.

Scopes needed for full gita GitHub support:
- `public_repo` — access public repositories (gita creates public repos with `gita init`)
- `delete_repo` — delete repositories (required for `gita delete` on GitHub)

Notes:
- `delete_repo` is a separate scope; without it, GitHub delete will fail.
- If you want gita to work with private repos in the future, use `repo` instead of `public_repo`.
- Minimum by feature:
  - init/create public GitHub repo only: `public_repo`
  - delete GitHub repo only: `delete_repo` (+ token must have access to that repo)
  - both: `public_repo` + `delete_repo`

### Fine-grained Personal Access Token

Create at: GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained tokens**.

Use this only if you prefer fine-grained tokens; make sure it actually covers the target repo/account.

Required settings:
- **Resource owner**: your GitHub user
- **Repository access**: select the repository/repositories you want gita to manage (or all repositories).  
  For delete, the token must have access to that specific repo; otherwise GitHub may return 404.
- **Repository permissions**:
  - **Administration: Read and write** — required for deleting repositories
  - **Metadata: Read** — required by GitHub

For repository creation (`gita init` on GitHub), the fine-grained token must also be allowed to create repositories for the account. If creation fails with 403/404/422, prefer a classic PAT with the scopes above.

## Common GitHub delete 404

`gita delete` calls:
`DELETE https://api.github.com/repos/<github_user>/<repo>`

A 404 usually means one of:
- the configured `github_user` is wrong (does not match the repo owner)
- the repo name is wrong / repo does not exist
- the token does not have access to that repo (common with fine-grained tokens)

Check config:

```bash
python3 -c "import json,os,pathlib; p=pathlib.Path(os.environ.get('GITA_CONFIG','~/.config/gita/config.json')).expanduser(); c=json.load(open(p)); print('github_user=',c.get('github_user')); print('github_token_saved=', bool(c.get('github_token')))"
```

## Per-repo push settings (`gita flag`)

Flag settings live in a **tracked `.gita.json` on the repository's main branch**
(detected from `origin/HEAD`, `init.defaultBranch`, then `main`/`master`), so
GitHub and Gitea carry them and every clone gets them:

```json
{
  "destination": "gitea",
  "auto-gitignore": false
}
```

- `destination`: `gitea` or `github` (absence means `both` / no restriction)
- `auto-gitignore`: `false` disables automatic `.gitignore` updates/untracking
  on push (absence means enabled)
- Default values are omitted; when no non-default flags remain, `.gita.json` is
  removed in a commit.

Flags can only be changed on the main branch. `gita flag` updates local git
config, commits **only `.gita.json`** (`gita: ...`) and pushes that commit to the
currently allowed destination(s). On any other branch it errors with a
`gita branch switch <main>` hint; reading flags still works from every branch
via `git show <main>:.gita.json`.

`~/.config/gita/repos.json` (override with `GITA_REPOS_CONFIG`, owner-only
`0600` permissions) keeps the **machine-local last push** and acts as a fallback
for repos without `.gita.json`, keyed by the lowercase repository name derived
from `origin`:

```json
{
  "myrepo": {
    "destination": "gitea",
    "auto-gitignore": false,
    "last_push": {
      "branch": "main",
      "targets": "Gitea,GitHub",
      "at": "2026-12-30 12:00:00 CET"
    }
  }
}
```

- `last_push`: branch, targets and time of the last successful `gita push`,
  updated automatically on every push (never by a flag commit)

Local git config keys used at runtime:

- `gita.pushTarget` (from `destination`)
- `gita.noAuGitignore` (`true` when `auto-gitignore` is `false`)
- `gita.lastPushBranch`, `gita.lastPushTargets`, `gita.lastPushAt`

Missing local keys are restored on any gita command inside the repo (including
`gita init` and `gita clone`) from `<main>:.gita.json` first, then from
`repos.json`. Repos that only had local git config values are migrated into
`repos.json` automatically on their next gita command.

Local profiles stay saved while the repository exists anywhere: `gita git-delete`
keeps them, and `gita delete` removes them only once deletion succeeded on all
configured remotes. Use `gita flag saved` to list profiles and
`gita flag forget [NAME]` to remove one manually.

Examples:

```bash
gita flag destination onlygitea
gita flag destination onlygit
gita flag destination both
gita flag plugin auto-gitignore off
gita flag plugin auto-gitignore on
gita flag show
gita flag saved
gita flag forget myrepo
```

## Auto-ignore patterns

`ignore_patterns.txt` (next to `gita.py`) contains default junk/cache patterns
used by `gita push`.

- One pattern per line
- `#` comments and empty lines are ignored
- Patterns are appended to `.gitignore` only when missing (no overwrite)
- Already-tracked matching files are untracked with `git rm --cached` (files stay
  on disk)
- To skip this for a single push, use `gita push --no-au-gitignore`
- To disable it for the current repo, use `gita flag plugin auto-gitignore off`

This makes the ignore list easy to extend for more languages/tools.

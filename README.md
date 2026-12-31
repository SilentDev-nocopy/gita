# Gita

Gita is a small Python command-line helper for everyday Git + Gitea work (with
optional GitHub support). It wraps the local `git` CLI and the Gitea/GitHub REST
APIs so common tasks (setup, init, push target selection, repo listing/deleting)
are faster and safer.

- No GUI, no database, no background service.
- Works with self-hosted Gitea instances (no hardcoded server).
- Destructive actions require explicit confirmation.

## Install

```bash
./install.sh
gita --help
```

`install.sh` creates `~/.local/bin/gita` (symlink) and installs Bash
completion. It will not overwrite an existing `gita` by accident; use
`--force` to replace it. Change the target directory with `GITA_BIN_DIR`.

Alternatives:
- `python3 gita.py --help`
- `pip install -e .` (installs a `gita` command)

## Quick start

1. Configure Gita once:

```bash
gita setup
```

2. Create a new project (run in a directory that is **not** already a Git repo):

```bash
mkdir myproject && cd myproject
gita init
```

3. Work normally, then push:

```bash
gita push
```

## Setup

`gita setup` asks for:
- **Gitea web/API URL** (e.g. `http://gitea.example.com:3000`)
- **Gitea owner** (your Gitea username)
- **SSH host alias** (the name after `Host ` in `~/.ssh/config`, e.g. `gitea`)
- **Gitea API token** (Gitea: *Settings → Applications → Generate Token*)
- Optional **GitHub username** and optional **GitHub API token**

Notes:
- Tokens are entered with hidden input and stored locally in
  `~/.config/gita/config.json` with `0600` permissions.
- `gita setup --github` updates only the GitHub username/token and keeps Gitea
  settings unchanged.
- Press Enter to keep an existing value (Gitea URL, owner, SSH host alias and
  Gitea token, as well as GitHub username/token); type `clear` (GitHub token
  prompt) to remove a saved GitHub token.
- `gita setup` also configures a global Git `insteadOf` rule that rewrites the
  configured Gitea HTTP(S) URLs to `<SSH host alias>:`, so every repository
  pointing at that Gitea uses your SSH key instead of asking for a username and
  password. Re-running `gita setup` updates this rule without duplicating it.
- Config path can be overridden with `GITA_CONFIG=/path/to/config.json`.

### Token permissions

**Gitea token** (Gitea → *Settings → Applications → Generate Token*): needs
permission to read the user and to list/create/delete repositories used by gita.

**GitHub token** (GitHub → *Settings → Developer settings → Personal access tokens*):
- Gita uses the GitHub token only for GitHub API actions (`init` repo
  create/check, `delete` repo delete). Git push/pull/clone over SSH uses your
  SSH key, not this token.
- Recommended (Classic PAT):
  - `public_repo` — needed for `gita init` when creating public GitHub repos
  - `delete_repo` — needed for `gita delete` on GitHub
  - Use `repo` instead of `public_repo` only if you also need private repo access
- Fine-grained PAT (alternative): give the token access to the target repo(s)
  and set repository permissions **Administration: Read and write** (and
  **Metadata: Read**). If the token cannot see the repo, GitHub may return 404.

See [docs/CONFIG.md](docs/CONFIG.md) for details and troubleshooting.

## Commands

| Command | What it does |
| --- | --- |
| `gita setup [--github]` | Configure/check Gitea connection; optionally store GitHub username/token |
| `gita init [NAME] [--to gitea\|github\|both] [--code]` | Create remote repo (API), run `git init -b main`, set `origin` |
| `gita push [--to gitea\|github\|both] [--no-au-gitignore]` | `git add -A`, ask for commit message (if needed), push to selected target(s) |
| `gita pull` | `git pull` from `origin` |
| `gita commit "MESSAGE"` | `git add -A` + commit (no push) |
| `gita stat` | Show changed files, last commit, last recorded push and destination |
| `gita clone <name-or-url>` | Clone by Gitea repo name (SSH via config) or by full git URL |
| `gita full-check [PATH]` | Check all Git repos in a projects directory and optionally push changed ones (default: `~/Projects` if present, else current dir) |
| `gita list` | List configured Gitea owner's repositories (public/private) |
| `gita delete [name]` | Delete remote repo on Gitea/GitHub (interactive, confirmed) |
| `gita git-delete` | Delete local `.git` folder (turn project into a normal folder) |
| `gita branch [add\|remove\|switch\|list] [NAME]` | Manage local branches (remove also tries remotes) |
| `gita flag show` | Show per-repo push destination, plugin settings and saved last push |
| `gita flag destination onlygitea\|onlygit\|both` | Set push destination (default: `both`) |
| `gita flag plugin auto-gitignore [on\|off]` | Enable/disable auto `.gitignore` plugin (default: `on`) |
| `gita flag saved` | List saved per-repo settings across all repos |
| `gita flag forget [NAME]` | Remove saved settings for a repo (when it no longer exists anywhere) |
| `gita help` | Show help (`gita --help` also works) |

For command details and examples, see [docs/COMMANDS.md](docs/COMMANDS.md).

## Important behavior

- **`init` safety:** refuses to run inside an existing Git repository/work tree.
  It creates the remote repo via API first (push-to-create is not assumed), then
  initializes local Git on `main` and sets `origin`. Existing remotes/repos are
  not overwritten destructively.
- **`push` targets:** interactive choices are Gitea / GitHub / Both. GitHub push
  URL comes from an existing `origin` GitHub push URL (if present) or from the
  configured GitHub username (`git@github.com:<user>/<repo>.git`).
- **Flags (`gita flag`):** per-repo settings are stored in a tracked `.gita.json`
  on the main branch (committed and pushed automatically, so GitHub/Gitea and
  every clone carry them), plus local git config and `~/.config/gita/repos.json`
  (override with `GITA_REPOS_CONFIG`).
  - `destination`: `onlygitea` / `onlygit` / `both` (default `both`).
  - `plugin auto-gitignore`: `on` / `off` (default `on`).
  - Flags may only be changed on the main branch; on any other branch gita reads
    `<main>:.gita.json` so feature branches cannot override them.
  - `repos.json` records the last `gita push` (branch, targets, time), so after
    local deletion and re-clone `gita stat` and `gita flag show` show the last
    push and the active destination without re-setting anything.
  - Local profiles are restored on any gita command inside the repo; they are
    kept through `gita git-delete` and only removed by `gita delete` once the
    repo is deleted from all configured remotes, or by `gita flag forget [NAME]`.
- **Auto `.gitignore`:** on every `push`, gita appends missing common junk/cache
  patterns (from `ignore_patterns.txt`) and untracks already-tracked matching
  files before staging. Use `--no-au-gitignore` for a single push, or
  `gita flag plugin auto-gitignore off` to disable it for the repo.
  See [docs/CONFIG.md](docs/CONFIG.md).
- **Delete vs git-delete:**
  - `delete` removes a **remote** repository (Gitea/GitHub API). It does not
    delete local files.
  - `git-delete` removes only the local **`.git`** directory after confirmation.

## Tab completion

Shell completions are in `completions/` (commands/flags; local branch names are
completed dynamically for `gita branch switch/remove`; no dynamic repo-name
lookup), plus directory completion for `gita full-check [PATH]`:

- Bash: installed by `./install.sh` to
  `~/.local/share/bash-completion/completions/gita`
- Zsh: `source /path/to/gita/completions/gita.zsh`
- Fish: `source /path/to/gita/completions/gita.fish`

For `gita full-check`, pressing Tab starts directory completion from your home
folder (`~/`), so you can autocomplete the path to any directory:

```bash
gita full-check <Tab>          # offers ~/... directories
gita full-check ~/Pro<Tab>     # completes to ~/Projects/
```

## Colors

Color is enabled only for TTY output. Use `GITA_COLOR=always|never|auto`
(default `auto`). `NO_COLOR` disables color unless `GITA_COLOR` is set.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Tests use mocks and do not touch the network or run real git commands.

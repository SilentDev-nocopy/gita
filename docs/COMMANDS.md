# Command reference

This page describes the actual behavior of `gita` commands.

## Global notes

- Run `gita --help` or `gita help [command]` for built-in help.
- `GITA_CONFIG` overrides the config file path (default: `~/.config/gita/config.json`).
- Many commands require a configured Gitea setup (`gita setup`).
- Destructive commands ask for confirmation.

## `gita setup [--github]`

Configures Gita.

```bash
gita setup
gita setup --github
```

- Without `--github`: prompts for Gitea URL, owner, SSH host alias, Gitea token;
  verifies the Gitea connection; then optionally asks for GitHub username/token.
- With `--github`: only updates GitHub username/token (keeps Gitea config).
- Token input is hidden. Empty input keeps an existing value (including the
  Gitea token); type a new value to replace it, or `clear` at the GitHub token
  prompt to remove the saved GitHub token.
- Sets a global Git `insteadOf` rule via `git config --global` so the configured
  Gitea HTTP(S) URLs resolve to `<SSH host alias>:` (SSH key auth, no password).
  Idempotent; a failure only produces a warning.

## `gita init [NAME] [--to gitea|github|both] [--code]`

Creates a new project repo and initializes local Git.

```bash
gita init
gita init myrepo
gita init myrepo --to both --code
```

- Must be run in a directory that is **not** inside an existing Git repository.
- Default repo name is the current directory name.
- Creates the remote repo via API (Gitea and/or GitHub), then runs
  `git init -b main` and sets `origin`.
- `--to` skips the interactive target prompt.
- `--code` opens the directory in VS Code after setup (if `code` is available).

## `gita push [--to gitea|github|both] [--no-au-gitignore]`

Commits local work (when on the selected branch) and pushes.

```bash
gita push
gita push --to gitea
gita push --to gitea --no-au-gitignore
```

- Requires a Git repo with an `origin` remote.
- If a push lock is set (`gita flag`), only the allowed target is offered and
  conflicting `--to` values are rejected.
- Ensures `.gitignore` contains common junk/cache patterns (from
  `ignore_patterns.txt`) and untracks matching already-tracked files.
- `--no-au-gitignore` skips that automatic `.gitignore` update and untracking
  for this push only. For a per-repo setting, use `gita flag plugin auto-gitignore off`.
- Stages changes (`git add -A`) and asks for a commit message when there are
  staged changes.
- Pushes the selected local branch to the selected target(s).
- GitHub target needs a configured GitHub account/token context as applicable;
  if GitHub is selected but not configured, gita shows a clear error/hint.

## `gita commit "MESSAGE"`

Stages and commits without pushing.

```bash
gita commit "Fix login bug"
```

## `gita pull`

Pulls from `origin`.

```bash
gita pull
```

## `gita stat`

Shows changed files and the last commit.

```bash
gita stat
```

- Lists changed file names (from `git status --porcelain`).
- Shows last commit summary/date when available.
- Shows last gita push info when recorded (restored from the saved repo profile
  after local deletion / re-clone).
- Shows the active `destination` flag (`Gitea only`, `GitHub only`, or
  `no restriction (both allowed)`).

## `gita clone <name-or-url>`

Clones a repository.

```bash
gita clone myrepo
gita clone https://github.com/user/repo.git
gita clone git@github.com:user/repo.git
```

- Name form uses configured Gitea SSH host/owner (`ssh_host:owner/name.git`).
- Full git URL form is passed to `git clone` as-is.

## `gita full-check [PATH]`

Checks all Git repositories in a projects directory and groups the results.

```bash
gita full-check
gita full-check ~/Projects
```

- Default path: `~/Projects` (if it exists), otherwise the current directory.
- Scans immediate subdirectories that are Git repositories.
- Shows clean repos with `[OK]` and changed repos with `[!!]` (including changed file names).
- For changed repos, offers an interactive push: select a number, a repo name, `a` for all, or Enter to skip.
- Selected pushes run through the normal `gita push` flow (commit prompt / target selection as usual).

## `gita list`

Lists repositories owned by the configured Gitea owner.

```bash
gita list
```

## `gita delete [name]`

Deletes a **remote** repository (does not delete local files).

```bash
gita delete
gita delete myrepo
```

Flow:
1. Choose target: Gitea / GitHub / Both (no default on Enter).
2. Enter/confirm repository name.
3. Confirm by typing `yes` (`no` or anything else cancels).

Notes:
- Gitea delete uses the configured Gitea owner/token.
- GitHub delete uses the configured GitHub username/token and calls the GitHub
  API. The configured GitHub username must match the repo owner.
- GitHub token permissions for delete:
  - Classic PAT: `delete_repo` scope (and the token must belong to/be allowed for that owner)
  - Fine-grained PAT: repository access to that repo + **Administration: Read and write** (Metadata Read is required by GitHub)
- If the repo owner/name is wrong or a fine-grained token cannot see the repo,
  GitHub may return `404`.
- If deletion succeeds on **all** configured remotes, the saved per-repo profile
  (`repos.json`) is removed as well. If the repo still exists on another target
  or deletion partially fails, the saved settings are kept.

## `gita git-delete`

Deletes the local `.git` directory only.

```bash
gita git-delete
```

- Run inside a Git repository.
- Asks for explicit `yes/no` confirmation.
- On success, the project remains on disk but is no longer a Git repository.
- Does **not** delete remote repositories (use `gita delete` for that).
- Does **not** remove saved per-repo `flag` / last-push settings; they are
  restored when the repo is cloned/initialized again.

## `gita branch [add|remove|switch|list] [NAME]`

Manages local branches.

```bash
gita branch list
gita branch add feature-x
gita branch switch feature-x
gita branch remove feature-x
```

- `add`: creates local branch (does not switch).
- `switch`: switches to an existing local branch.
- `remove`: deletes local branch and also attempts to delete it from configured
  remotes; asks for confirmation. `main` cannot be removed.
- Interactive mode is available when action/name are omitted.

## `gita flag [show|destination|plugin] ...`

Shows/sets per-repo push settings.

```bash
gita flag show
gita flag destination onlygitea
gita flag destination onlygit
gita flag destination both
gita flag plugin auto-gitignore off
gita flag plugin auto-gitignore on
```

- Flags can only be changed on the main branch (`main`/`master`, detected from
  `origin/HEAD` or `init.defaultBranch`); on another branch the command fails
  with a `gita branch switch <main>` hint. Reading flags works on every branch.
- `destination` controls where `push` is allowed to go (stored as `gita.pushTarget`):
  - `onlygitea` / `onlygit` (`onlygithub`) restrict push to that target.
  - `both` removes the restriction (default).
- `plugin auto-gitignore` controls the automatic `.gitignore` handling on push:
  - default is **enabled** (`on`)
  - `off` disables automatic `.gitignore` updates/untracking for this repo
  - `on` re-enables it (stored as `gita.noAuGitignore` internally)
- Each change writes a tracked `.gita.json` on the main branch, commits only
  that file (`gita: ...`) and pushes the commit to the allowed destination(s),
  so GitHub/Gitea and every clone carry the flags. Resetting a flag to its
  default removes the key (and the file when empty) in a commit.
- Local git config and `~/.config/gita/repos.json` (see
  [docs/CONFIG.md](CONFIG.md)) are updated too; `repos.json` holds the
  machine-local last push and serves as a fallback for repos without
  `.gita.json`. Missing local keys are restored on any gita command inside the
  repo (including `gita init` and `gita clone`), so local deletion followed by
  re-clone keeps all flags and `gita stat` history.
- `gita flag show` also displays the saved last push and that a saved profile is
  active.
- `gita flag saved` lists all saved repo profiles (can be run outside a repo).
- `gita flag forget [NAME]` removes one saved profile (defaults to the current
  repo). `gita delete` removes it automatically once the repo is deleted from
  all configured remotes; `gita git-delete` keeps it.

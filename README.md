# Gita

A small command-line Python helper that makes everyday Git and Gitea tasks
simpler. It uses the installed `git` CLI and the Gitea REST API behind the
scenes; there is no GUI, database or background service.

## Installation and usage

The quickest option is to run `install.sh`. It creates a
`~/.local/bin/gita` symlink so you only need to type `gita`:

```bash
./install.sh
gita --help
```

Alternatives: `python3 gita.py --help`, or `pip install -e .` (which also
provides a `gita` command). The installer will not overwrite an existing
`gita` link by accident; use `./install.sh --force` if you really want to.
The target directory can be changed with the `GITA_BIN_DIR` environment
variable. The installer also installs static Bash tab completion for `gita`
(commands and flags). For Zsh, source `completions/gita.zsh`; for Fish, source
`completions/gita.fish` (or copy it to your Fish completions directory).

Before the first use:

```bash
gita setup
```

Setup asks for your own Gitea web/API URL, owner name, SSH host alias and API
token — there are no hardcoded server addresses, so any self-hosted Gitea
instance works. Each prompt shows separate `Where:`, `Example:` and `Check:`
lines. For the SSH host alias, enter only the name after `Host ` in
`~/.ssh/config` (e.g. `gitea`), not the whole file; the hint lists aliases
with `grep '^Host ' ~/.ssh/config`. Create the API token in your Gitea under
**Settings → Applications → Generate Token**. The token is entered with
`getpass` (no terminal echo) and is stored only in
`~/.config/gita/config.json` with `0600` permissions. Run `gita setup` once
before using `gita init`.

Setup then asks for an optional GitHub username — the name in your
`github.com/<username>` profile. Press Enter to skip it; you can add or change
it later with `gita setup --github`, which only updates the GitHub setting and
does not ask for the Gitea details again. The GitHub push URL is derived from
this username as `git@github.com:<username>/<repo>.git`. If no GitHub account is
configured, `gita push` tells you to run `gita setup --github` when GitHub is
selected.

## Commands

| Command | Description |
| --- | --- |
| `gita setup` | Configure and verify the Gitea connection (URL, owner, SSH alias, token) and optionally a GitHub username; `gita setup --github` adds or updates only that username |
| `gita init [NAME]` | Create the repository on Gitea via the API, initialize Git locally on `main`, and set `origin` to `gitea:OWNER/NAME.git`; refuses to run inside an existing Git repository; `--code` opens the project in VS Code |
| `gita push [--to gitea\|github\|both]` | `git add -A`, ask for a commit message, commit, then ask where to push: `1` Gitea only, `2` GitHub only (archive), `3` both (default) |
| `gita commit "MESSAGE"` | `git add -A` and commit without pushing |
| `gita pull` | Pull changes from `origin` |
| `gita stat` | List changed files (one per line) and show the last commit message with its date; `gita status` still works as a hidden alias |
| `gita clone NAME\|URL` | Clone by repository name (SSH, from config) or by a full HTTPS/SSH git URL |
| `gita list` | List repositories owned by the configured owner with public/private visibility |
| `gita delete [name]` | Delete a remote repository from Gitea/GitHub (asks target, name, then yes/no confirmation) |
| `gita git-delete` | Delete the local `.git` folder (makes the project a normal non-git folder) |
| `gita branch [add\|remove\|switch\|list] [NAME]` | Manage local branches: add, remove, switch, or list selectable local branches |
| `gita flag [show\|set\|clear] [onlygitea\|onlygithub\|both]` | Show or set a per-repo push restriction (safety lock) |
| `gita help` | Show the same help text as `gita --help` |

Repositories are set up with Gitea as the `origin` SSH URL. If `origin` points
somewhere else (for example a repository cloned from GitHub), the Gitea
destination is derived from the configured SSH host and owner. `gita push` asks
where to push on every run: Gitea only, GitHub only (archive) or both. Use
`--to gitea`, `--to github` or `--to both` to skip the question (useful in
scripts). The GitHub archive URL is derived from the optional GitHub username
configured in `setup` as `git@github.com:<username>/<repo>.git`; no Git
`pushurl` is written automatically. If `origin` already has a GitHub push URL,
that URL takes precedence over the configured username. If no GitHub account
is configured, choosing GitHub fails with a hint to run `gita setup --github`,
and "both"
falls back to Gitea with the same warning. A failed push to one destination is
reported but does not prevent the other destination.

To prevent accidental pushes to the wrong remote, you can lock a repository to
one target with `gita flag set onlygitea` or `gita flag set onlygithub`. When a
restriction is set, only that option is offered and Enter selects it; trying to
push to the other target is rejected. There is no restriction by default (both
are allowed). Use `gita flag show` to see the current setting and
`gita flag clear` (or `gita flag set both`) to remove it.

Push-to-create is disabled on the server, so `init` creates the repository
with the Gitea API first and only then configures the SSH remote. An existing
remote repository is never deleted or overwritten; if `origin` already
exists, only its URL may be updated. `init` refuses to run in a directory that
is already a Git repository (or inside one) — use an empty directory, or
`gita push` in an existing project.

The config path can be overridden with the `GITA_CONFIG` environment variable
(useful for tests).

## Tab completion

Static shell completions are included in `completions/`. They complete command
names and flags (for example `setup --github` or `push --to gitea|github|both`);
they do not fetch repository names.

- Bash: installed automatically by `./install.sh` to
  `~/.local/share/bash-completion/completions/gita` (open a new terminal, or
  run `source completions/gita.bash`).
- Zsh: `source /path/to/gita/completions/gita.zsh`
- Fish: `source /path/to/gita/completions/gita.fish`

## Colors

Output is colored only when it goes to a terminal. Set `GITA_COLOR=always` to
force colors (also when piping output) or `GITA_COLOR=never` to disable them.
`NO_COLOR` also disables colors unless `GITA_COLOR` is set explicitly. Success
messages are green, warnings yellow, errors red and hints dim.

## Automatic .gitignore

On every `gita push`, gita silently makes sure the repository has a `.gitignore`
with common junk/cache patterns. The pattern list is stored in
`ignore_patterns.txt` next to `gita.py` (one pattern per line, `#` comments
allowed), so it can be extended later for other languages. Missing patterns are
appended without overwriting existing `.gitignore` content. If matching files
were already tracked, gita untracks them (`git rm --cached`) before staging, so
they can be removed from the remote on the next push while staying on disk.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests do not touch the network or run real git commands: they replace the
Gitea API and the Git CLI with mocks.

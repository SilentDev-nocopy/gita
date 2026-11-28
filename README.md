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
variable.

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

## Commands

| Command | Description |
| --- | --- |
| `gita setup` | Configure and verify the Gitea connection (URL, owner, SSH alias, token) |
| `gita init [NAME]` | Create the repository on Gitea via the API, initialize Git locally on `main`, and set `origin` to `gitea:OWNER/NAME.git`; `--code` opens the project in VS Code |
| `gita push [--to gitea\|github\|both]` | `git add -A`, ask for a commit message, commit, then ask where to push: `1` Gitea only, `2` GitHub only (archive), `3` both (default) |
| `gita commit "MESSAGE"` | `git add -A` and commit without pushing |
| `gita pull` | Pull changes from `origin` |
| `gita stat` | List changed files (one per line) and show the last commit message with its date; `gita status` still works as a hidden alias |
| `gita clone NAME` | Clone over SSH into a directory named after the repository |
| `gita list` | List repositories owned by the configured owner with public/private visibility |
| `gita help` | Show the same help text as `gita --help` |

Repositories are set up with Gitea as the `origin` fetch URL and two push
URLs: Gitea (primary) and GitHub (archive). `gita push` asks which of them to
update on every run, so a single push can go to either one or both. Use
`--to gitea`, `--to github` or `--to both` to skip the question (useful in
scripts). If no GitHub push URL is configured, choosing GitHub fails with a
clear message, and "both" falls back to Gitea with a warning. A failed push to
one destination is reported but does not prevent the other destination.

Push-to-create is disabled on the server, so `init` creates the repository
with the Gitea API first and only then configures the SSH remote. An existing
remote repository is never deleted or overwritten; if `origin` already
exists, only its URL may be updated.

The config path can be overridden with the `GITA_CONFIG` environment variable
(useful for tests).

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests do not touch the network or run real git commands: they replace the
Gitea API and the Git CLI with mocks.

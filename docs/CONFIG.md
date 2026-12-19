# Configuration and files

## Config file

Default path: `~/.config/gita/config.json` (override with `GITA_CONFIG`).

Typical keys:

```json
{
  "url": "http://gitea.example.com:3000",
  "owner": "YourGiteaUser",
  "ssh_host": "gitea",
  "token": "...",
  "github_user": "YourGitHubUser",
  "github_token": "..."
}
```

- `url`, `owner`, `ssh_host`, `token` are required for normal Gitea operations.
- `github_user` / `github_token` are optional but needed for GitHub-specific
  features (e.g. creating/deleting GitHub repos via API).
- File is written with owner-only permissions (`0600`).

## GitHub notes

- SSH push URL format used by gita: `git@github.com:<github_user>/<repo>.git`.
- Git push over SSH uses your SSH key setup; it does not use the GitHub API
  token.
- GitHub API operations (repo create/delete checks) use `github_token`.
- For delete with a fine-grained token, ensure the token can access the repo and
  has Administration read/write permission. A token that cannot see the repo may
  produce a 404.

## Per-repo push lock

`gita flag` stores a local git config value:

- key: `gita.pushTarget`
- values: `gitea` or `github` (absence means no restriction)

Examples:

```bash
gita flag set onlygitea
gita flag show
gita flag clear
```

## Auto-ignore patterns

`ignore_patterns.txt` (next to `gita.py`) contains default junk/cache patterns
used by `gita push`.

- One pattern per line
- `#` comments and empty lines are ignored
- Patterns are appended to `.gitignore` only when missing (no overwrite)
- Already-tracked matching files are untracked with `git rm --cached` (files stay
  on disk)

This makes the ignore list easy to extend for more languages/tools.

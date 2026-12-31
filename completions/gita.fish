# Fish completion for gita.

function __fish_gita_needs_command
    set -l cmd (commandline -opc)
    test (count $cmd) -eq 1
end

function __fish_gita_using_command
    set -l cmd (commandline -opc)
    test (count $cmd) -ge 2; and test "$cmd[2]" = "$argv[1]"
end

function __fish_gita_full_check_dirs
    set -l token (commandline -ct)
    if test -z "$token"
        set token "$HOME/"
    end
    __fish_complete_directories "$token"
end

complete -c gita -f
complete -c gita -n '__fish_gita_needs_command' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_needs_command' -a setup -d 'Configure Gita (Gitea URL, owner, SSH alias, token, optional GitHub user)'
complete -c gita -n '__fish_gita_needs_command' -a init -d 'Create a new project locally and on Gitea'
complete -c gita -n '__fish_gita_needs_command' -a push -d 'Commit changes and choose where to push'
complete -c gita -n '__fish_gita_needs_command' -a pull -d 'Pull changes from origin'
complete -c gita -n '__fish_gita_needs_command' -a commit -d 'Commit without pushing'
complete -c gita -n '__fish_gita_needs_command' -a stat -d 'List changed files and show the last commit'
complete -c gita -n '__fish_gita_needs_command' -a clone -d 'Clone a repository over SSH'
complete -c gita -n '__fish_gita_needs_command' -a full-check -d 'Check all project repos and optionally push changed ones'
complete -c gita -n '__fish_gita_needs_command' -a list -d 'List repositories on Gitea'
complete -c gita -n '__fish_gita_needs_command' -a delete -d 'Delete a repository from Gitea/GitHub (remote only)'
complete -c gita -n '__fish_gita_needs_command' -a git-delete -d 'Delete local .git folder (makes project non-git)'
complete -c gita -n '__fish_gita_needs_command' -a branch -d 'Manage local branches (add/remove/switch/list)'
complete -c gita -n '__fish_gita_needs_command' -a flag -d 'Show or set a per-repo push target restriction'
complete -c gita -n '__fish_gita_needs_command' -a help -d 'Show this help message and exit'

complete -c gita -n '__fish_gita_using_command setup' -l github -d 'Add or update the optional GitHub username'
complete -c gita -n '__fish_gita_using_command setup' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command init' -l code -d 'Open the project in VS Code'
complete -c gita -n '__fish_gita_using_command init' -l to -r -a 'gitea github both' -d 'Create target'
complete -c gita -n '__fish_gita_using_command init' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command push' -l to -r -a 'gitea github both' -d 'Push target'
complete -c gita -n '__fish_gita_using_command push' -l no-au-gitignore -d 'Skip automatic .gitignore updates and untracking for this push'
complete -c gita -n '__fish_gita_using_command push' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command branch; and test (count (commandline -opc)) -eq 2' -a 'add remove switch list' -d 'Branch action'
complete -c gita -n '__fish_gita_using_command branch; and __fish_seen_subcommand_from switch remove' -f -a '(git for-each-ref --format="%(refname:short)" refs/heads 2>/dev/null)' -d 'Local branch'
complete -c gita -n '__fish_gita_using_command branch' -l remove -d 'Remove the named branch'
complete -c gita -n '__fish_gita_using_command branch' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command flag' -a 'show destination plugin saved forget' -d 'Flag action'
complete -c gita -n '__fish_gita_using_command flag' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command commit' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command pull' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command stat' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command clone' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command full-check' -r -f -a '(__fish_gita_full_check_dirs)' -d 'Projects directory'
complete -c gita -n '__fish_gita_using_command full-check' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command list' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command delete' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command git-delete' -s h -l help -d 'Show help message and exit'
complete -c gita -n '__fish_gita_using_command help' -s h -l help -d 'Show help message and exit'

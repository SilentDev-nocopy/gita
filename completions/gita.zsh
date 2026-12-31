#compdef gita

_gita_full_check_dir() {
  # Start directory completion from the user's home folder when no path is typed.
  if [[ -z "$PREFIX" ]]; then
    PREFIX="~/"
  fi
  _files -/
}

_gita() {
  local -a commands
  commands=(
    'setup:Configure Gita (Gitea URL, owner, SSH alias, token, optional GitHub user)'
    'init:Create a new project locally and on Gitea'
    'push:Commit changes and choose where to push'
    'pull:Pull changes from origin'
    'commit:Commit without pushing'
    'stat:List changed files and show the last commit'
    'clone:Clone a repository over SSH'
    'full-check:Check all project repos and optionally push changed ones'
    'list:List repositories on Gitea'
    'delete:Delete a repository from Gitea/GitHub (remote only)'
    'git-delete:Delete local .git folder (makes project non-git)'
    'branch:Manage local branches (add/remove/switch/list)'
    'flag:Show or set a per-repo push target restriction'
    'help:Show this help message and exit'
  )

  _arguments -C \
    '(-h --help)'{-h,--help}'[Show help message and exit]' \
    '1:command:->command' \
    '*::arg:->args'

  case $state in
    command)
      _describe -t commands 'gita command' commands
      ;;
    args)
      case $words[1] in
        setup)
          _arguments \
            '--github[Add or update the optional GitHub username]' \
            '(-h --help)'{-h,--help}'[Show help message and exit]'
          ;;
        init)
          _arguments \
            '--code[Open the project in VS Code]' \
            '--to[Create target]:target:(gitea github both)' \
            '(-h --help)'{-h,--help}'[Show help message and exit]' \
            '1:repository name:'
          ;;
        push)
          _arguments \
            '--to[Push target]:target:(gitea github both)' \
            '--no-au-gitignore[Skip automatic .gitignore updates and untracking for this push]' \
            '(-h --help)'{-h,--help}'[Show help message and exit]'
          ;;
        branch)
          _arguments \
            '1:action:(add remove switch list)' \
            '--remove[Remove the named branch]' \
            '(-h --help)'{-h,--help}'[Show help message and exit]' \
            '2:branch name:->branch_name'
          case $state in
            branch_name)
              case $words[2] in
                switch|remove)
                  local -a branches
                  branches=(${(f)"$(git for-each-ref --format='%(refname:short)' refs/heads 2>/dev/null)"})
                  _describe -t branches 'local branch' branches
                  ;;
              esac
              ;;
          esac
          ;;
        flag)
          _arguments \
            '1:action:(show destination plugin saved forget)' \
            '2:value:(onlygitea onlygit both auto-gitignore)' \
            '3:option:(on off)' \
            '(-h --help)'{-h,--help}'[Show help message and exit]'
          ;;
        full-check)
          _arguments \
            '(-h --help)'{-h,--help}'[Show help message and exit]' \
            '1:projects directory:_gita_full_check_dir'
          ;;
        commit|clone)
          _arguments '(-h --help)'{-h,--help}'[Show help message and exit]' '1:argument:'
          ;;
        *)
          _arguments '(-h --help)'{-h,--help}'[Show help message and exit]'
          ;;
      esac
      ;;
  esac
}

_gita "$@"

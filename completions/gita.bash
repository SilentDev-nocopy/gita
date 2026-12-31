# Bash completion for gita.
# Source this file or install it as:
#   ~/.local/share/bash-completion/completions/gita

_gita_completions() {
    local cur prev words cword
    if declare -F _init_completion >/dev/null 2>&1; then
        _init_completion || return
    else
        COMPREPLY=()
        cur="${COMP_WORDS[COMP_CWORD]}"
        prev="${COMP_WORDS[COMP_CWORD-1]}"
        words=("${COMP_WORDS[@]}")
        cword=$COMP_CWORD
    fi

    local commands="setup init push pull commit stat clone full-check list delete git-delete branch flag help"
    local global_opts="-h --help"

    if [[ $cword -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "${commands} ${global_opts}" -- "$cur") )
        return
    fi

    local cmd="${words[1]}"
    case "$cmd" in
        setup)
            COMPREPLY=( $(compgen -W "--github -h --help" -- "$cur") )
            ;;
        init)
            COMPREPLY=( $(compgen -W "--code --to -h --help" -- "$cur") )
            ;;
        push)
            if [[ "$prev" == "--to" ]]; then
                COMPREPLY=( $(compgen -W "gitea github both" -- "$cur") )
            else
                COMPREPLY=( $(compgen -W "--to --no-au-gitignore -h --help" -- "$cur") )
            fi
            ;;
        branch)
            local sub="${words[2]}"
            if [[ $cword -eq 2 ]]; then
                COMPREPLY=( $(compgen -W "add remove switch list --remove -h --help" -- "$cur") )
            elif [[ "$sub" == "switch" || "$sub" == "remove" ]]; then
                local branches
                branches=$(git for-each-ref --format='%(refname:short)' refs/heads 2>/dev/null)
                COMPREPLY=( $(compgen -W "${branches}" -- "$cur") )
            elif [[ "$prev" == "--remove" ]]; then
                local branches
                branches=$(git for-each-ref --format='%(refname:short)' refs/heads 2>/dev/null)
                COMPREPLY=( $(compgen -W "${branches}" -- "$cur") )
            else
                COMPREPLY=( $(compgen -W "--remove -h --help" -- "$cur") )
            fi
            ;;
        flag)
            if [[ "$prev" == "destination" ]]; then
                COMPREPLY=( $(compgen -W "onlygitea onlygit both" -- "$cur") )
            elif [[ "$prev" == "plugin" ]]; then
                COMPREPLY=( $(compgen -W "auto-gitignore" -- "$cur") )
            elif [[ "$prev" == "auto-gitignore" ]]; then
                COMPREPLY=( $(compgen -W "on off" -- "$cur") )
            else
                COMPREPLY=( $(compgen -W "show destination plugin saved forget -h --help" -- "$cur") )
            fi
            ;;
        full-check)
            # Directory completion for [PATH], starting from the home folder.
            if [[ "$cur" == -* ]]; then
                COMPREPLY=( $(compgen -W "-h --help" -- "$cur") )
                return
            fi
            local dir_prefix="$cur"
            if [[ -z "$cur" || "$cur" == "~" ]]; then
                dir_prefix="~/"
            fi
            COMPREPLY=()
            while IFS= read -r dir; do
                COMPREPLY+=("$dir")
            done < <(compgen -d -- "$dir_prefix")
            compopt -o nospace 2>/dev/null || true
            ;;
        delete|git-delete|commit|pull|stat|clone|list|help)
            COMPREPLY=( $(compgen -W "-h --help" -- "$cur") )
            ;;
        *)
            COMPREPLY=()
            ;;
    esac
}

complete -F _gita_completions gita

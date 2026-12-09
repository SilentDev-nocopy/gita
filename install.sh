#!/usr/bin/env bash
# Install the gita command as a ~/.local/bin/gita symlink so you no longer
# need to type "python3 gita.py" every time.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="$SCRIPT_DIR/gita.py"
COMPLETION_SOURCE="$SCRIPT_DIR/completions/gita.bash"
BIN_DIR="${GITA_BIN_DIR:-${XDG_BIN_HOME:-$HOME/.local/bin}}"
LINK="$BIN_DIR/gita"
COMPLETION_DIR="${GITA_COMPLETION_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/bash-completion/completions}"
COMPLETION_LINK="$COMPLETION_DIR/gita"

if [[ ! -f "$SOURCE" ]]; then
    echo "Error: cannot find gita.py at: $SOURCE" >&2
    exit 1
fi

chmod +x "$SOURCE"
mkdir -p "$BIN_DIR"

if [[ -e "$LINK" || -L "$LINK" ]]; then
    current="$(readlink -f "$LINK" 2>/dev/null || true)"
    if [[ "$current" == "$SOURCE" ]]; then
        echo "gita is already installed: $LINK -> $SOURCE"
    else
        if [[ "${1:-}" != "--force" ]]; then
            echo "Error: $LINK already exists ($current)." >&2
            echo "Use '$0 --force' to replace it." >&2
            exit 1
        fi
        rm -f "$LINK"
        ln -s "$SOURCE" "$LINK"
        echo "gita link replaced: $LINK -> $SOURCE"
    fi
else
    ln -s "$SOURCE" "$LINK"
    echo "Done: $LINK -> $SOURCE"
fi

if [[ -f "$COMPLETION_SOURCE" ]]; then
    mkdir -p "$COMPLETION_DIR"
    if [[ -e "$COMPLETION_LINK" || -L "$COMPLETION_LINK" ]]; then
        current_completion="$(readlink -f "$COMPLETION_LINK" 2>/dev/null || true)"
        if [[ "$current_completion" == "$COMPLETION_SOURCE" ]]; then
            echo "Bash completion is already installed: $COMPLETION_LINK"
        else
            if [[ "${1:-}" != "--force" ]]; then
                echo "Warning: $COMPLETION_LINK already exists; not replacing it. Use --force to replace." >&2
            else
                rm -f "$COMPLETION_LINK"
                ln -s "$COMPLETION_SOURCE" "$COMPLETION_LINK"
                echo "Bash completion replaced: $COMPLETION_LINK -> $COMPLETION_SOURCE"
            fi
        fi
    else
        ln -s "$COMPLETION_SOURCE" "$COMPLETION_LINK"
        echo "Bash completion installed: $COMPLETION_LINK -> $COMPLETION_SOURCE"
    fi
    echo "Open a new terminal, or run: source \"$COMPLETION_SOURCE\""
fi

echo "You can now run: gita --help"

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *)
        echo "Warning: $BIN_DIR is not on your PATH." >&2
        echo "Add this to your shell startup file:" >&2
        echo "  export PATH=\"$BIN_DIR:\$PATH\"" >&2
        ;;
esac

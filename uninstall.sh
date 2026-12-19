#!/usr/bin/env bash
# Remove DeepSeek Harness Desktop from the current user's prefix.
set -euo pipefail

PREFIX="${PREFIX:-$HOME/.local}"
PURGE=0

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)
            [ $# -ge 2 ] || { echo "ошибка: --prefix требует каталог" >&2; exit 2; }
            PREFIX="$2"
            shift 2
            ;;
        --prefix=*)
            PREFIX="${1#--prefix=}"
            shift
            ;;
        --purge)
            PURGE=1
            shift
            ;;
        -h|--help)
            cat <<'EOF'
Удаление DeepSeek Harness Desktop.

  ./uninstall.sh [--prefix DIR] [--purge]

  --purge   также удалить настройки и журналы
            (~/.config/dsh-desktop, ~/.local/state/dsh-desktop)
EOF
            exit 0
            ;;
        *)
            echo "ошибка: неизвестный параметр $1" >&2
            exit 2
            ;;
    esac
done

PREFIX="${PREFIX%/}"
if [ -z "$PREFIX" ] || [ "$PREFIX" = "/" ]; then
    echo "ошибка: недопустимый --prefix '$PREFIX'" >&2
    exit 2
fi

APP_DIR="$PREFIX/share/dsh-desktop"
BIN_DIR="$PREFIX/bin"
DESKTOP_DIR="$PREFIX/share/applications"
ICON_ROOT="$PREFIX/share/icons/hicolor"

echo "==> Удаление DeepSeek Harness Desktop"
# Remove only the managed dsh command (and restore a previous command if we
# replaced one) before deleting the application files it points to.
if [ -f "$APP_DIR/dsh_desktop.py" ] && command -v python3 >/dev/null 2>&1; then
    STATE_JSON="$(python3 "$APP_DIR/dsh_desktop.py" --manage-command inspect 2>/dev/null || true)"
    FP="$(printf '%s' "$STATE_JSON" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("fingerprint",""))' 2>/dev/null || true)"
    if [ -n "$FP" ]; then
        python3 "$APP_DIR/dsh_desktop.py" --manage-command remove --expected "$FP" >/dev/null 2>&1 || true
    fi
fi
rm -f "$BIN_DIR/dsh-desktop"
rm -f "$DESKTOP_DIR/ai.deepseek.dsh.Desktop.desktop"
rm -rf "$APP_DIR"
for size in 16 24 32 48 64 128 256 512; do
    rm -f "$ICON_ROOT/${size}x${size}/apps/dsh-desktop.png"
done
rm -f "$ICON_ROOT/scalable/apps/dsh-desktop.svg"

command -v update-desktop-database >/dev/null 2>&1 && \
    update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && \
    gtk-update-icon-cache -f -t "$ICON_ROOT" >/dev/null 2>&1 || true

if [ "$PURGE" -eq 1 ]; then
    rm -rf "$HOME/.config/dsh-desktop" "$HOME/.local/state/dsh-desktop"
    echo "==> Настройки и журналы удалены"
fi

echo "Готово."

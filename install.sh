#!/usr/bin/env bash
# Install DeepSeek Harness Desktop for the current user (default: ~/.local).
set -euo pipefail

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${PREFIX:-$HOME/.local}"
SKIP_CHECKS=0

usage() {
    cat <<'EOF'
Установка DeepSeek Harness Desktop для Linux.

Использование:
  ./install.sh [--prefix DIR] [--skip-checks]

  --prefix DIR    куда установить (по умолчанию ~/.local)
  --skip-checks   не проверять python3-gi / WebKitGTK

После установки приложение появляется в меню приложений,
а команда dsh-desktop — в ~/.local/bin.
EOF
}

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
        --skip-checks)
            SKIP_CHECKS=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "ошибка: неизвестный параметр $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

PREFIX="${PREFIX%/}"
if [ -z "$PREFIX" ] || [ "$PREFIX" = "/" ]; then
    echo "ошибка: недопустимый --prefix '$PREFIX'" >&2
    exit 2
fi

mkdir -p "$PREFIX"
PREFIX="$(cd -- "$PREFIX" && pwd)"

APP_DIR="$PREFIX/share/dsh-desktop"
BIN_DIR="$PREFIX/bin"
DESKTOP_DIR="$PREFIX/share/applications"
ICON_ROOT="$PREFIX/share/icons/hicolor"

echo "==> Проверка окружения"
if [ "$SKIP_CHECKS" -eq 0 ]; then
    if ! command -v python3 >/dev/null 2>&1; then
        echo "ошибка: не найден python3" >&2
        exit 1
    fi
    if ! python3 - <<'PY' 2>/dev/null
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gtk, WebKit2  # noqa: F401
PY
    then
        cat >&2 <<'EOF'
ошибка: не найдены PyGObject (python3-gi) и/или WebKitGTK 4.1.

Установите их штатным пакетным менеджером:
  Ubuntu / Debian / Mint:  sudo apt install python3-gi gir1.2-webkit2-4.1
  Fedora:                  sudo dnf install python3-gobject webkit2gtk4.1
  Arch / Manjaro:          sudo pacman -S python-gobject webkit2gtk-4.1

Затем повторите ./install.sh
EOF
        exit 1
    fi
fi

echo "==> Установка файлов в $PREFIX"
install -d "$APP_DIR/assets/icons" "$APP_DIR/bin" "$BIN_DIR" "$DESKTOP_DIR"
install -m 644 "$HERE/dsh_desktop.py" "$APP_DIR/dsh_desktop.py"
install -m 644 "$HERE/dsh_command_manager.py" "$APP_DIR/dsh_command_manager.py"
install -m 644 "$HERE/dsh_runtime.py" "$APP_DIR/dsh_runtime.py"
install -d "$APP_DIR/tools"
install -m 755 "$HERE/tools/check-official-linux.py" "$APP_DIR/tools/check-official-linux.py"
install -m 644 "$HERE/assets/icon.svg" "$APP_DIR/assets/icon.svg"
for png in "$HERE"/assets/icons/*.png; do
    install -m 644 "$png" "$APP_DIR/assets/icons/$(basename "$png")"
done

RUNTIME_SRC="${DSH_DESKTOP_RUNTIME_SOURCE:-$HERE/dist/runtime}"
if [ -f "$RUNTIME_SRC/runtime.json" ]; then
    echo "==> Установка встроенного runtime из $RUNTIME_SRC"
    rm -rf "$APP_DIR/.runtime-staging"
    cp -a "$RUNTIME_SRC" "$APP_DIR/.runtime-staging"
    rm -rf "$APP_DIR/runtime.previous"
    if [ -d "$APP_DIR/runtime" ]; then
        mv "$APP_DIR/runtime" "$APP_DIR/runtime.previous"
    fi
    mv "$APP_DIR/.runtime-staging" "$APP_DIR/runtime"
fi

PYTHON3="$(command -v python3 || true)"
cat > "$APP_DIR/bin/dsh" <<EOF
#!/bin/sh
# Managed by DSH Desktop: run the dsh selected by the desktop settings.
set -e
launcher=\$0
while [ -L "\$launcher" ]; do
  directory=\$(CDPATH= cd -- "\$(dirname -- "\$launcher")" && pwd -P)
  target=\$(readlink "\$launcher")
  case "\$target" in
    /*) launcher=\$target ;;
    *) launcher=\$directory/\$target ;;
  esac
done
app_dir=\$(CDPATH= cd -- "\$(dirname -- "\$launcher")/.." && pwd -P)
exec "${PYTHON3:-python3}" "\$app_dir/dsh_desktop.py" --exec-dsh "\$@"
EOF
chmod 755 "$APP_DIR/bin/dsh"

cat > "$BIN_DIR/dsh-desktop" <<EOF
#!/bin/sh
if [ -d "\$HOME/.local/lib/girepository-1.0" ]; then
    if [ -n "\$GI_TYPELIB_PATH" ]; then
        GI_TYPELIB_PATH="\$HOME/.local/lib/girepository-1.0:\$GI_TYPELIB_PATH"
    else
        GI_TYPELIB_PATH="\$HOME/.local/lib/girepository-1.0"
    fi
    export GI_TYPELIB_PATH
fi
exec python3 "$APP_DIR/dsh_desktop.py" "\$@"
EOF
chmod 755 "$BIN_DIR/dsh-desktop"

for size in 16 24 32 48 64 128 256 512; do
    src="$APP_DIR/assets/icons/dsh-desktop-$size.png"
    [ -f "$src" ] || continue
    install -d "$ICON_ROOT/${size}x${size}/apps"
    install -m 644 "$src" "$ICON_ROOT/${size}x${size}/apps/dsh-desktop.png"
done
install -d "$ICON_ROOT/scalable/apps"
install -m 644 "$HERE/assets/icon.svg" "$ICON_ROOT/scalable/apps/dsh-desktop.svg"

sed "s|@EXEC@|$BIN_DIR/dsh-desktop|g" \
    "$HERE/packaging/ai.deepseek.dsh.Desktop.desktop" \
    > "$DESKTOP_DIR/ai.deepseek.dsh.Desktop.desktop"
chmod 644 "$DESKTOP_DIR/ai.deepseek.dsh.Desktop.desktop"

echo "==> Обновление кэшей рабочего стола"
command -v update-desktop-database >/dev/null 2>&1 && \
    update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && \
    gtk-update-icon-cache -f -t "$ICON_ROOT" >/dev/null 2>&1 || true

echo
echo "Готово."
echo "  Приложение:  $APP_DIR"
echo "  Команда:     $BIN_DIR/dsh-desktop"
echo "  Ярлык:       $DESKTOP_DIR/ai.deepseek.dsh.Desktop.desktop"
echo
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "Внимание: $BIN_DIR отсутствует в PATH — перезайдите в сессию или добавьте его в ~/.profile." ;;
esac
if ! command -v dsh >/dev/null 2>&1; then
    echo "Внимание: dsh не найден в PATH."
    echo "  Установите CLI:  npm install -g @deepseek-ai/dsh"
    echo "  или укажите путь: dsh-desktop --dsh /путь/к/dsh"
fi
echo "Запуск: меню приложений → DeepSeek Harness, либо команда dsh-desktop"

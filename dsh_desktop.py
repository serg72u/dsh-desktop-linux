#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DeepSeek Harness Desktop for Linux.

A small native shell around the DeepSeek Harness Web UI: it starts the
installed ``dsh web`` server on a loopback port, waits for the authenticated
launch URL the server prints, and renders that page in a GTK/WebKit window.

Why a shell instead of a browser tab: one click from the application menu,
its own window and taskbar entry, a single-instance behaviour, and the server
lifecycle tied to the window (closing the window stops the server).

Only PyGObject and WebKitGTK 4.1 are required; both ship with Ubuntu, Fedora,
Debian and most other distributions:

    sudo apt install python3-gi gir1.2-webkit2-4.1

The application is intentionally dependency-free beyond that.
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Deque, Iterable, Optional
from urllib.parse import urlsplit

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")

from gi.repository import Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, WebKit2

APP_ID = "ai.deepseek.dsh.Desktop"
APP_NAME = "DeepSeek Harness"
APP_VERSION = "1.0.0"
APP_SUMMARY = "Настольное приложение DeepSeek Harness для Linux"
APP_URL = "https://github.com/deepseek-ai/deepseek-harness"

PKG_DIR = Path(__file__).resolve().parent
ASSET_DIR = PKG_DIR / "assets"
ICON_DIR = ASSET_DIR / "icons"


def _xdg_dir(env_name: str, fallback: Path) -> Path:
    value = os.environ.get(env_name)
    return Path(value) if value else fallback


CONFIG_DIR = _xdg_dir("XDG_CONFIG_HOME", Path.home() / ".config") / "dsh-desktop"
STATE_DIR = _xdg_dir("XDG_STATE_HOME", Path.home() / ".local" / "state") / "dsh-desktop"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
STATE_FILE = STATE_DIR / "state.json"
LOG_FILE = STATE_DIR / "app.log"
LOG_MAX_BYTES = 1_000_000

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
URL_RE = re.compile(r"dsh web:\s+(https?://\S+)")
DSH_VERSION_RE = re.compile(r"\b\d+\.\d+\.\d+(?:-[0-9A-Za-z.\-]+)?\b")

VERBOSE = os.environ.get("DSH_DESKTOP_VERBOSE") == "1"

try:  # PyGObject >= 3.50 exposes GLibUnix.signal_add
    from gi.repository import GLibUnix

    _SIGNAL_ADD = GLibUnix.signal_add
except (ImportError, AttributeError):  # pragma: no cover - old PyGObject
    _SIGNAL_ADD = None


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def log(message: str) -> None:
    """Append one line to the state log and mirror it to stderr when asked."""
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}"
    if VERBOSE:
        print(line, file=sys.stderr)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > LOG_MAX_BYTES:
            LOG_FILE.replace(LOG_FILE.with_suffix(".log.1"))
        with open(LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def port_is_free(port: int) -> bool:
    """Return True when nothing is listening on 127.0.0.1:port."""
    if port <= 0:
        return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _login_shell_path() -> Optional[str]:
    """Read PATH from a login shell, for desktop launches without nvm/volta."""
    shell = os.environ.get("SHELL") or "/bin/sh"
    try:
        result = subprocess.run(
            [shell, "-lc", 'printf %s "$PATH"'],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    path = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    return path or None


def _which_via_login_shell(name: str) -> Optional[str]:
    shell = os.environ.get("SHELL") or "/bin/sh"
    try:
        result = subprocess.run(
            [shell, "-lc", f"command -v {shlex.quote(name)}"],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for line in reversed(result.stdout.strip().splitlines()):
        candidate = line.strip()
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def probe_dsh(command: list[str]) -> tuple[bool, str]:
    """Check that a candidate binary really is the DeepSeek Harness CLI.

    Ubuntu and Debian ship an unrelated ``dsh`` package (Distributed Shell),
    so a binary that merely is named ``dsh`` must prove it prints a version.
    """
    try:
        result = subprocess.run(
            [*command, "--version"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    output = (result.stdout + result.stderr).strip()
    first_line = output.splitlines()[0].strip() if output else f"код возврата {result.returncode}"
    lowered = output.lower()
    if "distributed shell" in lowered or "dancer's shell" in lowered:
        return False, "это Distributed Shell (пакет dsh), а не DeepSeek Harness"
    if result.returncode == 0 and DSH_VERSION_RE.search(output):
        return True, first_line
    return False, first_line


def _dsh_candidates() -> list[list[str]]:
    candidates: list[list[str]] = []
    found = shutil.which("dsh")
    if found:
        candidates.append([found])
    for base in (
        Path.home() / ".npm-global" / "bin",
        Path.home() / ".local" / "bin",
        Path.home() / ".bun" / "bin",
        Path.home() / ".volta" / "bin",
        Path.home() / ".asdf" / "shims",
        Path("/usr/local/bin"),
        Path("/usr/bin"),
    ):
        candidates.append([str(base / "dsh")])
    candidates.extend([str(path)] for path in sorted(Path.home().glob(".nvm/versions/node/*/bin/dsh"), reverse=True))
    login_found = _which_via_login_shell("dsh")
    if login_found:
        candidates.append([login_found])
    # A copy installed through `npx @deepseek-ai/dsh` lives in the npx cache.
    npx_cache = sorted(
        Path.home().glob(".npm/_npx/*/node_modules/.bin/dsh"),
        key=lambda path: path.stat().st_mtime if path.exists() else 0,
        reverse=True,
    )
    candidates.extend([str(path)] for path in npx_cache)
    return candidates


def resolve_dsh_command(
    explicit: Optional[list[str]],
    saved: Optional[list[str]],
) -> tuple[Optional[list[str]], list[str]]:
    """Locate and validate the dsh executable; return it plus rejection notes."""
    for spec in (explicit, saved):
        if spec:
            return list(spec), []
    env_spec = os.environ.get("DSH_DESKTOP_DSH")
    if env_spec:
        return shlex.split(env_spec), []

    notes: list[str] = []
    seen: set[str] = set()
    for command in _dsh_candidates():
        key = " ".join(command)
        if key in seen:
            continue
        seen.add(key)
        path = Path(command[0])
        if not (path.is_file() and os.access(path, os.X_OK)):
            continue
        ok, detail = probe_dsh(command)
        if ok:
            log(f"accepted dsh candidate {key} ({detail})")
            return command, notes
        log(f"rejected dsh candidate {key}: {detail}")
        notes.append(f"{key} — {detail}")
    return None, notes


def _child_pdeathsig() -> None:
    """Ask the kernel to terminate the child when this process disappears."""
    try:
        import ctypes

        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(1, signal.SIGTERM, 0, 0, 0)  # PR_SET_PDEATHSIG
    except Exception:  # pragma: no cover - best effort only
        pass


# --------------------------------------------------------------------------
# settings and state
# --------------------------------------------------------------------------


@dataclass
class Settings:
    """Persistent user preferences (``~/.config/dsh-desktop/settings.json``)."""

    dsh_command: Optional[list[str]] = None
    preferred_port: int = 3080
    devtools: bool = False
    window: dict = field(default_factory=dict)

    @classmethod
    def load(cls) -> "Settings":
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        command = data.get("dsh_command")
        if not (isinstance(command, list) and all(isinstance(part, str) for part in command)):
            command = None
        port = data.get("preferred_port")
        if not isinstance(port, int) or not 0 <= port <= 65535:
            port = 3080
        window = data.get("window") if isinstance(data.get("window"), dict) else {}
        return cls(
            dsh_command=command,
            preferred_port=port,
            devtools=bool(data.get("devtools")),
            window=window,
        )

    def save(self) -> None:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            payload = {
                "dsh_command": self.dsh_command,
                "preferred_port": self.preferred_port,
                "devtools": self.devtools,
                "window": self.window,
            }
            tmp = SETTINGS_FILE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(SETTINGS_FILE)
        except OSError as exc:
            log(f"cannot save settings: {exc}")


@dataclass
class Options:
    """Command-line options of one launch."""

    attach: Optional[str] = None
    port: Optional[int] = None
    devtools: bool = False
    dsh_command: Optional[list[str]] = None
    snapshot: Optional[str] = None
    snapshot_delay: float = 6.0
    quit_after: Optional[float] = None
    verbose: bool = False


def parse_args(argv: list[str]) -> Options:
    parser = argparse.ArgumentParser(
        prog="dsh-desktop",
        description="DeepSeek Harness Desktop for Linux",
        add_help=True,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {APP_VERSION}")
    parser.add_argument("--attach", metavar="URL", help="открыть готовый адрес dsh web вместо запуска сервера")
    parser.add_argument("--port", type=int, metavar="N", help="предпочитаемый порт локального сервера (0 — любой)")
    parser.add_argument("--devtools", action="store_true", help="запустить с включённым инспектором WebKit")
    parser.add_argument("--dsh", metavar="PATH", help="путь к исполняемому файлу dsh (можно с аргументами)")
    parser.add_argument("--verbose", action="store_true", help="писать журнал в stderr")
    parser.add_argument("url", nargs="?", help="адрес dsh web для открытия (то же, что --attach)")
    parser.add_argument("--snapshot", metavar="PATH", help=argparse.SUPPRESS)
    parser.add_argument("--snapshot-delay", type=float, default=6.0, metavar="SEC", help=argparse.SUPPRESS)
    parser.add_argument("--quit-after", type=float, metavar="SEC", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    return Options(
        attach=args.attach or args.url,
        port=args.port,
        devtools=args.devtools,
        dsh_command=shlex.split(args.dsh) if args.dsh else None,
        snapshot=args.snapshot,
        snapshot_delay=args.snapshot_delay,
        quit_after=args.quit_after,
        verbose=args.verbose,
    )


# --------------------------------------------------------------------------
# server process
# --------------------------------------------------------------------------


class DshServer(GObject.GObject):
    """One ``dsh web`` child process and its readiness handshake."""

    __gsignals__ = {
        "ready": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "failed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "stopped": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
    }

    def __init__(self, command: list[str], port: int, extra_path: Optional[str] = None) -> None:
        super().__init__()
        self.command = list(command)
        self.port = port
        self.extra_path = extra_path
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._url: Optional[str] = None
        self._stopping = False
        self._ready = False
        self._finished = False
        self._timeout_id: Optional[int] = None
        self.tail: Deque[str] = deque(maxlen=200)

    # -- lifecycle ------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def url(self) -> Optional[str]:
        return self._url

    def start(self) -> None:
        if self._proc is not None:
            return
        env = os.environ.copy()
        if self.extra_path:
            env["PATH"] = self.extra_path + os.pathsep + env.get("PATH", "")
        argv = [*self.command, "web", "--port", str(self.port), "--no-open"]
        log("starting: " + " ".join(shlex.quote(part) for part in argv))
        try:
            self._proc = subprocess.Popen(
                argv,
                cwd=str(Path.home()),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=True,
                preexec_fn=_child_pdeathsig,
            )
        except OSError as exc:
            GLib.idle_add(self._emit_failed, f"Не удалось запустить «{' '.join(argv)}»: {exc}")
            return
        self._thread = threading.Thread(target=self._read_output, name="dsh-log", daemon=True)
        self._thread.start()
        self._timeout_id = GLib.timeout_add_seconds(180, self._on_timeout)

    def stop(self, timeout: float = 6.0) -> None:
        self._stopping = True
        if self._timeout_id is not None:
            GLib.source_remove(self._timeout_id)
            self._timeout_id = None
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        log("stopping dsh web")
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (OSError, ProcessLookupError):
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                pass
        self._proc = None

    # -- internals ------------------------------------------------------

    def _read_output(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for raw in proc.stdout:
            line = ANSI_RE.sub("", raw.rstrip("\n"))
            if not line.strip():
                continue
            self.tail.append(line)
            log("dsh: " + line)
            if self._url is None:
                match = URL_RE.search(line)
                if match:
                    self._url = match.group(1)
                    GLib.idle_add(self._emit_ready, self._url)
        code = proc.wait()
        GLib.idle_add(self._emit_exit, code)

    def _emit_ready(self, url: str) -> bool:
        if self._ready or self._stopping:
            return False
        self._ready = True
        if self._timeout_id is not None:
            GLib.source_remove(self._timeout_id)
            self._timeout_id = None
        self.emit("ready", url)
        return False

    def _emit_failed(self, message: str) -> bool:
        if self._finished or self._stopping:
            return False
        self._finished = True
        self.emit("failed", message)
        return False

    def _emit_exit(self, code: int) -> bool:
        if self._finished or self._stopping:
            return False
        self._finished = True
        if self._timeout_id is not None:
            GLib.source_remove(self._timeout_id)
            self._timeout_id = None
        if not self._ready:
            detail = "\n".join(list(self.tail)[-12:]).strip()
            message = f"Сервер dsh web завершился с кодом {code} до готовности."
            if detail:
                message += "\n\n" + detail
            self.emit("failed", message)
        else:
            self.emit("stopped", code)
        return False

    def _on_timeout(self) -> bool:
        self._timeout_id = None
        if not self._ready:
            detail = "\n".join(list(self.tail)[-12:]).strip()
            message = "Сервер dsh web не сообщил адрес за 180 секунд."
            if detail:
                message += "\n\n" + detail
            self._emit_failed(message)
        return False


# --------------------------------------------------------------------------
# main window
# --------------------------------------------------------------------------


class DesktopWindow(Gtk.ApplicationWindow):
    """Owns the WebView, the header bar and the dsh web child process."""

    def __init__(self, app: "DesktopApp") -> None:
        super().__init__(application=app)
        self.app = app
        self.settings = app.settings
        self.options = app.options
        self._server: Optional[DshServer] = None
        self._origin: Optional[str] = None
        self._log_tail: Deque[str] = deque(maxlen=200)
        self._loading = False
        self._snapshot_done = False

        self.set_title(APP_NAME)
        self.set_default_size(1280, 860)
        self.set_position(Gtk.WindowPosition.CENTER)
        self._apply_icon()

        self._build_ui()
        self._restore_geometry()
        self.connect("delete-event", self._on_delete)
        self.connect("key-press-event", self._on_key)

        log(f"window ready (pid {os.getpid()})")

    # -- construction ---------------------------------------------------

    def _apply_icon(self) -> None:
        icons: list[GdkPixbuf.Pixbuf] = []
        for size in (16, 24, 32, 48, 64, 128, 256):
            path = ICON_DIR / f"dsh-desktop-{size}.png"
            if path.exists():
                try:
                    icons.append(GdkPixbuf.Pixbuf.new_from_file(str(path)))
                except GLib.Error:
                    continue
        if icons:
            Gtk.Window.set_default_icon_list(icons)
        big = ICON_DIR / "dsh-desktop-512.png"
        if big.exists():
            try:
                self.set_icon_from_file(str(big))
            except GLib.Error:
                pass

    def _build_ui(self) -> None:
        header = Gtk.HeaderBar(show_close_button=True)
        header.set_title(APP_NAME)
        header.set_subtitle("")
        self._header = header

        self._spinner = Gtk.Spinner()
        header.pack_start(self._spinner)

        reload_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON)
        reload_button.set_tooltip_text("Обновить (Ctrl+R)")
        reload_button.connect("clicked", lambda *_: self.reload())
        header.pack_start(reload_button)
        self._reload_button = reload_button

        menu_button = Gtk.MenuButton()
        menu_button.set_image(Gtk.Image.new_from_icon_name("open-menu-symbolic", Gtk.IconSize.BUTTON))
        menu_button.set_tooltip_text("Меню приложения")
        menu_button.set_menu_model(self.app.build_menu())
        header.pack_end(menu_button)

        self.set_titlebar(header)

        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._progress = Gtk.ProgressBar()
        self._progress.set_no_show_all(True)
        container.pack_start(self._progress, False, False, 0)

        self.view = WebKit2.WebView()
        self._configure_view()

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_transition_duration(160)
        self._stack.add_named(self._build_loading_page(), "loading")
        self._stack.add_named(self.view, "web")
        self._stack.add_named(self._build_error_page(), "error")
        container.pack_start(self._stack, True, True, 0)

        self.add(container)
        self.show_all()
        self._progress.hide()
        self._stack.set_visible_child_name("loading")

    def _build_loading_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        box.set_margin_start(48)
        box.set_margin_end(48)
        icon_path = ICON_DIR / "dsh-desktop-128.png"
        if icon_path.exists():
            box.pack_start(Gtk.Image.new_from_file(str(icon_path)), False, False, 0)
        self._loading_spinner = Gtk.Spinner()
        self._loading_spinner.set_size_request(30, 30)
        self._loading_spinner.start()
        box.pack_start(self._loading_spinner, False, False, 0)
        title = Gtk.Label()
        title.set_markup('<span size="x-large" weight="bold">Запуск DeepSeek Harness…</span>')
        box.pack_start(title, False, False, 0)
        self._loading_label = Gtk.Label(
            label="Поднимаем локальный сервер dsh web.\nПервый запуск может занять до минуты."
        )
        self._loading_label.set_line_wrap(True)
        self._loading_label.set_max_width_chars(46)
        self._loading_label.set_justify(Gtk.Justification.CENTER)
        self._loading_label.get_style_context().add_class("dim-label")
        box.pack_start(self._loading_label, False, False, 0)
        return box

    def _build_error_page(self) -> Gtk.Widget:
        outer = Gtk.ScrolledWindow()
        outer.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        outer.set_shadow_type(Gtk.ShadowType.NONE)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        box.set_margin_start(48)
        box.set_margin_end(48)
        box.set_margin_top(36)
        box.set_margin_bottom(36)

        icon_path = ICON_DIR / "dsh-desktop-128.png"
        if icon_path.exists():
            box.pack_start(Gtk.Image.new_from_file(str(icon_path)), False, False, 0)

        self._error_title = Gtk.Label()
        self._error_title.set_markup("<b>Ошибка</b>")
        self._error_title.set_line_wrap(True)
        self._error_title.set_justify(Gtk.Justification.CENTER)
        box.pack_start(self._error_title, False, False, 0)

        self._error_message = Gtk.Label()
        self._error_message.set_line_wrap(True)
        self._error_message.set_max_width_chars(64)
        self._error_message.set_selectable(True)
        self._error_message.set_justify(Gtk.Justification.CENTER)
        self._error_message.get_style_context().add_class("dim-label")
        box.pack_start(self._error_message, False, False, 0)

        self._error_log = Gtk.TextView()
        self._error_log.set_editable(False)
        self._error_log.set_cursor_visible(False)
        self._error_log.set_monospace(True)
        self._error_log.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._error_log.set_left_margin(10)
        self._error_log.set_right_margin(10)
        self._error_log.set_top_margin(8)
        self._error_log.set_bottom_margin(8)
        self._error_log_scroller = Gtk.ScrolledWindow()
        self._error_log_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self._error_log_scroller.set_size_request(560, 170)
        self._error_log_scroller.set_shadow_type(Gtk.ShadowType.IN)
        self._error_log_scroller.add(self._error_log)
        box.pack_start(self._error_log_scroller, False, False, 0)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons.set_halign(Gtk.Align.CENTER)
        retry = Gtk.Button(label="Повторить")
        retry.get_style_context().add_class("suggested-action")
        retry.connect("clicked", lambda *_: self.start_server())
        locate = Gtk.Button(label="Указать путь к dsh…")
        locate.connect("clicked", lambda *_: self.app.locate_dsh(self))
        open_log = Gtk.Button(label="Открыть журнал")
        open_log.connect("clicked", lambda *_: self.open_log())
        buttons.pack_start(retry, False, False, 0)
        buttons.pack_start(locate, False, False, 0)
        buttons.pack_start(open_log, False, False, 0)
        box.pack_start(buttons, False, False, 0)

        outer.add(box)
        return outer

    def _configure_view(self) -> None:
        view = self.view
        view.set_hexpand(True)
        view.set_vexpand(True)
        settings = view.get_settings()
        settings.set_enable_developer_extras(True)
        settings.set_enable_javascript(True)
        settings.set_enable_webgl(True)
        settings.set_enable_media(True)
        settings.set_enable_mediasource(True)
        settings.set_enable_smooth_scrolling(True)
        settings.set_enable_page_cache(True)
        settings.set_javascript_can_open_windows_automatically(False)
        settings.set_allow_file_access_from_file_urls(False)
        settings.set_allow_universal_access_from_file_urls(False)
        settings.set_enable_write_console_messages_to_stdout(False)
        view.set_background_color(Gdk.RGBA(0.051, 0.059, 0.071, 1.0))

        view.connect("load-changed", self._on_load_changed)
        view.connect("load-failed", self._on_load_failed)
        view.connect("web-process-terminated", self._on_web_process_terminated)
        view.connect("notify::estimated-load-progress", self._on_progress)
        view.connect("decide-policy", self._on_decide_policy)
        view.connect("create", self._on_create)
        view.connect("permission-request", self._on_permission_request)
        view.connect("run-file-chooser", self._on_file_chooser)

        # Downloads are announced by the WebContext, not the WebView, in WebKitGTK 4.1.
        context = WebKit2.WebContext.get_default()
        context.connect("download-started", self._on_download_started)



    # -- geometry -------------------------------------------------------

    def _restore_geometry(self) -> None:
        state = self.settings.window or {}
        width = state.get("width")
        height = state.get("height")
        if isinstance(width, int) and isinstance(height, int) and width >= 640 and height >= 480:
            self.resize(width, height)
        x, y = state.get("x"), state.get("y")
        if isinstance(x, int) and isinstance(y, int) and self._position_on_screen(x, y):
            self.move(x, y)
        if state.get("maximized"):
            self.maximize()

    @staticmethod
    def _position_on_screen(x: int, y: int) -> bool:
        display = Gdk.Display.get_default()
        if display is None:
            return False
        for index in range(display.get_n_monitors()):
            geometry = display.get_monitor(index).get_geometry()
            if (
                geometry.x - 40 <= x <= geometry.x + geometry.width - 80
                and geometry.y - 40 <= y <= geometry.y + geometry.height - 80
            ):
                return True
        return False

    def _save_geometry(self) -> None:
        try:
            width, height = self.get_size()
            x, y = self.get_position()
            self.settings.window = {
                "width": width,
                "height": height,
                "x": x,
                "y": y,
                "maximized": self.is_maximized(),
            }
            self.settings.save()
        except Exception as exc:  # pragma: no cover - geometry is best effort
            log(f"cannot save window geometry: {exc}")

    # -- server lifecycle ----------------------------------------------

    def start(self) -> None:
        if self.options.attach:
            self.attach(self.options.attach)
            return
        self.start_server()

    def attach(self, url: str) -> None:
        self._origin = self._origin_of(url)
        self._set_status("Подключение…")
        self._show_loading("Подключаемся к внешнему серверу dsh web.")
        self.view.load_uri(url)

    def start_server(self) -> None:
        if self._server is not None and self._server.running:
            return
        self._stop_server()
        command = self.app.resolve_command()
        if command is None:
            details = "\n".join(self.app.resolution_notes)
            self._show_error(
                "Не найден dsh от DeepSeek Harness",
                "Установите CLI командой npm install -g @deepseek-ai/dsh "
                "или укажите путь к нему вручную.",
                details or self._log_text(),
            )
            self._set_status("dsh не найден")
            return

        preferred = self.app.preferred_port()
        if preferred and not port_is_free(preferred):
            log(f"port {preferred} is busy; letting the OS pick a free port")
            preferred = 0

        self._show_loading("Поднимаем локальный сервер dsh web.")
        self._set_status("Запуск сервера…")

        server = DshServer(command, preferred, self.app.child_path())
        server.connect("ready", self._on_server_ready)
        server.connect("failed", self._on_server_failed)
        server.connect("stopped", self._on_server_stopped)
        self._server = server
        server.start()

    def _stop_server(self) -> None:
        if self._server is not None:
            self._server.stop()
            self._server = None

    def _on_server_ready(self, _server: DshServer, url: str) -> None:
        log(f"server ready: {url}")
        self._origin = self._origin_of(url)
        self._set_status("Загрузка интерфейса…")
        self.view.load_uri(url)

    def _on_server_failed(self, server: DshServer, message: str) -> None:
        log("server failed: " + message.replace("\n", " | ")[:400])
        self._set_status("Ошибка запуска")
        self._show_error(
            "Не удалось запустить DeepSeek Harness",
            message,
            "\n".join(list(server.tail)[-40:]),
        )

    def _on_server_stopped(self, server: DshServer, code: int) -> None:
        if self._shutting_down:
            return
        log(f"server stopped unexpectedly with code {code}")
        self._set_status("Сервер остановлен")
        self._show_error(
            "Сервер неожиданно остановился",
            f"Процесс dsh web завершился с кодом {code}. Перезапустите сервер, чтобы продолжить.",
            "\n".join(list(server.tail)[-40:]),
        )

    @property
    def _shutting_down(self) -> bool:
        return bool(getattr(self.app, "shutting_down", False))

    # -- view helpers ---------------------------------------------------

    def _set_status(self, text: str) -> None:
        self._header.set_subtitle(text)

    def _show_loading(self, message: str) -> None:
        self._loading_label.set_text(message)
        self._loading_spinner.start()
        self._spinner.start()
        self._stack.set_visible_child_name("loading")

    def _show_error(self, title: str, message: str, log_text: str = "") -> None:
        if self._shutting_down:
            return
        self._spinner.stop()
        self._loading_spinner.stop()
        self._progress.hide()
        self._error_title.set_markup(f"<b>{GLib.markup_escape_text(title)}</b>")
        self._error_message.set_text(message)
        self._error_log.get_buffer().set_text(log_text)
        self._error_log_scroller.set_visible(bool(log_text.strip()))
        self._stack.set_visible_child_name("error")

    def _log_text(self) -> str:
        lines = list(self._server.tail) if self._server else []
        if not lines:
            try:
                lines = LOG_FILE.read_text(encoding="utf-8").splitlines()[-40:]
            except OSError:
                lines = []
        return "\n".join(lines[-40:])

    def reload(self) -> None:
        if self.view.get_uri() and not self.view.get_uri().startswith("file://"):
            self.view.reload()
        else:
            self.start()

    def _on_load_changed(self, view: WebKit2.WebView, event: WebKit2.LoadEvent) -> None:
        log(f"load {event.value_nick}: {view.get_uri()}")
        if os.environ.get("DSH_DESKTOP_DEBUG") == "1" and event == WebKit2.LoadEvent.FINISHED:
            view.evaluate_javascript(
                "JSON.stringify({href: location.href, title: document.title,"
                " text: (document.body ? document.body.innerText : '').slice(0, 160)})",
                -1, None, None, None, self._debug_js,
            )
        if event == WebKit2.LoadEvent.STARTED:
            self._loading = True
            self._spinner.start()
            self._progress.show()
            self._progress.set_fraction(0.0)
        elif event == WebKit2.LoadEvent.FINISHED:
            self._loading = False
            self._spinner.stop()
            self._progress.hide()
            uri = view.get_uri() or ""
            if uri.startswith(("http://", "https://")):
                self._set_status("Готово")
                view.grab_focus()
        elif event == WebKit2.LoadEvent.REDIRECTED:
            self._progress.set_fraction(0.35)
        elif event == WebKit2.LoadEvent.COMMITTED:
            uri = view.get_uri() or ""
            if uri.startswith(("http://", "https://")):
                self._stack.set_visible_child_name("web")

    def _debug_js(self, view: WebKit2.WebView, result, _data=None) -> None:
        try:
            log("debug: " + view.evaluate_javascript_finish(result).to_string())
        except Exception as exc:  # pragma: no cover - diagnostics only
            log(f"debug failed: {exc}")

    def _on_load_failed(self, view, _event, uri, error) -> bool:
        if self._shutting_down or error.matches(WebKit2.network_error_quark(), WebKit2.NetworkError.CANCELLED):
            return False
        log(f"load failed for {uri}: {error.message}")
        self._set_status("Ошибка загрузки")
        self._show_error(
            "Не удалось открыть страницу",
            f"Адрес: {uri}\n{error.message}\n\nЕсли сервер уже остановлен, нажмите «Повторить».",
            self._log_text(),
        )
        return False

    def _on_web_process_terminated(self, view, reason) -> None:
        if self._shutting_down:
            return
        log(f"web process terminated: {getattr(reason, 'value_nick', reason)}")
        if reason == WebKit2.WebProcessTerminationReason.CRASHED:
            self._set_status("Сбой WebKit")
            self._show_error(
                "Процесс отображения аварийно завершился",
                "WebKit перестал отвечать. Сервер dsh web продолжает работать — "
                "нажмите «Повторить», чтобы открыть интерфейс заново.",
                self._log_text(),
            )

    def _on_progress(self, view: WebKit2.WebView, _param) -> None:
        if self._loading:
            self._progress.set_fraction(view.get_estimated_load_progress())

    def _origin_of(self, url: str) -> Optional[str]:
        try:
            parsed = urlsplit(url)
        except ValueError:
            return None
        scheme, host = parsed.scheme, parsed.hostname
        if not scheme or not host:
            return None
        port = parsed.port or (443 if scheme == "https" else 80)
        return f"{scheme}://{host}:{port}"

    def _is_external(self, uri: str) -> bool:
        if not uri:
            return False
        if uri.startswith(("about:", "data:", "blob:", "file:")):
            return False
        if self._origin is None:
            return uri.startswith(("http://", "https://"))
        return self._origin_of(uri) != self._origin

    # -- navigation and web integration ---------------------------------

    def _on_decide_policy(self, view, decision, decision_type) -> bool:
        if decision_type in (
            WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
            WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION,
        ):
            action = decision.get_navigation_action()
            uri = action.get_request().get_uri() or ""
            if self._is_external(uri):
                self.open_external(uri)
                decision.ignore()
                return True
        return False

    def _on_create(self, view, action):
        uri = action.get_request().get_uri() or ""
        if uri:
            self.open_external(uri)
        return None

    def _on_permission_request(self, view, request) -> bool:
        uri = ""
        try:
            uri = request.get_origin() or ""
        except AttributeError:
            uri = ""
        if self._origin and uri and self._origin_of(uri) == self._origin:
            request.allow()
        else:
            request.deny()
        return True

    def _on_file_chooser(self, view, request) -> bool:
        dialog = Gtk.FileChooserDialog(
            title="Выберите файлы",
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "Открыть", Gtk.ResponseType.ACCEPT)
        dialog.set_select_multiple(request.get_select_multiple())
        try:
            response = dialog.run()
            if response == Gtk.ResponseType.ACCEPT:
                request.select_files(dialog.get_files())
            else:
                request.cancel()
        finally:
            dialog.destroy()
        return True

    def _on_download_started(self, _context, download) -> None:
        dialog = Gtk.FileChooserDialog(
            title="Сохранить файл",
            parent=self,
            action=Gtk.FileChooserAction.SAVE,
        )
        dialog.set_do_overwrite_confirmation(True)
        dialog.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "Сохранить", Gtk.ResponseType.ACCEPT)
        dialog.set_current_name(download.get_suggested_filename() or "download")
        try:
            if dialog.run() == Gtk.ResponseType.ACCEPT:
                download.set_destination(Gio.File.new_for_path(dialog.get_filename()))
            else:
                download.cancel()
        finally:
            dialog.destroy()

    def open_external(self, uri: str) -> None:
        if not uri.startswith(("http://", "https://", "mailto:")):
            return
        try:
            Gtk.show_uri_on_window(self, uri, Gdk.CURRENT_TIME)
        except GLib.Error as exc:
            log(f"cannot open external uri: {exc}")

    def open_log(self) -> None:
        try:
            Gtk.show_uri_on_window(self, LOG_FILE.as_uri(), Gdk.CURRENT_TIME)
        except GLib.Error as exc:
            log(f"cannot open log: {exc}")

    def authenticated_url(self) -> str:
        if self._server is not None and self._server.url:
            return self._server.url
        return self.view.get_uri() or ""

    def copy_url(self) -> None:
        url = self.authenticated_url()
        if not url:
            return
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(url, -1)
        clipboard.store()
        self._set_status("Адрес скопирован")

    def open_in_browser(self) -> None:
        url = self.authenticated_url()
        if url:
            self.open_external(url)

    # -- keyboard and window events --------------------------------------

    def _on_key(self, _widget, event) -> bool:
        if event.keyval == Gdk.KEY_Escape and self.is_fullscreen():
            self.unfullscreen()
            self._header.show()
            return True
        return False

    def toggle_fullscreen(self) -> None:
        if self.is_fullscreen():
            self.unfullscreen()
            self._header.show()
        else:
            self.fullscreen()
            self._header.hide()

    def toggle_devtools(self) -> None:
        inspector = self.view.get_inspector()
        inspector.show()

    def _on_delete(self, *_args) -> bool:
        if self.options.snapshot and not self._snapshot_done:
            self._take_snapshot()
        self._save_geometry()
        self._stop_server()
        return False

    # -- diagnostics ------------------------------------------------------

    def schedule_snapshot(self) -> None:
        if self.options.snapshot:
            GLib.timeout_add(int(self.options.snapshot_delay * 1000), self._take_snapshot)
        if self.options.quit_after:
            GLib.timeout_add(int(self.options.quit_after * 1000), self._quit_soon)

    def _quit_soon(self) -> bool:
        if self.get_realized():
            self.close()
        return False

    def _take_snapshot(self) -> bool:
        self._snapshot_done = True
        if not self.options.snapshot:
            return False
        try:
            window = self.get_window()
            if window is None:
                raise RuntimeError("window is not realized")
            pixbuf = Gdk.pixbuf_get_from_window(window, 0, 0, window.get_width(), window.get_height())
            if pixbuf is None:
                raise RuntimeError("Gdk.pixbuf_get_from_window returned None")
            path = Path(self.options.snapshot).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            pixbuf.savev(str(path), "png", [], [])
            log(f"snapshot saved to {path}")
        except Exception as exc:  # pragma: no cover - diagnostics only
            log(f"snapshot failed: {exc}")
        return False


# --------------------------------------------------------------------------
# application
# --------------------------------------------------------------------------


class DesktopApp(Gtk.Application):
    """Gtk.Application wrapper: menus, actions and single-instance behaviour."""

    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.settings = Settings.load()
        self.options = Options()
        self.window: Optional[DesktopWindow] = None
        self.shutting_down = False
        self._command_cache: Optional[list[str]] = None
        self.resolution_notes: list[str] = []
        self._menu: Optional[Gio.Menu] = None
        self._login_path: Optional[str] = None

    # -- startup ---------------------------------------------------------

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        self._install_actions()
        for signum in (signal.SIGTERM, signal.SIGINT):
            if _SIGNAL_ADD is not None:
                _SIGNAL_ADD(GLib.PRIORITY_HIGH, signum, self._on_signal)
            else:  # pragma: no cover - old PyGObject
                GLib.unix_signal_add(GLib.PRIORITY_HIGH, signum, self._on_signal)

    def _on_signal(self) -> bool:
        self.quit()
        return False

    def build_menu(self) -> Gio.Menu:
        if self._menu is not None:
            return self._menu
        menu = Gio.Menu()
        menu.append("Обновить", "app.reload")
        menu.append("Перезапустить сервер", "app.restart")
        menu.append("Открыть в браузере", "app.open-browser")
        menu.append("Скопировать адрес", "app.copy-url")
        zoom = Gio.Menu()
        zoom.append("Увеличить", "app.zoom-in")
        zoom.append("Уменьшить", "app.zoom-out")
        zoom.append("Сбросить", "app.zoom-reset")
        menu.append_submenu("Масштаб", zoom)
        menu.append("Инструменты разработчика", "app.devtools")
        menu.append("Указать путь к dsh…", "app.locate-dsh")
        menu.append("Журнал приложения", "app.open-log")
        menu.append("О программе", "app.about")
        menu.append("Выход", "app.quit")
        self._menu = menu
        return menu

    def _install_actions(self) -> None:
        def add(name: str, callback, accels: Iterable[str] = ()) -> None:
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_: callback())
            self.add_action(action)
            if accels:
                self.set_accels_for_action(f"app.{name}", list(accels))

        add("reload", lambda: self.window and self.window.reload(), ["<Primary>r", "F5"])
        add("restart", lambda: self.window and self.window.start_server())
        add("open-browser", lambda: self.window and self.window.open_in_browser())
        add("copy-url", lambda: self.window and self.window.copy_url())
        add("zoom-in", lambda: self._zoom(0.1), ["<Primary>plus", "<Primary>equal"])
        add("zoom-out", lambda: self._zoom(-0.1), ["<Primary>minus"])
        add("zoom-reset", self._zoom_reset, ["<Primary>0"])
        add("devtools", lambda: self.window and self.window.toggle_devtools(), ["F12"])
        add("fullscreen", lambda: self.window and self.window.toggle_fullscreen(), ["F11"])
        add("locate-dsh", lambda: self.window and self.locate_dsh(self.window))
        add("open-log", lambda: self.window and self.window.open_log())
        add("about", self.show_about)
        add("quit", self._on_quit, ["<Primary>q"])

    # -- activation ------------------------------------------------------

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        argv = command_line.get_arguments()
        try:
            options = parse_args(list(argv[1:]))
        except SystemExit as exc:
            code = int(exc.code or 0)
            if self.window is None:
                GLib.idle_add(self.quit)
            return code
        global VERBOSE
        if options.verbose:
            VERBOSE = True
        self.options = options
        self.activate()
        return 0

    def do_activate(self) -> None:
        if self.window is None:
            self.window = DesktopWindow(self)
            self.window.start()
            self.window.schedule_snapshot()
            self.window.present()
            return
        if self.options.attach:
            self.window.attach(self.options.attach)
        self.window.present()

    def do_shutdown(self) -> None:
        self.shutting_down = True
        if self.window is not None:
            self.window._save_geometry()
            self.window._stop_server()
        Gtk.Application.do_shutdown(self)

    def _on_quit(self) -> None:
        if self.window is not None:
            self.window.close()
        else:
            self.quit()

    # -- zoom ------------------------------------------------------------

    def _zoom(self, delta: float) -> None:
        if not self.window:
            return
        level = max(0.5, min(3.0, self.window.view.get_zoom_level() + delta))
        self.window.view.set_zoom_level(level)

    def _zoom_reset(self) -> None:
        if self.window:
            self.window.view.set_zoom_level(1.0)

    # -- command resolution ----------------------------------------------

    def resolve_command(self) -> Optional[list[str]]:
        if self._command_cache:
            return self._command_cache
        command, notes = resolve_dsh_command(self.options.dsh_command, self.settings.dsh_command)
        self.resolution_notes = notes
        if command:
            self._command_cache = command
            log("using dsh command: " + " ".join(shlex.quote(part) for part in command))
        return command

    def child_path(self) -> Optional[str]:
        if shutil.which("node"):
            return None
        self._login_path = self._login_path or _login_shell_path()
        return self._login_path

    def preferred_port(self) -> int:
        if self.options.port is not None:
            return max(0, min(65535, self.options.port))
        return self.settings.preferred_port

    # -- dialogs ---------------------------------------------------------

    def locate_dsh(self, parent: Optional[Gtk.Window]) -> None:
        dialog = Gtk.FileChooserDialog(
            title="Укажите исполняемый файл dsh",
            parent=parent,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "Выбрать", Gtk.ResponseType.ACCEPT)
        try:
            if dialog.run() != Gtk.ResponseType.ACCEPT:
                return
            path = dialog.get_filename()
        finally:
            dialog.destroy()
        if not path:
            return
        self.settings.dsh_command = [path]
        self.settings.save()
        self._command_cache = None
        if self.window is not None:
            self.window.start_server()

    def show_about(self) -> None:
        dialog = Gtk.AboutDialog(
            transient_for=self.window,
            modal=True,
            program_name=APP_NAME,
            version=APP_VERSION,
            comments=APP_SUMMARY + "\n\nЗапускает локальный сервер dsh web и показывает его интерфейс.",
            website=APP_URL,
            logo_icon_name="dsh-desktop",
            license_type=Gtk.License.MIT,
        )
        dialog.set_authors(["DeepSeek Harness Desktop contributors"])
        dialog.run()
        dialog.destroy()


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # WebKit's DMA-BUF renderer is broken on a number of Wayland drivers.
    # Users can force the cairo path with DSH_DESKTOP_NO_DMABUF=1.
    if os.environ.get("DSH_DESKTOP_NO_DMABUF") == "1":
        os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")

    if any(arg in ("-h", "--help", "--version") for arg in argv):
        parse_args(argv)  # prints the requested text and exits

    GLib.set_prgname(APP_ID)
    GLib.set_application_name(APP_NAME)
    Gtk.Window.set_default_icon_name("dsh-desktop")

    app = DesktopApp()

    def _cleanup() -> None:
        if not app.shutting_down and app.window is not None:
            try:
                app.window._stop_server()
            except Exception:  # pragma: no cover - last-resort cleanup
                pass

    atexit.register(_cleanup)
    return app.run([sys.argv[0], *argv])


if __name__ == "__main__":
    sys.exit(main())

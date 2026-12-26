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
import base64
import hashlib
import importlib
import json
import os
import random
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Deque, Iterable, Optional
from urllib.parse import urlsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")

from gi.repository import Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, WebKit2

import dsh_command_manager as cmdman
import dsh_runtime as runtime_manager

APP_ID = "ai.deepseek.dsh.Desktop"
APP_NAME = "DeepSeek Harness"
APP_VERSION = "1.2.0"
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
CRASH_DIR = STATE_DIR / "crash"
UPDATE_JOURNAL_FILE = STATE_DIR / "updates.jsonl"
LOG_MAX_BYTES = 1_000_000
CRASH_KEEP = 20
CRASH_TAIL_BYTES = 16 * 1024
UPDATE_JOURNAL_MAX_BYTES = 1_000_000
SAFE_PROFILE = "dsh-desktop-safe"

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
URL_RE = re.compile(r"dsh web:\s+(https?://\S+)")
DSH_VERSION_RE = re.compile(r"\b\d+\.\d+\.\d+(?:-[0-9A-Za-z.\-]+)?\b")
SEMVER_RE = re.compile(r"^\s*v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.\-]+))?(?:\+[0-9A-Za-z.\-]+)?\s*$")
SENSITIVE_QUERY_RE = re.compile(
    r"(?i)([?&](?:token|access_token|api_key|apikey|secret|password|auth)=)[^&#\s\"']+"
)
EADDRINUSE_RE = re.compile(r"EADDRINUSE|address already in use|listen EADDRINUSE", re.IGNORECASE)

THEME_OBSERVER_JS = r"""
(function () {
  function report() {
    try {
      var root = document.documentElement;
      if (!root || !window.webkit || !window.webkit.messageHandlers ||
          !window.webkit.messageHandlers.dshThemeSource) return;
      var value = root.getAttribute('data-ds-theme-source') || root.getAttribute('data-ds-theme');
      if (value) window.webkit.messageHandlers.dshThemeSource.postMessage(String(value));
    } catch (e) {}
  }
  function install() {
    try {
      var root = document.documentElement;
      if (!root) return;
      var observer = new MutationObserver(report);
      observer.observe(root, {attributes: true, attributeFilter: ['data-ds-theme-source', 'data-ds-theme']});
      report();
    } catch (e) {}
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', install, {once: true});
  } else {
    install();
  }
})();
"""

CLIPBOARD_PASTE_JS = r"""
(function () {
  try {
    var binary = atob(__PAYLOAD__);
    var bytes = new Uint8Array(binary.length);
    for (var i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    var transfer = new DataTransfer();
    transfer.items.add(new File([bytes], __FILENAME__, {type: "image/png"}));
    if (__TEXT__) transfer.setData("text/plain", __TEXT__);
    var event = new ClipboardEvent("paste", {
      clipboardData: transfer,
      bubbles: true,
      cancelable: true
    });
    var target = document.activeElement || document.body;
    target.dispatchEvent(event);
  } catch (err) {}
})();
"""

DSH_PACKAGE = "@deepseek-ai/dsh"
DSH_REGISTRY_LATEST_URL = "https://registry.npmjs.org/@deepseek-ai%2Fdsh/latest"
DSH_REGISTRY_BASE_URL = "https://registry.npmjs.org/@deepseek-ai%2Fdsh"
UPDATE_CHANNEL_TAGS = {
    "stable": ("latest",),
    "nightly": ("nightly", "next"),
}
UPDATE_FIRST_CHECK_DELAY_SECONDS = 4
UPDATE_DEFAULT_INTERVAL_SECONDS = 6 * 60 * 60
UPDATE_DEFAULT_MAX_BACKOFF_SECONDS = 24 * 60 * 60
UPDATE_DEFAULT_JITTER = 0.2
UPDATE_RESPONSE_ID = 1
UPDATE_CHECK_DISABLED = os.environ.get("DSH_DESKTOP_NO_UPDATE_CHECK") == "1"

VERBOSE = os.environ.get("DSH_DESKTOP_VERBOSE") == "1"

CURRENT_LOCALE = "ru"
_LOGIN_PATH_CACHE: Optional[tuple[Optional[str], list[str]]] = None

STRINGS: dict[str, dict[str, str]] = {
    "ru": {
        "app_summary": "Настольное приложение DeepSeek Harness для Linux",
        "app_about_comment": "Запускает локальный сервер dsh web и показывает его интерфейс.",
        "menu_reload": "Перезагрузить страницу",
        "menu_restart": "Перезапустить сервер",
        "menu_open_browser": "Открыть в браузере",
        "menu_copy_url": "Скопировать адрес",
        "menu_zoom": "Масштаб",
        "menu_zoom_in": "Увеличить",
        "menu_zoom_out": "Уменьшить",
        "menu_zoom_reset": "Сбросить",
        "menu_devtools": "Инструменты разработчика",
        "menu_install_runtime": "Установить runtime из архива…",
        "runtime_install_title": "Установка встроенного runtime",
        "runtime_install_choose": "Выберите архив runtime (.tar.gz, .tar.xz, .zip)",
        "runtime_install_confirm": "Установить runtime из файла\n{path}?\nСервер будет остановлен и перезапущен.",
        "runtime_install_success": "Встроенный runtime обновлён: dsh {version}, Node {node}, pnpm {pnpm}.",
        "runtime_install_error": "Не удалось установить runtime: {detail}",
        "menu_settings": "Настройки…",
        "menu_manage_command": "Управление командой dsh…",
        "menu_locate_dsh": "Указать путь к dsh…",
        "menu_check_updates": "Проверить обновления",
        "menu_open_log": "Журнал приложения",
        "menu_about": "О программе",
        "menu_quit": "Выход",
        "tooltip_reload": "Перезагрузить страницу (Ctrl+R)",
        "tooltip_menu": "Меню приложения",
        "loading_title": "Запуск DeepSeek Harness…",
        "loading_server": "Поднимаем локальный сервер dsh web.\nПервый запуск может занять до минуты.",
        "loading_server_fallback": "Поднимаем локальный сервер dsh web.\nПорт {port} занят — используется случайный порт, локальные данные страницы будут привязаны к новому адресу.",
        "loading_attach": "Подключаемся к внешнему серверу dsh web.",
        "loading_safe_mode": "Запускаем DeepSeek Harness с чистым профилем (безопасный режим).",
        "error_title_default": "Ошибка",
        "button_retry": "Повторить",
        "button_locate": "Указать путь к dsh…",
        "button_open_log": "Открыть журнал",
        "button_copy_details": "Скопировать детали",
        "button_open_report": "Открыть отчёт",
        "button_safe_mode": "Запустить с чистым профилем",
        "button_close": "Закрыть",
        "button_cancel": "Отмена",
        "button_later": "Позже",
        "button_update": "Обновить",
        "button_ok": "ОК",
        "button_save": "Сохранить",
        "button_open": "Открыть",
        "button_choose": "Выбрать",
        "button_continue": "Продолжить",
        "button_install": "Установить",
        "button_repair": "Исправить",
        "button_remove": "Удалить",
        "status_connecting": "Подключение…",
        "status_starting_server": "Запуск сервера…",
        "status_loading_ui": "Загрузка интерфейса…",
        "status_ready": "Готово",
        "status_dsh_not_found": "dsh не найден",
        "status_start_failed": "Ошибка запуска",
        "status_server_stopped": "Сервер остановлен",
        "status_checking": "Проверка обновлений…",
        "status_check_in_progress": "Проверка уже выполняется…",
        "status_updating": "Обновление DeepSeek Harness до {version}…",
        "status_updated": "Обновлено до {version}",
        "status_update_failed": "Ошибка обновления",
        "status_load_failed": "Ошибка загрузки",
        "status_webkit_crashed": "Сбой WebKit",
        "status_address_copied": "Адрес скопирован",
        "status_safe_mode": "Безопасный режим",
        "status_details_copied": "Детали скопированы",
        "safe_mode_badge": "безопасный режим",
        "update_bar_text": "Доступно обновление DeepSeek Harness {latest} (установлена версия {current}).",
        "update_button_busy": "Обновление…",
        "update_check_title": "Проверка обновлений",
        "update_check_no_update": "Обновлений нет: установлена версия {current}, в реестре — {latest}.",
        "update_check_failed": "Не удалось проверить обновления: {error}",
        "update_check_no_version": "Не удалось определить установленную версию DeepSeek Harness.",
        "update_bundled_info": "Используется встроенный runtime; обновление выполняется заменой архива через «Установить runtime из архива…», а не глобальным npm.\n\n{runtime}",
        "update_check_attach": "Приложение подключено к внешнему серверу dsh web, поэтому обновление недоступно.",
        "update_check_no_dsh": "Сначала нужно найти исполняемый файл dsh — укажите путь в меню «Указать путь к dsh…».",
        "update_available_title": "Доступно обновление DeepSeek Harness",
        "update_available_text": "Установлена версия {current}, доступна {latest}.\nПосле обновления локальный сервер dsh web будет перезапущен.",
        "update_command_label": "Команда обновления:",
        "update_manual_title": "Обновление вручную",
        "update_failed_title": "Не удалось обновить DeepSeek Harness",
        "update_failed_text": "Команда завершилась с кодом {code}. Подробности — в журнале приложения.",
        "update_version_mismatch": "После обновления установленная версия — {actual}, ожидалась {expected}.",
        "update_timeout": "Обновление прервано по таймауту (20 минут).",
        "err_network": "Ошибка сети при обновлении.",
        "err_space": "Недостаточно места на диске для обновления.",
        "err_permission": "Нет прав на изменение установленного dsh.",
        "err_busy": "Ресурс занят другим процессом; повторите позже.",
        "err_missing_command": "Не найдена команда для обновления.",
        "err_version_mismatch": "После обновления версия dsh не совпала с целевой.",
        "err_unknown": "Неизвестная ошибка обновления.",
        "error_missing_dsh_title": "Не найден dsh от DeepSeek Harness",
        "error_missing_dsh_message": "Установите CLI командой npm install -g @deepseek-ai/dsh или укажите путь к нему вручную.",
        "error_start_title": "Не удалось запустить DeepSeek Harness",
        "error_exit_after_ready": "Сервер неожиданно остановился",
        "error_exit_after_ready_message": "Процесс dsh web завершился с кодом {code}. Перезапустите сервер, чтобы продолжить.",
        "error_exited_before_ready": "Сервер dsh web завершился с кодом {code} до готовности.",
        "error_timeout": "Сервер dsh web не сообщил адрес за 180 секунд.",
        "error_bad_url": "Сервер вернул недопустимый адрес. Разрешён только loopback-адрес http://127.0.0.1, localhost или [::1].",
        "error_port_busy_title": "Порт уже используется",
        "error_port_busy_message": "Другой экземпляр dsh уже запущен (EADDRINUSE). Закройте его или используйте --attach с адресом запущенного сервера.",
        "error_load_title": "Не удалось открыть страницу",
        "error_load_message": "Адрес: {uri}\n{detail}\n\nЕсли сервер уже остановлен, нажмите «Повторить».",
        "error_web_process_title": "Процесс отображения аварийно завершился",
        "error_web_process_message": "WebKit перестал отвечать. Сервер dsh web продолжает работать — нажмите «Повторить», чтобы открыть интерфейс заново.",
        "error_unknown_title": "Ошибка",
        "error_spawn_failed": "Не удалось запустить «{command}»: {error}",
        "file_chooser_title": "Выберите файлы",
        "download_title": "Сохранить файл",
        "download_symlink_error": "Нельзя сохранить файл поверх символической ссылки. Выберите другое имя.",
        "about_comment": "Запускает локальный сервер dsh web и показывает его интерфейс.",
        "about_website": "GitHub",
        "command_dialog_title": "Управление командой dsh",
        "command_status_installed": "Команда dsh установлена приложением.",
        "command_status_broken": "Ссылка команды dsh повреждена или ведёт на недоступный launcher.",
        "command_status_not_installed": "Команда dsh не установлена приложением.",
        "command_location": "Путь команды: {path}",
        "command_launcher": "Launcher: {path}",
        "command_selected": "Текущая команда dsh в PATH: {path}",
        "command_shadowed": "В PATH есть другая команда dsh — она может перекрывать нашу.",
        "command_selection_unknown": "Не удалось надёжно определить команду dsh в PATH.",
        "command_switch_title": "Другая команда dsh уже используется",
        "command_switch_message": "{selected}\n\nПродолжить установку нашей команды? Прежняя запись будет сохранена как резервная копия.",
        "command_preserve": "Прежняя команда будет сохранена как резервная копия.",
        "command_no_selection": "Другая команда dsh не найдена в PATH.",
        "command_installed": "Команда установлена. Откройте новый терминал, чтобы изменения PATH вступили в силу.",
        "command_removed": "Команда удалена.",
        "command_restored": "Прежняя команда восстановлена.",
        "command_kept": "Прежняя команда сохранена в резервной копии.",
        "command_backup_kept": "Резервная копия прежней команды: {path}",
        "command_shadowed_after": "Команда в PATH всё ещё перекрывается: {path}",
        "command_failed": "Не удалось изменить команду dsh.",
        "command_stale": "Команда dsh изменилась после подтверждения. Повторите операцию.",
        "command_ownership": "Файл принадлежит другой программе или повреждён.",
        "command_busy": "Другая операция с командой уже выполняется.",
        "command_error": "Ошибка управления командой: {error}",
        "command_launcher_unavailable": "launcher приложения недоступен",
        "command_new_terminal": "Откройте новый терминал, чтобы изменения PATH вступили в силу.",
        "command_not_installed_app": "Управление командой доступно только для установленного приложения.",
        "update_channel_label": "Канал обновлений",
        "settings_title": "Настройки",
        "settings_tray": "Сворачивать окно в трей",
        "settings_tray_unavailable": "Трей недоступен: не установлен AppIndicator (libayatana-appindicator3).",
        "settings_language": "Язык интерфейса",
        "settings_language_auto": "Авто (системный)",
        "settings_language_ru": "Русский",
        "settings_language_en": "English",
        "settings_language_note": "Язык интерфейса применится после перезапуска приложения.",
        "settings_apply": "Применить",
        "settings_command_dir": "Каталог команды dsh",
        "settings_command_choose": "Выбрать…",
        "settings_command_reset": "По умолчанию",
        "settings_command_default": "По умолчанию: {path}",
        "settings_command_not_in_path": "Каталог {path} не входит в PATH — команда dsh не будет найдена в новом терминале.",
        "command_dir_dialog_title": "Выберите каталог для команды dsh",
        "settings_runtime": "Runtime dsh",
        "settings_runtime_auto": "Авто (встроенный, если установлен)",
        "settings_runtime_bundled": "Только встроенный",
        "settings_runtime_system": "Системный",
        "settings_runtime_installed": "Встроенный runtime: dsh {version}, Node {node}, pnpm {pnpm}.",
        "settings_runtime_unavailable": "Встроенный runtime недоступен: {detail}",
        "settings_runtime_note": "Применяется при следующем запуске сервера или приложения.",
        "about_runtime_bundled": "Runtime: встроенный, dsh {version} (Node {node}, pnpm {pnpm})",
        "about_runtime_system": "Runtime: системный dsh {version} ({path})",
        "settings_update_channel": "Канал обновлений",
        "settings_channel_stable": "Стабильный (latest)",
        "settings_channel_nightly": "Ночной (nightly/next)",
        "settings_channel_note": "Ночной канал может содержать нестабильные сборки и включается только после подтверждения.",
        "settings_nightly_title": "Включить ночной канал?",
        "settings_nightly_text": "Ночные обновления могут быть нестабильными. Включить канал nightly?",
        "settings_channel_unavailable": "Канал {channel} недоступен в источнике обновлений: {detail}",
        "tray_open": "Открыть",
        "tray_quit": "Выйти",
        "tray_unavailable_title": "Трей недоступен",
        "ctx_undo": "Отменить",
        "ctx_redo": "Повторить",
        "ctx_cut": "Вырезать",
        "ctx_copy": "Копировать",
        "ctx_paste": "Вставить",
        "ctx_delete": "Удалить",
        "ctx_select_all": "Выделить всё",
        "probe_distributed_shell": "это Distributed Shell (пакет dsh), а не DeepSeek Harness",
        "probe_own_launcher": "это собственный launcher приложения",
        "update_manual_npx": "Не найден npx. Обновите вручную: npm install -g @deepseek-ai/dsh@latest",
        "update_manual_bun": "Не найден bun. Обновите вручную: bun add -g @deepseek-ai/dsh@latest",
        "update_manual_volta": "Не найден volta. Обновите вручную: volta install @deepseek-ai/dsh@latest",
        "update_manual_npm": "Не найден npm. Обновите вручную: npm install -g @deepseek-ai/dsh@latest",
        "update_manual_custom": "Автоматическое обновление работает для установок из npm (глобально или через npx), bun и volta. Установку в {path} обновите вручную: npm install -g @deepseek-ai/dsh@latest",
        "update_no_dsh": "dsh не найден.",
    },
    "en": {
        "app_summary": "DeepSeek Harness desktop application for Linux",
        "app_about_comment": "Starts a local dsh web server and shows its interface.",
        "menu_reload": "Reload page",
        "menu_restart": "Restart server",
        "menu_open_browser": "Open in browser",
        "menu_copy_url": "Copy address",
        "menu_zoom": "Zoom",
        "menu_zoom_in": "Zoom in",
        "menu_zoom_out": "Zoom out",
        "menu_zoom_reset": "Reset zoom",
        "menu_devtools": "Developer tools",
        "menu_install_runtime": "Install runtime from archive…",
        "runtime_install_title": "Install bundled runtime",
        "runtime_install_choose": "Choose a runtime archive (.tar.gz, .tar.xz, .zip)",
        "runtime_install_confirm": "Install runtime from file\n{path}?\nThe server will be stopped and restarted.",
        "runtime_install_success": "Bundled runtime updated: dsh {version}, Node {node}, pnpm {pnpm}.",
        "runtime_install_error": "Cannot install runtime: {detail}",
        "menu_settings": "Settings…",
        "menu_manage_command": "Manage dsh Command…",
        "menu_locate_dsh": "Locate dsh…",
        "menu_check_updates": "Check for updates",
        "menu_open_log": "Application log",
        "menu_about": "About",
        "menu_quit": "Quit",
        "tooltip_reload": "Reload page (Ctrl+R)",
        "tooltip_menu": "Application menu",
        "loading_title": "Starting DeepSeek Harness…",
        "loading_server": "Starting the local dsh web server.\nThe first launch may take up to a minute.",
        "loading_server_fallback": "Starting the local dsh web server.\nPort {port} is busy, so a random port is used; page data will be bound to the new address.",
        "loading_attach": "Connecting to an external dsh web server.",
        "loading_safe_mode": "Starting DeepSeek Harness with a clean profile (safe mode).",
        "error_title_default": "Error",
        "button_retry": "Retry",
        "button_locate": "Locate dsh…",
        "button_open_log": "Open log",
        "button_copy_details": "Copy details",
        "button_open_report": "Open report",
        "button_safe_mode": "Start with a clean profile",
        "button_close": "Close",
        "button_cancel": "Cancel",
        "button_later": "Later",
        "button_update": "Update",
        "button_ok": "OK",
        "button_save": "Save",
        "button_open": "Open",
        "button_choose": "Choose",
        "button_continue": "Continue",
        "button_install": "Install",
        "button_repair": "Repair",
        "button_remove": "Remove",
        "status_connecting": "Connecting…",
        "status_starting_server": "Starting server…",
        "status_loading_ui": "Loading interface…",
        "status_ready": "Ready",
        "status_dsh_not_found": "dsh not found",
        "status_start_failed": "Startup failed",
        "status_server_stopped": "Server stopped",
        "status_checking": "Checking for updates…",
        "status_check_in_progress": "A check is already running…",
        "status_updating": "Updating DeepSeek Harness to {version}…",
        "status_updated": "Updated to {version}",
        "status_update_failed": "Update failed",
        "status_load_failed": "Load failed",
        "status_webkit_crashed": "WebKit crashed",
        "status_address_copied": "Address copied",
        "status_safe_mode": "Safe mode",
        "status_details_copied": "Details copied",
        "safe_mode_badge": "safe mode",
        "update_bundled_info": "The bundled runtime is in use; update it by replacing the archive via “Install runtime from archive…”, not via global npm.\n\n{runtime}",
        "update_bar_text": "DeepSeek Harness {latest} is available (installed: {current}).",
        "update_button_busy": "Updating…",
        "update_check_title": "Check for updates",
        "update_check_no_update": "Up to date: installed {current}, registry {latest}.",
        "update_check_failed": "Could not check for updates: {error}",
        "update_check_no_version": "Could not determine the installed DeepSeek Harness version.",
        "update_check_attach": "The application is connected to an external dsh web server, so updating is unavailable.",
        "update_check_no_dsh": "Find the dsh executable first — use the «Locate dsh…» menu item.",
        "update_available_title": "DeepSeek Harness update available",
        "update_available_text": "Installed {current}, available {latest}.\nThe local dsh web server will be restarted after the update.",
        "update_command_label": "Update command:",
        "update_manual_title": "Manual update",
        "update_failed_title": "Could not update DeepSeek Harness",
        "update_failed_text": "The command exited with code {code}. See the application log for details.",
        "update_version_mismatch": "After the update the installed version is {actual}, expected {expected}.",
        "update_timeout": "The update timed out (20 minutes).",
        "err_network": "Network error while updating.",
        "err_space": "Not enough disk space for the update.",
        "err_permission": "Permission denied while updating the installed dsh.",
        "err_busy": "The resource is busy in another process; try again later.",
        "err_missing_command": "The update command was not found.",
        "err_version_mismatch": "The installed dsh version did not match the target after updating.",
        "err_unknown": "Unknown update error.",
        "error_missing_dsh_title": "DeepSeek Harness dsh not found",
        "error_missing_dsh_message": "Install the CLI with npm install -g @deepseek-ai/dsh or point to it manually.",
        "error_start_title": "Could not start DeepSeek Harness",
        "error_exit_after_ready": "The server stopped unexpectedly",
        "error_exit_after_ready_message": "The dsh web process exited with code {code}. Restart the server to continue.",
        "error_exited_before_ready": "The dsh web server exited with code {code} before becoming ready.",
        "error_timeout": "The dsh web server did not report an address within 180 seconds.",
        "error_bad_url": "The server returned an invalid address. Only the loopback address http://127.0.0.1, localhost or [::1] is allowed.",
        "error_port_busy_title": "Port already in use",
        "error_port_busy_message": "Another dsh instance is already running (EADDRINUSE). Close it or use --attach with the running server address.",
        "error_load_title": "Could not open the page",
        "error_load_message": "Address: {uri}\n{detail}\n\nIf the server has already stopped, click «Retry».",
        "error_web_process_title": "Web content process crashed",
        "error_web_process_message": "WebKit stopped responding. The dsh web server is still running — click «Retry» to reopen the interface.",
        "error_unknown_title": "Error",
        "error_spawn_failed": "Could not start «{command}»: {error}",
        "file_chooser_title": "Choose files",
        "download_title": "Save file",
        "download_symlink_error": "A file cannot be saved over a symbolic link. Choose another name.",
        "about_comment": "Starts a local dsh web server and shows its interface.",
        "about_website": "GitHub",
        "command_dialog_title": "Manage dsh Command",
        "command_status_installed": "The dsh command is installed by this application.",
        "command_status_broken": "The dsh command link is broken or points to an unavailable launcher.",
        "command_status_not_installed": "The dsh command is not installed by this application.",
        "command_location": "Command path: {path}",
        "command_launcher": "Launcher: {path}",
        "command_selected": "Current dsh command in PATH: {path}",
        "command_shadowed": "Another dsh command is in PATH and may shadow ours.",
        "command_selection_unknown": "Could not reliably determine the dsh command in PATH.",
        "command_switch_title": "Another dsh command is already in use",
        "command_switch_message": "{selected}\n\nInstall our command anyway? The previous entry will be kept as a backup.",
        "command_preserve": "The previous command will be kept as a backup.",
        "command_no_selection": "No other dsh command was found in PATH.",
        "command_installed": "Command installed. Open a new terminal for the PATH changes to take effect.",
        "command_removed": "Command removed.",
        "command_restored": "The previous command was restored.",
        "command_kept": "The previous command was kept as a backup.",
        "command_backup_kept": "Previous command backup: {path}",
        "command_shadowed_after": "The command in PATH is still shadowed: {path}",
        "command_failed": "Could not change the dsh command.",
        "command_stale": "The dsh command changed after confirmation. Repeat the operation.",
        "command_ownership": "The file belongs to another program or is damaged.",
        "command_busy": "Another command operation is already running.",
        "command_error": "Command management error: {error}",
        "command_launcher_unavailable": "the application launcher is unavailable",
        "command_new_terminal": "Open a new terminal for the PATH changes to take effect.",
        "command_not_installed_app": "Command management is only available for an installed application.",
        "update_channel_label": "Update channel",
        "settings_title": "Settings",
        "settings_tray": "Close window to tray",
        "settings_tray_unavailable": "Tray unavailable: AppIndicator is not installed (libayatana-appindicator3).",
        "settings_language": "Interface language",
        "settings_language_auto": "Auto (system)",
        "settings_language_ru": "Русский",
        "settings_language_en": "English",
        "settings_language_note": "The interface language will apply after the application restarts.",
        "settings_apply": "Apply",
        "settings_command_dir": "dsh command directory",
        "settings_command_choose": "Choose…",
        "settings_command_reset": "Default",
        "settings_command_default": "Default: {path}",
        "settings_command_not_in_path": "Directory {path} is not in PATH — the dsh command will not be found in a new terminal.",
        "command_dir_dialog_title": "Choose the dsh command directory",
        "settings_runtime": "dsh runtime",
        "settings_runtime_auto": "Auto (bundled when installed)",
        "settings_runtime_bundled": "Bundled only",
        "settings_runtime_system": "System",
        "settings_runtime_installed": "Bundled runtime: dsh {version}, Node {node}, pnpm {pnpm}.",
        "settings_runtime_unavailable": "Bundled runtime is unavailable: {detail}",
        "settings_runtime_note": "Applies on the next server or application start.",
        "about_runtime_bundled": "Runtime: bundled, dsh {version} (Node {node}, pnpm {pnpm})",
        "about_runtime_system": "Runtime: system dsh {version} ({path})",
        "settings_update_channel": "Update channel",
        "settings_channel_stable": "Stable (latest)",
        "settings_channel_nightly": "Nightly (nightly/next)",
        "settings_channel_note": "The nightly channel may contain unstable builds and requires explicit confirmation.",
        "settings_nightly_title": "Enable nightly channel?",
        "settings_nightly_text": "Nightly updates may be unstable. Enable the nightly channel?",
        "settings_channel_unavailable": "Channel {channel} is unavailable in the update source: {detail}",
        "tray_open": "Open",
        "tray_quit": "Quit",
        "tray_unavailable_title": "Tray unavailable",
        "ctx_undo": "Undo",
        "ctx_redo": "Redo",
        "ctx_cut": "Cut",
        "ctx_copy": "Copy",
        "ctx_paste": "Paste",
        "ctx_delete": "Delete",
        "ctx_select_all": "Select all",
        "probe_distributed_shell": "this is Distributed Shell (the dsh package), not DeepSeek Harness",
        "probe_own_launcher": "this is the application's own launcher",
        "update_manual_npx": "npx was not found. Update manually: npm install -g @deepseek-ai/dsh@latest",
        "update_manual_bun": "bun was not found. Update manually: bun add -g @deepseek-ai/dsh@latest",
        "update_manual_volta": "volta was not found. Update manually: volta install @deepseek-ai/dsh@latest",
        "update_manual_npm": "npm was not found. Update manually: npm install -g @deepseek-ai/dsh@latest",
        "update_manual_custom": "Automatic updates support npm (global or npx), bun and volta installations. Update {path} manually: npm install -g @deepseek-ai/dsh@latest",
        "update_no_dsh": "dsh was not found.",
    },
}


def redact_sensitive(text: str) -> str:
    """Hide credentials in query strings before they reach logs or the UI."""
    if not text:
        return ""
    return SENSITIVE_QUERY_RE.sub(r"\1***", text)


def detect_system_locale(env: Optional[dict] = None) -> str:
    env = os.environ if env is None else env
    for name in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        value = env.get(name) or ""
        for part in value.split(":"):
            normalized = part.split(".")[0].split("@")[0].lower()
            if normalized.startswith("ru"):
                return "ru"
            if normalized.startswith("en"):
                return "en"
    return "en"


def resolve_locale(value: Optional[str]) -> str:
    if value in ("ru", "en"):
        return value
    return detect_system_locale()


def set_locale(value: Optional[str]) -> str:
    global CURRENT_LOCALE
    CURRENT_LOCALE = resolve_locale(value)
    return CURRENT_LOCALE


def tr(key: str, **values: object) -> str:
    table = STRINGS.get(CURRENT_LOCALE) or STRINGS["en"]
    template = table.get(key) or STRINGS["en"].get(key) or key
    try:
        return template.format(**values) if values else template
    except (KeyError, ValueError):
        return template


def validate_ready_url(url: str) -> Optional[str]:
    """Return the URL when it is a plain loopback HTTP(S) launch URL."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        _ = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if host not in ("127.0.0.1", "localhost", "::1"):
        return None
    return url


def sanitize_filename(name: str) -> str:
    """Keep only a safe basename for a downloaded file."""
    value = (name or "").replace("\\", "/")
    value = value.rsplit("/", 1)[-1]
    value = "".join(ch for ch in value if ch >= " " and ch != "\x7f")
    value = value.strip(" .")
    if not value:
        return "download"
    if len(value.encode("utf-8")) > 240:
        encoded = value.encode("utf-8")[:240]
        value = encoded.decode("utf-8", "ignore")
    return value or "download"


def valid_update_channel(value: object) -> str:
    return value if isinstance(value, str) and value in UPDATE_CHANNEL_TAGS else "stable"


def clipboard_paste_script(
    image: bytes,
    text: str = "",
    filename: str = "pasted-image.png",
) -> str:
    payload = base64.b64encode(image).decode("ascii")
    return (
        CLIPBOARD_PASTE_JS.replace("__PAYLOAD__", json.dumps(payload))
        .replace("__FILENAME__", json.dumps(filename))
        .replace("__TEXT__", json.dumps(text))
    )


def path_contains_directory(path_value: str, directory: Path) -> bool:
    """True when one PATH entry names the same directory after normalization."""
    if not path_value:
        return False
    target = os.path.normpath(str(Path(directory).expanduser()))
    for entry in path_value.split(os.pathsep):
        if not entry:
            continue
        if os.path.normpath(os.path.expanduser(entry)) == target:
            return True
    return False


def next_update_delay(
    previous_base: float,
    failed: bool,
    config: dict,
    rng: Optional[Callable[[], float]] = None,
) -> tuple[float, int]:
    """Return the next backoff base and a jittered delay in whole seconds."""
    interval = max(1.0, float(config.get("interval_seconds", UPDATE_DEFAULT_INTERVAL_SECONDS)))
    max_backoff = max(interval, float(config.get("max_backoff_seconds", UPDATE_DEFAULT_MAX_BACKOFF_SECONDS)))
    jitter = max(0.0, min(1.0, float(config.get("jitter", UPDATE_DEFAULT_JITTER))))
    base = min(max_backoff, previous_base * 2) if failed else interval
    base = max(interval, base)
    lower = max(1.0, base * (1.0 - jitter))
    upper = min(max_backoff, base * (1.0 + jitter))
    if upper < lower:
        upper = lower
    sampler = random.random if rng is None else rng
    delay = int(round(lower + (upper - lower) * sampler()))
    return base, max(1, delay)


def resolve_update_config(settings: "Settings", env: Optional[dict] = None) -> tuple[dict, list[str]]:
    """Read validated update schedule settings with environment overrides."""
    env = os.environ if env is None else env
    stored = settings.updates if isinstance(settings.updates, dict) else {}
    interval = stored.get("interval_seconds", UPDATE_DEFAULT_INTERVAL_SECONDS)
    max_backoff = stored.get("max_backoff_seconds", UPDATE_DEFAULT_MAX_BACKOFF_SECONDS)
    jitter = stored.get("jitter", UPDATE_DEFAULT_JITTER)
    notes: list[str] = []

    def _read_int(name: str, value: object, fallback: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return fallback
        return parsed

    def _read_float(name: str, value: object, fallback: float) -> float:
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return fallback
        return parsed

    env_interval = env.get("DSH_DESKTOP_UPDATE_CHECK_INTERVAL_SECONDS")
    if env_interval is not None:
        parsed = _read_int("interval", env_interval, 0)
        if parsed >= 1:
            interval = parsed
        else:
            notes.append(f"invalid DSH_DESKTOP_UPDATE_CHECK_INTERVAL_SECONDS={env_interval!r}")
    env_backoff = env.get("DSH_DESKTOP_UPDATE_CHECK_MAX_BACKOFF_SECONDS")
    if env_backoff is not None:
        parsed = _read_int("backoff", env_backoff, 0)
        if parsed >= 1:
            max_backoff = parsed
        else:
            notes.append(f"invalid DSH_DESKTOP_UPDATE_CHECK_MAX_BACKOFF_SECONDS={env_backoff!r}")
    env_jitter = env.get("DSH_DESKTOP_UPDATE_CHECK_JITTER")
    if env_jitter is not None:
        try:
            parsed_jitter = float(env_jitter)
        except (TypeError, ValueError):
            parsed_jitter = -1.0
        if 0.0 <= parsed_jitter <= 1.0:
            jitter = parsed_jitter
        else:
            notes.append(f"invalid DSH_DESKTOP_UPDATE_CHECK_JITTER={env_jitter!r}")
    try:
        interval = int(interval)
        max_backoff = int(max_backoff)
        jitter = float(jitter)
    except (TypeError, ValueError):
        interval = UPDATE_DEFAULT_INTERVAL_SECONDS
        max_backoff = UPDATE_DEFAULT_MAX_BACKOFF_SECONDS
        jitter = UPDATE_DEFAULT_JITTER
    if interval < 60:
        notes.append("update interval was below 60 seconds; using default")
        interval = UPDATE_DEFAULT_INTERVAL_SECONDS
    if max_backoff < interval:
        notes.append("update max backoff was below interval; using interval")
        max_backoff = interval
    if not 0.0 <= jitter <= 1.0:
        jitter = UPDATE_DEFAULT_JITTER
    return (
        {
            "auto_check": bool(stored.get("auto_check", True)),
            "interval_seconds": interval,
            "max_backoff_seconds": max_backoff,
            "jitter": jitter,
            "channel": valid_update_channel(stored.get("channel")),
        },
        notes,
    )


def classify_update_error(operation: str, message: str) -> str:
    text = (message or "").lower()
    if "version-mismatch" in text:
        return "version-mismatch"
    if any(item in text for item in ("enospc", "no space left", "not enough space")):
        return "space"
    if any(
        item in text
        for item in (
            "eacces",
            "eperm",
            "permission denied",
            "operation not permitted",
            "access is denied",
        )
    ):
        return "permission"
    if any(item in text for item in ("ebusy", "resource temporarily unavailable", "is busy")):
        return "busy"
    if any(
        item in text
        for item in (
            "command not found",
            "not found",
            "no such file or directory",
            "enoent",
        )
    ) and not any(
        item in text
        for item in (
            "name or service not known",
            "temporary failure in name resolution",
            "getaddrinfo",
        )
    ):
        return "missing-command"
    if any(
        item in text
        for item in (
            "timed out",
            "timeout",
            "urlopen error",
            "name or service not known",
            "temporary failure in name resolution",
            "connection refused",
            "connection reset",
            "network is unreachable",
            "err_internet_disconnected",
            "err_name_not_resolved",
            "err_connection",
            "ssl",
        )
    ):
        return "network"
    return "unknown"


def update_error_summary(code: str) -> str:
    return tr(
        {
            "network": "err_network",
            "space": "err_space",
            "permission": "err_permission",
            "busy": "err_busy",
            "missing-command": "err_missing_command",
            "version-mismatch": "err_version_mismatch",
            "unknown": "err_unknown",
        }.get(code, "err_unknown")
    )

try:  # PyGObject >= 3.50 exposes GLibUnix.signal_add
    try:
        gi.require_version("GLibUnix", "2.0")
    except ValueError:
        pass
    from gi.repository import GLibUnix

    _SIGNAL_ADD = GLibUnix.signal_add
except (ImportError, AttributeError):  # pragma: no cover - old PyGObject
    _SIGNAL_ADD = None


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def log(message: str) -> None:
    """Append one redacted line to the state log and mirror it when asked."""
    safe_message = redact_sensitive(str(message))
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {safe_message}"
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


def read_log_tail(max_lines: int = 40, max_bytes: int = CRASH_TAIL_BYTES) -> str:
    """Read the end of app.log without leaking tokens."""
    try:
        with open(LOG_FILE, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            data = handle.read()
        text = data.decode("utf-8", "replace")
    except OSError:
        return ""
    lines = text.splitlines()
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    return redact_sensitive("\n".join(lines))


def _session_facts() -> dict:
    return {
        "desktop": (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "")[:120],
        "sessionType": (os.environ.get("XDG_SESSION_TYPE") or "")[:20],
    }


def crash_report_payload(
    kind: str,
    message: str,
    *,
    command: Optional[list[str]] = None,
    exit_code: Optional[int] = None,
    signal_name: Optional[str] = None,
    phase: str = "running",
    log_tail: str = "",
    dsh_version: Optional[str] = None,
    session: Optional[dict] = None,
    now: Optional[datetime] = None,
) -> dict:
    timestamp = now if now is not None else datetime.now().astimezone()
    tail = redact_sensitive(log_tail or "")
    encoded = tail.encode("utf-8")
    if len(encoded) > CRASH_TAIL_BYTES:
        tail = encoded[-CRASH_TAIL_BYTES:].decode("utf-8", "ignore")
    payload = {
        "schemaVersion": 1,
        "time": timestamp.isoformat(timespec="seconds"),
        "appVersion": APP_VERSION,
        "phase": phase,
        "kind": kind,
        "message": redact_sensitive(str(message))[:4000],
        "dshVersion": dsh_version,
        "command": [redact_sensitive(str(part)) for part in (command or [])],
        "exitCode": exit_code,
        "signal": signal_name,
        "session": session if session is not None else _session_facts(),
        "logTail": tail,
    }
    return payload


def _write_private_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except Exception:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def prune_crash_reports(directory: Path, keep: int = CRASH_KEEP) -> None:
    try:
        entries = [item for item in directory.iterdir() if item.is_file() and item.suffix == ".json"]
    except OSError:
        return
    entries.sort(key=lambda item: item.stat().st_mtime if item.exists() else 0, reverse=True)
    for item in entries[keep:]:
        try:
            item.unlink()
        except OSError:
            pass


def write_crash_report(
    kind: str,
    message: str,
    *,
    command: Optional[list[str]] = None,
    exit_code: Optional[int] = None,
    signal_name: Optional[str] = None,
    phase: str = "running",
    log_tail: str = "",
    dsh_version: Optional[str] = None,
    directory: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> Optional[Path]:
    """Persist a bounded, redacted crash report; return its path or None."""
    target_dir = Path(directory) if directory is not None else CRASH_DIR
    payload = crash_report_payload(
        kind,
        message,
        command=command,
        exit_code=exit_code,
        signal_name=signal_name,
        phase=phase,
        log_tail=log_tail,
        dsh_version=dsh_version,
        now=now,
    )
    timestamp = (now if now is not None else datetime.now()).strftime("%Y%m%d-%H%M%S-%f")
    target = target_dir / f"{timestamp}-{os.getpid()}.json"
    try:
        _write_private_json(target, payload)
        prune_crash_reports(target_dir)
        return target
    except OSError as exc:
        log(f"crash report could not be written: {exc}")
        return None


class UpdateJournal:
    """Bounded JSONL journal of update phases with fixed, non-secret fields."""

    ALLOWED_FIELDS = {
        "phase",
        "operation",
        "channel",
        "currentVersion",
        "targetVersion",
        "percent",
        "errorCode",
    }

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path is not None else UPDATE_JOURNAL_FILE
        self.sequence = 0
        self.disabled = False

    def append(self, event: str, **fields: object) -> None:
        if self.disabled:
            return
        record: dict = {
            "schemaVersion": 1,
            "sequence": self.sequence,
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "pid": os.getpid(),
            "appVersion": APP_VERSION,
            "event": event,
        }
        for key, value in fields.items():
            if key not in self.ALLOWED_FIELDS or value is None:
                continue
            record[key] = value
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                size = self.path.stat().st_size
            except OSError:
                size = 0
            if size + len(line.encode("utf-8")) > UPDATE_JOURNAL_MAX_BYTES:
                backup = self.path.with_name(self.path.name + ".1")
                try:
                    os.replace(self.path, backup)
                except OSError:
                    pass
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
        except OSError as exc:
            self.disabled = True
            log(f"update journal disabled: {exc}")
        self.sequence += 1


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
    global _LOGIN_PATH_CACHE
    if _LOGIN_PATH_CACHE is not None:
        return _LOGIN_PATH_CACHE[0]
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
        _LOGIN_PATH_CACHE = (None, [])
        return None
    path = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    _LOGIN_PATH_CACHE = (path or None, path.split(os.pathsep) if path else [])
    return path or None


def dsh_environment(command: Optional[list[str]] = None) -> dict:
    """Environment for running dsh and its launchers with a usable Node.

    A GUI-launched process often inherits a PATH where /usr/bin/node is an
    old system Node.  The dsh shim uses ``#!/usr/bin/env node``; prefer the
    node beside the selected dsh, then login-shell directories and known nvm
    / volta installations before the ambient PATH.
    """
    env = os.environ.copy()
    entries: list[str] = []

    def add(value: Optional[str]) -> None:
        if value and value not in entries:
            entries.append(value)

    if command:
        executable = Path(command[0]).expanduser()
        add(str(executable.parent))
    login_path = _login_shell_path()
    if login_path:
        for entry in login_path.split(os.pathsep):
            add(entry)
    node_bins: list[tuple[tuple[int, ...], str]] = []
    for candidate in Path.home().glob(".nvm/versions/node/*/bin"):
        numbers = tuple(int(part) for part in re.findall(r"\d+", candidate.parent.name))
        node_bins.append((numbers, str(candidate)))
    for candidate in (
        Path.home() / ".volta" / "bin",
        Path.home() / ".bun" / "bin",
        Path.home() / ".asdf" / "shims",
    ):
        if candidate.is_dir():
            node_bins.append(((), str(candidate)))
    for _, directory in sorted(node_bins, reverse=True):
        add(directory)
    for entry in env.get("PATH", "").split(os.pathsep):
        add(entry)
    env["PATH"] = os.pathsep.join(entries)
    return env


def bundled_runtime_dir() -> Path:
    value = os.environ.get("DSH_DESKTOP_RUNTIME_DIR")
    if value:
        candidate = Path(value).expanduser()
        return candidate if candidate.is_absolute() else Path.cwd() / candidate
    return PKG_DIR / "runtime"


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
            env=dsh_environment(command),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    output = (result.stdout + result.stderr).strip()
    first_line = output.splitlines()[0].strip() if output else f"код возврата {result.returncode}"
    lowered = output.lower()
    if "distributed shell" in lowered or "dancer's shell" in lowered:
        return False, tr("probe_distributed_shell")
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
    path_entries = (os.environ.get("PATH", "") + os.pathsep + (_login_shell_path() or "")).split(
        os.pathsep
    )
    for entry in path_entries:
        if entry:
            candidates.append([str(Path(entry) / "dsh")])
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


def _is_own_launcher(path: str) -> bool:
    """True for our managed ``dsh`` launcher (avoid probing it recursively)."""
    try:
        candidate = Path(path).expanduser()
        launcher = (PKG_DIR / "bin" / "dsh").resolve()
        if candidate.resolve() == launcher or candidate == (PKG_DIR / "bin" / "dsh"):
            return True
    except OSError:
        return False
    return False


def resolve_dsh_command(
    explicit: Optional[list[str]],
    saved: Optional[list[str]],
    *,
    runtime_dir: Optional[Path] = None,
    runtime_mode: str = "auto",
) -> tuple[Optional[list[str]], list[str]]:
    """Locate and validate the dsh executable; return it plus rejection notes."""
    notes: list[str] = []
    configured: list[tuple[str, Optional[list[str]]]] = []
    if explicit:
        configured.append(("explicit", explicit))
    env_spec = os.environ.get("DSH_DESKTOP_DSH")
    if env_spec:
        try:
            configured.append(("env", shlex.split(env_spec)))
        except ValueError as exc:
            notes.append(f"DSH_DESKTOP_DSH — {exc}")
    if saved:
        configured.append(("saved", saved))
    for source, spec in configured:
        if not spec:
            continue
        key = " ".join(spec)
        if _is_own_launcher(spec[0]):
            notes.append(f"{key} — {tr('probe_own_launcher')}")
            continue
        ok, detail = probe_dsh(list(spec))
        if ok:
            log(f"accepted dsh candidate ({source}) {key} ({detail})")
            return list(spec), notes
        log(f"rejected dsh candidate ({source}) {key}: {detail}")
        notes.append(f"{key} — {detail}")

    runtime_mode = runtime_manager.valid_runtime_mode(runtime_mode)
    if runtime_mode != "system" and runtime_dir is not None:
        bundled = Path(runtime_dir).expanduser()
        manifest_path = bundled / runtime_manager.RUNTIME_FILE
        if manifest_path.is_file():
            ok, detail, manifest = runtime_manager.inspect_runtime(bundled, full=False)
            if ok:
                wrapper = bundled / "bin" / "dsh"
                if wrapper.is_file() and os.access(wrapper, os.X_OK):
                    probe = probe_dsh([str(wrapper)])
                    if probe[0]:
                        version = ""
                        if isinstance(manifest, dict):
                            release = manifest.get("release", {})
                            if isinstance(release, dict):
                                version = str(release.get("version", ""))
                        log(f"using bundled runtime dsh {version} ({bundled})")
                        return [str(wrapper)], notes
                    notes.append(f"bundled runtime: {probe[1]}")
                else:
                    notes.append(f"bundled runtime: {wrapper} is unavailable")
            else:
                notes.append(f"bundled runtime: {detail}")
        elif runtime_mode == "bundled":
            notes.append(f"bundled runtime: {manifest_path} not found")
        if runtime_mode == "bundled":
            return None, notes

    seen: set[str] = set()
    for command in _dsh_candidates():
        key = " ".join(command)
        if key in seen:
            continue
        seen.add(key)
        if _is_own_launcher(command[0]):
            continue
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


def semver_key(version: str) -> Optional[tuple]:
    """Sortable key for a semver version, with prereleases below releases."""
    match = SEMVER_RE.match(version or "")
    if match is None:
        return None
    major, minor, patch = (int(match.group(index)) for index in (1, 2, 3))
    prerelease = match.group(4)
    if prerelease is None:
        pre_key: tuple = (1, ())
    else:
        identifiers = []
        for part in prerelease.split("."):
            if part.isdigit():
                identifiers.append((0, int(part), ""))
            else:
                identifiers.append((1, 0, part))
        pre_key = (0, tuple(identifiers))
    return (major, minor, patch, pre_key)


def is_newer_version(candidate: str, current: str) -> bool:
    """True when candidate is a strictly newer semver than current."""
    candidate_key = semver_key(candidate)
    current_key = semver_key(current)
    if candidate_key is None or current_key is None:
        return False
    return candidate_key > current_key


def read_dsh_version(command: list[str]) -> Optional[str]:
    """Return the installed dsh version, or None when it cannot be read."""
    ok, detail = probe_dsh(command)
    if not ok:
        return None
    match = DSH_VERSION_RE.search(detail)
    return match.group(0) if match else None


def fetch_latest_dsh_version(
    timeout: float = 8.0,
    channel: str = "stable",
) -> tuple[Optional[str], Optional[str]]:
    """Ask the npm registry for the version of the selected dist-tag channel."""
    channel = valid_update_channel(channel)
    tags = UPDATE_CHANNEL_TAGS[channel]
    last_error: Optional[str] = None
    for tag in tags:
        request = Request(
            f"{DSH_REGISTRY_BASE_URL}/{tag}",
            headers={
                "Accept": "application/json",
                "User-Agent": f"dsh-desktop/{APP_VERSION}",
            },
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                payload = json.load(response)
        except HTTPError as exc:
            if exc.code == 404:
                last_error = f"dist-tag {tag} not found"
                continue
            return None, str(exc)
        except (OSError, ValueError) as exc:
            return None, str(exc)
        version = payload.get("version") if isinstance(payload, dict) else None
        if not isinstance(version, str) or not DSH_VERSION_RE.search(version):
            return None, "реестр npm вернул неожиданный ответ"
        return version, None
    return None, f"канал {channel} недоступен в npm-реестре ({last_error or 'no dist-tag'})"


def find_tool(name: str) -> Optional[str]:
    """Locate a command in PATH, falling back to the login shell PATH."""
    found = shutil.which(name)
    if found:
        return found
    login_path = _login_shell_path()
    if login_path:
        found = shutil.which(name, path=login_path)
        if found:
            return found
    return None


def node_prefix_for_path(path: str) -> Optional[Path]:
    """Return the Node installation prefix for a path under lib/node_modules."""
    try:
        resolved = Path(path).expanduser().resolve()
    except OSError:
        resolved = Path(path).expanduser()
    parts = resolved.parts
    for index in range(len(parts) - 2):
        if parts[index] == "lib" and parts[index + 1] == "node_modules":
            return Path(*parts[:index])
    return None


def npm_global_root(npm: str) -> Optional[Path]:
    """Directory that holds the global node_modules tree of this npm."""
    try:
        result = subprocess.run(
            [npm, "root", "-g"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            env=dsh_environment([npm]),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    output = result.stdout.strip()
    if not output:
        return None
    return Path(output.splitlines()[-1])


def build_update_command(
    command: Optional[list[str]],
    target_version: str,
) -> tuple[Optional[list[str]], str]:
    """Return the argv that updates the dsh installation this app is using.

    The second value is a human-readable explanation when no safe automatic
    update is possible (custom/local install) or a required tool is missing.
    """
    if not command:
        return None, tr("update_no_dsh")
    package = f"{DSH_PACKAGE}@{target_version}"
    exe = Path(command[0]).expanduser()
    try:
        resolved = exe.resolve()
    except OSError:
        resolved = exe
    parts = resolved.parts

    prefix = node_prefix_for_path(resolved)

    if "_npx" in parts and "node_modules" in parts:
        # Running npx for the target version downloads it into a fresh cache
        # directory instead of rewriting the cache the app is running from.
        npx_candidates: list[str] = []
        if prefix is not None:
            npx_candidates.append(str(prefix / "bin" / "npx"))
        found_npx = find_tool("npx")
        if found_npx:
            npx_candidates.append(found_npx)
        for npx in npx_candidates:
            npx_path = Path(npx)
            if npx_path.is_file() and os.access(npx_path, os.X_OK):
                return [npx, "-y", package, "--version"], ""
        return None, tr("update_manual_npx")

    if ".bun" in parts:
        bun = find_tool("bun")
        if bun is None:
            return None, tr("update_manual_bun")
        return [bun, "add", "-g", package], ""

    if ".volta" in parts:
        volta = find_tool("volta")
        if volta is None:
            return None, tr("update_manual_volta")
        return [volta, "install", package], ""

    npm_candidates: list[str] = []
    if prefix is not None:
        npm_candidates.append(str(prefix / "bin" / "npm"))
    found_npm = find_tool("npm")
    if found_npm and found_npm not in npm_candidates:
        npm_candidates.append(found_npm)
    saw_npm = False
    for npm in npm_candidates:
        npm_path = Path(npm)
        if not (npm_path.is_file() and os.access(npm_path, os.X_OK)):
            continue
        saw_npm = True
        global_root = npm_global_root(npm)
        if global_root is not None and global_root in resolved.parents:
            return [npm, "install", "-g", package], ""
    if not saw_npm:
        return None, tr("update_manual_npm")
    return None, tr("update_manual_custom", path=resolved)


def find_updated_npx_command(target_version: str) -> Optional[list[str]]:
    """Locate the npx cache copy of dsh that npx just installed."""
    candidates = sorted(
        Path.home().glob(".npm/_npx/*/node_modules/.bin/dsh"),
        key=lambda path: path.stat().st_mtime if path.exists() else 0,
        reverse=True,
    )
    fallback: Optional[list[str]] = None
    for path in candidates:
        if not (path.is_file() and os.access(path, os.X_OK)):
            continue
        command = [str(path)]
        if fallback is None:
            fallback = command
        if read_dsh_version(command) == target_version:
            return command
    return fallback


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
    locale: str = "auto"
    updates: dict = field(
        default_factory=lambda: {
            "auto_check": True,
            "interval_seconds": UPDATE_DEFAULT_INTERVAL_SECONDS,
            "max_backoff_seconds": UPDATE_DEFAULT_MAX_BACKOFF_SECONDS,
            "jitter": UPDATE_DEFAULT_JITTER,
            "channel": "stable",
        }
    )
    command: dict = field(default_factory=lambda: {"directory": None})
    close_to_tray: bool = False
    runtime_mode: str = "auto"
    version: int = 2
    extra: dict = field(default_factory=dict)

    @classmethod
    def load(cls) -> "Settings":
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        command = data.get("dsh_command")
        if not (isinstance(command, list) and all(isinstance(part, str) for part in command)):
            command = None
        port = data.get("preferred_port")
        if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
            port = 3080
        window = data.get("window") if isinstance(data.get("window"), dict) else {}
        locale = data.get("locale")
        if locale not in ("auto", "ru", "en"):
            locale = "auto"
        updates = {
            "auto_check": True,
            "interval_seconds": UPDATE_DEFAULT_INTERVAL_SECONDS,
            "max_backoff_seconds": UPDATE_DEFAULT_MAX_BACKOFF_SECONDS,
            "jitter": UPDATE_DEFAULT_JITTER,
            "channel": "stable",
        }
        raw_updates = data.get("updates")
        if isinstance(raw_updates, dict):
            if isinstance(raw_updates.get("auto_check"), bool):
                updates["auto_check"] = raw_updates["auto_check"]
            interval = raw_updates.get("interval_seconds")
            if isinstance(interval, int) and not isinstance(interval, bool) and interval >= 60:
                updates["interval_seconds"] = interval
            max_backoff = raw_updates.get("max_backoff_seconds")
            if isinstance(max_backoff, int) and not isinstance(max_backoff, bool) and max_backoff >= 60:
                updates["max_backoff_seconds"] = max_backoff
            jitter = raw_updates.get("jitter")
            if isinstance(jitter, (int, float)) and not isinstance(jitter, bool) and 0.0 <= float(jitter) <= 1.0:
                updates["jitter"] = float(jitter)
            channel = raw_updates.get("channel")
            if isinstance(channel, str) and channel in UPDATE_CHANNEL_TAGS:
                updates["channel"] = channel
            if updates["max_backoff_seconds"] < updates["interval_seconds"]:
                updates["max_backoff_seconds"] = updates["interval_seconds"]
        runtime_mode = runtime_manager.valid_runtime_mode(data.get("runtime_mode"))
        raw_command = data.get("command")
        command_settings = {"directory": None}
        if isinstance(raw_command, dict):
            directory = raw_command.get("directory")
            if isinstance(directory, str) and directory.startswith("/"):
                command_settings["directory"] = directory
        known = {
            "dsh_command",
            "preferred_port",
            "devtools",
            "window",
            "locale",
            "updates",
            "command",
            "close_to_tray",
            "runtime_mode",
            "version",
        }
        extra = {key: value for key, value in data.items() if key not in known}
        return cls(
            dsh_command=command,
            preferred_port=port,
            devtools=bool(data.get("devtools")),
            window=window,
            locale=locale,
            updates=updates,
            command=command_settings,
            close_to_tray=bool(data.get("close_to_tray", False)),
            runtime_mode=runtime_mode,
            version=2,
            extra=extra,
        )

    def save(self) -> None:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            payload = dict(self.extra)
            payload.update({
                "version": 2,
                "dsh_command": self.dsh_command,
                "preferred_port": self.preferred_port,
                "devtools": self.devtools,
                "window": self.window,
                "locale": self.locale,
                "updates": self.updates,
                "command": self.command,
                "close_to_tray": bool(self.close_to_tray),
                "runtime_mode": runtime_manager.valid_runtime_mode(self.runtime_mode),
            })
            tmp = SETTINGS_FILE.with_name(f"{SETTINGS_FILE.name}.{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            os.replace(tmp, SETTINGS_FILE)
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
    manage_command: Optional[str] = None
    expected: Optional[str] = None
    command_dir: Optional[str] = None
    print_crash_dir: bool = False
    verify_runtime: bool = False
    install_runtime: Optional[str] = None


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
    parser.add_argument(
        "--manage-command",
        choices=("inspect", "install", "repair", "remove"),
        help="управлять командой dsh в PATH без запуска графического интерфейса",
    )
    parser.add_argument("--expected", metavar="FINGERPRINT", help="ожидаемый fingerprint для --manage-command", )
    parser.add_argument("--command-dir", metavar="DIR", help="каталог для управляемой команды dsh")
    parser.add_argument("--print-crash-dir", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--verify-runtime", action="store_true", help="проверить встроенный runtime и выйти")
    parser.add_argument("--install-runtime", metavar="PATH", help="атомарно установить/заменить встроенный runtime из каталога или архива")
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
        manage_command=args.manage_command,
        expected=args.expected,
        command_dir=args.command_dir,
        print_crash_dir=args.print_crash_dir,
        verify_runtime=args.verify_runtime,
        install_runtime=args.install_runtime,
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

    def __init__(
        self,
        command: list[str],
        port: int,
        extra_path: Optional[str] = None,
        *,
        safe_mode: bool = False,
    ) -> None:
        super().__init__()
        self.command = list(command)
        self.port = port
        self.extra_path = extra_path
        self.safe_mode = safe_mode
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._url: Optional[str] = None
        self._stopping = False
        self._ready = False
        self._finished = False
        self._timeout_id: Optional[int] = None
        self.tail: Deque[str] = deque(maxlen=200)
        self.failure_kind: Optional[str] = None
        self.exit_code: Optional[int] = None
        self.spawn_argv: list[str] = []

    # -- lifecycle ------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def url(self) -> Optional[str]:
        return self._url

    def build_argv(self) -> list[str]:
        """Arguments for one ``dsh web`` (or safe-profile) launch."""
        if self.safe_mode:
            return [
                *self.command,
                "--profile",
                SAFE_PROFILE,
                "--from-default-profile",
                "web",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--no-open",
            ]
        return [
            *self.command,
            "web",
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
            "--no-open",
        ]

    def start(self) -> None:
        if self._proc is not None:
            return
        env = dsh_environment(self.command)
        if self.extra_path:
            env["PATH"] = self.extra_path + os.pathsep + env.get("PATH", "")
        argv = self.build_argv()
        self.spawn_argv = list(argv)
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
            message = tr("error_spawn_failed", command=" ".join(argv), error=exc)
            GLib.idle_add(self._emit_failed, message, "spawn-failed")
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
            plain = ANSI_RE.sub("", raw.rstrip("\n"))
            line = redact_sensitive(plain)
            if not line.strip():
                continue
            self.tail.append(line)
            log("dsh: " + line)
            if self._url is None:
                match = URL_RE.search(plain)
                if match:
                    candidate = validate_ready_url(match.group(1))
                    if candidate is None:
                        self.failure_kind = "bad-url"
                        GLib.idle_add(self._emit_failed, tr("error_bad_url"), "bad-url")
                    else:
                        self._url = candidate
                        GLib.idle_add(self._emit_ready, self._url)
        code = proc.wait()
        self.exit_code = code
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

    def _emit_failed(self, message: str, kind: str = "startup") -> bool:
        if self._finished or self._stopping:
            return False
        self._finished = True
        if self.failure_kind is None:
            self.failure_kind = kind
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
            if self.failure_kind is None:
                self.failure_kind = "exited-before-ready"
            detail = "\n".join(list(self.tail)[-12:]).strip()
            message = tr("error_exited_before_ready", code=code)
            if detail:
                message += "\n\n" + detail
            self.emit("failed", message)
        else:
            self.emit("stopped", code)
        return False

    def _on_timeout(self) -> bool:
        self._timeout_id = None
        if not self._ready:
            if self.failure_kind is None:
                self.failure_kind = "timeout"
            detail = "\n".join(list(self.tail)[-12:]).strip()
            message = tr("error_timeout")
            if detail:
                message += "\n\n" + detail
            self._emit_failed(message, "timeout")
        return False


def load_indicator_module():
    """Return the optional AppIndicator GI module, or None when unavailable."""
    for name in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(name, "0.1")
            return importlib.import_module(f"gi.repository.{name}")
        except Exception:
            continue
    return None


def should_hide_to_tray(close_to_tray: bool, tray_available: bool, quitting: bool) -> bool:
    return bool(close_to_tray and tray_available and not quitting)


class DesktopTray:
    """Optional status icon backed by AppIndicator."""

    def __init__(self, app: "DesktopApp", module) -> None:
        self.app = app
        self.module = module
        self.indicator = None
        self.menu = None
        try:
            category = getattr(
                getattr(module, "IndicatorCategory", None), "APPLICATION_STATUS", 0
            )
            self.indicator = module.Indicator.new(APP_ID, "dsh-desktop", category)
            self.indicator.set_title(APP_NAME)
            if hasattr(self.indicator, "set_status"):
                self.indicator.set_status(
                    getattr(getattr(module, "IndicatorStatus", None), "ACTIVE", 0)
                )
            menu = Gtk.Menu()
            open_item = Gtk.MenuItem(label=tr("tray_open"))
            open_item.connect("activate", self._on_open)
            menu.append(open_item)
            quit_item = Gtk.MenuItem(label=tr("tray_quit"))
            quit_item.connect("activate", self._on_quit)
            menu.append(quit_item)
            menu.show_all()
            self.indicator.set_menu(menu)
            self.menu = menu
        except Exception as exc:
            log(f"tray unavailable: {exc}")
            self.dispose()

    def _on_open(self, *_args) -> None:
        self.app.focus_window()

    def _on_quit(self, *_args) -> None:
        self.app.quit_from_tray()

    def dispose(self) -> None:
        try:
            if self.indicator is not None and hasattr(self.indicator, "set_status"):
                self.indicator.set_status(
                    getattr(getattr(self.module, "IndicatorStatus", None), "PASSIVE", 0)
                )
        except Exception:
            pass
        self.indicator = None
        self.menu = None

    @property
    def active(self) -> bool:
        return self.indicator is not None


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
        self._update_bar: Optional[Gtk.InfoBar] = None
        self._update_label: Optional[Gtk.Label] = None
        self._update_button: Optional[Gtk.Button] = None
        self._available_update: Optional[tuple[str, str]] = None
        self._dismissed_update: Optional[str] = None
        self._update_config, update_notes = resolve_update_config(self.settings)
        for note in update_notes:
            log(f"update configuration: {note}")
        self._update_base_delay = float(self._update_config["interval_seconds"])
        self._update_timer: Optional[int] = None
        self._update_state = "idle"
        self._update_current_version: Optional[str] = None
        self._update_previous_command: Optional[list[str]] = None
        self._update_journal = UpdateJournal()
        self._update_journal.append("started")
        self._last_crash_report: Optional[Path] = None
        self._error_plain: tuple[str, str, str] = ("", "", "")
        self._safe_mode = False
        self._theme_manager = None
        self._download_timers: dict[int, int] = {}
        self._download_paths: dict[int, tuple[Path, bool]] = {}
        self._context_actions: list = []
        self._command_busy = False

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
        reload_button.set_tooltip_text(tr("tooltip_reload"))
        reload_button.connect("clicked", lambda *_: self.reload())
        header.pack_start(reload_button)
        self._reload_button = reload_button

        menu_button = Gtk.MenuButton()
        menu_button.set_image(Gtk.Image.new_from_icon_name("open-menu-symbolic", Gtk.IconSize.BUTTON))
        menu_button.set_tooltip_text(tr("tooltip_menu"))
        menu_button.set_menu_model(self.app.build_menu())
        header.pack_end(menu_button)

        self.set_titlebar(header)

        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._build_update_bar(container)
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

    def _build_update_bar(self, container: Gtk.Box) -> None:
        bar = Gtk.InfoBar()
        bar.set_message_type(Gtk.MessageType.INFO)
        bar.set_show_close_button(True)
        bar.set_revealed(False)

        self._update_label = Gtk.Label()
        self._update_label.set_line_wrap(True)
        self._update_label.set_xalign(0.0)
        self._update_label.set_margin_start(4)
        self._update_label.set_margin_end(4)
        bar.get_content_area().add(self._update_label)

        self._update_button = bar.add_button(tr("button_update"), UPDATE_RESPONSE_ID)
        self._update_button.get_style_context().add_class("suggested-action")
        bar.connect("response", self._on_update_bar_response)

        self._update_bar = bar
        container.pack_start(bar, False, False, 0)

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
        title.set_markup(
            f'<span size="x-large" weight="bold">{GLib.markup_escape_text(tr("loading_title"))}</span>'
        )
        box.pack_start(title, False, False, 0)
        self._loading_label = Gtk.Label(label=tr("loading_server"))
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
        self._error_title.set_markup(f"<b>{GLib.markup_escape_text(tr('error_title_default'))}</b>")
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
        retry = Gtk.Button(label=tr("button_retry"))
        retry.get_style_context().add_class("suggested-action")
        retry.connect("clicked", lambda *_: self.start_server())
        safe = Gtk.Button(label=tr("button_safe_mode"))
        safe.connect("clicked", lambda *_: self.start_server(safe_mode=True))
        locate = Gtk.Button(label=tr("button_locate"))
        locate.connect("clicked", lambda *_: self.app.locate_dsh(self))
        buttons.pack_start(retry, False, False, 0)
        buttons.pack_start(safe, False, False, 0)
        buttons.pack_start(locate, False, False, 0)
        box.pack_start(buttons, False, False, 0)

        secondary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        secondary.set_halign(Gtk.Align.CENTER)
        copy_details = Gtk.Button(label=tr("button_copy_details"))
        copy_details.connect("clicked", lambda *_: self.copy_error_details())
        open_log = Gtk.Button(label=tr("button_open_log"))
        open_log.connect("clicked", lambda *_: self.open_log())
        open_report = Gtk.Button(label=tr("button_open_report"))
        open_report.set_sensitive(False)
        open_report.connect("clicked", lambda *_: self.open_crash_report())
        self._error_report_button = open_report
        secondary.pack_start(copy_details, False, False, 0)
        secondary.pack_start(open_log, False, False, 0)
        secondary.pack_start(open_report, False, False, 0)
        box.pack_start(secondary, False, False, 0)

        outer.add(box)
        return outer

    def _configure_view(self) -> None:
        view = self.view
        view.set_hexpand(True)
        view.set_vexpand(True)
        settings = view.get_settings()
        settings.set_enable_developer_extras(bool(self.options.devtools or self.settings.devtools))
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
        try:
            view.connect("context-menu", self._on_context_menu)
        except Exception as exc:
            log(f"context menu unavailable: {exc}")
        try:
            view.connect("key-press-event", self._on_webview_key_press)
        except Exception as exc:
            log(f"image paste shortcut unavailable: {exc}")

        # Downloads are announced by the WebContext, not the WebView, in WebKitGTK 4.1.
        context = WebKit2.WebContext.get_default()
        context.connect("download-started", self._on_download_started)

        try:
            manager = view.get_user_content_manager()
            manager.register_script_message_handler("dshThemeSource")
            manager.connect("script-message-received::dshThemeSource", self._on_theme_message)
            manager.add_script(
                WebKit2.UserScript.new(
                    THEME_OBSERVER_JS,
                    WebKit2.UserContentInjectedFrames.TOP_FRAME,
                    WebKit2.UserScriptInjectionTime.END,
                    None,
                    None,
                )
            )
            self._theme_manager = manager
        except Exception as exc:  # theme sync is an enhancement, never fatal
            log(f"theme sync unavailable: {exc}")

    @staticmethod
    def _js_string(value: object) -> Optional[str]:
        try:
            js_value = value.get_js_value() if hasattr(value, "get_js_value") else value
            if hasattr(js_value, "to_string"):
                return str(js_value.to_string())
            if hasattr(js_value, "get_string"):
                return str(js_value.get_string())
            return str(js_value)
        except Exception:
            return None

    def _on_theme_message(self, _manager, value) -> None:
        source = self._js_string(value)
        if source is None:
            return
        source = source.strip().strip('"').strip("'")
        if source in ("light", "dark", "system"):
            self._apply_theme_source(source)

    def _apply_theme_source(self, source: str) -> None:
        try:
            settings = Gtk.Settings.get_default()
            if settings is None:
                return
            if source == "dark":
                dark = True
            elif source == "light":
                dark = False
            else:
                dark = False
                try:
                    gnome = Gio.Settings.new("org.gnome.desktop.interface")
                    dark = gnome.get_string("color-scheme") == "prefer-dark"
                except Exception:
                    dark = False
            settings.set_property("gtk-application-prefer-dark-theme", dark)
        except Exception as exc:
            log(f"cannot apply theme source {source!r}: {exc}")

    def _context_action_item(self, label: str, callback) -> "WebKit2.ContextMenuItem":
        action = Gtk.Action.new(f"ctx-{len(self._context_actions)}", label, None, None)
        action.connect("activate", lambda *_args: callback())
        self._context_actions.append(action)
        return WebKit2.ContextMenuItem.new(action)

    def _context_menu_item(self, label: str, command: str) -> "WebKit2.ContextMenuItem":
        return self._context_action_item(
            label, lambda: self.view.execute_editing_command(command)
        )

    @staticmethod
    def _stock_context_item(action, label: str) -> "WebKit2.ContextMenuItem":
        return WebKit2.ContextMenuItem.new_from_stock_action_with_label(action, label)

    def _on_context_menu(self, view, menu, _event, hit_test_result, *_args) -> bool:
        try:
            editable = bool(hit_test_result and hit_test_result.context_is_editable())
        except Exception:
            editable = False
        if not editable:
            return False
        try:
            menu.remove_all()
            menu.append(self._context_menu_item(tr("ctx_undo"), "Undo"))
            menu.append(self._context_menu_item(tr("ctx_redo"), "Redo"))
            menu.append(WebKit2.ContextMenuItem.new_separator())
            menu.append(
                self._stock_context_item(WebKit2.ContextMenuAction.CUT, tr("ctx_cut"))
            )
            menu.append(
                self._stock_context_item(WebKit2.ContextMenuAction.COPY, tr("ctx_copy"))
            )
            menu.append(self._context_action_item(tr("ctx_paste"), self._paste_from_clipboard))
            menu.append(
                self._stock_context_item(WebKit2.ContextMenuAction.DELETE, tr("ctx_delete"))
            )
            menu.append(WebKit2.ContextMenuItem.new_separator())
            menu.append(
                self._stock_context_item(
                    WebKit2.ContextMenuAction.SELECT_ALL, tr("ctx_select_all")
                )
            )
        except Exception as exc:
            log(f"context menu customization failed: {exc}")
        return False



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
        self._schedule_update_checks()
        if self.options.attach:
            self.attach(self.options.attach)
            return
        self.start_server()

    def attach(self, url: str) -> None:
        self._origin = self._origin_of(url)
        self._set_status(tr("status_connecting"))
        self._show_loading(tr("loading_attach"))
        self.view.load_uri(url)

    def _set_safe_mode_title(self) -> None:
        if self._safe_mode:
            self.set_title(f"{APP_NAME} ({tr('safe_mode_badge')})")
        else:
            self.set_title(APP_NAME)

    def start_server(self, safe_mode: bool = False) -> None:
        if self._server is not None and self._server.running:
            if not safe_mode:
                return
            self._stop_server()
        self._safe_mode = bool(safe_mode)
        self._set_safe_mode_title()
        self._stop_server()
        command = self.app.resolve_command()
        if command is None:
            details = "\n".join(self.app.resolution_notes)
            self._show_error(
                tr("error_missing_dsh_title"),
                tr("error_missing_dsh_message"),
                details or self._log_text(),
                kind="missing-dsh",
            )
            self._set_status(tr("status_dsh_not_found"))
            return

        preferred = self.app.preferred_port()
        fallback = False
        requested_port = preferred
        if preferred and not port_is_free(preferred):
            log(f"port {preferred} is busy; letting the OS pick a free port")
            preferred = 0
            fallback = True

        if self._safe_mode:
            loading = tr("loading_safe_mode")
        elif fallback:
            loading = tr("loading_server_fallback", port=requested_port)
        else:
            loading = tr("loading_server")
        self._show_loading(loading)
        self._set_status(tr("status_starting_server"))

        server = DshServer(command, preferred, self.app.child_path(), safe_mode=self._safe_mode)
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
        log(f"server ready: {redact_sensitive(url)}")
        self._origin = self._origin_of(url)
        self._set_status(tr("status_loading_ui"))
        self.view.load_uri(url)

    def _on_server_failed(self, server: DshServer, message: str) -> None:
        combined = message + "\n" + "\n".join(list(server.tail))
        kind = server.failure_kind or "startup"
        title = tr("error_start_title")
        if EADDRINUSE_RE.search(combined):
            kind = "address-in-use"
            title = tr("error_port_busy_title")
            message = tr("error_port_busy_message")
        elif kind == "bad-url":
            message = tr("error_bad_url")
        log("server failed: " + redact_sensitive(message.replace("\n", " | ")[:400]))
        self._set_status(tr("status_start_failed"))
        self._show_error(
            title,
            message,
            "\n".join(list(server.tail)[-40:]),
            kind=kind,
            command=server.spawn_argv,
            exit_code=server.exit_code,
            phase="startup",
        )
        self._stop_server()

    def _on_server_stopped(self, server: DshServer, code: int) -> None:
        if self._shutting_down:
            return
        log(f"server stopped unexpectedly with code {code}")
        self._set_status(tr("status_server_stopped"))
        self._show_error(
            tr("error_exit_after_ready"),
            tr("error_exit_after_ready_message", code=code),
            "\n".join(list(server.tail)[-40:]),
            kind="exit-after-ready",
            command=server.spawn_argv,
            exit_code=code,
        )
        self._server = None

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

    def _show_error(
        self,
        title: str,
        message: str,
        log_text: str = "",
        *,
        kind: str = "unknown",
        fatal: bool = True,
        command: Optional[list[str]] = None,
        exit_code: Optional[int] = None,
        phase: str = "running",
    ) -> None:
        if self._shutting_down:
            return
        title = redact_sensitive(title)
        message = redact_sensitive(message)
        log_text = redact_sensitive(log_text)
        if exit_code is not None and exit_code < 0:
            try:
                signal_name: Optional[str] = signal.Signals(-exit_code).name
            except ValueError:
                signal_name = f"SIG{-exit_code}"
        else:
            signal_name = None
        if fatal:
            if command is None and self._server is not None:
                command = self._server.spawn_argv
            report = write_crash_report(
                kind,
                f"{title}: {message}",
                command=command,
                exit_code=exit_code,
                signal_name=signal_name,
                phase=phase,
                log_tail=log_text or read_log_tail(),
                dsh_version=self.app.current_dsh_version,
            )
            self._last_crash_report = report
            if hasattr(self, "_error_report_button"):
                self._error_report_button.set_sensitive(report is not None)
        self._error_plain = (title, message, log_text)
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
            return read_log_tail()
        return redact_sensitive("\n".join(lines[-40:]))

    def copy_error_details(self) -> None:
        title, message, log_text = self._error_plain
        text = "\n\n".join(part for part in (title, message, log_text) if part)
        if not text:
            return
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(redact_sensitive(text), -1)
        clipboard.store()
        self._set_status(tr("status_details_copied"))

    def open_crash_report(self) -> None:
        report = self._last_crash_report
        if report is None or not report.exists():
            self._inform(tr("error_title_default"), tr("button_open_report"))
            return
        try:
            Gtk.show_uri_on_window(self, report.as_uri(), Gdk.CURRENT_TIME)
        except GLib.Error as exc:
            log(f"cannot open crash report: {exc}")

    # -- dsh update check ------------------------------------------------

    def _cancel_update_timer(self) -> None:
        if self._update_timer is not None:
            try:
                GLib.source_remove(self._update_timer)
            except Exception:
                pass
            self._update_timer = None

    def _schedule_update_checks(self) -> None:
        if self._shutting_down or UPDATE_CHECK_DISABLED:
            return
        if not self._update_config.get("auto_check", True):
            return
        self._cancel_update_timer()
        self._update_timer = GLib.timeout_add_seconds(UPDATE_FIRST_CHECK_DELAY_SECONDS, self._auto_check)

    def _schedule_next_check(self, failed: bool) -> None:
        self._cancel_update_timer()
        if self._shutting_down or UPDATE_CHECK_DISABLED:
            return
        if not self._update_config.get("auto_check", True):
            return
        self._update_base_delay, delay = next_update_delay(
            self._update_base_delay, failed, self._update_config
        )
        self._update_timer = GLib.timeout_add_seconds(max(1, int(delay)), self._auto_check)

    def _auto_check(self) -> bool:
        self._update_timer = None
        if self._shutting_down or UPDATE_CHECK_DISABLED:
            return False
        if not self._update_config.get("auto_check", True):
            return False
        if self.options.attach:
            self._schedule_next_check(False)
            return False
        if self._update_state in ("checking", "installing"):
            return False
        started = self.check_updates(manual=False)
        if not started and self._update_state not in ("checking", "installing"):
            self._schedule_next_check(False)
        return False

    def _on_update_bar_response(self, bar: Gtk.InfoBar, response_id: int) -> None:
        if response_id == UPDATE_RESPONSE_ID:
            if self._available_update:
                self._confirm_update(*self._available_update)
        else:
            bar.set_revealed(False)
            if self._available_update:
                self._dismissed_update = self._available_update[0]

    def check_updates(self, manual: bool = False) -> bool:
        if self._shutting_down:
            return False
        if self.options.attach:
            if manual:
                self._inform(tr("update_check_title"), tr("update_check_attach"))
            return False
        if self._update_state in ("checking", "installing"):
            if manual:
                self._set_status(tr("status_check_in_progress"))
            return False
        command = self.app.resolve_command()
        if command is None:
            if manual:
                self._inform(tr("update_check_title"), tr("update_check_no_dsh"))
            return False
        if self.app.is_using_bundled_runtime():
            log("update check skipped: bundled runtime is active")
            if manual:
                self._inform(
                    tr("update_check_title"),
                    tr("update_bundled_info", runtime=self.app.describe_active_runtime()),
                )
            return False
        self._update_state = "checking"
        channel = valid_update_channel(self._update_config.get("channel"))
        self._update_journal.append(
            "check",
            phase="checking",
            operation="check",
            channel=channel,
            currentVersion=self.app.current_dsh_version,
        )
        if manual:
            self._set_status(tr("status_checking"))
        threading.Thread(
            target=self._update_check_worker,
            args=(command, manual, channel),
            name="dsh-update-check",
            daemon=True,
        ).start()
        return True

    def _update_check_worker(self, command: list[str], manual: bool, channel: str) -> None:
        current = read_dsh_version(command)
        latest, error = fetch_latest_dsh_version(channel=channel)
        GLib.idle_add(self._update_check_finished, manual, current, latest, error)

    def _update_check_finished(
        self,
        manual: bool,
        current: Optional[str],
        latest: Optional[str],
        error: Optional[str],
    ) -> bool:
        if self._shutting_down:
            return False
        if current:
            self.app.current_dsh_version = current
        error_code = classify_update_error("check", error) if error else None
        failed = bool(error) or not current or not latest
        update_found = bool(latest and current and is_newer_version(latest, current))
        if update_found:
            self._update_state = "available"
            self._available_update = (latest, current)
            log(f"dsh update available: {latest} (installed {current})")
            if latest != self._dismissed_update:
                self._update_label.set_text(
                    tr("update_bar_text", latest=latest, current=current)
                )
                self._update_button.set_sensitive(True)
                self._update_button.set_label(tr("button_update"))
                self._update_bar.set_revealed(True)
            self._update_journal.append(
                "check",
                phase="available",
                operation="check",
                channel=valid_update_channel(self._update_config.get("channel")),
                currentVersion=current,
                targetVersion=latest,
            )
        else:
            self._available_update = None
            self._update_state = "error" if error else "idle"
            log(
                "dsh update check: installed "
                f"{current or '?'}, registry {latest or '?'}"
                + (f", error: {redact_sensitive(error)}" if error else "")
            )
            self._update_bar.set_revealed(False)
            if error:
                self._update_journal.append(
                    "error",
                    phase="error",
                    operation="check",
                    channel=valid_update_channel(self._update_config.get("channel")),
                    currentVersion=current,
                    targetVersion=latest,
                    errorCode=error_code or "unknown",
                )
            elif latest:
                self._update_journal.append(
                    "check",
                    phase="idle",
                    operation="check",
                    channel=valid_update_channel(self._update_config.get("channel")),
                    currentVersion=current,
                    targetVersion=latest,
                )
        if manual:
            self._show_check_result(update_found, current, latest, error, error_code)
        self._schedule_next_check(failed)
        return False

    def _show_check_result(
        self,
        update_found: bool,
        current: Optional[str],
        latest: Optional[str],
        error: Optional[str],
        error_code: Optional[str] = None,
    ) -> None:
        if update_found:
            self._confirm_update(latest or "", current or "")
        elif error:
            summary = update_error_summary(error_code or classify_update_error("check", error))
            detail = redact_sensitive(error or "").strip()
            message = tr("update_check_failed", error=summary)
            if detail and detail != summary:
                message += f"\n\n{detail}"
            self._inform(tr("update_check_title"), message)
        elif not current:
            self._inform(tr("update_check_title"), tr("update_check_no_version"))
        else:
            self._inform(
                tr("update_check_title"),
                tr("update_check_no_update", current=current, latest=latest or "?"),
            )

    def _confirm_update(self, latest: str, current: str) -> None:
        if self._update_state in ("checking", "installing"):
            return
        argv, note = build_update_command(self.app.resolve_command(), latest)
        if argv is None:
            self._inform(tr("update_manual_title"), note)
            return
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.NONE,
            text=tr("update_available_title"),
        )
        command_text = " ".join(shlex.quote(part) for part in argv)
        dialog.format_secondary_text(
            tr("update_available_text", current=current, latest=latest)
            + "\n\n"
            + tr("update_command_label")
            + "\n"
            + command_text
        )
        dialog.add_button(tr("button_later"), Gtk.ResponseType.CANCEL)
        update_button = dialog.add_button(tr("button_update"), Gtk.ResponseType.OK)
        update_button.get_style_context().add_class("suggested-action")
        dialog.set_default_response(Gtk.ResponseType.OK)
        response = dialog.run()
        dialog.destroy()
        if response == Gtk.ResponseType.OK:
            self._begin_update(argv, latest, current)

    def _inform(self, title: str, message: str = "") -> None:
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        if message:
            dialog.format_secondary_text(redact_sensitive(message))
        dialog.run()
        dialog.destroy()

    def _begin_update(self, argv: list[str], latest: str, current: str) -> None:
        if self._update_state == "installing":
            return
        self._update_state = "installing"
        self._update_current_version = current
        self._update_previous_command = self.app.resolve_command()
        self._update_button.set_sensitive(False)
        self._update_button.set_label(tr("update_button_busy"))
        self._set_status(tr("status_updating", version=latest))
        log("update command: " + redact_sensitive(" ".join(shlex.quote(part) for part in argv)))
        self._update_journal.append(
            "installing",
            phase="installing",
            operation="install",
            currentVersion=current,
            targetVersion=latest,
        )
        update_env = dsh_environment(self._update_previous_command or self.app.resolve_command())
        threading.Thread(
            target=self._update_worker,
            args=(argv, latest, update_env),
            name="dsh-update",
            daemon=True,
        ).start()

    def _update_worker(self, argv: list[str], latest: str, env: Optional[dict] = None) -> None:
        output = ""
        code = 1
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,
                preexec_fn=_child_pdeathsig,
                env=env,
            )
        except OSError as exc:
            GLib.idle_add(self._update_finished, latest, 1, str(exc))
            return
        try:
            output, _ = proc.communicate(timeout=1200)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except OSError:
                proc.kill()
            try:
                output, _ = proc.communicate(timeout=10)
            except Exception:  # pragma: no cover - best effort on timeout
                output = ""
            code = 124
            output = (output or "") + "\n" + tr("update_timeout")
        GLib.idle_add(self._update_finished, latest, code, output or "")

    def _update_finished(self, latest: str, code: int, output: str) -> bool:
        if self._shutting_down:
            self._update_state = "idle"
            return False
        output = redact_sensitive(output or "")
        tail = "\n".join(output.strip().splitlines()[-25:])
        if self._update_button is not None:
            self._update_button.set_sensitive(True)
            self._update_button.set_label(tr("button_update"))
        if code != 0:
            error_code = classify_update_error("install", output + f"\ncode {code}")
            self._update_state = "error"
            log(f"dsh update failed (code {code}): {tail[:600]}")
            self._set_status(tr("status_update_failed"))
            self._update_journal.append(
                "error",
                phase="error",
                operation="install",
                currentVersion=self._update_current_version,
                targetVersion=latest,
                errorCode=error_code,
            )
            self._inform(
                tr("update_failed_title"),
                update_error_summary(error_code)
                + "\n\n"
                + tr("update_failed_text", code=code)
                + (f"\n\n{tail}" if tail else ""),
            )
            if self._update_current_version:
                self._available_update = (latest, self._update_current_version)
            self._schedule_next_check(False)
            return False

        previous = self._update_previous_command or self.app.resolve_command()
        self.app.current_dsh_version = None
        self.app.invalidate_command()
        command = self.app.resolve_command()
        actual = read_dsh_version(command) if command else None
        if previous:
            try:
                previous_path = Path(previous[0]).expanduser().resolve()
            except OSError:
                previous_path = Path(previous[0]).expanduser()
            if "_npx" in previous_path.parts:
                updated = find_updated_npx_command(latest)
                if updated:
                    self.app.adopt_command(updated)
                    command = updated
                    actual = read_dsh_version(command)
        if command:
            self.app.current_dsh_version = actual or None
        if actual != latest:
            self._update_state = "error"
            log(f"dsh update version mismatch: installed {actual or '?'}, expected {latest}")
            self._set_status(tr("status_update_failed"))
            self._update_journal.append(
                "error",
                phase="error",
                operation="install",
                currentVersion=actual,
                targetVersion=latest,
                errorCode="version-mismatch",
            )
            self._inform(
                tr("update_failed_title"),
                tr("update_version_mismatch", actual=actual or "?", expected=latest)
                + "\n\n"
                + update_error_summary("version-mismatch"),
            )
            if self._update_current_version:
                self._available_update = (latest, self._update_current_version)
            self._schedule_next_check(False)
            return False

        self._update_state = "idle"
        log(f"dsh updated to {latest}")
        self._update_journal.append(
            "done",
            phase="done",
            operation="install",
            currentVersion=latest,
            targetVersion=latest,
        )
        self._available_update = None
        self._dismissed_update = None
        self._update_bar.set_revealed(False)
        self._set_status(tr("status_updated", version=latest))
        self._stop_server()
        self.start_server()
        self._cancel_update_timer()
        self._update_timer = GLib.timeout_add_seconds(8, self._auto_check)
        return False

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
                self._set_status(tr("status_ready"))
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
        self._set_status(tr("status_load_failed"))
        self._show_error(
            tr("error_load_title"),
            tr("error_load_message", uri=uri, detail=error.message),
            self._log_text(),
            kind="load-failed",
        )
        return False

    def _on_web_process_terminated(self, view, reason) -> None:
        if self._shutting_down:
            return
        log(f"web process terminated: {getattr(reason, 'value_nick', reason)}")
        if reason == WebKit2.WebProcessTerminationReason.CRASHED:
            self._set_status(tr("status_webkit_crashed"))
            self._show_error(
                tr("error_web_process_title"),
                tr("error_web_process_message"),
                self._log_text(),
                kind="web-process",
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

    # -- navigation and web integration ---------------------------------

    def _on_decide_policy(self, view, decision, decision_type) -> bool:
        if decision_type == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            action = decision.get_navigation_action()
            uri = action.get_request().get_uri() or ""
            if uri.startswith(("http://", "https://", "mailto:")):
                self.open_external(uri)
            decision.ignore()
            return True
        if decision_type == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            action = decision.get_navigation_action()
            uri = action.get_request().get_uri() or ""
            if not uri or uri.startswith("about:"):
                return False
            if uri.startswith(("http://", "https://")):
                if self._origin is not None and self._origin_of(uri) == self._origin:
                    return False
                self.open_external(uri)
                decision.ignore()
                return True
            if uri.startswith("mailto:"):
                self.open_external(uri)
                decision.ignore()
                return True
            # file:, data:, blob:, javascript: and unknown schemes are not
            # allowed as top-level navigation targets.
            decision.ignore()
            return True
        return False

    def _on_create(self, view, action):
        uri = action.get_request().get_uri() or ""
        if uri.startswith(("http://", "https://", "mailto:")):
            self.open_external(uri)
        return None

    def _on_permission_request(self, view, request) -> bool:
        uri = ""
        try:
            uri = request.get_origin() or ""
        except AttributeError:
            try:
                uri = view.get_uri() or ""
            except Exception:
                uri = ""
        origin_ok = bool(self._origin and uri and self._origin_of(uri) == self._origin)
        if isinstance(request, WebKit2.UserMediaPermissionRequest):
            try:
                audio = bool(request.get_property("is-for-audio-device"))
                video = bool(request.get_property("is-for-video-device"))
            except Exception:
                audio, video = False, True
            if origin_ok and audio and not video:
                request.allow()
                return True
        request.deny()
        return True

    def _on_file_chooser(self, view, request) -> bool:
        dialog = Gtk.FileChooserDialog(
            title=tr("file_chooser_title"),
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons(
            tr("button_cancel"), Gtk.ResponseType.CANCEL, tr("button_open"), Gtk.ResponseType.ACCEPT
        )
        dialog.set_select_multiple(request.get_select_multiple())
        try:
            response = dialog.run()
            if response == Gtk.ResponseType.ACCEPT:
                paths = [path for path in dialog.get_filenames() if path]
                if paths:
                    request.select_files(paths)
                else:
                    request.cancel()
            else:
                request.cancel()
        except Exception as exc:
            log(f"file chooser failed: {exc}")
            try:
                request.cancel()
            except Exception:
                pass
        finally:
            dialog.destroy()
        return True

    def _clipboard_image_png(self) -> Optional[bytes]:
        try:
            clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            if not clipboard.wait_is_image_available():
                return None
            pixbuf = clipboard.wait_for_image()
            if pixbuf is None:
                return None
            ok, buffer = pixbuf.save_to_bufferv("png", [], [])
            if not ok or not buffer:
                return None
            return bytes(buffer)
        except Exception as exc:
            log(f"clipboard image unavailable: {exc}")
            return None

    def _paste_image_from_clipboard(self) -> bool:
        image = self._clipboard_image_png()
        if image is None:
            return False
        text = ""
        try:
            clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            if clipboard.wait_is_text_available():
                text = clipboard.wait_for_text() or ""
        except Exception:
            text = ""
        script = clipboard_paste_script(image, text)
        try:
            self.view.run_javascript(script, None, None, None)
        except Exception as exc:
            log(f"clipboard image paste failed: {exc}")
            return False
        log(f"pasted clipboard image ({len(image)} bytes)")
        return True

    def _paste_from_clipboard(self) -> None:
        if not self._paste_image_from_clipboard():
            self.view.execute_editing_command("Paste")

    def _on_webview_key_press(self, _widget, event) -> bool:
        try:
            if event.type != Gdk.EventType.KEY_PRESS:
                return False
            if not (event.state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.META_MASK)):
                return False
            if event.state & (Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.MOD1_MASK):
                return False
            if event.keyval not in (Gdk.KEY_v, Gdk.KEY_V):
                return False
            return self._paste_image_from_clipboard()
        except Exception as exc:
            log(f"image paste shortcut failed: {exc}")
            return False

    def _on_download_started(self, _context, download) -> None:
        log("download started")
        try:
            download.connect("decide-destination", self._on_download_decide)
        except Exception as exc:
            log(f"download decide-destination signal unavailable: {exc}")

    def _on_download_decide(self, download, suggested_filename=None, *_args) -> bool:
        suggested_raw = suggested_filename or ""
        if not suggested_raw:
            try:
                response = download.get_response()
                if response is not None:
                    suggested_raw = response.get_suggested_filename() or ""
            except Exception as exc:
                log(f"download response unavailable: {exc}")
        if not suggested_raw:
            try:
                suggested_raw = Path(urlsplit(download.get_request().get_uri() or "").path).name
            except Exception:
                suggested_raw = ""
        suggested = sanitize_filename(suggested_raw or "download")
        dialog = Gtk.FileChooserDialog(
            title=tr("download_title"),
            parent=self,
            action=Gtk.FileChooserAction.SAVE,
        )
        dialog.set_do_overwrite_confirmation(True)
        dialog.add_buttons(
            tr("button_cancel"), Gtk.ResponseType.CANCEL, tr("button_save"), Gtk.ResponseType.ACCEPT
        )
        dialog.set_current_name(suggested)
        try:
            if dialog.run() == Gtk.ResponseType.ACCEPT:
                destination = dialog.get_filename()
                if destination and os.path.islink(destination):
                    self._inform(tr("download_title"), tr("download_symlink_error"))
                    download.cancel()
                    return True
                if destination:
                    existed_before = os.path.lexists(destination)
                    self._download_paths[id(download)] = (Path(destination), existed_before)
                    connected = False
                    try:
                        download.connect("finished", self._on_download_finished)
                        connected = True
                    except Exception as exc:
                        log(f"download finished signal unavailable: {exc}")
                    # WebKitDownload.set_destination expects a filesystem path string.
                    download.set_destination(destination)
                    log(f"download destination: {destination}")
                    if connected:
                        timer = GLib.timeout_add_seconds(300, self._on_download_timeout, download)
                        self._download_timers[id(download)] = timer
                else:
                    download.cancel()
            else:
                download.cancel()
        finally:
            dialog.destroy()
        return True

    def _on_download_finished(self, *args) -> None:
        download = args[0] if args else None
        if download is None:
            return
        try:
            log(f"download finished: {download.get_destination()}")
        except Exception:
            log("download finished")
        self._download_paths.pop(id(download), None)
        timer = self._download_timers.pop(id(download), None)
        if timer is not None:
            try:
                GLib.source_remove(timer)
            except Exception:
                pass

    def _on_download_timeout(self, download) -> bool:
        self._download_timers.pop(id(download), None)
        saved = self._download_paths.pop(id(download), None)
        try:
            download.cancel()
        except Exception:
            pass
        if saved is not None:
            path, existed_before = saved
            if not existed_before:
                try:
                    path.unlink()
                except OSError:
                    pass
        log("download timed out and was cancelled")
        return False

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
        self._set_status(tr("status_address_copied"))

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
        self._cancel_update_timer()
        self._save_geometry()
        if should_hide_to_tray(
            bool(self.settings.close_to_tray),
            self.app.tray_active(),
            bool(getattr(self.app, "_quitting", False) or self._shutting_down),
        ):
            self.hide()
            return True
        self._stop_server()
        return False

    # -- diagnostics ------------------------------------------------------

    def schedule_snapshot(self) -> None:
        if self.options.snapshot:
            GLib.timeout_add(int(self.options.snapshot_delay * 1000), self._take_snapshot)
        if self.options.quit_after:
            GLib.timeout_add(int(self.options.quit_after * 1000), self._quit_soon)

    def _quit_soon(self) -> bool:
        if getattr(self.app, "window", None) is not None:
            self.app._on_quit()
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


def same_command(left: str, right: str) -> bool:
    return os.path.normpath(left) == os.path.normpath(right)


def ensure_command_launcher() -> Optional[Path]:
    """Create the stable app-owned launcher used by the managed dsh link."""
    launcher = PKG_DIR / "bin" / "dsh"
    if launcher.is_file() and os.access(launcher, os.X_OK):
        return launcher
    if launcher.exists() or launcher.is_symlink():
        return None
    python = sys.executable or shutil.which("python3") or "python3"
    script = (
        "#!/bin/sh\n"
        "# Managed by DSH Desktop: run the dsh selected by the desktop settings.\n"
        "set -e\n"
        "launcher=$0\n"
        'while [ -L "$launcher" ]; do\n'
        '  directory=$(CDPATH= cd -- "$(dirname -- "$launcher")" && pwd -P)\n'
        '  target=$(readlink "$launcher")\n'
        '  case "$target" in\n'
        "    /*) launcher=$target ;;\n"
        "    *) launcher=$directory/$target ;;\n"
        "  esac\n"
        "done\n"
        'app_dir=$(CDPATH= cd -- "$(dirname -- "$launcher")/.." && pwd -P)\n'
        f"exec {shlex.quote(python)} \"$app_dir/dsh_desktop.py\" --exec-dsh \"$@\"\n"
    )
    try:
        launcher.parent.mkdir(parents=True, exist_ok=True)
        temp = launcher.with_name(f"{launcher.name}.{os.getpid()}.tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o755)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(script)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp, 0o755)
            os.replace(temp, launcher)
        except Exception:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise
        return launcher
    except OSError as exc:
        log(f"cannot create dsh launcher: {exc}")
        return None


def resolve_command_directory(options: Options, settings: Settings) -> Path:
    value: Optional[str] = options.command_dir
    if not value and isinstance(settings.command, dict):
        stored = settings.command.get("directory")
        if isinstance(stored, str):
            value = stored
    if value:
        directory = Path(value).expanduser()
        return directory if directory.is_absolute() else Path.cwd() / directory
    return Path.home() / ".local" / "bin"


def manage_command_state(directory: Path, launcher: Path) -> dict:
    destination = Path(directory).expanduser() / "dsh"
    state = cmdman.inspect_command(destination, launcher)
    active = _which_via_login_shell("dsh") or shutil.which("dsh")
    if active:
        state["activeCommand"] = active
    return state


def command_error_message(error: Optional[BaseException]) -> str:
    if isinstance(error, cmdman.CommandInstallationError):
        if error.code == "ESTALE":
            return tr("command_stale")
        if error.code == "EOWNERSHIP":
            return tr("command_ownership")
        if error.code == "EBUSY":
            return tr("command_busy")
        if error.code == "ENOENT":
            return tr("command_launcher_unavailable")
        return tr("command_error", error=str(error))
    if error is None:
        return tr("err_unknown")
    return tr("command_error", error=str(error))


def run_manage_command(options: Options, settings: Settings) -> int:
    action = options.manage_command
    if action not in ("inspect", "install", "repair", "remove"):
        print(json.dumps({"ok": False, "code": "EINVAL", "message": "invalid command operation"}))
        return 2
    launcher = ensure_command_launcher()
    if launcher is None:
        print(
            json.dumps(
                {
                    "ok": False,
                    "code": "ENOENT",
                    "message": tr("command_launcher_unavailable"),
                },
                ensure_ascii=False,
            )
        )
        return 1
    directory = resolve_command_directory(options, settings)
    destination = directory / "dsh"
    try:
        if action == "inspect":
            state = manage_command_state(directory, launcher)
        else:
            expected = options.expected or ""
            if not re.fullmatch(r"[0-9a-f]{64}", expected):
                raise cmdman.CommandInstallationError("EINVAL", "Missing command confirmation.")
            if action in ("install", "repair"):
                cmdman.install_command(destination, launcher, expected)
            else:
                cmdman.remove_command(destination, launcher, expected)
            state = manage_command_state(directory, launcher)
    except cmdman.CommandInstallationError as exc:
        print(
            json.dumps(
                {"ok": False, "code": exc.code, "message": str(exc)},
                ensure_ascii=False,
            )
        )
        return 1
    except Exception as exc:
        print(
            json.dumps(
                {"ok": False, "code": "EIO", "message": str(exc)},
                ensure_ascii=False,
            )
        )
        return 1
    print(json.dumps(state, ensure_ascii=False))
    return 0


def run_verify_runtime() -> int:
    target = bundled_runtime_dir()
    ok, detail, manifest = runtime_manager.inspect_runtime(target, full=True)
    payload: dict = {"ok": ok, "runtimeDir": str(target), "detail": detail}
    if isinstance(manifest, dict):
        payload["release"] = manifest.get("release")
        payload["files"] = len(manifest.get("files", []))
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if ok else 1


def run_install_runtime(source: str) -> int:
    target = bundled_runtime_dir()
    ok, detail, manifest = runtime_manager.install_runtime(Path(source), target, keep_previous=True)
    payload: dict = {"ok": ok, "runtimeDir": str(target), "detail": detail}
    if isinstance(manifest, dict):
        payload["release"] = manifest.get("release")
        payload["files"] = len(manifest.get("files", []))
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if ok else 1


def exec_dsh_command(arguments: list[str]) -> int:
    settings = Settings.load()
    set_locale(settings.locale)
    command, notes = resolve_dsh_command(
        None,
        settings.dsh_command,
        runtime_dir=bundled_runtime_dir(),
        runtime_mode=settings.runtime_mode,
    )
    if command is None:
        print(tr("error_missing_dsh_message"), file=sys.stderr)
        for note in notes:
            print(note, file=sys.stderr)
        return 127
    os.environ["PATH"] = dsh_environment(command)["PATH"]
    argv = [*command, *arguments]
    try:
        os.execvp(argv[0], argv)
    except OSError as exc:
        print(f"dsh: {exc}", file=sys.stderr)
        return 127


# --------------------------------------------------------------------------
# application
# --------------------------------------------------------------------------


class DesktopApp(Gtk.Application):
    """Gtk.Application wrapper: menus, actions and single-instance behaviour."""

    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.settings = Settings.load()
        set_locale(self.settings.locale)
        self.options = Options()
        self.window: Optional[DesktopWindow] = None
        self.shutting_down = False
        self._command_cache: Optional[list[str]] = None
        self.resolution_notes: list[str] = []
        self.current_dsh_version: Optional[str] = None
        self._menu: Optional[Gio.Menu] = None
        self._login_path: Optional[str] = None
        self._command_busy = False
        self._quitting = False
        self._tray: Optional[DesktopTray] = None
        self._indicator_module_loaded = False
        self._indicator_module = None

    # -- startup ---------------------------------------------------------

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        self._install_actions()
        self.update_tray()
        for signum in (signal.SIGTERM, signal.SIGINT):
            if _SIGNAL_ADD is not None:
                _SIGNAL_ADD(GLib.PRIORITY_HIGH, signum, self._on_signal)
            else:  # pragma: no cover - old PyGObject
                GLib.unix_signal_add(GLib.PRIORITY_HIGH, signum, self._on_signal)

    def _on_signal(self) -> bool:
        self._quitting = True
        self.quit()
        return False

    def build_menu(self) -> Gio.Menu:
        if self._menu is not None:
            return self._menu
        menu = Gio.Menu()
        menu.append(tr("menu_reload"), "app.reload")
        menu.append(tr("menu_restart"), "app.restart")
        menu.append(tr("menu_open_browser"), "app.open-browser")
        menu.append(tr("menu_copy_url"), "app.copy-url")
        zoom = Gio.Menu()
        zoom.append(tr("menu_zoom_in"), "app.zoom-in")
        zoom.append(tr("menu_zoom_out"), "app.zoom-out")
        zoom.append(tr("menu_zoom_reset"), "app.zoom-reset")
        menu.append_submenu(tr("menu_zoom"), zoom)
        menu.append(tr("menu_devtools"), "app.devtools")
        menu.append(tr("menu_settings"), "app.settings")
        menu.append(tr("menu_manage_command"), "app.manage-command")
        menu.append(tr("menu_install_runtime"), "app.install-runtime")
        menu.append(tr("menu_locate_dsh"), "app.locate-dsh")
        menu.append(tr("menu_check_updates"), "app.check-updates")
        menu.append(tr("menu_open_log"), "app.open-log")
        menu.append(tr("menu_about"), "app.about")
        menu.append(tr("menu_quit"), "app.quit")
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
        add("settings", self.show_settings)
        add("manage-command", self.manage_command)
        add("install-runtime", self.install_runtime_dialog)
        add("locate-dsh", lambda: self.window and self.locate_dsh(self.window))
        add("check-updates", lambda: self.window and self.window.check_updates(manual=True))
        add("open-log", lambda: self.window and self.window.open_log())
        add("about", self.show_about)
        add("quit", self._on_quit, ["<Primary>q"])

    # -- activation ------------------------------------------------------

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        global VERBOSE
        argv = command_line.get_arguments()
        raw_arguments = list(argv[1:])
        filtered: list[str] = []
        focus_only = False
        for argument in raw_arguments:
            if argument.startswith("dsh://"):
                if argument.rstrip("/") == "dsh://open":
                    focus_only = True
                continue
            filtered.append(argument)
        if focus_only:
            try:
                options = parse_args(filtered)
            except SystemExit as exc:
                return int(exc.code or 0)
            if options.verbose:
                VERBOSE = True
            self.options = options
            self.activate()
            if self.window is not None:
                self.window.present()
            return 0
        try:
            options = parse_args(filtered)
        except SystemExit as exc:
            code = int(exc.code or 0)
            if self.window is None:
                GLib.idle_add(self.quit)
            return code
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
        if self._tray is not None:
            self._tray.dispose()
            self._tray = None
        if self.window is not None:
            self.window._cancel_update_timer()
            self.window._save_geometry()
            self.window._stop_server()
        Gtk.Application.do_shutdown(self)

    def _on_quit(self) -> None:
        self._quitting = True
        if self.window is not None:
            self.window.close()
        else:
            self.quit()

    # -- tray and settings -----------------------------------------------

    def indicator_module(self):
        if not self._indicator_module_loaded:
            self._indicator_module_loaded = True
            self._indicator_module = load_indicator_module()
            if self._indicator_module is None:
                log("tray: AppIndicator is not available")
        return self._indicator_module

    def tray_available(self) -> bool:
        return self.indicator_module() is not None

    def tray_active(self) -> bool:
        return bool(self._tray is not None and self._tray.active and self.settings.close_to_tray)

    def is_using_bundled_runtime(self) -> bool:
        command = self._command_cache or self.resolve_command()
        if not command:
            return False
        try:
            return (
                Path(command[0]).expanduser().resolve()
                == (bundled_runtime_dir() / "bin" / "dsh").resolve()
            )
        except OSError:
            return False

    def update_tray(self) -> None:
        if self.settings.close_to_tray and self.tray_available():
            if self._tray is None or not self._tray.active:
                self._tray = DesktopTray(self, self.indicator_module())
                if self._tray is not None and not self._tray.active:
                    self._tray = None
        elif self._tray is not None:
            self._tray.dispose()
            self._tray = None

    def focus_window(self) -> None:
        if self.window is not None:
            self.window.present()

    def quit_from_tray(self) -> None:
        self._on_quit()

    def show_settings(self) -> None:
        window = self.window
        if window is None:
            return
        available = self.tray_available()
        dialog = Gtk.Dialog(
            title=tr("settings_title"),
            transient_for=window,
            modal=True,
        )
        dialog.add_buttons(
            tr("button_cancel"),
            Gtk.ResponseType.CANCEL,
            tr("settings_apply"),
            Gtk.ResponseType.OK,
        )
        dialog.set_default_response(Gtk.ResponseType.OK)
        area = dialog.get_content_area()
        area.set_spacing(10)
        area.set_border_width(14)

        tray_check = Gtk.CheckButton(label=tr("settings_tray"))
        tray_check.set_active(bool(self.settings.close_to_tray))
        if not available:
            tray_check.set_sensitive(bool(self.settings.close_to_tray))
            tray_check.set_tooltip_text(tr("settings_tray_unavailable"))
            hint = Gtk.Label(label=tr("settings_tray_unavailable"))
            hint.set_line_wrap(True)
            hint.set_max_width_chars(56)
            hint.set_xalign(0)
            hint.get_style_context().add_class("dim-label")
            area.pack_start(tray_check, False, False, 0)
            area.pack_start(hint, False, False, 0)
        else:
            area.pack_start(tray_check, False, False, 0)

        language_label = Gtk.Label(label=tr("settings_language"))
        language_label.set_xalign(0)
        area.pack_start(language_label, False, False, 0)
        combo = Gtk.ComboBoxText()
        combo.append("auto", tr("settings_language_auto"))
        combo.append("ru", tr("settings_language_ru"))
        combo.append("en", tr("settings_language_en"))
        combo.set_active_id(
            self.settings.locale if self.settings.locale in ("auto", "ru", "en") else "auto"
        )
        area.pack_start(combo, False, False, 0)
        note = Gtk.Label(label=tr("settings_language_note"))
        note.set_line_wrap(True)
        note.set_max_width_chars(56)
        note.set_xalign(0)
        note.get_style_context().add_class("dim-label")
        area.pack_start(note, False, False, 0)

        runtime_dir = bundled_runtime_dir()
        rt_ok, rt_detail, rt_manifest = runtime_manager.inspect_runtime(runtime_dir, full=False)
        runtime_label = Gtk.Label(label=tr("settings_runtime"))
        runtime_label.set_xalign(0)
        area.pack_start(runtime_label, False, False, 0)
        runtime_combo = Gtk.ComboBoxText()
        runtime_combo.append("auto", tr("settings_runtime_auto"))
        runtime_combo.append("bundled", tr("settings_runtime_bundled"))
        runtime_combo.append("system", tr("settings_runtime_system"))
        old_runtime_mode = runtime_manager.valid_runtime_mode(self.settings.runtime_mode)
        runtime_combo.set_active_id(old_runtime_mode)
        area.pack_start(runtime_combo, False, False, 0)
        if rt_ok and isinstance(rt_manifest, dict):
            release = rt_manifest.get("release", {})
            if not isinstance(release, dict):
                release = {}
            runtime_text = tr(
                "settings_runtime_installed",
                version=release.get("version", "?"),
                node=release.get("nodeVersion", "?"),
                pnpm=release.get("pnpmVersion", "?"),
            )
        else:
            runtime_text = tr("settings_runtime_unavailable", detail=rt_detail or "?")
        runtime_info = Gtk.Label(label=runtime_text)
        runtime_info.set_xalign(0)
        runtime_info.set_line_wrap(True)
        runtime_info.set_max_width_chars(56)
        runtime_info.get_style_context().add_class("dim-label")
        area.pack_start(runtime_info, False, False, 0)
        runtime_note = Gtk.Label(label=tr("settings_runtime_note"))
        runtime_note.set_xalign(0)
        runtime_note.set_line_wrap(True)
        runtime_note.set_max_width_chars(56)
        runtime_note.get_style_context().add_class("dim-label")
        area.pack_start(runtime_note, False, False, 0)

        default_command_dir = Path.home() / ".local" / "bin"
        command_settings = self.settings.command if isinstance(self.settings.command, dict) else {}
        stored_dir = command_settings.get("directory")
        chosen_directory: Optional[Path] = (
            Path(stored_dir).expanduser()
            if isinstance(stored_dir, str) and stored_dir.startswith("/")
            else None
        )
        command_label = Gtk.Label(label=tr("settings_command_dir"))
        command_label.set_xalign(0)
        area.pack_start(command_label, False, False, 0)
        command_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        command_path_label = Gtk.Label()
        command_path_label.set_xalign(0)
        command_path_label.set_hexpand(True)
        command_path_label.set_line_wrap(True)
        command_path_label.set_max_width_chars(48)
        command_choose = Gtk.Button(label=tr("settings_command_choose"))
        command_reset = Gtk.Button(label=tr("settings_command_reset"))
        command_row.pack_start(command_path_label, True, True, 0)
        command_row.pack_start(command_choose, False, False, 0)
        command_row.pack_start(command_reset, False, False, 0)
        area.pack_start(command_row, False, False, 0)
        command_hint = Gtk.Label(
            label=tr("settings_command_default", path=str(default_command_dir))
        )
        command_hint.set_xalign(0)
        command_hint.set_line_wrap(True)
        command_hint.set_max_width_chars(56)
        command_hint.get_style_context().add_class("dim-label")
        area.pack_start(command_hint, False, False, 0)
        command_warning = Gtk.Label()
        command_warning.set_xalign(0)
        command_warning.set_line_wrap(True)
        command_warning.set_max_width_chars(56)
        area.pack_start(command_warning, False, False, 0)

        def effective_command_dir() -> Path:
            return chosen_directory if chosen_directory is not None else default_command_dir

        def refresh_command_dir() -> None:
            current = effective_command_dir()
            command_path_label.set_text(str(current))
            combined_path = os.environ.get("PATH", "") + os.pathsep + (_login_shell_path() or "")
            if path_contains_directory(combined_path, current):
                command_warning.set_text("")
                command_warning.set_visible(False)
            else:
                command_warning.set_text(
                    tr("settings_command_not_in_path", path=str(current))
                )
                command_warning.set_visible(True)

        def choose_command_dir(*_args) -> None:
            nonlocal chosen_directory
            chooser = Gtk.FileChooserDialog(
                title=tr("command_dir_dialog_title"),
                transient_for=dialog,
                action=Gtk.FileChooserAction.SELECT_FOLDER,
            )
            chooser.add_buttons(
                tr("button_cancel"),
                Gtk.ResponseType.CANCEL,
                tr("button_choose"),
                Gtk.ResponseType.ACCEPT,
            )
            chooser.set_current_folder(str(effective_command_dir()))
            try:
                if chooser.run() == Gtk.ResponseType.ACCEPT:
                    filename = chooser.get_filename()
                    if filename:
                        chosen_directory = Path(filename).expanduser()
            finally:
                chooser.destroy()
            refresh_command_dir()

        def reset_command_dir(*_args) -> None:
            nonlocal chosen_directory
            chosen_directory = None
            refresh_command_dir()

        command_choose.connect("clicked", choose_command_dir)
        command_reset.connect("clicked", reset_command_dir)

        channel_label = Gtk.Label(label=tr("settings_update_channel"))
        channel_label.set_xalign(0)
        area.pack_start(channel_label, False, False, 0)
        channel_combo = Gtk.ComboBoxText()
        channel_combo.append("stable", tr("settings_channel_stable"))
        channel_combo.append("nightly", tr("settings_channel_nightly"))
        old_channel = valid_update_channel(self.settings.updates.get("channel"))
        channel_combo.set_active_id(old_channel)
        area.pack_start(channel_combo, False, False, 0)
        channel_note = Gtk.Label(label=tr("settings_channel_note"))
        channel_note.set_line_wrap(True)
        channel_note.set_max_width_chars(56)
        channel_note.set_xalign(0)
        channel_note.get_style_context().add_class("dim-label")
        area.pack_start(channel_note, False, False, 0)

        dialog.show_all()
        refresh_command_dir()
        response = dialog.run()
        tray_selected = bool(tray_check.get_active())
        locale_selected = combo.get_active_id() or "auto"
        runtime_selected = runtime_manager.valid_runtime_mode(runtime_combo.get_active_id())
        channel_selected = valid_update_channel(channel_combo.get_active_id())
        selected_directory = chosen_directory
        dialog.destroy()
        if response != Gtk.ResponseType.OK:
            return
        if tray_selected and not available:
            window._inform(tr("tray_unavailable_title"), tr("settings_tray_unavailable"))
            tray_selected = False

        new_channel = old_channel
        if channel_selected == "nightly":
            if old_channel == "nightly":
                new_channel = "nightly"
            else:
                confirm = Gtk.MessageDialog(
                    transient_for=window,
                    modal=True,
                    message_type=Gtk.MessageType.QUESTION,
                    buttons=Gtk.ButtonsType.NONE,
                    text=tr("settings_nightly_title"),
                )
                confirm.format_secondary_text(tr("settings_nightly_text"))
                confirm.add_button(tr("button_cancel"), Gtk.ResponseType.CANCEL)
                enable_button = confirm.add_button(tr("button_continue"), Gtk.ResponseType.OK)
                enable_button.get_style_context().add_class("suggested-action")
                confirm.set_default_response(Gtk.ResponseType.CANCEL)
                confirmed = confirm.run() == Gtk.ResponseType.OK
                confirm.destroy()
                if confirmed:
                    version, channel_error = fetch_latest_dsh_version(channel="nightly")
                    if version is None:
                        window._inform(
                            tr("settings_title"),
                            tr(
                                "settings_channel_unavailable",
                                channel="nightly",
                                detail=channel_error or "?",
                            ),
                        )
                    else:
                        new_channel = "nightly"
        else:
            new_channel = "stable"

        self.settings.close_to_tray = tray_selected
        self.settings.locale = locale_selected
        self.settings.runtime_mode = runtime_selected
        if not isinstance(self.settings.updates, dict):
            self.settings.updates = {}
        self.settings.updates["channel"] = new_channel
        if not isinstance(self.settings.command, dict):
            self.settings.command = {}
        stored_directory = None
        if selected_directory is not None:
            normalized = os.path.normpath(str(selected_directory))
            if normalized != os.path.normpath(str(default_command_dir)):
                stored_directory = normalized
        self.settings.command["directory"] = stored_directory
        self.settings.save()
        window._update_config["channel"] = new_channel
        self.update_tray()
        if runtime_selected != old_runtime_mode:
            self.invalidate_command()
            window._set_status(tr("settings_runtime_note"))
        if new_channel != old_channel:
            window._available_update = None
            window._update_bar.set_revealed(False)
            window._update_state = "idle"
            GLib.timeout_add_seconds(
                1, lambda: (window.check_updates(manual=False), False)[1]
            )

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
        command, notes = resolve_dsh_command(
            self.options.dsh_command,
            self.settings.dsh_command,
            runtime_dir=bundled_runtime_dir(),
            runtime_mode=self.settings.runtime_mode,
        )
        self.resolution_notes = notes
        if command:
            self._command_cache = command
            log("using dsh command: " + " ".join(shlex.quote(part) for part in command))
        return command

    def invalidate_command(self) -> None:
        self._command_cache = None

    def adopt_command(self, command: list[str]) -> None:
        """Use the freshly installed dsh for this run and for future launches."""
        self._command_cache = list(command)
        if self.options.dsh_command:
            self.options.dsh_command = list(command)
        if self.settings.dsh_command:
            self.settings.dsh_command = list(command)
            self.settings.save()

    def child_path(self) -> Optional[str]:
        if shutil.which("node"):
            return None
        self._login_path = self._login_path or _login_shell_path()
        return self._login_path

    def preferred_port(self) -> int:
        if self.options.port is not None:
            return max(0, min(65535, self.options.port))
        return self.settings.preferred_port

    # -- dsh command management ------------------------------------------

    def _command_directory(self) -> Path:
        value: Optional[str] = self.options.command_dir
        if not value:
            settings_command = self.settings.command if isinstance(self.settings.command, dict) else {}
            value = settings_command.get("directory")
        if value:
            return Path(value).expanduser().absolute().parent / Path(value).name
        return Path.home() / ".local" / "bin"

    def manage_command(self) -> None:
        if self._command_busy or self.window is None:
            return
        launcher = ensure_command_launcher()
        if launcher is None:
            self.window._inform(
                tr("command_dialog_title"),
                tr("command_error", error=tr("command_launcher_unavailable")),
            )
            return
        directory = self._command_directory()
        self._command_busy = True
        threading.Thread(
            target=self._command_inspect_worker,
            args=(directory, launcher),
            name="dsh-command-inspect",
            daemon=True,
        ).start()

    def _command_inspect_worker(self, directory: Path, launcher: Path) -> None:
        try:
            state = manage_command_state(directory, launcher)
            error: Optional[BaseException] = None
        except Exception as exc:
            state = None
            error = exc
        GLib.idle_add(self._command_inspect_finished, directory, launcher, state, error)

    def _command_inspect_finished(
        self,
        directory: Path,
        launcher: Path,
        state: Optional[dict],
        error: Optional[BaseException],
    ) -> bool:
        self._command_busy = False
        window = self.window
        if window is None:
            return False
        if error is not None or state is None:
            window._inform(
                tr("command_dialog_title"),
                tr("command_error", error=command_error_message(error)),
            )
            return False
        action = self._present_command_dialog(window, state)
        if action is None:
            return False
        if action in ("install", "repair"):
            active = state.get("activeCommand")
            destination = state.get("destination", "")
            owned_selection = bool(state.get("managed")) and (
                not active or same_command(str(active), destination)
            )
            if state.get("selectionUnknown") or (
                not owned_selection and (state.get("occupied") or active)
            ):
                if not self._confirm_command_switch(window, state):
                    return False
        self._start_command_operation(directory, launcher, action, str(state.get("fingerprint", "")))
        return False

    def _present_command_dialog(self, window: "DesktopWindow", state: dict) -> Optional[str]:
        managed = bool(state.get("managed"))
        available = bool(state.get("available"))
        if managed:
            text = tr("command_status_installed") if available else tr("command_status_broken")
        else:
            text = tr("command_status_not_installed")
        lines = [
            tr("command_location", path=state.get("destination", "")),
            tr("command_launcher", path=state.get("target") or state.get("launcher", "")),
        ]
        active = state.get("activeCommand")
        if active:
            lines.append(tr("command_selected", path=active))
        if active and not same_command(str(active), str(state.get("destination", ""))):
            lines.append(tr("command_shadowed"))
        if state.get("backup"):
            lines.append(tr("command_backup_kept", path=state["backup"]))
        if state.get("selectionUnknown"):
            lines.append(tr("command_selection_unknown"))
        dialog = Gtk.MessageDialog(
            transient_for=window,
            modal=True,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.NONE,
            text=text,
        )
        dialog.format_secondary_text("\n\n".join(lines))
        response_close = 1
        response_install = 2
        response_repair = 3
        response_remove = 4
        response_cancel = 5
        if managed:
            dialog.add_button(tr("button_close"), response_close)
            dialog.add_button(tr("button_repair"), response_repair)
            dialog.add_button(tr("button_remove"), response_remove)
            dialog.set_default_response(response_close)
        else:
            dialog.add_button(tr("button_cancel"), response_cancel)
            install_button = dialog.add_button(tr("button_install"), response_install)
            install_button.get_style_context().add_class("suggested-action")
            dialog.set_default_response(response_install)
        response = dialog.run()
        dialog.destroy()
        if managed:
            if response == response_repair:
                return "repair"
            if response == response_remove:
                return "remove"
            return None
        if response == response_install:
            return "install"
        return None

    def _confirm_command_switch(self, window: "DesktopWindow", state: dict) -> bool:
        active = state.get("activeCommand")
        selected = active or state.get("destination", "")
        dialog = Gtk.MessageDialog(
            transient_for=window,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE,
            text=tr("command_switch_title"),
        )
        dialog.format_secondary_text(
            tr("command_switch_message", selected=selected) + "\n\n" + tr("command_preserve")
        )
        dialog.add_button(tr("button_cancel"), Gtk.ResponseType.CANCEL)
        continue_button = dialog.add_button(tr("button_continue"), Gtk.ResponseType.OK)
        continue_button.get_style_context().add_class("suggested-action")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        response = dialog.run()
        dialog.destroy()
        return response == Gtk.ResponseType.OK

    def _start_command_operation(
        self,
        directory: Path,
        launcher: Path,
        action: str,
        expected: str,
    ) -> None:
        if self._command_busy or not expected:
            return
        self._command_busy = True
        threading.Thread(
            target=self._command_mutate_worker,
            args=(directory, launcher, action, expected),
            name="dsh-command-mutate",
            daemon=True,
        ).start()

    def _command_mutate_worker(
        self,
        directory: Path,
        launcher: Path,
        action: str,
        expected: str,
    ) -> None:
        destination = directory / "dsh"
        try:
            if action == "remove":
                cmdman.remove_command(destination, launcher, expected)
            else:
                cmdman.install_command(destination, launcher, expected)
            state = manage_command_state(directory, launcher)
            error: Optional[BaseException] = None
        except Exception as exc:
            state = None
            error = exc
        GLib.idle_add(self._command_mutate_finished, action, state, error)

    def _command_mutate_finished(
        self,
        action: str,
        state: Optional[dict],
        error: Optional[BaseException],
    ) -> bool:
        self._command_busy = False
        window = self.window
        if window is None:
            return False
        if error is not None or state is None:
            window._inform(
                tr("command_dialog_title"),
                tr("command_failed") + "\n\n" + command_error_message(error),
            )
            return False
        if action == "remove":
            message = tr("command_removed")
            if state.get("occupied") and not state.get("managed"):
                message += "\n\n" + tr("command_restored")
        else:
            message = tr("command_installed")
            if state.get("backup"):
                message += "\n\n" + tr("command_backup_kept", path=state["backup"])
        active = state.get("activeCommand")
        if (
            state.get("managed")
            and active
            and not same_command(str(active), str(state.get("destination", "")))
        ):
            message += "\n\n" + tr("command_shadowed_after", path=active)
        window._inform(tr("command_dialog_title"), message)
        return False

    # -- dialogs ---------------------------------------------------------

    def locate_dsh(self, parent: Optional[Gtk.Window]) -> None:
        dialog = Gtk.FileChooserDialog(
            title=tr("menu_locate_dsh"),
            parent=parent,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons(
            tr("button_cancel"), Gtk.ResponseType.CANCEL, tr("button_choose"), Gtk.ResponseType.ACCEPT
        )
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

    def install_runtime_dialog(self) -> None:
        window = self.window
        if window is None:
            return
        chooser = Gtk.FileChooserDialog(
            title=tr("runtime_install_title"),
            transient_for=window,
            action=Gtk.FileChooserAction.OPEN,
        )
        chooser.add_buttons(
            tr("button_cancel"),
            Gtk.ResponseType.CANCEL,
            tr("button_continue"),
            Gtk.ResponseType.ACCEPT,
        )
        archive_filter = Gtk.FileFilter()
        archive_filter.set_name(tr("runtime_install_choose"))
        for pattern in ("*.tar.gz", "*.tgz", "*.tar.xz", "*.txz", "*.zip"):
            archive_filter.add_pattern(pattern)
        chooser.add_filter(archive_filter)
        filename = None
        try:
            if chooser.run() == Gtk.ResponseType.ACCEPT:
                filename = chooser.get_filename()
        finally:
            chooser.destroy()
        if not filename:
            return
        confirm = Gtk.MessageDialog(
            transient_for=window,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text=tr("runtime_install_title"),
        )
        confirm.format_secondary_text(tr("runtime_install_confirm", path=filename))
        confirm.add_button(tr("button_cancel"), Gtk.ResponseType.CANCEL)
        install_button = confirm.add_button(tr("button_continue"), Gtk.ResponseType.OK)
        install_button.get_style_context().add_class("suggested-action")
        confirm.set_default_response(Gtk.ResponseType.CANCEL)
        confirmed = confirm.run() == Gtk.ResponseType.OK
        confirm.destroy()
        if not confirmed:
            return
        window._stop_server()
        ok, detail, manifest = runtime_manager.install_runtime(
            Path(filename), bundled_runtime_dir(), keep_previous=True
        )
        self.invalidate_command()
        window.start_server()
        if not ok:
            window._inform(
                tr("runtime_install_title"),
                tr("runtime_install_error", detail=detail),
            )
            return
        release = manifest.get("release", {}) if isinstance(manifest, dict) else {}
        if not isinstance(release, dict):
            release = {}
        log(f"bundled runtime installed: {filename} -> {bundled_runtime_dir()}")
        window._inform(
            tr("runtime_install_title"),
            tr(
                "runtime_install_success",
                version=release.get("version", "?"),
                node=release.get("nodeVersion", "?"),
                pnpm=release.get("pnpmVersion", "?"),
            ),
        )

    def describe_active_runtime(self) -> str:
        runtime_dir = bundled_runtime_dir()
        command = self._command_cache or self.resolve_command()
        if command:
            try:
                if Path(command[0]).expanduser().resolve() == (runtime_dir / "bin" / "dsh").resolve():
                    ok, _detail, manifest = runtime_manager.inspect_runtime(runtime_dir, full=False)
                    if ok and isinstance(manifest, dict):
                        release = manifest.get("release", {})
                        if not isinstance(release, dict):
                            release = {}
                        return tr(
                            "about_runtime_bundled",
                            version=release.get("version", "?"),
                            node=release.get("nodeVersion", "?"),
                            pnpm=release.get("pnpmVersion", "?"),
                        )
            except OSError:
                pass
            version = self.current_dsh_version or read_dsh_version(command) or "?"
            return tr("about_runtime_system", version=version, path=" ".join(command))
        return tr("error_missing_dsh_title")

    def show_about(self) -> None:
        dialog = Gtk.AboutDialog(
            transient_for=self.window,
            modal=True,
            program_name=APP_NAME,
            version=APP_VERSION,
            comments=tr("app_summary")
            + "\n\n"
            + tr("about_comment")
            + "\n\n"
            + self.describe_active_runtime(),
            website=APP_URL,
            logo_icon_name="dsh-desktop",
            license_type=Gtk.License.MIT_X11,
        )
        dialog.set_authors(["DeepSeek Harness Desktop contributors"])
        dialog.run()
        dialog.destroy()


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def main(argv: Optional[list[str]] = None) -> int:
    global VERBOSE
    argv = list(sys.argv[1:] if argv is None else argv)
    # WebKit's DMA-BUF renderer is broken on a number of Wayland drivers.
    # Users can force the cairo path with DSH_DESKTOP_NO_DMABUF=1.
    if os.environ.get("DSH_DESKTOP_NO_DMABUF") == "1":
        os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")

    if "--exec-dsh" in argv:
        index = argv.index("--exec-dsh")
        return exec_dsh_command(argv[index + 1 :])

    if any(
        argument == "--manage-command"
        or argument.startswith("--manage-command=")
        or argument == "--print-crash-dir"
        or argument in ("--verify-runtime", "--install-runtime")
        or argument.startswith("--install-runtime=")
        for argument in argv
    ):
        try:
            options = parse_args(argv)
        except SystemExit as exc:
            return int(exc.code or 0)
        if options.verbose:
            VERBOSE = True
        settings = Settings.load()
        set_locale(settings.locale)
        if options.print_crash_dir:
            print(CRASH_DIR)
            return 0
        if options.verify_runtime:
            return run_verify_runtime()
        if options.install_runtime:
            return run_install_runtime(options.install_runtime)
        return run_manage_command(options, settings)

    if any(arg in ("-h", "--help", "--version") for arg in argv):
        settings = Settings.load()
        set_locale(settings.locale)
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

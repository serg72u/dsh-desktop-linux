# DeepSeek Harness Desktop для Linux

[![validate](https://github.com/serg72u/dsh-desktop-linux/actions/workflows/validate.yml/badge.svg)](https://github.com/serg72u/dsh-desktop-linux/actions/workflows/validate.yml)

Настольная оболочка для DeepSeek Harness: приложение само поднимает локальный
сервер `dsh web`, дожидается адреса входа и показывает интерфейс Harness в
отдельном окне GTK/WebKit — без вкладки браузера и без ручного запуска команд.

![Окно DeepSeek Harness Desktop](docs/screenshot.png)

Страница загрузки: [docs/loading.png](docs/loading.png) ·
страница ошибки: [docs/error.png](docs/error.png)

## Что внутри

* запускает `dsh web` на свободном loopback-порту и читает из его вывода
  одноразовый адрес с токеном (`dsh web: http://127.0.0.1:…/?token=…`);
* показывает страницу в WebKitGTK с постоянным профилем (cookies, localStorage);
* закрытие окна останавливает сервер, второй запуск фокусирует уже открытое окно;
* нативная страница загрузки и страница ошибки с журналом и кнопкой «Повторить»;
* меню: обновление, перезапуск сервера, открыть в браузере, копировать адрес,
  масштаб, инспектор WebKit, «Указать путь к dsh…», журнал, «О программе»;
* горячие клавиши: `Ctrl+R`/`F5` — обновить, `Ctrl+±`/`Ctrl+0` — масштаб,
  `F11` — полный экран, `F12` — инструменты разработчика, `Ctrl+Q` — выход;
* запоминает размер и положение окна.

Зависимости — только системные: Python 3, PyGObject и WebKitGTK 4.1.
Никаких `npm`/`pip` пакетов приложению не нужно.

## Требования

| Дистрибутив | Команда |
|---|---|
| Ubuntu / Debian / Mint | `sudo apt install python3-gi gir1.2-webkit2-4.1` |
| Fedora | `sudo dnf install python3-gobject webkit2gtk4.1` |
| Arch / Manjaro | `sudo pacman -S python-gobject webkit2gtk-4.1` |

Нужен установленный CLI DeepSeek Harness: `npm install -g @deepseek-ai/dsh`
(или уже установленное приложение DeepSeek Harness Desktop для macOS/Windows —
его `dsh` тоже подойдёт, если он доступен в `PATH`).

## Установка

```sh
cd dsh-desktop-linux
./install.sh
```

Скрипт копирует файлы в `~/.local` и создаёт:

* `~/.local/share/dsh-desktop/` — сама программа и ресурсы;
* `~/.local/bin/dsh-desktop` — команда запуска;
* `~/.local/share/applications/ai.deepseek.dsh.Desktop.desktop` — ярлык в меню;
* `~/.local/share/icons/hicolor/…/dsh-desktop.png|svg` — иконки.

Другие варианты:

```sh
./install.sh --prefix /opt/dsh-desktop     # свой префикс
PREFIX=$HOME/.local ./install.sh           # то же через переменную
./install.sh --skip-checks                 # без проверки зависимостей
```

Если `~/.local/bin` отсутствует в `PATH`, перезайдите в сессию или добавьте
каталог в `~/.profile`.

## Запуск

* меню приложений → **DeepSeek Harness**;
* или из терминала: `dsh-desktop`;
* открыть конкретный адрес: `dsh-desktop http://127.0.0.1:3080/?token=…`;
* подключиться к уже запущенному серверу: `dsh-desktop --attach <URL>`;
* указать нестандартный `dsh`: `dsh-desktop --dsh /путь/к/dsh`;
* принудительно другой порт: `dsh-desktop --port 4200`.

## Настройки и журналы

* `~/.config/dsh-desktop/settings.json` — путь к `dsh`, порт, состояние окна;
* `~/.local/state/dsh-desktop/app.log` — журнал приложения и вывода `dsh web`
  (обрезается при превышении 1 МБ);
* переменные окружения:
  * `DSH_DESKTOP_DSH` — путь к `dsh` (альтернатива `--dsh`);
  * `DSH_DESKTOP_NO_DMABUF=1` — отключить DMA-BUF рендеринг WebKit
    (помогает при пустом/чёрном окне на некоторых драйверах Wayland/NVIDIA);
  * `DSH_DESKTOP_VERBOSE=1` — дублировать журнал в stderr.

## Устранение неполадок

**«Не найден dsh от DeepSeek Harness».** В Debian/Ubuntu пакет `dsh` — это
Distributed Shell, чужой бинарник с тем же именем. Приложение поэтому проверяет
каждого кандидата через `dsh --version` и отбрасывает всё, что не печатает
версию DeepSeek Harness; отклонённые кандидаты перечислены на странице ошибки.

Приложение ищет `dsh` в `PATH`, `~/.npm-global/bin`,
`~/.local/bin`, `~/.bun/bin`, `~/.volta/bin`, `~/.nvm/versions/node/*/bin`,
`/usr/local/bin` и в кэше `npx`. Если CLI установлен в необычное место —
нажмите «Указать путь к dsh…» на странице ошибки или запустите
`dsh-desktop --dsh /путь/к/dsh`.

**Окно пустое или чёрное.** Запустите с `DSH_DESKTOP_NO_DMABUF=1 dsh-desktop`.
На старых драйверах также помогает `WEBKIT_DISABLE_COMPOSITING_MODE=1`.

**Порт занят.** По умолчанию приложение пробует 3080; если порт занят, сервер
запускается на свободном порту (ОС выбирает сама). Уже запущенный вручную
`dsh web` приложение не переиспользует: токен доступа живёт только в памяти
своего процесса, поэтому безопаснее закрыть ручной сервер или указать
`--attach` с адресом, который он напечатал.

**Медленный первый запуск.** Первый старт профиля `web` инициализирует
`~/.dsh/profiles/web`; это может занять до минуты.

## Удаление

```sh
./uninstall.sh            # убрать приложение
./uninstall.sh --purge    # вместе с настройками и журналами
```

## Как это устроено

`dsh_desktop.py` — один файл без сторонних зависимостей:

1. `DesktopApp` (Gtk.Application, `HANDLES_COMMAND_LINE`) даёт единственный
   экземпляр: повторный запуск активирует существующее окно и, если передан
   URL, открывает его;
2. `DshServer` запускает `dsh web --port … --no-open` в отдельной сессии
   (`setsid`, `PR_SET_PDEATHSIG`), читает stdout и ловит строку
   `dsh web: <URL>` — это и адрес, и токен;
3. `DesktopWindow` показывает нативную страницу загрузки, затем WebKit-страницу
   Harness; закрытие окна или выход приложения останавливает сервер (`SIGTERM`,
   затем `SIGKILL`).

Диагностические флаги (для разработки и скриншотов):

```sh
dsh-desktop --snapshot shot.png --snapshot-delay 12 --quit-after 15
```

## Разработка

```sh
python3 tools/build-icons.py      # пересобрать PNG из assets/icon.svg
python3 -m py_compile dsh_desktop.py
```

Лицензия: MIT.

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
  адрес проверяется на loopback, а токен скрывается в журналах и отчётах;
* показывает страницу в WebKitGTK с постоянным профилем (cookies, localStorage);
* закрытие окна останавливает сервер, второй запуск и ссылка `dsh://open`
  фокусируют уже открытое окно;
* нативная страница загрузки и страница ошибки с журналом, кнопками «Повторить»,
  «Запустить с чистым профилем», копированием деталей и открытием crash-отчёта;
* Crash-отчёты в `~/.local/state/dsh-desktop/crash/` (без токенов и секретов,
  последние 20 файлов);
* управление командой `dsh` в PATH: установка/исправление/удаление управляемого
  симлинка с квитанцией владения и резервной копией прежней команды;
* проверяет обновления DeepSeek Harness в npm-реестре и при наличии новой
  версии показывает баннер с кнопкой «Обновить»; ошибки проверки повторяются
  с экспоненциальной задержкой, журнал обновлений — `updates.jsonl`;
* меню: перезагрузка страницы, перезапуск сервера, открыть в браузере,
  копировать адрес, масштаб, инспектор WebKit, «Настройки…»,
  «Управление командой dsh…», «Установить runtime из архива…»,
  «Указать путь к dsh…», проверка обновлений, журнал, «О программе»;
* опциональный встроенный runtime (Node + публичный `@deepseek-ai/dsh` + pnpm)
  в `~/.local/share/dsh-desktop/runtime/` с манифестом и проверкой целостности;
  включается в настройках (`auto`/`bundled`/`system`) и имеет приоритет над
  системным `dsh`;
* в настройках можно выбрать язык оболочки (авто/ru/en, применяется после
  перезапуска), включить сворачивание окна в трей (если в системе доступен
  AppIndicator; по умолчанию выключено), выбрать каталог установки команды
  `dsh` и канал обновлений stable/nightly. При включённом трее закрытие окна
  скрывает его, а сервер продолжает работать; в меню трея есть «Открыть» и
  «Выйти»;
* в полях ввода WebKit показывает локализованное контекстное меню
  (отменить/повторить, вырезать/копировать/вставить, удалить, выделить всё);
* изображения из системного буфера обмена вставляются в композер как
  вложения (Ctrl+V или «Вставить» в контекстном меню): shell читает картинку
  через GTK clipboard и отправляет странице синтетический `paste` с `File`;
  обычная текстовая вставка при этом не меняется;
* горячие клавиши: `Ctrl+R`/`F5` — обновить, `Ctrl+±`/`Ctrl+0` — масштаб,
  `F11` — полный экран, `F12` — инструменты разработчика, `Ctrl+Q` — выход;
* запоминает размер и положение окна, локаль интерфейса (ru/en) и синхронизирует
  тёмную тему GTK с `data-ds-theme-source` веб-интерфейса;
* скачивания сохраняются с очищенным именем файла; внешние ссылки открываются
  в системном браузере, произвольные схемы и `file:` как переходы заблокированы.

Самой оболочке нужны только системные Python 3, PyGObject и WebKitGTK 4.1.
Node.js, `dsh` и `pnpm` могут быть системными или поставляться встроенным
runtime; Python-пакеты для офисных инструментов ставятся в системный Python.

## Требования

| Дистрибутив | Команда |
|---|---|
| Ubuntu / Debian / Mint | `sudo apt install python3-gi gir1.2-webkit2-4.1` |
| Fedora | `sudo dnf install python3-gobject webkit2gtk4.1` |
| Arch / Manjaro | `sudo pacman -S python-gobject webkit2gtk-4.1` |

Нужен установленный CLI DeepSeek Harness: `npm install -g @deepseek-ai/dsh`
(или уже установленное приложение DeepSeek Harness Desktop для macOS/Windows —
его `dsh` тоже подойдёт, если он доступен в `PATH`). Если установлен встроенный
runtime (см. раздел ниже), системные Node.js и `dsh` не требуются.

Опционально для сворачивания в трей нужен AppIndicator:
`sudo apt install gir1.2-ayatanaappindicator3-0.1` (в GNOME также может
понадобиться расширение AppIndicator). Без него приложение работает, а
настройка трея недоступна.

## Установка

```sh
cd dsh-desktop-linux
./install.sh
```

Скрипт копирует файлы в `~/.local` и создаёт:

* `~/.local/share/dsh-desktop/` — сама программа и ресурсы;
* `~/.local/share/dsh-desktop/runtime/` — встроенный runtime, если в дереве
  исходников собран `dist/runtime` (см. «Встроенный runtime»);
* `~/.local/bin/dsh-desktop` — команда запуска;
* `~/.local/share/dsh-desktop/bin/dsh` — launcher для управляемой команды `dsh`;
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

## Управление командой dsh

Меню → **Управление командой dsh…** позволяет установить управляемый симлинк
`~/.local/bin/dsh` (или каталог из настройки) на launcher приложения, исправить
его или удалить. Если в этом месте уже есть чужая команда `dsh`, приложение
предупредит и после подтверждения сохранит её в
`.dsh-command-backup-<uuid>`; при удалении прежняя команда восстанавливается.
Владение подтверждается файлом `.dsh-desktop-command.json` и fingerprint,
поэтому внешние изменения не перезаписываются (`ESTALE`/`EOWNERSHIP`).

Все операции доступны без графического интерфейса:

```sh
dsh-desktop --manage-command inspect [--command-dir DIR]
dsh-desktop --manage-command install --expected FINGERPRINT [--command-dir DIR]
dsh-desktop --manage-command remove --expected FINGERPRINT [--command-dir DIR]
```

`uninstall.sh` перед удалением приложения удаляет только управляемый симлинк и
восстанавливает сохранённую прежнюю команду.

Каталог установки команды можно изменить в **Настройки…** → «Каталог команды
dsh» (кнопки «Выбрать…»/«По умолчанию»). Если выбранный каталог не входит в
`PATH` (с учётом PATH login-оболочки), в диалоге показывается предупреждение.

## Встроенный runtime (bundled)

Свой bundle собирается из публичных пакетов и кладётся в `runtime/` установочного
префикса. Внутри: `bin/node`, `bin/dsh`, `bin/pnpm`, `node_modules/@deepseek-ai/dsh`
(со всеми зависимостями) и `runtime.json` с версиями, платформой/архитектурой,
`sharedPackages`, списком `files` (`bytes`, `sha256`, `executable`) и
`payloadDigest`.

Сборка (нужны сеть и установленный `@deepseek-ai/dsh`; Node берётся из `--node`
или из `PATH`/nvm и должен удовлетворять `^24.22.3 || >=26.13.1`; pnpm 11.28.5
скачивается из npm-реестра):

```sh
python3 tools/build-runtime.py --output dist/runtime
./install.sh
```

При желании можно сразу сделать архив:

```sh
python3 tools/build-runtime.py --archive dist/dsh-desktop-runtime-0.3.0-rc.5-linux-x64.tar.gz
```

Текущий собранный комплект: `dsh 0.3.0-rc.5`, Node `24.24.0`, pnpm `11.28.5`,
≈890 МБ (≈44 тыс. файлов). Готовый архив:
`dist/deepseek-harness-desktop-runtime-0.3.0-rc.5-linux-x64.tar.gz` (272 МБ,
sha256 `97f0266e62238d0bf7dcb955ba71fa6b48618e8bacfb9b31963f19804163023b`). `install.sh` копирует `dist/runtime` в
`~/.local/share/dsh-desktop/runtime` (или в путь из `DSH_DESKTOP_RUNTIME_SOURCE`).

Проверка и обновление:

```sh
dsh-desktop --verify-runtime                 # полная проверка sha256/payloadDigest
dsh-desktop --install-runtime PATH           # каталог или .tar.gz/.tar.xz/.zip
```

`--install-runtime` полностью проверяет манифест, атомарно заменяет `runtime`
(сохраняя `runtime.previous` для отката); при любой ошибке прежний runtime
остаётся на месте. В GUI: **меню → «Установить runtime из архива…»** — приложение
останавливает сервер, устанавливает архив, перезапускает сервер и показывает
ошибку/успех. Обновление встроенного runtime не использует глобальный npm.

В **Настройки…** есть режим runtime:

* `auto` (по умолчанию) — встроенный runtime, если он установлен и валиден,
  иначе системный `dsh`;
* `bundled` — только встроенный (при отсутствии/повреждении — ошибка без
  запуска повреждённого runtime);
* `system` — только системный `dsh`.

Явные `--dsh`, `DSH_DESKTOP_DSH` и сохранённый `settings.dsh_command` всегда
имеют приоритет. Активный runtime и версия видны в «Настройки…» и «О программе».
При активном встроенном runtime проверка обновлений npm отключается: обновлять
его нужно заменой архива.

**Python для офисных инструментов.** Встроенный Python primary runtime в этот
bundle не входит; офисные скиллы используют системный Python. Нужные пакеты
(ставьте в системный Python или venv, который выбран для DSH):

```sh
python3 -m pip install numpy pandas python-docx python-pptx openpyxl Pillow lxml XlsxWriter pypdf
```

## Обновления DeepSeek Harness

![Баннер обновления](docs/update.png)

Приложение запрашивает последнюю версию `@deepseek-ai/dsh` из реестра npm
через 4 секунды после запуска и затем раз в 6 часов. При ошибках проверки
интервал увеличивается с экспоненциальным backoff до 24 часов и джиттером
±20%. Если в реестре есть
версия новее установленной, под заголовком появляется баннер
«Доступно обновление DeepSeek Harness …» с кнопкой **Обновить**; крестик
скрывает баннер до следующего запуска. Проверку можно запустить вручную:
меню → **Проверить обновления** (появится диалог с результатом).

Кнопка «Обновить» обновляет ту копию `dsh`, которой пользуется приложение:

| Как установлен dsh | Команда обновления |
|---|---|
| кэш `npx` (`~/.npm/_npx/…`) | `npx -y @deepseek-ai/dsh@<версия> --version` — скачивается в новый каталог кэша, старая копия не переписывается |
| глобальный npm | `npm install -g @deepseek-ai/dsh@<версия>` |
| bun | `bun add -g @deepseek-ai/dsh@<версия>` |
| volta | `volta install @deepseek-ai/dsh@<версия>` |

Перед установкой показывается диалог с точной командой и версией. После успеха
приложение проверяет установленную версию, подхватывает новую копию,
перезапускает сервер `dsh web` и через несколько секунд ещё раз сверяет версию.
Для локальных и нестандартных установок кнопка не запускает чужие файлы, а
показывает команду для ручного обновления. Ошибки классифицируются (сеть, место
на диске, права, занято, команда не найдена, несовпадение версии) и пишутся в
`updates.jsonl`. Пока идёт обновление, кнопка заблокирована.

Автопроверку можно отключить: `DSH_DESKTOP_NO_UPDATE_CHECK=1` (ручная проверка
из меню продолжает работать). Для проверки нужен доступ к
`registry.npmjs.org`, для автоматического обновления — `npm`/`npx`, `bun` или
`volta` в `PATH` (приложение также ищет их в `PATH` login-оболочки).

Канал обновлений выбирается в **Настройки…**: `stable` использует dist-tag
`latest`, `nightly` — `nightly`/`next` (если тег `nightly` отсутствует).
Переключение на `nightly` требует явного подтверждения и предварительной
проверки наличия тега в npm-реестре; выбор сохраняется в `settings.json`.

Расписание можно настроить через окружение:
`DSH_DESKTOP_UPDATE_CHECK_INTERVAL_SECONDS` (по умолчанию 21600),
`DSH_DESKTOP_UPDATE_CHECK_MAX_BACKOFF_SECONDS` (86400) и
`DSH_DESKTOP_UPDATE_CHECK_JITTER` (0.2).

## Настройки и журналы

* `~/.config/dsh-desktop/settings.json` — версия 2: путь к `dsh`, порт,
  состояние окна, локаль, расписание обновлений, каталог команды,
  канал обновлений, режим runtime (`auto`/`bundled`/`system`), `close_to_tray`;
* `~/.local/state/dsh-desktop/app.log` — журнал приложения и вывода `dsh web`
  (обрезается при превышении 1 МБ);
* `~/.local/state/dsh-desktop/updates.jsonl` — журнал обновлений (только
  фиксированный набор полей, ротация 1 МБ);
* `~/.local/state/dsh-desktop/crash/` — crash-отчёты JSON (0600, последние 20);
* переменные окружения:
  * `DSH_DESKTOP_DSH` — путь к `dsh` (альтернатива `--dsh`);
  * `DSH_DESKTOP_RUNTIME_DIR` — переопределить каталог встроенного runtime
    (по умолчанию `~/.local/share/dsh-desktop/runtime`);
  * `DSH_DESKTOP_NO_DMABUF=1` — отключить DMA-BUF рендеринг WebKit
    (помогает при пустом/чёрном окне на некоторых драйверах Wayland/NVIDIA);
  * `DSH_DESKTOP_NO_UPDATE_CHECK=1` — не проверять обновления DeepSeek Harness
    автоматически (ручная проверка из меню остаётся);
  * `DSH_DESKTOP_VERBOSE=1` — дублировать журнал в stderr.

## Мониторинг официальной Linux-сборки

Скрипт проверяет, появилась ли официальная Linux-сборка DeepSeek Harness
Desktop: ссылки на странице `https://www.deepseek.com/harness/`, прямые
кандидаты `download.deepseek.com/desktop/dsh-latest-linux-*`, feed-каталоги
`dsh-desk/feeds/linux-x64|linux-arm64` и Linux-ассеты GitHub-релизов
`deepseek-ai/deepseek-harness`:

```sh
python3 tools/check-official-linux.py          # 0 — не найдено, 10 — найдено
python3 tools/check-official-linux.py --json   # подробный отчёт
```

Состояние и последний отчёт: `~/.local/state/dsh-desktop/official-linux-monitor.json`.
На 20.12.2026 официальная страница предлагает только macOS и Windows; при
появлении Linux-ссылки/ассета скрипт вернёт код 10 и перечислит найденные URL.
Наш встроенный bundle остаётся запасным вариантом до выхода официального
Linux-runtime.

Для фоновой проверки можно установить systemd user timer из `packaging/`:
он запускает `--quiet --notify` 4 раза в день (08:00, 12:00, 16:00, 20:00) и
показывает desktop-уведомление только при появлении Linux-сборки:

```sh
cp packaging/dsh-official-linux-monitor.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now dsh-official-linux-monitor.timer
```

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
запускается на свободном порту (ОС выбирает сама); при этом origin страницы
меняется, поэтому локальные данные WebKit для старого порта не используются.
Ошибка `EADDRINUSE` от самого сервера распознаётся отдельным сообщением. Уже
запущенный вручную
`dsh web` приложение не переиспользует: токен доступа живёт только в памяти
своего процесса, поэтому безопаснее закрыть ручной сервер или указать
`--attach` с адресом, который он напечатал.

**Ошибка запуска или сбой.** На странице ошибки доступны «Повторить», «Запустить
с чистым профилем» (отдельный профиль `dsh-desktop-safe`, созданный из
шаблона `web`, не трогает `~/.dsh/profiles/web`), «Указать путь к dsh…»,
копирование деталей, открытие журнала и crash-отчёта.

**Выбор каталога из веб-интерфейса.** WebKitGTK 4.1 не передаёт в
`run-file-chooser` признак выбора каталога (`webkitdirectory`), поэтому кнопка
выбора папки в веб-форме открывает обычный выбор файлов. Нативный диалог выбора
каталога доступен только в официальном Electron-приложении через его
desktop-бридж; в нашей оболочке это известное ограничение.

**Подтверждение выхода по активным задачам.** В режиме `dsh web` нет API или
IPC для опроса активных задач и взведённых напоминаний (это `quit-inspection`
приватного desktop-host), поэтому подтверждение выхода при активной работе
пока недоступно; сервер останавливается штатно с записью в журнал.

**Медленный первый запуск.** Первый старт профиля `web` инициализирует
`~/.dsh/profiles/web`; это может занять до минуты.

## Удаление

```sh
./uninstall.sh            # убрать приложение (управляемая команда dsh удаляется/восстанавливается)
./uninstall.sh --purge    # вместе с настройками и журналами
```

## Реализация

Оболочка — один процесс Python 3 на GTK 3 + WebKitGTK 4.1 без сторонних
Python-зависимостей; `dsh web` работает дочерним процессом. Код разделён на
модули и инструменты:

| Файл | Назначение |
|---|---|
| `dsh_desktop.py` | GTK-приложение, окно и WebKit, управление сервером, настройки, меню, трей, обновления, диагностика |
| `dsh_command_manager.py` | управляемый симлинк `dsh` в PATH: fingerprint, квитанция, lock, backup/restore |
| `dsh_runtime.py` | формат `runtime.json`, проверка манифеста/файлов, атомарная установка runtime с откатом |
| `tools/build-runtime.py` | сборка встроенного bundle из Node.js, публичного `@deepseek-ai/dsh` и pnpm |
| `tools/check-official-linux.py` | мониторинг официальной Linux-сборки |
| `tools/build-icons.py` | рендер PNG-иконок из `assets/icon.svg` |
| `tests/` | unit-тесты (`unittest`, 55 тестов, без сети) |

### Жизненный цикл и процессы

`main()` сначала разбирает аргументы. Служебные режимы (`--manage-command`,
`--verify-runtime`, `--install-runtime`, `--exec-dsh`, `--print-crash-dir`)
выполняются без графического интерфейса; остальные передаются в
`DesktopApp` (`Gtk.Application`, `HANDLES_COMMAND_LINE`, id
`ai.deepseek.dsh.Desktop`). Повторный запуск активирует существующее окно,
переданный URL открывается в нём, а `dsh://open` только фокусирует окно.

`DesktopApp.do_startup()` регистрирует действия меню, tray и обработчики
`SIGTERM`/`SIGINT`; `do_activate()` создаёт `DesktopWindow`, вызывает
`start()`, затем `present()`. `do_shutdown()` останавливает сервер, сохраняет
геометрию и освобождает tray.

`DshServer` запускает `dsh web --host 127.0.0.1 --port <порт> --no-open` в
отдельной сессии (`setsid`, `PR_SET_PDEATHSIG`), читает stdout, ловит строку
`dsh web: <URL>`, проверяет loopback-адрес и редактирует секретные query-параметры
(`token=***`) в журналах, ошибках и crash-отчётах. Остановка — `SIGTERM` с
ожиданием и затем `SIGKILL`. Режим безопасного запуска использует отдельный
профиль `dsh-desktop-safe` (`--profile dsh-desktop-safe --from-default-profile
web`), не трогая `~/.dsh/profiles/web`; `EADDRINUSE` распознаётся отдельно и
показывается на странице ошибки.

Окно содержит headerbar с меню и `WebKit2.WebView`; нативные страницы загрузки
и ошибки (журнал, повтор, безопасный профиль, копирование деталей, открытие
crash-отчёта) отображаются до/вместо веб-интерфейса. При включённом трее
закрытие окна скрывает его и оставляет сервер работать; реальный выход
останавливает сервер. Геометрия окна сохраняется в `settings.json`.

### Выбор dsh и встроенный runtime

`resolve_dsh_command()` соблюдает приоритет:

1. `--dsh`;
2. `DSH_DESKTOP_DSH`;
3. `settings.dsh_command`;
4. встроенный runtime (если режим `auto`/`bundled` и runtime валиден);
5. системные кандидаты: `PATH`, login-shell PATH, `~/.local/bin`, `~/.bun/bin`,
   `~/.volta/bin`, nvm и npx-кэш.

Каждый кандидат проверяется `--version`; вывод должен содержать версию
DeepSeek Harness, а `distributed shell`/`dancer's shell` отвергаются. Отвергнутые
кандидаты попадают в примечания на странице ошибки. `dsh_environment()` строит
`PATH` так, чтобы выбранный `dsh` и его Node.js были первыми: каталог выбранной
команды → login-shell PATH → nvm/volta/bun → текущий PATH.

Встроенный runtime лежит в `<каталог приложения>/runtime` (или в
`DSH_DESKTOP_RUNTIME_DIR`). `dsh_runtime.inspect_runtime()` проверяет:

* `schemaVersion`, `release.version`, `platform` и `arch` текущей системы;
* что все пути из `files` относительные, без `..`, и указывают на обычные файлы
  (не симлинки) с ожидаемым размером;
* при быстрой проверке перед запуском — SHA-256 ключевых файлов (`bin/node`,
  `bin/dsh`, `package.json` и `lib/bin.js` пакета `dsh`);
* при полной проверке (`--verify-runtime`, установка) — SHA-256 всех файлов и
  `payloadDigest` (SHA-256 по отсортированным строкам
  `path:sha256:bytes\n`).

Режимы задаются в «Настройки…»: `auto` (встроенный при валидности, иначе
системный), `bundled` (только встроенный; ошибка без запуска повреждённого) и
`system`. Активный runtime и версия показываются в настройках и «О программе».

Установка/обновление runtime (`dsh_runtime.install_runtime()`, CLI
`--install-runtime`, меню «Установить runtime из архива…»): источник (каталог или
`.tar.gz`/`.tar.xz`/`.zip`) распаковывается в staging, полностью проверяется,
затем `runtime` переименовывается в `runtime.previous`, а staging — в `runtime`;
при ошибке выполняется откат. В GUI перед установкой сервер останавливается и
после неё перезапускается. При активном встроенном runtime автоматическая
проверка npm отключается — обновление идёт только заменой архива.

`tools/build-runtime.py` собирает bundle: копирует совместимый Node.js
(`^24.22.3 || >=26.13.1`), установленный пакет `@deepseek-ai/dsh` со всеми
зависимостями, скачивает pnpm 11.28.5 из npm с проверкой integrity, создаёт
обёртки `bin/node`, `bin/dsh`, `bin/pnpm`, лицензии и `runtime.json`. Python
primary runtime в bundle не входит.

### Настройки, локаль, тема, трей и WebKit

`Settings` (`~/.config/dsh-desktop/settings.json`, версия 2) хранит путь к `dsh`,
порт, состояние окна, локаль, расписание обновлений и канал, каталог команды,
режим runtime, `close_to_tray`; неизвестные поля сохраняются, запись атомарная с
правами 0600.

Локализация оболочки — словари `STRINGS` (`ru`/`en`) и `tr()`; язык выбирается
в настройках (`auto`/`ru`/`en`) и применяется после перезапуска. Тема: в
top-frame WebKit внедряется `THEME_OBSERVER_JS` через `UserContentManager` с
каналом `dshThemeSource`; он слушает `data-ds-theme-source` и `data-ds-theme` и
передаёт `light`/`dark`/`system`, после чего GTK переключает
`gtk-application-prefer-dark-theme` (для `system` читается
`org.gnome.desktop.interface color-scheme`).

Трей опционален: `load_indicator_module()` ищет GI-модули
`AyatanaAppIndicator3`/`AppIndicator3`; launcher добавляет в `GI_TYPELIB_PATH`
пользовательский каталог `~/.local/lib/girepository-1.0`, если он есть. При
включённом `close_to_tray` и наличии трея окно скрывается, в меню индикатора
есть «Открыть»/«Выйти»; без AppIndicator настройка недоступна, приложение
работает как обычно.

Для редактируемых полей обрабатывается сигнал WebKit `context-menu`:
меню заменяется локализованным (undo/redo через
`execute_editing_command()`, cut/copy/paste/delete/select-all — штатные
`ContextMenuAction`; «Вставить» проходит через общий обработчик изображений).
WebKitGTK не кладёт картинку из системного буфера в `clipboardData` события
`paste` (он вставляет только `blob:`-`<img>`), поэтому `key-press-event` на
Ctrl+V перехватывает случай с изображением, читает PNG через
`Gtk.Clipboard` и диспетчеризует синтетическое событие `paste` с
`DataTransfer`/`File` — его уже обрабатывает штатный composer DSH. Обычный
текст и `Ctrl+Shift+V` остаются на стандартном пути WebKit; выбор файлов в
`run-file-chooser` передаёт WebKit список строковых путей
(`get_filenames()`), а не `Gio.File`. Скачивания обслуживаются через
`download-started` и
`decide-destination`: имя очищается и берётся из ответа/`Content-Disposition`,
показывается диалог сохранения. Разрешения WebKit ограничены: same-origin
только аудио с main-frame, видео и остальные запросы отклоняются. Внешние
`http(s)`-ссылки открываются в системном браузере, переходы на `file:` и
неизвестные схемы блокируются.

### Обновления

`fetch_latest_dsh_version()` ходит в npm-реестр за dist-tag: `stable` → `latest`,
`nightly` → `nightly` с запасным `next`. Переключение на `nightly` требует
подтверждения и предварительной проверки тега; выбор хранится в
`settings.updates.channel`. Сравнение версий — semver с учётом pre-release.
Расписание задаётся `interval_seconds`/`max_backoff_seconds`/`jitter` и
переопределяется `DSH_DESKTOP_UPDATE_CHECK_*`; ошибки классифицируются
(`network`, `space`, `permission`, `busy`, `missing-command`,
`version-mismatch`) и повторяются с backoff. Установка запускает выбранный
пакетный менеджер (`npm`/`bun`/`volta`) после подтверждения, проверяет версию и
перезапускает сервер; журнал `updates.jsonl` пишет только whitelist-поля и
ротируется по 1 МБ.

### Команда `dsh` в PATH

`dsh_command_manager.py` устанавливает в каталог из настроек (по умолчанию
`~/.local/bin`) только управляемый симлинк на launcher приложения; чужой
`dsh` предварительно сохраняется в backup. Владение подтверждается
fingerprint и квитанцией `.dsh-desktop-command.json`, операции защищены
блокировкой; при ошибке выполняется восстановление. `uninstall.sh` удаляет
управляемый симлинк и возвращает прежнюю команду. GUI-диалог и headless-режим
`--manage-command inspect|install|repair|remove --expected FP` используют общий
код. Команда `dsh` из терминала запускает `dsh_desktop.py --exec-dsh`, который
выбирает runtime по тем же правилам, что и GUI.

### Диагностика и журналы

`app.log` ротируется при 1 МБ; в него пишутся события приложения и вывод
`dsh web` после редакции секретов. Crash-отчёты — JSON с правами 0600 в
`~/.local/state/dsh-desktop/crash/` (последние 20), включают версии, окружение,
хвост журнала и argv без токенов; телеметрия не отправляется. Флаги
`--snapshot`, `--snapshot-delay`, `--quit-after` и `--print-crash-dir`
используются для диагностики и скриншотов.

### Мониторинг официальной сборки

`tools/check-official-linux.py` проверяет страницу загрузки
`deepseek.com/harness`, прямые кандидаты `download.deepseek.com/desktop/
dsh-latest-linux-*`, feed-каталоги `dsh-desk/feeds/linux-*` и Linux-ассеты
GitHub-релизов, сохраняет отчёт в
`~/.local/state/dsh-desktop/official-linux-monitor.json`; код возврата 10 —
найдена Linux-сборка. `packaging/dsh-official-linux-monitor.{service,timer}`
запускают проверку 4 раза в день и показывают desktop-уведомление при
появлении сборки.

### Тестирование

```sh
python3 -m py_compile dsh_desktop.py dsh_command_manager.py dsh_runtime.py \
  tools/build-runtime.py tools/check-official-linux.py
python3 -m unittest discover -s tests -v
```

55 тестов покрывают: запуск/URL-валидацию и редакцию токенов, безопасный профиль,
среду Node/`dsh`, настройки и миграцию v1→v2, локаль, обновления (semver,
backoff, классификация ошибок, каналы, журнал), менеджер команды, tray-политику,
контекстное меню, генерацию скрипта вставки изображения из буфера, валидацию runtime (размеры, SHA-256, platform/arch, path
traversal, payloadDigest), атомарную установку и откат, разрешение bundled
runtime. Сеть в unit-тестах не используется.

## Разработка

```sh
python3 tools/build-icons.py          # пересобрать PNG из assets/icon.svg
python3 tools/build-runtime.py        # собрать dist/runtime (нужны Node и dsh)
python3 tools/check-official-linux.py # проверить официальную Linux-сборку
python3 -m py_compile dsh_desktop.py dsh_command_manager.py dsh_runtime.py \
  tools/build-runtime.py tools/check-official-linux.py
python3 -m unittest discover -s tests -v
```

Лицензия: MIT.

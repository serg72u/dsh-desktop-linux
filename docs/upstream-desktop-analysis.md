# DeepSeek Harness Desktop 0.3.0-rc.4: разбор сборок macOS и Windows

Дата разбора: 19.12.2026. Цель — понять, как устроен официальный десктоп
DeepSeek Harness, и выделить наработки, применимые к нашему
`dsh-desktop-linux` (Python + GTK/WebKitGTK).

## Артефакты

| Файл | Размер | SHA-256 |
|---|---:|---|
| `deepseek-harness-0.3.0-rc.4-win-x64.exe` | 312 770 288 | `3fecf421897df50603e2a559ca900212b5274d629ab2621dba8c64478a5d2e0f` |
| `deepseek-harness-0.3.0-rc.4-mac-arm64.dmg` | 287 456 312 | `64d420cec68f609e176d02242b251bd97d887fa3244a12e7311c06ca52c11e95` |

Метод: REA (`analyze_javascript_application`, `inspect_electron_fuses`,
`inspect_binary_hardening`, `inspect_artifact`/`inspect_pe_*`), плюс
распаковка носителей: Windows — NSIS через `7z` 23.01 (скачан в `/tmp`,
система не менялась), macOS — DMG (UDIF, HFS+ с xz-блоками) разобран
скриптом на Python; готовые `app.asar` затем инвентаризированы REA.

## Коротко

* Официальный десктоп — **Electron 44.11.5**-оболочка с полностью
  встроенным runtime: `dsh` 0.3.0-rc.4 (389 пакетов, 23 тыс. файлов),
  Node 24.22.3, pnpm 11.28.5 и Python 3.12.14 с набором библиотек.
  Код оболочки на macOS и Windows **один и тот же** (`lib/main.js`,
  `package.json`, preload-скрипты совпадают по SHA-256), различаются
  только нативные аддоны, update-фид и упаковка/подпись.
* Оболочка запускает не `dsh web` напрямую, а отдельный
  **Desktop Host** (`@deepseek-ai/dsh-desktop-host`) под
  `ELECTRON_RUN_AS_NODE=1`, в профиле `desktop` каталога `~/.dsh`:
  `--no-open --host 127.0.0.1 --port 0`. Порт случайный, аутентификация —
  приватный cookie-секрет, UI отдаётся через собственный
  привилегированный протокол `dsh-app://app/` с проксированием HTTP/WS.
  Это даёт стабильный origin и не отдаёт токен в URL страницы.
* Вокруг этого — развитая обвязка: single-instance и `dsh://open`,
  welcome/вход по API-ключу и аккаунту, tray и подтверждение выхода,
  каналы обновлений stable/nightly, обязательные обновления,
  crash-recovery с отключением плагинов, менеджер команды `dsh` в PATH
  (macOS/Windows), проверка прав и sender-origin для IPC, локализация на
  8 языков, настраиваемые горячие клавиши.
* В коде уже есть Linux-ветки (feed `desktop-linux`, профиль
  `desktop:linux`, policy для linux x64/arm64, Linux-ветка в
  CLI-лаунчере `runtime/cli/bin/dsh`), но в этих установщиках Linux-сборки
  нет: нативных Linux-аддонов и Linux-пакета в `/home/serg72u/Загрузки`
  не обнаружено.

## 1. Что лежит внутри установщиков

### Windows

* Установщик — PE32 (x86 stub), **NSIS 3 Unicode**, 312 770 288 байт.
  Внутри: `$PLUGINSDIR/app-64.7z` (311 555 659 байт, LZMA2:20 BCJ,
  8 032 файла, после распаковки 1 177 369 687 байт), `dsh-7za.exe`,
  `Uninstall DeepSeek Harness.exe`, плагины `UAC.dll`, `nsDialogs.dll`,
  `StdUtils.dll`, `System.dll`, `WinShell.dll`, `window-frame.dll`,
  брендированные BMP (dark/light, 1x/2x), лицензии 7-Zip.
* Version info: ProductName `DeepSeek Harness`, FileDescription
  `Electron desktop shell for a bundled dsh runtime and external plugins`,
  CompanyName `Hangzhou DeepSeek Artificial Intelligence Co., Ltd.`,
  версия `0.3.0-rc.4`.
* `resources/`: `app.asar` 244 857 701 байт (23 208 файлов),
  `app.asar.unpacked` 276 093 794 байт, `runtime/` 270 412 626 байт,
  `app-update.yml`, `tray.ico`, `elevate.exe`, `icon.png`,
  `default_app.asar`, `version` (`44.11.5`).
* `resources/app-update.yml`:
  `provider: generic`, `url: https://download.deepseek.com/dsh-desk/feeds/win-x64/`,
  `channel: stable`, `updaterCacheDirName: '@deepseek-aidsh-desktop-updater'`,
  `publisherName: CN=Hangzhou DeepSeek Artificial Intelligence Co., Ltd.`.
* PE-заголовки приложения: x86_64, ASLR/NX/CFG, Authenticode-каталог
  присутствует (валидность подписи на Linux не проверялась).

### macOS

* DMG — UDIF с HFS+-томом (arm64), приложение
  `DeepSeek Harness.app`, симлинк `Applications -> /Applications`,
  `icon.icns`, фон и `.VolumeIcon.icns`.
* `Info.plist`: `CFBundleIdentifier = com.deepseek.dsh`,
  `CFBundleShortVersionString = 0.3.0-rc.4`,
  `LSMinimumSystemVersion = 13.0`,
  `LSApplicationCategoryType = public.app-category.developer-tools`,
  локализации `en, zh_CN, ja, es, fr, de, ru, pt`,
  `ElectronAsarIntegrity` для `app.asar` и `default_app.asar`,
  ATS разрешает arbitrary loads и local networking, есть описания
  microphone/camera/Bluetooth и т.п.
* Размеры: `.app` 789 705 931 байт, `app.asar` 246 219 345 байт
  (23 275 файлов), `app.asar.unpacked` 239 021 613 байт,
  `runtime/` 315 890 601 байт; в `runtime/primary-runtime/dependencies`:
  python 172 224 296, node 122 030 573, pnpm 21 546 532 байт.
  Frameworks (Electron) 301 074 224 байта.
* В бинарнике присутствуют строки entitlements:
  `com.apple.security.cs.allow-jit`,
  `com.apple.security.cs.allow-unsigned-executable-memory`,
  `com.apple.security.cs.disable-library-validation`,
  `com.apple.security.device.audio-input`.
  Валидность подписи и notarization на Linux не проверялись.

### Общий runtime и манифесты

* `runtime/versions.json`: `{schemaVersion:1, node:"24.22.3", pnpm:"11.28.5"}`.
* `runtime/primary-runtime/runtime.json` (mac/win): `desktopVersion`,
  `platform`, `arch`, `payloadDigest`, `python: "3.12.14"`,
  `node: "24.22.3"`, `pnpm: "11.28.5"`, `pythonPackages`:
  numpy 2.3.5, pandas 3.0.1, python-dateutil, six, tzdata, python-docx,
  python-pptx, openpyxl, Pillow, lxml, XlsxWriter, pypdf,
  typing_extensions, et_xmlfile.
* `dsh/desktop-runtime.json` (внутри `app.asar`): `schemaVersion: 1`,
  `release: {version:"0.3.0-rc.4", hostProtocolVersion:5,
  nodeVersion:"24.22.3", pnpmVersion:"11.28.5"}`, `platform`, `arch`,
  389 `sharedPackages`, 22 092 файла с `bytes`/`sha256`/`executable`.
  Оболочка проверяет этот манифест (`readDesktopRuntime`) при старте и
  подготовке профиля.
* Обёртки runtime:
  * `runtime/bin/node` и `node.cmd` выставляют `ELECTRON_RUN_AS_NODE=1`
    и запускают `$DSH_DESKTOP_NODE_EXECUTABLE --expose-internals`;
  * `runtime/cli/bin/dsh` (sh) и `dsh.cmd` (cmd) запускают
    `dsh-desktop-host/lib/cli.js` через Electron-as-Node;
    на Linux-ветке sh-скрипт ищет исполняемый файл
    `$resources/../deepseek-harness` (признак planned Linux-раскладки);
  * `runtime/cli/command-manager.js`, `command-path.ps1`, `link-entry` —
    управление командой `dsh` в PATH.
* В `app.asar` лежит весь `dsh`-runtime: `@deepseek-ai/dsh` 0.3.0-rc.4 и
  388 других пакетов, включая нативные (`libreoffice-kit` ~199 МБ на
  Windows, `sherpa-onnx`, `sharp`, `ripgrep`, CUA-бинарники и т.п.).
  В `app.asar.unpacked` — `lib/native/<platform-arch>/` (frame-forwarding,
  shared-texture-hop/ingress) и распакованные нативные пакеты.

### Electron fuses и подсистемы безопасности

Одинаково на обеих платформах: `RunAsNode` — enabled (нужен CLI),
`EnableCookieEncryption` — disabled, `EnableNodeOptionsEnvironmentVariable`
— enabled, `EnableNodeCliInspectArguments` — enabled,
`EnableEmbeddedAsarIntegrityValidation` — disabled,
`OnlyLoadAppFromAsar` — disabled, `GrantFileProtocolExtraPrivileges` —
enabled. То есть защита целостности ASAR в рантайме не включена, хотя
хеши в `Info.plist` объявлены.

## 2. Как запускается и работает Desktop Host

Это самое важное для нашей Linux-оболочки.

* `DSH_HOME` общий с CLI (`~/.dsh`); desktop-профиль —
  `~/.dsh/profiles/desktop`. `DesktopProjectManager` создаёт профиль из
  web-шаблона, добавляет в список бандлов `@deepseek-ai/dsh-desktop-host`,
  пишет `pnpm-workspace.yaml` (`nodeLinker: hoisted`,
  `autoInstallPeers: false`, whitelist `allowBuilds`: node-pty, koffi,
  fs-ext, dsh-subprocess-local) и мигрирует старую настройку.
  Операции записи профиля идут под `<profile>/lock` (O_EXCL + PID).
* Main-процесс запускает Host так (`DesktopHostProcess.start`):
  * исполняемый файл — сам Electron (`process.execPath`), обёрнутый в
    `ELECTRON_RUN_AS_NODE=1`;
  * аргументы: `--expose-internals [--inspect=127.0.0.1:<port>]
    <runtimeDir>/node_modules/@deepseek-ai/dsh-desktop-host/lib/index.js
    <runtimeDir> <projectDir> <primaryRuntime>
    [<pnpm.mjs> <nodeBin>] [--frame-receiver-path <addon>]`;
  * `cwd` = профиль (`~/.dsh/profiles/desktop`), stdio
    `['ignore','pipe','pipe','ipc']`, stderr-хвост хранится (64 КБ);
  * окружение: `ELECTRON_RUN_AS_NODE=1`, `DSH_DESKTOP_NODE_EXECUTABLE`,
    `PATH` с `runtime/bin`, `DSH_CLIENT_VERSION`;
    перед запуском подхватывается окружение login-shell (важно для GUI-
    запуска на macOS).
* Handshake: Host шлёт в IPC `{type:"starting", runId}`; main отвечает
  `{type:"desktop-auth", secret}` (32 случайных байта base64url, 43
  символа). Host поднимает профиль `desktop` через `runProfile`:
  `environment: loadLayeredEnv("dsh")`, `profile: "desktop"`,
  args `["--no-open","--host","127.0.0.1","--port","0"]`,
  `DSH_PRIMARY_RUNTIME` = `runtime/primary-runtime`.
* Пакет `dsh-desktop-host`:
  * регистрирует authentication-провайдер
    (`@deepseek-ai/dsh-host-authentication-desktop`), который принимает
    cookie `dsh-desktop-session=<secret>` (сравнение `timingSafeEqual`);
  * после старта проверяет свой credential, шлёт
    `{type:"ready", url, injections}`; URL всегда
    `http://127.0.0.1:<random-port>/`; main сохраняет cookie для своих
    запросов;
  * публикует `platform-session` (аккаунт DeepSeek), `plugin-operation`
    (диагностика операций с плагинами), `fatal`;
  * управляется IPC-контролем: `shutdown`,
    `quit-inspection` (активные задачи/таймеры),
    `update-tasks` (`inspect|lock|unlock` — admission-lock для
    обновления), `file-drag-resource`/`file-drag-cancel` (проверка
    локального файла перед drag-out).
* Окно приложения грузит **`dsh-app://app/`** (зарегистрирован как
  privileged scheme: standard, secure, supportFetchAPI, corsEnabled,
  stream, codeCache). Обработчик:
  * `/`, `/index.html`, `/assets/*`, `/favicon.svg`,
    `/manifest.webmanifest` отдаёт статику из
    `dsh-web-frontend/dist` (в `index.html` добавляет
    `globalThis.__DSH_BOOT_READY__ = Promise.withResolvers()`);
  * всё остальное проксирует на реальный Host-URL, подставляя cookie,
    убирая `Host`/`Origin`/`Cookie`/`Sec-Fetch-Site`, не пробрасывая
    `Set-Cookie`, `Content-Encoding`, `Content-Length`, hop-by-hop
    заголовки; для `/plugins/*` форсит `cache-control: no-store`;
  * WebSocket-запросы `ws://127.0.0.1/*` к Host переписывает с
    `Origin: http://127.0.0.1:<port>` и cookie;
  * при старте удаляет старые `dsh-auth-*` cookie с Host-хоста.
* Практический итог: **стабильный origin** (`dsh-app://app`) при
  случайном порту бэкенда, токен не доступен JS страницы и не попадает в
  URL/историю, а проксируется только собственный Host.

### Что это даёт для desktop-функций

Профиль `desktop` включает в web-композиции вещи, которых нет в обычном
`web`-профиле (`dsh-web-app/cordis.patch.yml`):

* при заданном `DSH_PRIMARY_RUNTIME` (и только для профиля `desktop`)
  включается инструмент `load_workspace_dependencies` и Office-скиллы
  переключаются на встроенный Python (`workspace-dependencies`), иначе —
  на системный Python пользователя (`user`);
* включаются desktop-only product analytics и
  `ui-sidebar-browser` (вкладки встроенного браузера);
* `dsh-desktop-host` добавляет `remote-config`.

Важно: `@deepseek-ai/dsh-desktop-host` и
`@deepseek-ai/dsh-desktop-runtime` — приватные пакеты, их нет в
публичном npm-пакете `dsh` (проверено: в глобально установленном
`dsh` 0.3.0-rc.4 есть `dsh-web-app`, `dsh-tool-workspace-dependencies`,
но нет `dsh-desktop-host`). То есть просто вызвать `dsh --profile desktop`
с публичным CLI недостаточно — нужен либо официальный desktop-runtime,
либо своя реализация хоста.

## 3. Окна, меню, жизненный цикл

* Single-instance lock (`requestSingleInstanceLock`), второй запуск
  фокусирует окно. В packaged-режиме регистрируется схема `dsh://`
  (`app.setAsDefaultProtocolClient("dsh")`), `open-url` обрабатывает
  `dsh://open` только для фокуса окна.
* Главное окно: 1280×820, минимум 520×600 (во время onboarding минимум
  960×600), `sandbox: true`, `contextIsolation: true`,
  `nodeIntegration: false`, `webSecurity: true`, `webviewTag` только для
  главного окна. macOS — `hiddenInset` + vibrancy, Windows —
  `hidden` + `titleBarOverlay` с цветами темы; контекстное меню
  (undo/cut/copy/paste/select all) собирается вручную.
* Навигация: внешние `http`/`https`-ссылки уходят в системный браузер,
  окно не покидает свой origin/protocol; `will-attach-webview` для
  гостей ограничен арендой; разрешения (микрофон) проверяются отдельно.
* Закрытие окна не завершает процесс: на Windows — скрытие в трей
  (с одноразовым подтверждением и маркером
  `userData/background-close-confirmed`), на остальных — hide;
  `app.quit()`/меню «Выход» запускает подтверждение, если Host сообщает
  о активных задачах (`quit-inspection`: running-агенты, очередь,
  jobs, взведённые scheduled-напоминания). Graceful stop Host: IPC
  `shutdown` → 10 с ожидания → SIGTERM → 5 с → SIGKILL.
* Трей (Windows): иконка `tray.ico` видна всегда, клик открывает окно,
  контекстное меню «Открыть/Выйти», локализуется.
* Меню приложения: About, Settings (фокус главного окна), Check updates,
  Manage dsh Command (macOS/Windows), devtools; на Windows — собственное
  popup-меню через IPC (`dsh-desktop:windows-menu`), на macOS —
  `editMenu`/`windowMenu`.
* Горячие клавиши: собственный слой (`installDesktopShortcuts`) с
  профилями `desktop:macos|windows|linux`, сохраняет в
  `userData/keybindings.json`, принимает ввод в ифреймах/webview и
  отправляет веб-UI; окно может управлять клавишами через
  `dshDesktop.keyboard`.
* Тема/локаль: preload наблюдает `html[data-ds-theme-source]` и
  синхронизирует `nativeTheme`; локаль хранится в
  `userData/desktop/locale-cache`, меню и окна перерисовываются;
  поддерживаются 8 языков (ru есть). Windows-appearance (цвет titlebar)
  передаётся из рендерера в main отдельным IPC.

### Welcome, аккаунт, платёжные страницы

* Welcome-окно 600×700, фиксированное, sandboxed preload; показывается,
  если нет ни аккаунта DeepSeek, ни API-ключа. Варианты:
  вход по аккаунту в браузере (ссылка/копирование), ввод API-ключа
  (через Host RPC `credentials.set` и `credentials.describe`),
  пропуск. Локаль/тема читаются из настроек Host.
* Account backend ходит в Host по HTTP JSON-RPC (`/api/<ns>/<method>`):
  `settings.describe`, `llm.listConfigurableProviders`,
  `credentials.describe/set`, `productAnalytics.enabled/report` —
  с явным cookie, без cookie-jar. UI-аналитика ограничена whitelist
  событий.
* `dshPlatform` (`PlatformView`) — встроенный `WebContentsView` для
  страниц `usage`/`top-up`: отдельная сессия-партиция на аккаунт,
  инъекция заголовков `x-client-platform` (`desktop-mac|desktop-win|
  desktop-linux`), `x-client-version`, `x-client-locale`,
  `x-client-timezone-offset`, `x-client-bundle-id: ""`; заголовки
  снимаются на чужих origin; все разрешения запрещены; навигация только
  внутри origin аккаунта; bootstrap-секрет (origin, token, locale)
  отдаётся только preload текущего main-frame.
* Действия с файлами: `fileActions.save` (скачивание с проверкой
  владельца, имени, `mode=download|saveAs`, уникальные имена в
  Downloads, удаление недокачанного), `readClipboardImage` (проверка
  URL, ручной редирект до 20, лимит 64 МБ, таймаут 30 с, прерывание
  при навигации/закрытии), выбор каталога, drag-out файлов,
  авторизуемый через Host (проверка fs + SHA-256).

## 4. Обновления

* `electron-updater` с `GenericProvider`; фид из `app-update.yml`
  (`.../feeds/mac-arm64/`, `.../feeds/win-x64/`), канал по умолчанию
  `stable` (в `package.json` `dshDesktopUpdateChannel`), состояние
  каналов — в `userData/desktop/settings.json` (атомарная запись с
  блокировкой; при ошибке — `settings.json.save.jsonl`).
* Каналы `stable`/`nightly`; `nightly` включается только явным
  подтверждением (`updatesChannelUnlock`), UI получает состояние через
  `dshDesktop.updates` (protocolVersion 1).
* Провайдер добавляет к запросам `.yml` только несекретные заголовки:
  `x-dsh-config-version`, `x-client-update-channel`,
  `x-client-channel-source`, `x-client-version`,
  `x-client-bundled-dsh-version`, `x-client-platform` (в т.ч.
  `desktop-linux`), `x-client-arch`, `x-client-device-id` (`.updaterId`).
* Проверка: интервал по умолчанию 10 минут, максимальный backoff 1 час,
  jitter 0.2 (настраивается env `DSH_DESKTOP_UPDATE_CHECK_*`),
  монотонный дедлайн, ручной запуск; ошибки проверки — отдельный вид.
* Установка: `autoDownload=false`, `autoInstallOnAppQuit=false`;
  скачивание и установка — отдельные пользовательские подтверждения.
  Перед установкой: проверка активных задач Host, lock admission,
  подтверждение «остановить задачи?», grace-stopping Host, ожидание
  `shutdown-complete`, только затем `quitAndInstall`. При отмене/ошибке
  Host поднимается обратно.
* Обязательные обновления (`DesktopMandatoryUpdatePolicy`): из
  `package.json` `dshMandatoryUpdatePolicy` (origin
  `https://harness.deepseek.com`, `allowedPageOrigins`, режим
  аутентификации, в т.ч. `feishu-test`/anonymous), проверки при
  запуске/смене канала/вручную; отдельное mandatory-окно с preload,
  блокирует обычные окна; поддерживает политику авторизации и
  скачивание/установку по версии.
* Диагностика обновлений: опциональный JSONL-журнал
  (`DSH_DESKTOP_UPDATE_JOURNAL_DIR`), только whitelist полей
  (phase, targetVersion, percent, operation, фиксированный код ошибки);
  классификация ошибок для локализованных сообщений (сеть, место на
  диске, права, занято, остановка, изменились задачи,
  полноэкранный режим и т.д.).

## 5. Надёжность, диагностика, безопасность

* Crash report пишется в `logs` Electron: версия/платформа/Electron/Node/
  locale, фаза (startup/running), ошибка, Host-диагностика (до 64 КБ),
  хвост ошибок консоли renderer, история операций плагинов. Диалог:
  «Выход», «Перезапуск», «Отключить сторонние плагины», «Открыть отчёт».
  Для `EADDRINUSE` — отдельный текст про уже запущенный DSH.
  Отключение плагинов делает `sanitizeProfile("dsh", profile,
  DESKTOP_BUNDLES)` с бэкапом патча.
* `OperationJournal` — ограниченный журнал операций плагинов в
  `userData/plugin-operations` (сегменты 256 КБ, запись 4 КБ, очередь
  64 КБ) с атомарной ротацией/восстановлением; Host шлёт операции по IPC
  с ограничением очереди (32).
* Sender-проверки IPC: `assertDesktopSender` (origin
  `dsh-app:` + hostname `app`), проверка конкретного webContents/
  mainFrame в большинстве обработчиков; Windows/guests — отдельные
  проверки. `contextIsolation`/`sandbox`/`webSecurity` включены;
  `preload-app` пробрасывает в страницу только `dshDesktop` (27 методов
  в 11 группах), `dshPlatform`, `dshDesktopBoot`, `__DSH_LOCALE__`,
  `__DSH_DIRECTORY_PICKER__`, `__DSH_HOST_PATHS__`, `dshOnboarding`.
* Сессии: главная разрешает permission-запросы по origin (микрофон —
  только main-frame и только audio, на macOS — с системным запросом);
  platform/guest-сессии запрещают все permission, скачивания, опасные
  протоколы, Basic-auth и навигацию вне разрешённого.
* Профиль и настройки: `<profile>/lock` от гонок, атомарные записи
  (`writeFileAtomic` + rename, на Windows ретраи), журнал ошибок записи;
  command-менеджер ведёт ownership-receipt и fingerprint, делает бэкап
  прежней команды и восстанавливает её.

## 6. Что из этого стоит взять в DSH-desktop-linux

Наш текущий `dsh_desktop.py` (см. README): Python 3 + GTK3 + WebKitGTK 4.1,
запускает найденный в системе `dsh web --port <3080|0> --no-open`,
показывает URL с токеном, хранит настройки окна и умеет обновлять
`dsh` через npm/npx/bun/volta. Уже есть единый экземпляр (Gtk.Application),
нативные страницы загрузки/ошибки, обновления, горячие клавиши, меню,
логи, `--attach`, `--dsh`, `--port`.

Ниже — что имеет смысл перенять (по убыванию ценности/трудоёмкости).

### P1. Менеджер команды `dsh` в PATH (готовый паттерн, Linux пока нет у официальных)

Официальные поддерживают это только на macOS (`/usr/local/bin/dsh` →
симлинк на launcher) и Windows (user PATH → `runtime/cli/bin/dsh.cmd`),
на Linux возвращают `EUNSUPPORTED`. При этом наша проблема острая: в
Debian/Ubuntu `/usr/bin/dsh` — чужой Distributed Shell.

Что взять:
* install/remove/repair симлинка `~/.local/bin/dsh` (или выбранного
  каталога) на наш launcher/runtime с **ownership-receipt**
  (`.dsh-desktop-command.json`: schemaVersion, launcher, fingerprint
  установленного симлинка, backup);
* перед изменением — fingerprint текущего файла/симлинка; если пришёл
  чужой `dsh`, показать предупреждение и после подтверждения сохранить
  бэкап `.dsh-command-backup-<uuid>`, а не перезаписывать молча;
* восстанавливать прежнюю команду при удалении; при внешнем изменении —
  `ESTALE`;
* проверка `command -v dsh` после установки в login-shell (в официальном
  коде это делает `shellCommand()` через `shell -ilc`), чтобы показать
  «команда затенена другим dsh»;
* пункт меню «Управление командой dsh…».
Это самостоятельная небольшая подсистема (~300 строк Python) с большим
эффектом.

### P1. Запуск: явный host и стабильный origin

* Передавать `--host 127.0.0.1` явно (официальные делают это всегда;
  `dsh web --help` подтверждает, что `--host` принимает literal
  локального интерфейса).
* Случайный порт (`--port 0`) у официальных сочетается с **стабильным
  origin** `dsh-app://app/` и cookie-аутентификацией. У нас при падении
  на случайный порт меняется origin, а с ним — данные WebKit
  (localStorage/cookies) для `http://127.0.0.1:<port>`. Если хотим
  `--port 0` по умолчанию, нужен локальный reverse-proxy/фиксированный
  origin (например, свой loopback-proxy или WebKit URI scheme), иначе
  лучше оставить предпочтительный порт 3080 и честно документировать
  смену origin при конфликте.
* Токен в URL (`dsh web` печатает `?token=…`) виден JS страницы и в
  меню «Скопировать адрес». Официальные убирают его в httpOnly-подобный
  cookie и проксируют запросы. Для Linux-обёртки можно рассмотреть
  локальный прокси с одноразовым cookie/секретом, который отдаёт страницу
  на фиксированном origin; это же решит проблему порта. Требует
  аккуратной реализации (случайный токен на прокси, только loopback,
  проверка Origin/Host).
* Профиль: официальные используют отдельный `desktop`, мы — `web`.
  Это осознанный выбор: наш UI делит настройки/плагины/сессии с CLI
  `dsh web`, а официальный desktop изолирован. Плюс профиля `desktop` —
  desktop-only возможности (в т.ч. `load_workspace_dependencies` с
  встроенным Python); минус — без пакета `dsh-desktop-host` и без
  собственной реализации бриджа они недоступны.

### P1. Обновления: надёжнее и предсказуемее

Наш апдейтер проще, но у него есть риски: проверка каждые 6 часов без
backoff/jitter, автоматическое выполнение `npm install -g` и т.п. в
глобальную среду (может требовать sudo и ломать чужую установку),
мало состояний и нет журнала.

Что взять из официальной схемы:
* разделить состояния `checking → available → downloading → ready →
  installing/error`; скачивание и установка — раздельные подтверждения;
  перед установкой перезапускать сервер после успешной проверки;
* экспоненциальный backoff при ошибках проверки + jitter; интервал
  по умолчанию 10 минут (у нас можно оставить 6 часов, но с backoff);
* каналы `stable`/`nightly` (явное подтверждение при включении
  nightly) и хранение выбора в settings;
* проверка целостности/версии после обновления (у нас уже есть повторная
  сверка версии — сохранить); для self-contained сборки — манифест
  (`runtime.json`/`desktop-runtime.json` с файлами и SHA-256) и
  обновление всего пакета, а не глобального npm;
* журнал обновлений JSONL только с whitelist-полями и фиксированными
  кодами ошибок (удобно для диагностики «почему не обновилось»);
* при запуске после обновления поднимать окно на передний план (у
  официальных — аргумент `--updated`; у нас можно сохранять флаг в
  settings).

### P1. Crash-recovery и «безопасный режим»

Официальные пишут crash report (окружение, фаза, ошибка, диагностика
Host, хвост консоли renderer) и предлагают «Перезапуск», «Выход»,
«Отключить сторонние плагины». У нас ошибка старта показывает страницу
с логом и «Повторить».

Что добавить:
* писать отчёт в `~/.local/state/dsh-desktop/crash/<timestamp>.json`
  (версия, dsh, команда запуска без токена, tail лога до N КБ, код
  выхода);
* кнопка/диалог «Открыть отчёт», «Перезапустить», «Запустить с
  чистым/резервным профилем» (официальные отключают сторонние бандлы,
  сохраняя бэкап патча профиля);
* отдельный понятный текст для `EADDRINUSE` (порт занят другим
  экземпляром `dsh web`), сейчас у нас общий текст ошибки.

### P2. Deep-link, трей, жизненный цикл

* Добавить `MimeType=x-scheme-handler/dsh;` в `.desktop` и обработку
  `dsh://open` как «показать/сфокусировать окно» (без открытия
  произвольных URL из deep-link); `Exec` уже с `%U`.
* Трей опционален и в GNOME не гарантирован (нужен AppIndicator);
  копировать Windows-поведение «закрытие = скрыть в трей» не стоит,
  но можно добавить настройку «сворачивать в трей» при наличии
  libayatana-appindicator.
* Подтверждение выхода при активных задачах — полезно, но требует
  источника состояния. В `dsh web` без desktop-host нет IPC
  `quit-inspection`; можно либо использовать API/статус (если есть
  подходящий endpoint), либо отложить до появления своего host-слоя.
* `dsh-desktop` уже использует единственный экземпляр Gtk.Application;
  стоит убедиться, что второй запуск с URL/файлом корректно
  активирует окно (сейчас в `do_command_line` это делается только для
  `--attach`/позиционного URL, но не для повторного `activate`).

### P2. Безопасность WebKit-оболочки

* Сейчас `permission-request` разрешает **все** permission для
  собственного origin. Официальные в main-сессии отдельно разрешают
  микрофон (только main-frame, только audio, на macOS — с системным
  запросом), а в platform/guest-сессиях запрещают всё. Стоит сузить
  список под реальные нужды UI (audio/clipboard/notifications), остальное
  — deny.
* Ограничить `file://` доступ (у нас уже выключен), запретить
  автоматические всплывающие окна (уже выключено), сохранить проверку
  origin при навигации и внешние ссылки только через системный браузер.
* Для скачиваний взять идею уникального имени/удаления частичного файла
  и ограничения размера/таймаута для чтения изображений из буфера.
* Если когда-либо будем встраивать `dshDesktop`-бридж: соблюдать
  версионирование (`protocolVersion: 1`), отдавать API только main-frame
  нашего origin и не объявлять методы, которые реально не реализованы.

### P2. `window.dshDesktop`-бридж и desktop-профиль (перспективно)

Веб-UI уже умеет desktop-режим: `dshDesktop.updates`, `.shortcuts`,
`.keyboard`, `.fileActions`, `.browser`, `.fileDrag`, `.deviceInfo`,
`.textures`; `dshPlatform`; `__DSH_DIRECTORY_PICKER__`;
`dshDesktopBoot`. Например, `dsh-client-shortcuts` в desktop-режиме
требует `dshDesktop.keyboard`, а `ui-settings-general` показывает
desktop-обновления только при `carrier.protocolVersion === 1`.

Для WebKitGTK это можно эмулировать через `UserContentManager`
(script message handler + injected JS), но это отдельный проект:
нужно точно повторять контракт и версию. Начинать имеет смысл с малого
(`deviceInfo`, `fileActions.save`, `directoryPicker`) и только после
проверки, что веб-UI не включает desktop-only ветки без полного набора
методов. Пока наш UI работает в обычном web-режиме — это безопаснее.
Плюс desktop-профиль/`dsh-desktop-host` без официального Linux-пакета
недоступны (приватные пакеты), поэтому полноценный паритет с
официальным приложением в Linux-обёртке — отдельное решение.

### P2. Язык, тема, UX

* Наш UI на русском хардкодом; у официальных 8 локалей и fallback по
  системному языку. Стоит вынести строки в словари (минимум ru/en) и
  выбирать по `LANG`.
* Синхронизировать тёмную тему GTK с темой веб-UI: official-preload
  наблюдает `html[data-ds-theme-source]`, мы можем инжектить
  MutationObserver через `UserContentManager` и переключать
  `Gtk.Settings:gtk-application-prefer-dark-theme`.
* Контекстное меню WebKit (undo/cut/copy/paste) и нативный выбор
  каталога (`webkitdirectory`) стоит проверить отдельно; официальные
  реализуют это IPC-методами.

### P3. Встроенный runtime и Python-окружение (большой шаг)

Официальные поставляют всё с собой: Electron-as-Node для Host/CLI,
отдельный Node 24.22.3, pnpm, Python 3.12.14 с numpy/pandas/docx/pptx/
openpyxl/Pillow/lxml/pypdf и т.д., плюс манифесты с хешами. Наш
`dsh-desktop` требует установленный в системе `dsh` и системные
PyGObject/WebKitGTK, а Python-библиотеки для Office-инструментов не
проверяются.

Варианты:
1. Оставить «system mode» (как сейчас) и документировать/проверять
   Python-зависимости для Office-инструментов.
2. Добавить опциональный «bundled mode»: каталог `runtime/` с
   Node + `@deepseek-ai/dsh` + pnpm (+ при желании Python/venv),
   `runtime/versions.json` и манифест с SHA-256; `resolve_dsh_command`
   сначала смотрит в `runtime/`, потом в PATH; обновление — заменой
   всего runtime-каталога по манифесту, а не `npm install -g`.
   Это даст офлайн-запуск и уберёт зависимость от системного npm, но
   увеличит размер поставки (у официальных ~790 МБ macOS / ~907 МБ
   Windows без установщика; сжатый установщик ~290–313 МБ).

### P3. Прочее из официальной обвязки

* Манифест целостности runtime (`release.version`, `hostProtocolVersion`,
  список файлов с `sha256`/`bytes`/`executable`) — полезен, если
  появится bundled mode; проверять до запуска и показывать понятную
  ошибку при расхождении.
* Изоляция профиля и блокировка `<profile>/lock` (O_EXCL + проверка
  PID) — если будем запускать/останавливать сервер параллельно с CLI.
* Атомарная запись настроек у нас уже есть (`.tmp` + replace); можно
  добавить fsync и журнал ошибок сохранения по образцу official.
* Локализованные сообщения об ошибках обновления по классам (сеть/место/
  права/занято) вместо сырого текста npm.

## 7. Ограничения разбора

* Это статический разбор упаковок и кода; macOS/Windows-бинарники не
  запускались, поведение в рантайме не наблюдалось. REA-граф JS неполон:
  семантические лимиты (20 000 узлов/файл, alias-бюджет 512), часть
  Electron-источников помечена как partial; IPC-каналы и окна — это
  синтаксические наблюдения, а не подтверждение регистрации в рантайме.
* Проверка подписи macOS (codesign/notarization/hardened runtime) и
  валидность Authenticode на Linux недоступны; зафиксировано только
  наличие подписи/строк entitlements и хеши.
* У `app.asar` macOS обнаружено расхождение объявленного SHA-256
  распакованного `lib/native/darwin-arm64/frame-forwarding.node` с
  файлом на диске (ожидаемо при повторной подписи/стриппинге); анализ
  выполнялся с `record-and-continue`, эти байты не считались доверенными.
* Linux-сборки официального десктопа в загруженных файлах нет; выводы
  о Linux-поддержке сделаны только по веткам кода.
* Вспомогательные утилиты (`7z`) ставились только в `/tmp` без
  изменения системы.

## Приложение: REA Evidence (текущая сессия)

* `ev_aa91ebac7f21f57c3721059fdfa0069776b2df42708b69eb32456ca7eb3eed97` —
  `analyze_javascript_application` по извлечённой оболочке: 12 JS-файлов,
  6 `BrowserWindow`, 31 `webPreferences`, 57 литеральных IPC-каналов,
  3 регистрации протокола; статус partial.
* `ev_a2c166b4a69a75e5f88c61c497d37d40e9452d412745d1c3685a266df1389118` —
  страница IPC-каналов (operation/channel).
* `ev_a2180e71913b6c1a0f351f36ea691173f6f97b58c347fd29b6ee2e8602d053f9` —
  группы Electron-фактов (browser-window/context-bridge/ipc-handler/
  url-scheme/storage/endpoint/worker).
* `ev_75e11706db6c65bab1fa4604c82f20e433ea754b0290bb0fecc7c33ef5a8bb47` —
  Electron fuses Windows `DeepSeek Harness.exe`.
* `ev_5e16f4a85b500780a44d2d1409ce429f5a477d945e1d3d8778f6a861ba6fcab5` —
  Electron fuses macOS `Electron Framework`.
* `ev_81604a089809bc976f1cf73321eeca59c006c4af4add34b450551a961916465f` —
  hardening PE Windows-приложения.
* `ev_9a745fe1cc51805d969971c583a6aec8ef3a2689d237c36ec11968dee119e1f2` —
  hardening Mach-O macOS-приложения.
* `ev_6ee8c6f45c6fdf13ef3adc9dce6b1b29eba44ec17cece6266751aa69ab365d23` /
  `ev_5ef217c4a493001c8b19360edb7b53066112acbe00933a852eb42351bbad921b` —
  инвентарь исходного Windows NSIS-инсталлятора (только корневые байты;
  вложенное содержимое затем распаковано 7-Zip).

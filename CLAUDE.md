# Sentinel PRO — памятка для Claude

Центр управления безопасностью для Linux: GTK 4 клиент + безграфический сервер (Python 3.10+, только stdlib на сервере). Пользователь пишет по-русски; код, комментарии, docstring и UI — на русском. Репозиторий: `Valeritylive/sentinel-client` (старое имя `sentinel-video-client` — редирект).

## Правила проекта

- **Версия** — в файле `VERSION`, растёт мелкими шагами `0.6.x.x` (0.6.4.8 → 0.6.4.9), не 0.7/0.8. Повышать только если версию просят; при релизе обновить также `packaging/flatpak/io.sentinel.SentinelPro.metainfo.xml` (список `<release>`). В README/установке версии заменены плейсхолдером `<версия>`.
- **Название в UI — «Sentinel PRO»**. Никаких брендов Hikvision/Dahua/Hik-Connect в интерфейсе, кроме выпадающего списка типа устройства («Dahua HTTP API / RTSP»). Облако называется «Облако P2P». Продукт позиционируется как универсальный, не привязан к производителю.
- **Каждая настройка должна быть доступна из GUI**, а не только из консоли/конфига (сервер, кластер, облако и т. д.).
- **Документация**: подробности фич — в `docs/MANUAL.md` (22 раздела, оглавление, со скриншотами в `docs/screenshots/`); `README.md` короткая витрина, трогать только для заметных новинок.
- **Скриншоты**: без брендов, публичных IP и названий объектов клиентов (сначала замазать).
- **Сборка `.deb`/AppImage — только к релизу** или по явной просьбе; обычная задача заканчивается кодом, тестами и PR.
- Не сравнивать `device["protocol"]` со строками — спрашивать `sentinel_vendors.supports(device, "playback"|"events"|"ptz"|…)`.
- Новая логика — без GTK в отдельном модуле `sentinel_*.py` + тест в `tests/`; GTK-часть тонкая.
- Код должен работать на **Python 3.10** (CI на ubuntu-22.04): например, f-строки с обратным слешем внутри выражений ломают сборку.

## Запуск, тесты, сборка

```sh
python3 app.py                                   # клиент (нужны python3-gi, GTK 4, GStreamer)
python3 sentinel_server.py run --host 127.0.0.1 --port 8765   # сервер без графики
python3 -m unittest discover -s tests            # все тесты (~350, ~20 с, GTK не нужен: tests/gtk_stub.py)
python3 -m unittest tests.test_archive -v        # один модуль тестов
packaging/build-deb.sh                           # sentinel-pro_<ver>_amd64.deb + sentinel-pro-server_<ver>_all.deb
packaging/build-release.sh                       # deb + AppImage (appimage-builder); Flatpak в packaging/flatpak/
```

- Серверный .deb собирает список модулей автоматически: `packaging/server-modules.py` берёт транзитивные импорты от `sentinel_server*`. Новый модуль клиента подхватывается `sentinel_*.py` по маске.
- Релиз: CI `.github/workflows/release.yml` (тесты → .deb, AppImage, Flatpak → GitHub Release). Публикация: тег `vX.Y.Z` = `VERSION` **или** `workflow_dispatch` с `publish=true` на main (создаёт тег и релиз сам). Из облачных сессий пушить теги нельзя (прокси 403) — использовать dispatch; релиз вручную в веб-интерфейсе не создавать.
- Данные клиента: `~/.local/share/sentinel/` (SQLite `devices.sqlite3`), пароли устройств — в Secret Service. Установленный клиент: `/usr/lib/sentinel`, сервер: `/usr/lib/sentinel-server`.

## Карта модулей (плоская раскладка в корне)

**Клиент (GTK)**
- `app.py` (~850 строк) — точка входа; `SentinelWindow` собирается из примесей, `MonitorWindow`, `SentinelApplication`; здесь же `__init__`, шапка/статус-бар, закрытие, миграция учётных данных, окна просмотра. Константы и `make_label` — в `sentinel_common.py`. Примеси `SentinelWindow` (по темам):
  - `sentinel_grid_ui.py` — видеосетка, раскладки, плитки, меню камер, цифровой зум, перетаскивание; `sentinel_connect_ui.py` — запуск потоков, облачный поток, учётные данные, RTSP-адреса; `sentinel_stream_ui.py` — GStreamer-конвейер плитки, кадры, ошибки, запись; `sentinel_ptz_ui.py` — PTZ.
  - `sentinel_archive_ui.py` — архив (страница, шкала, воспроизведение, экспорт); `sentinel_device_add_ui.py` — добавление/поиск/удаление устройств; `sentinel_groups_ui.py` — группы устройств; `sentinel_access_ui.py` — журнал проходов.
  - Старые: Board, ViewShare, AlarmMap, AccessCenter, Ops, WallEvidence, Services, TileBar, MainWindow.
- `sentinel_mainwin.py` (~1050 строк) — `MainWindowMixin`: сборка окна, шапка, панели, навигация по модулям, «Главная». Подмодули: `sentinel_mainwin_views.py` (вкладки видов), `_resources.py` (дерево ресурсов, веб-страницы, файлы, ярлыки, плитки), `_bar.py` (нижняя панель, временная шкала), `_events.py` (тревоги, центр событий, дашборд, отчёты), `_session.py` (блокировка, пароль, резервная копия), `_consts.py` (константы разделов). `sentinel_shell.py` — каталог модулей и вкладок. `sentinel_board.py` / `sentinel_dashboard.py` — панель мониторинга, видимость модулей по ролям. `sentinel_module_art.py` — 3D-иллюстрации плиток «Главной».
- `sentinel_system.py` (~100 строк) — окно «Система» (`SystemWindow` + вкладки `TABS`), разбито на `sentinel_system_devices.py`, `_people.py` (персоны, транспорт), `_access.py` (уровни доступа, домофон, правила тревог), `_accounts.py` (учётные записи), `_config.py` (конфигурация); общие помощники форм (`_form`, `_dialog`…) — в `sentinel_sysui.py`. `sentinel_cluster_ui.py` — страница кластера. `sentinel_cloud_ui.py` — вход в облако P2P и подключение к серверу.
- `sentinel_widgets.py` (шкала времени, уведомления), `sentinel_tilebar.py` (панель плитки, PTZ), `sentinel_viewshare.py` / `sentinel_shared_views.py` (приватные/публичные виды на сервере).
- Модули: `sentinel_accesscenter.py` (контроль доступа), `sentinel_ops_ui.py` (парковка, патруль), `sentinel_wall_ui.py` (видеостена, доказательства), `sentinel_alarmmap.py` (E-map) + `sentinel_mapview.py` (виджет онлайн-карты).
- `sentinel_server_settings.py` / `sentinel_server_tray.py` — окно настроек и трей сервера (GTK), `sentinel_server_helper.py` — root-помощник через pkexec.

**Логика без GTK (тестируется)**
- Устройства/вендоры: `sentinel_vendors.py` (типы, возможности, `supports()`, общие операции), `sentinel_protocols.py` (RTSP/ISAPI-хелперы, URL, GStreamer-плееры), `sentinel_dahua.py`, `sentinel_discovery.py` (SADP), `sentinel_devmgmt.py`, `sentinel_talk.py` (двусторонняя связь).
- Архив/запись: `sentinel_archive.py` (поиск записей, `DeviceClock`), `sentinel_timeline.py`, `sentinel_recording.py` (резервная запись на ПК), `sentinel_decoding.py` (CPU/GPU-декодер), `sentinel_layouts.py`, `sentinel_views.py`, `sentinel_tiletools.py`.
- События/тревоги: `sentinel_alarms.py`, `sentinel_arming.py`, `sentinel_services.py` (фоновые службы окна), `sentinel_evidence.py`, `sentinel_reports.py`, `sentinel_videowall.py`.
- Доступ и люди: `sentinel_access_rules.py`, `sentinel_people.py`, `sentinel_attendance.py`, `sentinel_visitors.py`, `sentinel_parking.py`, `sentinel_patrol.py`, `sentinel_security.py` (пользователи, роли, пароли PBKDF2).
- Карты: `sentinel_geomap.py` (тайлы, Web Mercator, кэш). Два вида E-map: своё изображение и онлайн-карта.
- Облако P2P: `sentinel_hikconnect.py` (вход, список устройств), `sentinel_cloudstream.py` (видео через VTM-ретранслятор, хелпер в отдельном venv с Python 3.12+).
- Хранение: `sentinel_storage.py` (SQLite + Secret Service).

**Сервер (stdlib, без GTK)**
- `sentinel_server.py` — REST API + SSE, каталог устройств, пользователи, облако; `sentinel_engine.py` — ядро (подписка на события, правила тревог, шина); `sentinel_cluster.py` — горячий резерв из двух узлов; `sentinel_remote.py` — клиент REST API сервера; `sentinel_server_ctl.py` — управление службой/настройки/пароль (общая часть GUI и трея). Администратор по умолчанию `admin`, сброс пароля: `sudo sentinel-server reset-password`. Клиент на том же ПК подключается к `http://127.0.0.1:8765` (по умолчанию клиент идёт по https).

**Прочее**: `packaging/` (deb, AppImage, Flatpak, polkit, systemd), `install.sh` (локальная установка клиента), `tests/` (31 файл; `gtk_stub.py` — заглушка PyGObject для смоук-тестов окна, `fake_hikconnect.py` — фейковое облако).

## Подводные камни

- **Чёрный экран архива**: GStreamer `playbin` не выходит из PAUSED на архивных RTSP-потоках Hikvision без ошибки. Для архива — `playbin3` (`ARCHIVE_PLAYERS` в `sentinel_protocols.py`), для живого — `playbin`.
- Архивный RTSP: `rtspsrc` без `onvif-mode=true` превращает SDP `a=range:clock` в `Range: npt=…` и регистратор играет с начала файла → задавать `ARCHIVE_RTSP_OPTIONS` (`onvif-mode`, `protocols=tcp`) через `source-setup`. ffmpeg работает и без этого, поэтому проверять именно GStreamer.
- Регистратор отвечает 400 на `tracks/X02` — архив всегда основным потоком (X01).
- **timeType=local**: у части регистраторов время в RTSP `starttime/endtime` и в ISAPI-поиске — локальное время устройства с меткой «Z», смещения игнорируются. Признак лежит только в `/ISAPI/System/time/capabilities`. Код: `sentinel_archive.DeviceClock`, `ServicesMixin.device_clock()`. У Dahua время архива считается равным часам ПК.
- **Облако P2P**: устройства из облака имеют только локальный IP чужой сети и WAN-порты 0, прямой RTSP не работает — видео идёт через `sentinel_cloudstream` (хелпер в venv, Python 3.12+; `SENTINEL_CLOUD_PYTHON` задаёт интерпретатор). Видео может быть зашифровано (нужен validate-code). Архив/запись через облако не реализованы. Параллельные соединения ограничены слотами (`cloud_parallel_connections`, по умолчанию 4).
- Только ISAPI-устройства умеют: визуальный PTZ (position3D), двустороннюю связь, контроль доступа, облако P2P. Dahua пока не проверялся на реальном железе.
- Тест парковки не должен зависеть от даты (счётчик «за сегодня»).
- Авто-режим на ноутбуке пользователя блокирует запуск непроверенного кода с реальными паролями NVR: пользователь проверяет, устанавливая пакет.

## Структура и размер файлов

Большие классы разбиты на примеси (mixin) по темам: метод ищите по карте выше, затем `grep -n "def имя"` в нужном модуле. Новые методы добавляйте в подходящую примесь, а не в `app.py`; новый mixin-модуль подключается в списке баз `SentinelWindow` (`app.py`) / `MainWindowMixin` / `SystemWindow`. Тесты, подменяющие имена через `patch.object`, должны патчить модуль, где код живёт (например, `sentinel_stream_ui.Gst`, `sentinel_device_add_ui.save_credentials`), а не `app`. Самые крупные оставшиеся: `sentinel_mainwin.py` (~1050), `sentinel_server.py` (~1150), `sentinel_accesscenter.py` (~1050), `sentinel_archive_ui.py` / `sentinel_grid_ui.py` (~700).

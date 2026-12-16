"""Окно «Система»: конфигурация (почта, хранилище, сеть, карты, декодирование и др.)."""
from __future__ import annotations

import threading
from datetime import datetime

from gi.repository import GLib, Gtk

import sentinel_alarms as alarms
import sentinel_protocols as protocols
import sentinel_recording as recording
import sentinel_storage as storage
import sentinel_widgets as W
from sentinel_sysui import _dialog, _dropdown, _field, _form, _scroll, _spacer, _toolbar


class SystemConfigMixin:
    # ================================================================== конфигурация системы
    def _config_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        nav = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        nav.add_css_class("system-nav")
        nav.set_size_request(220, -1)
        stack = Gtk.Stack()
        stack.set_hexpand(True)
        self.config_nav = {}
        first = None
        for key, title, builder in (("email", "Email", self._email_config),
                                    ("storage", "Системное хранилище", self._storage_config),
                                    ("retention", "Срок хранения данных", self._retention_config),
                                    ("holiday", "Праздники", self._holiday_config),
                                    ("network", "Время и сеть", self._network_config),
                                    ("decoding", "Видео и декодирование", self._decoding_config),
                                    ("maps", "Онлайн-карты", self._maps_config),
                                    ("capability", "Возможности сервиса", self._capability_config),
                                    ("cluster", "Кластер серверов", self._cluster_config)):
            button = Gtk.ToggleButton(label=title)
            if first:
                button.set_group(first)
            else:
                first = button
            button.connect("toggled", lambda b, k=key: b.get_active() and stack.set_visible_child_name(k))
            nav.append(button)
            self.config_nav[key] = button
            stack.add_named(_scroll(builder()), key)
        first.set_active(True)
        page.append(nav)
        page.append(stack)
        return page

    def _cluster_config(self):
        import sentinel_cluster_ui
        return sentinel_cluster_ui.build_page(self)

    def _email_config(self):
        config = storage.get_json_setting("smtp", dict(alarms.DEFAULT_SMTP))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(box, 16)
        box.append(W.label("Почта для отправки тревог", "section-title"))
        form = Gtk.Grid(column_spacing=12, row_spacing=9)
        server = _field(form, 0, "SMTP-сервер", Gtk.Entry(text=config["server"]))
        port = _field(form, 1, "Порт", Gtk.SpinButton.new_with_range(1, 65535, 1))
        port.set_value(config["port"])
        mode = _field(form, 2, "Шифрование", _dropdown(["STARTTLS", "SSL/TLS", "Нет"],
                                                       ["starttls", "ssl", "none"].index(config["security"])))
        user = _field(form, 3, "Пользователь", Gtk.Entry(text=config["username"]))
        password = _field(form, 4, "Пароль", Gtk.PasswordEntry(show_peek_icon=True))
        sender = _field(form, 5, "Адрес отправителя", Gtk.Entry(text=config["sender"]))
        name = _field(form, 6, "Имя отправителя", Gtk.Entry(text=config["sender_name"]))
        test_to = _field(form, 7, "Тестовое письмо на", Gtk.Entry())
        box.append(form)

        def collect():
            return {"server": server.get_text().strip(), "port": port.get_value_as_int(),
                    "security": ["starttls", "ssl", "none"][mode.get_selected()], "username": user.get_text().strip(),
                    "sender": sender.get_text().strip(), "sender_name": name.get_text().strip() or "Sentinel PRO"}

        def save():
            data = collect()
            storage.set_json_setting("smtp", data)
            if password.get_text():
                try:
                    storage.save_credentials({"host": "smtp:" + data["server"], "http_port": 0},
                                             {"username": data["username"] or "smtp", "password": password.get_text()})
                except (storage.CredentialStoreError, ValueError) as exc:
                    self.owner.notify(f"Пароль SMTP не сохранён: {exc}", error=True)
                    return
            self.owner.notify("Настройки почты сохранены")

        def test():
            data = collect()
            secret = password.get_text()

            def worker():
                try:
                    alarms.send_email(data, secret, test_to.get_text(), "Sentinel PRO: тест", "Тестовое письмо Sentinel PRO.")
                    GLib.idle_add(self.owner.notify, "Тестовое письмо отправлено")
                except Exception as exc:
                    GLib.idle_add(self.owner.notify, f"Ошибка отправки: {exc}", True)

            threading.Thread(target=worker, daemon=True).start()

        box.append(_toolbar(W.button("Сохранить", save, "red-button"), W.button("Отправить тест", test)))
        return box

    def _storage_config(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        W.margins(box, 16)
        box.append(W.label("Пространство хранения", "section-title"))
        root = Gtk.Entry(text=str(recording.storage_root()))
        box.append(_toolbar(W.label("Папка резервной записи", "muted"), root,
                            W.button("Сохранить", lambda: (storage.set_setting("storage_root", root.get_text().strip()),
                                                           refresh(), self.owner.notify("Папка сохранена")),
                                     "red-button")))
        level = Gtk.LevelBar()
        level.set_min_value(0)
        level.set_max_value(1)
        level.set_size_request(-1, 16)
        box.append(level)
        info = W.label("", "muted", wrap=True)
        box.append(info)
        box.append(W.button("Обновить", lambda: refresh()))
        box.append(W.label("Какие камеры записывать на ПК, задаётся в «Управление устройствами» → устройство → "
                           "«Ресурсы» → «Настройка записи». Рекомендуется оставлять основной архив на регистраторе: "
                           "ПК — резервная копия.", "muted", wrap=True))

        def refresh():
            data = recording.usage(recording.storage_root())
            total = data["total"] or 1
            used = total - data["free"]
            level.set_value(used / total)
            days = max(data["days"].values(), default=0)
            estimate = recording.estimate_days_left(data["video_bytes"], days, data["free"])
            info.set_text(f"Диск: занято {recording.human_bytes(used)} из {recording.human_bytes(total)} · "
                          f"свободно {recording.human_bytes(data['free'])}\n"
                          f"Видео Sentinel: {recording.human_bytes(data['video_bytes'])} · камер: {len(data['days'])} · "
                          f"записано дней: {days}" + (f" · хватит ещё примерно на {estimate} дн." if estimate else ""))

        refresh()
        return box

    def _retention_config(self):
        settings = recording.retention_settings()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(box, 16)
        form = Gtk.Grid(column_spacing=12, row_spacing=9)
        fields = {}
        for row, (key, title, maximum) in enumerate((("recording_days", "Видео на ПК, дней (по умолчанию)", 3650),
                                                     ("events_days", "События, дней", 3650),
                                                     ("alarms_days", "Тревоги, дней", 3650),
                                                     ("log_days", "Журнал операций, дней", 3650),
                                                     ("min_free_gb", "Держать свободными на диске, ГБ", 10000))):
            spin = _field(form, row, title, Gtk.SpinButton.new_with_range(1, maximum, 1))
            spin.set_value(settings[key])
            fields[key] = spin
        box.append(form)
        box.append(_toolbar(W.button("Сохранить", lambda: (storage.set_json_setting("data_retention", {
            k: s.get_value_as_int() for k, s in fields.items()}), self.owner.notify("Сохранено")), "red-button")))
        return box

    def _holiday_config(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(box, 16)
        table = W.Table(("Название", "С", "По"))
        name = Gtk.Entry(placeholder_text="Новый год")
        start = Gtk.Entry(placeholder_text="2027-01-01")
        end = Gtk.Entry(placeholder_text="2027-01-08")

        def refresh():
            with storage.database() as db:
                rows = [dict(r) for r in db.execute("SELECT * FROM holidays ORDER BY start_date")]
            table.set_rows([(r["name"], r["start_date"], r["end_date"]) for r in rows], [r["id"] for r in rows])

        def add():
            try:
                for value in (start.get_text(), end.get_text() or start.get_text()):
                    datetime.strptime(value, "%Y-%m-%d")
            except ValueError:
                self.owner.notify("Даты в формате ГГГГ-ММ-ДД", error=True)
                return
            with storage.database() as db:
                db.execute("INSERT INTO holidays(name,start_date,end_date) VALUES(?,?,?)",
                           (name.get_text().strip() or "Праздник", start.get_text(), end.get_text() or start.get_text()))
            refresh()

        def delete():
            with storage.database() as db:
                db.executemany("DELETE FROM holidays WHERE id=?", [(i,) for i in table.selected()])
            refresh()

        box.append(_toolbar(name, start, end, W.button("Добавить", add, "red-button"), W.button("Удалить", delete)))
        box.append(W.label("В праздничные дни правила тревог и расписания доступа действуют как в выходной.",
                           "muted", wrap=True))
        box.append(table)
        refresh()
        return box

    def _network_config(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(box, 16)
        box.append(W.label("Синхронизация времени устройств", "section-title"))
        settings = storage.get_json_setting("time_sync", {"enabled": False, "hours": 24})
        enabled = Gtk.CheckButton(label="Периодически устанавливать на устройствах время этого ПК")
        enabled.set_active(settings["enabled"])
        hours = Gtk.SpinButton.new_with_range(1, 168, 1)
        hours.set_value(settings["hours"])
        box.append(enabled)
        box.append(_toolbar(W.label("Интервал, ч", "muted"), hours))
        box.append(_toolbar(W.button("Сохранить", lambda: (storage.set_json_setting("time_sync", {
            "enabled": enabled.get_active(), "hours": hours.get_value_as_int()}), self.owner.notify("Сохранено")),
                                     "red-button"),
                            W.button("Синхронизировать сейчас", self.sync_selected_time)))
        box.append(W.label("Протоколы доступа", "section-title"))
        insecure = Gtk.CheckButton(label="Разрешить HTTP Basic по http:// (только для старых камер без Digest)")
        insecure.set_active(self.owner.allow_insecure_basic)
        insecure.connect("toggled", lambda b: self.owner._set_insecure_basic(b.get_active()))
        box.append(insecure)
        box.append(W.label("Удалённый доступ к клиенту и мобильные приложения облачных сервисов не поддерживаются: Sentinel PRO "
                           "работает локально и подключается к устройствам напрямую.", "muted", wrap=True))
        return box

    def _decoding_config(self):
        import sentinel_decoding as decoding
        settings = decoding.load_settings()
        modes, backends = [m for m, _t in decoding.MODES], [b for b, _t in decoding.BACKENDS]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        W.margins(box, 16)
        box.append(W.label("Декодирование видео", "section-title"))
        box.append(W.label("Видеокарта снимает с процессора распаковку H.264/H.265 — это главная нагрузка при "
                           "многих окнах видео. Если с видеокартой появляются артефакты или чёрные окна, верните "
                           "«Процессор».", "muted", wrap=True))
        form = _form()
        mode = _field(form, 0, "Чем декодировать", _dropdown([t for _m, t in decoding.MODES],
                                                             modes.index(settings["mode"])))
        backend = _field(form, 1, "Интерфейс видеокарты", _dropdown([t for _b, t in decoding.BACKENDS],
                                                                     backends.index(settings["backend"])))
        transports = [t for t, _title in protocols.RTSP_TRANSPORTS]
        current_transport = protocols.normalize_rtsp_transport(
            storage.get_setting(protocols.RTSP_TRANSPORT_SETTING, "tcp"))
        transport = _field(form, 2, "Транспорт RTSP (живое видео)",
                           _dropdown([title for _t, title in protocols.RTSP_TRANSPORTS],
                                     transports.index(current_transport)))
        box.append(form)
        box.append(W.label("TCP открывает видео регистраторов через интернет и проброс портов за 1–2 секунды. "
                           "«Автоматически» сначала ждёт UDP 5 секунд. Архив всегда идёт по TCP.",
                           "muted", wrap=True))
        try:
            hardware = decoding.hardware_decoders(decoding.video_decoders())
        except Exception:       # GStreamer недоступен
            hardware = {}
        found = W.label("Найдены аппаратные декодеры: " + decoding.describe_hardware(hardware)
                        + ("" if hardware else ". " + decoding.install_hint("any")), "muted", wrap=True)
        box.append(found)
        status = W.label(getattr(self.owner, "decoding_status", ""), None, wrap=True)
        box.append(status)
        windows = W.label("", "muted", wrap=True)
        windows.set_selectable(True)

        def mode_changed(*_):
            backend.set_sensitive(modes[mode.get_selected()] == "gpu")

        def show_windows():
            items = self.owner.active_decoders() if hasattr(self.owner, "active_decoders") else []
            windows.set_text("\n".join(f"Окно {n} · {name}: {decoding.decoder_title(dec)}" for n, name, dec in items)
                             or "Открытых окон видео нет.")

        def save():
            chosen = decoding.save_settings(modes[mode.get_selected()], backends[backend.get_selected()])
            chosen_transport = transports[transport.get_selected()]
            storage.set_setting(protocols.RTSP_TRANSPORT_SETTING, chosen_transport)
            restarted = self.owner.apply_decoding(restart=True)
            status.set_text(self.owner.decoding_status)
            alarms.log_operation(self.owner.session.username, "Декодирование видео",
                                 f"{chosen['mode']} / {chosen['backend']} / RTSP {chosen_transport}")
            self.owner.notify(self.owner.decoding_status
                              + (f" Переоткрыто окон: {restarted}." if restarted else ""))
            GLib.timeout_add_seconds(3, lambda: (show_windows(), False)[1])

        mode.connect("notify::selected", mode_changed)
        mode_changed()
        box.append(_toolbar(W.button("Сохранить и применить", save, "red-button"),
                            W.button("Обновить список окон", show_windows)))
        box.append(W.label("Какой декодер работает в открытых окнах", "section-title"))
        box.append(windows)
        box.append(W.label("Живые окна переоткрываются сразу. Архив и окна, открытые через облако, возьмут новый "
                           "режим при следующем открытии.", "muted", wrap=True))
        show_windows()
        self.decoding_page = {"mode": mode, "backend": backend, "transport": transport, "save": save, "status": status,
                              "windows": windows, "found": found}
        return box

    def _maps_config(self):
        import sentinel_geomap as geo
        settings = geo.load_settings()
        state = {"custom": [dict(p) for p in settings["custom_providers"]]}
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        W.margins(box, 16)
        box.append(W.label("Онлайн-карты", "section-title"))
        box.append(W.label("Подложка для карт типа «Онлайн-карта» в разделе «Электронная карта». Карты из своего "
                           "изображения работают как прежде. Загруженные тайлы сохраняются на диске и показываются "
                           "без интернета.", "muted", wrap=True))
        form = _form()
        provider = _field(form, 0, "Подложка по умолчанию", Gtk.DropDown.new_from_strings([]))
        offline = _field(form, 1, "Без интернета", Gtk.CheckButton(label="Показывать только сохранённые тайлы"))
        offline.set_active(settings["offline"])
        days = _field(form, 2, "Обновлять тайлы старше, дней", Gtk.SpinButton.new_with_range(1, 365, 1))
        days.set_value(settings["cache_days"])
        size = _field(form, 3, "Предел кэша на диске, МБ", Gtk.SpinButton.new_with_range(20, 20000, 10))
        size.set_value(settings["cache_mb"])
        geocoder = _field(form, 4, "Сервис поиска адреса", Gtk.Entry(text=settings["geocoder_url"],
                                                                   placeholder_text="Пусто — искать только координаты"))
        lat = _field(form, 5, "Центр новых карт: широта", Gtk.SpinButton.new_with_range(-85, 85, 0.0001))
        lon = _field(form, 6, "Центр новых карт: долгота", Gtk.SpinButton.new_with_range(-180, 180, 0.0001))
        for spin, value in ((lat, settings["default_lat"]), (lon, settings["default_lon"])):
            spin.set_digits(6)
            spin.set_value(value)
        zoom = _field(form, 7, "Масштаб новых карт", Gtk.SpinButton.new_with_range(1, 19, 1))
        zoom.set_value(settings["default_zoom"])
        box.append(form)
        cache_label = W.label("", "muted")

        def show_cache():
            def worker():
                mb = geo.cache_size_bytes() / 1024 / 1024
                GLib.idle_add(lambda: (cache_label.set_text(f"Сейчас в кэше: {mb:.1f} МБ · {geo.cache_root()}"),
                                       False)[1])
            threading.Thread(target=worker, daemon=True).start()

        def clear_cache():
            geo.clear_cache()
            show_cache()
            self.owner.reload_online_maps()
            self.owner.notify("Кэш тайлов очищен")

        box.append(_toolbar(cache_label, _spacer(), W.button("Очистить кэш", clear_cache)))

        box.append(W.label("Свои источники тайлов", "section-title"))
        box.append(W.label("Любой сервер тайлов в проекции Web Mercator (XYZ): свой картографический сервер "
                           "в закрытой сети, коммерческая подложка по ключу или папка с тайлами на диске. В адресе: "
                           "{z} — масштаб, {x}/{y} — номер тайла, {s} — поддомен, {-y} — номер по схеме TMS. "
                           "Пример папки: /srv/tiles/{z}/{x}/{y}.png", "muted", wrap=True))
        custom_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.append(custom_box)

        def fill_providers():
            current = dict(settings, custom_providers=state["custom"])
            items = geo.providers(current)
            state["items"] = items
            previous, chosen = state.get("items_prev"), provider.get_selected()
            wanted = previous[chosen]["id"] if previous and chosen < len(previous) else settings["default_provider"]
            provider.set_model(Gtk.StringList.new([p["name"] for p in items]))
            provider.set_selected(next((i for i, p in enumerate(items) if p["id"] == wanted), 0))
            state["items_prev"] = items
            W.clear(custom_box)
            if not state["custom"]:
                custom_box.append(W.label("Своих источников нет.", "muted"))
            for index, item in enumerate(state["custom"]):
                row = _toolbar(W.label(f"{item['name']} · {item['url']}", None), _spacer(),
                               W.button("Изменить", lambda i=index: edit_provider(i)),
                               W.button("Удалить", lambda i=index: (state["custom"].pop(i), fill_providers())))
                custom_box.append(row)

        def edit_provider(index=None):
            item = state["custom"][index] if index is not None else {"name": "", "url": "", "subdomains": "",
                                                                      "max_zoom": 19, "attribution": ""}
            dialog = _dialog(self.owner, "Источник тайлов", "Сохранить", 560)
            grid = _form()
            name = _field(grid, 0, "Название", Gtk.Entry(text=item["name"]))
            url = _field(grid, 1, "Адрес тайлов", Gtk.Entry(text=item["url"],
                                                           placeholder_text="https://tiles.example.org/{z}/{x}/{y}.png"))
            subdomains = _field(grid, 2, "Поддомены {s}", Gtk.Entry(text=item["subdomains"], placeholder_text="abc"))
            maxz = _field(grid, 3, "Максимальный масштаб", Gtk.SpinButton.new_with_range(1, 22, 1))
            maxz.set_value(item["max_zoom"])
            attribution = _field(grid, 4, "Подпись на карте", Gtk.Entry(text=item["attribution"],
                                                                       placeholder_text="© владелец данных"))
            error = W.label("", "status-error", wrap=True)
            grid.attach(error, 0, 5, 2, 1)
            dialog.get_content_area().append(grid)

            def response(dlg, result):
                if result == Gtk.ResponseType.ACCEPT:
                    problem = geo.validate_template(url.get_text())
                    if problem:
                        error.set_text(problem)
                        return
                    new = geo.normalize_provider({"id": item.get("id", ""), "name": name.get_text(),
                                                  "url": url.get_text(), "subdomains": subdomains.get_text(),
                                                  "max_zoom": maxz.get_value_as_int(),
                                                  "attribution": attribution.get_text()})
                    if index is None:
                        taken = {p["id"] for p in geo.providers(dict(settings, custom_providers=state["custom"]))}
                        base, n = new["id"], 2
                        while new["id"] in taken:
                            new["id"] = f"{base}-{n}"
                            n += 1
                        state["custom"].append(new)
                    else:
                        state["custom"][index] = new
                    fill_providers()
                dlg.close()

            dialog.connect("response", response)
            dialog.present()

        box.append(_toolbar(W.button("＋ Добавить источник", lambda: edit_provider())))

        def save():
            items = state.get("items") or geo.providers(settings)
            chosen = items[min(provider.get_selected(), len(items) - 1)]["id"]
            saved = geo.save_settings({
                "default_provider": chosen, "custom_providers": state["custom"], "offline": offline.get_active(),
                "cache_days": days.get_value_as_int(), "cache_mb": size.get_value_as_int(),
                "geocoder_url": geocoder.get_text().strip(), "default_lat": lat.get_value(),
                "default_lon": lon.get_value(), "default_zoom": zoom.get_value_as_int()})
            settings.update(saved)
            alarms.log_operation(self.owner.session.username, "Настройки онлайн-карт",
                                 f"подложка {chosen}, своих источников: {len(state['custom'])}")
            self.owner.reload_online_maps()
            self.owner.notify("Настройки онлайн-карт сохранены")

        box.append(_toolbar(W.button("Сохранить и применить", save, "red-button")))
        box.append(W.label("Встроенные подложки берутся из открытых источников и требуют доступа в интернет; "
                           "соблюдайте их условия использования (подпись внизу карты обязательна). Для объектов без "
                           "интернета подключите свой сервер тайлов или папку с тайлами.", "muted", wrap=True))
        fill_providers()
        show_cache()
        self.maps_page = {"provider": provider, "offline": offline, "custom": state, "save": save,
                          "edit_provider": edit_provider}
        return box

    def _capability_config(self):
        settings = storage.get_json_setting("capability", {"video": True, "access": True, "alarm": True})
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(box, 16)
        checks = {}
        for key, title in (("video", "Видео"), ("access", "Контроль доступа"), ("alarm", "Обнаружение тревог")):
            check = Gtk.CheckButton(label=title)
            check.set_active(settings[key])
            checks[key] = check
            box.append(check)
        checks["video"].set_sensitive(False)
        box.append(W.label("Отключённые модули скрываются из ярлыков и меню.", "muted"))

        def save():
            storage.set_json_setting("capability", {k: c.get_active() for k, c in checks.items()})
            self.owner.apply_capabilities()
            self.owner.notify("Сохранено")

        box.append(_toolbar(W.button("Сохранить", save, "red-button")))
        return box

"""Главное окно: о программе, резервная копия, блокировка и сеанс пользователя."""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

from gi.repository import GLib, Gtk

import sentinel_alarms as alarms
import sentinel_people as people
import sentinel_security as security
import sentinel_widgets as W


class SessionMixin:
    def show_about(self):
        from app import APP_VERSION
        self.notify(f"Sentinel PRO {APP_VERSION} — универсальный центр управления безопасностью для Linux: "
                    "видеонаблюдение, контроль доступа, тревоги и учёт посещений.\n"
                    "Клавиши: F11 — полный экран, Esc — закрыть окно модуля, Ctrl+T — новый вид, "
                    "Ctrl+S — сохранить вид, Ctrl+L — заблокировать, Пробел — пауза воспроизведения.")

    def show_license_info(self):
        self.notify("Sentinel PRO не требует лицензий: каналы, двери и ANPR не ограничены. "
                    "Возможности зависят только от моделей и прошивок устройств.")

    def backup_restore_dialog(self):
        if not self.session.can("system"):
            self.notify("Нет прав на системную конфигурацию", error=True)
            return
        dialog = Gtk.Dialog(title="Резервное копирование и восстановление", transient_for=self, modal=True)
        dialog.add_button("Закрыть", Gtk.ResponseType.CLOSE)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        W.margins(box, 16)
        box.append(W.label("В копию входят устройства, виды, карты, персоны, ТС, уровни доступа, правила тревог, "
                           "пользователи и настройки. Пароли устройств остаются в системном хранилище и в копию "
                           "не попадают.", "muted", wrap=True))
        folder = Gtk.Entry(text=str(Path.home() / "Documents"))
        box.append(folder)

        def backup():
            target = Path(folder.get_text()).expanduser() / datetime.now().strftime("sentinel_%Y%m%d_%H%M%S")
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                path = security.backup_database(target)
            except (OSError, ValueError) as exc:
                self.notify(f"Ошибка резервного копирования: {exc}", error=True)
                return
            alarms.log_operation(self.session.username, "Резервное копирование", str(path))
            self.notify(f"Копия сохранена: {path}")

        def restore():
            chooser = Gtk.FileChooserNative.new("Файл резервной копии", self, Gtk.FileChooserAction.OPEN,
                                                "Восстановить", "Отмена")
            self._restore_chooser = chooser

            def done(native, response):
                file = native.get_file()
                native.destroy()
                if response != Gtk.ResponseType.ACCEPT or not file:
                    return
                self._confirm("Заменить текущую базу резервной копией? Текущая база сохранится рядом "
                              "с расширением .before-restore.", lambda: self._restore_from(file.get_path()),
                              "Восстановить")

            chooser.connect("response", done)
            chooser.show()

        box.append(W.button("Создать резервную копию", backup, "red-button"))
        box.append(W.button("Восстановить из файла…", restore))
        dialog.get_content_area().append(box)
        dialog.connect("response", lambda dlg, *_: dlg.close())
        dialog.present()

    def _restore_from(self, path):
        try:
            self.stop_all_streams()
            keep = security.restore_database(path)
        except (OSError, ValueError, Exception) as exc:
            self.notify(f"Не удалось восстановить: {exc}", error=True)
            return
        self.refresh()
        self.notify(f"База восстановлена. Прежняя версия: {keep}")

    # ================================================================== вход и блокировка
    def _note_activity(self):
        self.last_activity = time.monotonic()

    def _show_lock_screen(self, mode):
        """mode: 'login' | 'unlock' | 'setup'."""
        W.clear(self.lock_layer)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.set_halign(Gtk.Align.CENTER)
        card.set_valign(Gtk.Align.CENTER)
        card.set_size_request(320, -1)
        card.append(W.label("⬢", "hcl-logo", 0.5))
        card.append(W.label("Sentinel PRO", "page-title", 0.5))
        subtitle = {"login": "Вход в клиент", "unlock": "Клиент заблокирован",
                    "setup": "Задайте пароль администратора (admin)"}[mode]
        card.append(W.label(subtitle, "muted", 0.5))
        username = Gtk.Entry(text="admin" if mode != "unlock" else self.session.username)
        username.set_sensitive(mode == "login")
        password = Gtk.PasswordEntry(show_peek_icon=True)
        password.set_property("placeholder-text", "Пароль")
        confirm = Gtk.PasswordEntry(show_peek_icon=True)
        confirm.set_property("placeholder-text", "Повторите пароль")
        error = W.label("", "status-error", 0.5, True)
        card.append(username)
        card.append(password)
        if mode == "setup":
            card.append(confirm)
            card.append(W.label("Не короче 8 символов, буквы и цифры.", "muted", 0.5, True))

        def submit(*_args):
            try:
                if mode == "setup":
                    if password.get_text() != confirm.get_text():
                        raise ValueError("Пароли не совпадают")
                    security.ensure_admin(password.get_text())
                    session = security.authenticate("admin", password.get_text(), security.load_policy())
                else:
                    session = security.authenticate(username.get_text(), password.get_text(), security.load_policy())
            except ValueError as exc:
                error.set_text(str(exc))
                return
            self._begin_session(session)
            self.lock_layer.set_visible(False)

        password.connect("activate", submit)
        confirm.connect("activate", submit)
        card.append(W.button({"login": "Войти", "unlock": "Разблокировать", "setup": "Сохранить и войти"}[mode],
                             submit, "red-button"))
        if mode == "setup":
            card.append(W.button("Отмена", lambda: self.lock_layer.set_visible(False), flat=True))
        card.append(error)
        self.lock_layer.append(card)
        self.lock_layer.set_visible(True)
        password.grab_focus()

    def _begin_session(self, session):
        previous = self.session.username
        self.session = session
        self.user_button.set_label(f"{session.username} ▾")
        self.user_title.set_text(f"{session.username} · {session.role}")
        self.header_buttons["system"].set_sensitive(any(session.can(p) for p in
                                                        ("devices", "persons", "access", "alarms", "users", "system")))
        self.apply_role()
        if session.username != previous:
            alarms.log_operation(session.username, "Вход в клиент")
        if session.password_expires_in is not None:
            policy = security.load_policy()
            if session.password_expires_in <= 0:
                self.notify("Срок действия пароля истёк — смените пароль", error=True)
                GLib.idle_add(self.change_password_dialog)
            elif session.password_expires_in <= policy["warn_before_days"]:
                self.notify(f"Пароль истекает через {session.password_expires_in} дн.")
        self._note_activity()

    def lock_client(self):
        if not security.has_users():
            self._show_lock_screen("setup")
            return
        self._show_lock_screen("unlock")

    def log_out(self):
        if not security.has_users():
            self.notify("Пользователи не заведены: задайте пароль admin, чтобы включить вход")
            self._show_lock_screen("setup")
            return
        alarms.log_operation(self.session.username, "Выход из клиента")
        self.stop_all_streams()
        self._show_lock_screen("login")

    def _auto_lock_tick(self):
        if getattr(self, "_closing", False):
            return False
        minutes = int(security.load_policy().get("auto_lock_minutes") or 0)
        idle = time.monotonic() - getattr(self, "last_activity", 0)
        if minutes and security.has_users() and not self.lock_layer.get_visible() and idle > minutes * 60:
            self._show_lock_screen("unlock")
        return True

    def change_password_dialog(self):
        if not security.has_users():
            self._show_lock_screen("setup")
            return
        dialog = Gtk.Dialog(title="Сменить пароль", transient_for=self, modal=True)
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("Сменить", Gtk.ResponseType.ACCEPT)
        form = Gtk.Grid(column_spacing=10, row_spacing=10)
        W.margins(form, 16)
        old = Gtk.PasswordEntry(show_peek_icon=True)
        new = Gtk.PasswordEntry(show_peek_icon=True)
        again = Gtk.PasswordEntry(show_peek_icon=True)
        strength = W.label("", "muted")
        new.connect("changed", lambda e: strength.set_text(
            security.STRENGTH_TITLES[security.password_strength(e.get_text())]))
        self._field(form, "Текущий пароль", old, 0)
        self._field(form, "Новый пароль", new, 1)
        self._field(form, "Повторите", again, 2)
        self._field(form, "Надёжность", strength, 3)
        dialog.get_content_area().append(form)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                try:
                    if new.get_text() != again.get_text():
                        raise ValueError("Пароли не совпадают")
                    security.change_password(self.session.username, old.get_text(), new.get_text(),
                                             security.load_policy())
                except ValueError as exc:
                    self.notify(str(exc), error=True)
                    return
                alarms.log_operation(self.session.username, "Смена пароля")
                self.notify("Пароль изменён")
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    # ================================================================== двери
    def quick_lock_dialog(self):
        controllers = [d for d in self.devices if d.get("category") == "access"]
        if not controllers:
            self.notify("Нет контроллеров доступа. Добавьте устройство с типом «Контроль доступа».")
            return
        dialog = Gtk.Dialog(title="Быстрая блокировка/разблокировка", transient_for=self, modal=True)
        dialog.add_button("Закрыть", Gtk.ResponseType.CLOSE)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        W.margins(box, 16)
        total = sum(max(1, int(d.get("door_count") or 1)) for d in controllers)
        box.append(W.label(f"Контроллеров: {len(controllers)} · дверей: {total}", "muted"))

        def all_doors(command):
            for device in controllers:
                for door in range(1, max(1, int(device.get("door_count") or 1)) + 1):
                    self.door_command(device, door, command, quiet=True)
            alarms.log_operation(self.session.username, f"Все двери: {people.DOOR_TITLES[command]}")
            self.notify(f"Команда «{people.DOOR_TITLES[command]}» отправлена на {total} дверей")

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.append(W.button("Разблокировать все", lambda: self._confirm(
            "Открыть все двери (режим «Всегда открыта»)?", lambda: all_doors("always_open"), "Открыть"), "red-button"))
        row.append(W.button("Заблокировать все", lambda: self._confirm(
            "Закрыть все двери (режим «Всегда закрыта»)?", lambda: all_doors("always_close"), "Закрыть")))
        row.append(W.button("Обычный режим", lambda: all_doors("resume")))
        box.append(row)
        dialog.get_content_area().append(box)
        dialog.connect("response", lambda dlg, *_: dlg.close())
        dialog.present()

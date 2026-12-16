"""Окно «Система»: учётные записи, роли и безопасность."""
from __future__ import annotations

import sqlite3

from gi.repository import Gtk

import sentinel_alarms as alarms
import sentinel_security as security
import sentinel_widgets as W
from sentinel_sysui import _dialog, _dropdown, _field, _form, _scroll, _toolbar


class SystemAccountsMixin:
    # ================================================================== учётные записи
    def _accounts_page(self):
        notebook = Gtk.Notebook()
        W.margins(notebook, 12)
        users = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(users, 10)
        users.append(_toolbar(W.button("＋ Добавить", lambda: self.edit_user(None), "red-button"),
                              W.button("Удалить", self.delete_users), W.button("Сбросить пароль", self.reset_user)))
        self.user_table = W.Table(("Пользователь", "Роль", "Email", "Состояние", "Срок действия"),
                                  on_activate=lambda uid: self.edit_user(uid))
        users.append(_scroll(self.user_table))
        notebook.append_page(users, W.label("Пользователи"))
        roles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(roles, 10)
        roles.append(_toolbar(W.button("＋ Добавить роль", lambda: self.edit_role(None), "red-button"),
                              W.button("Удалить", self.delete_roles)))
        self.role_table = W.Table(("Роль", "Права"), on_activate=lambda rid: self.edit_role(rid))
        roles.append(_scroll(self.role_table))
        notebook.append_page(roles, W.label("Роли"))
        notebook.append_page(self._security_settings(), W.label("Настройки безопасности"))
        return notebook

    def refresh_accounts(self):
        users = security.load_users()
        self.users = {u["id"]: u for u in users}
        if not users:
            self.user_table.set_rows([("admin (без пароля)", "Администратор", "—",
                                       "Задайте пароль через 🔒 или «Сменить пароль»", "—")], [0])
        else:
            self.user_table.set_rows([(u["username"], u["role_name"] or "—", u["email"] or "—",
                                       "включён" if u["enabled"] else "отключён", u["expires"] or "бессрочно")
                                      for u in users], [u["id"] for u in users])
        roles = security.load_roles()
        self.roles = {r["id"]: r for r in roles}
        self.role_table.set_rows([(r["name"] + (" (встроенная)" if r["builtin"] else ""),
                                   ", ".join(security.PERMISSIONS[p] for p in r["permissions"])) for r in roles],
                                 [r["id"] for r in roles])

    def edit_user(self, user_id):
        if not security.has_users():
            self.owner.notify("Сначала задайте пароль администратора (admin)")
            self.owner._show_lock_screen("setup")
            return
        user = self.users.get(user_id) if user_id else None
        roles = security.load_roles()
        dialog = _dialog(self, "Пользователь", "Сохранить")
        form = _form()
        username = _field(form, 0, "Имя пользователя *", Gtk.Entry(text=user["username"] if user else ""))
        username.set_sensitive(user is None)
        password = None
        if user is None:
            password = _field(form, 1, "Пароль *", Gtk.PasswordEntry(show_peek_icon=True))
        role = _field(form, 2, "Роль", _dropdown([r["name"] for r in roles],
                                                 next((i for i, r in enumerate(roles)
                                                       if user and r["id"] == user["role_id"]), 1)))
        email = _field(form, 3, "Email", Gtk.Entry(text=user["email"] if user else ""))
        expires = _field(form, 4, "Действует до (ГГГГ-ММ-ДД)", Gtk.Entry(text=user["expires"] if user else ""))
        enabled = Gtk.CheckButton(label="Включён")
        enabled.set_active(bool(user["enabled"]) if user else True)
        form.attach(enabled, 0, 5, 2, 1)
        dialog.get_content_area().append(form)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                try:
                    if user is None:
                        security.create_user(username.get_text(), password.get_text(),
                                             roles[role.get_selected()]["id"], email.get_text(),
                                             expires.get_text().strip(), security.load_policy())
                    else:
                        security.update_user(user_id, roles[role.get_selected()]["id"], email.get_text(),
                                             enabled.get_active(), expires.get_text().strip())
                except (ValueError, sqlite3.IntegrityError) as exc:
                    self.owner.notify(f"Не сохранено: {exc}", error=True)
                    return
                alarms.log_operation(self.owner.session.username, "Изменение пользователя", username.get_text())
                self.refresh_accounts()
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    def delete_users(self):
        ids = [i for i in self.user_table.selected() if i]
        if ids:
            def go():
                for user_id in ids:
                    try:
                        security.delete_user(user_id)
                    except ValueError as exc:
                        self.owner.notify(str(exc), error=True)
                self.refresh_accounts()
            self.owner._confirm(f"Удалить пользователей: {len(ids)}?", go)

    def reset_user(self):
        ids = [i for i in self.user_table.selected() if i]
        if len(ids) != 1:
            self.owner.notify("Отметьте одного пользователя")
            return
        user = self.users[ids[0]]
        dialog = _dialog(self, f"Новый пароль · {user['username']}", "Сохранить")
        form = _form()
        password = _field(form, 0, "Новый пароль", Gtk.PasswordEntry(show_peek_icon=True))
        dialog.get_content_area().append(form)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                try:
                    security.reset_password(user["id"], password.get_text(), user["username"], security.load_policy())
                except ValueError as exc:
                    self.owner.notify(str(exc), error=True)
                    return
                alarms.log_operation(self.owner.session.username, "Сброс пароля", user["username"])
                self.owner.notify("Пароль изменён")
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    def edit_role(self, role_id):
        role = self.roles.get(role_id) if role_id else None
        if role and role["builtin"]:
            self.owner.notify("Встроенные роли не изменяются — создайте новую")
            return
        dialog = _dialog(self, "Роль", "Сохранить")
        form = _form()
        name = _field(form, 0, "Название *", Gtk.Entry(text=role["name"] if role else ""))
        checks = []
        for index, (key, title) in enumerate(security.PERMISSIONS.items()):
            check = Gtk.CheckButton(label=title)
            check.set_active(bool(role) and key in role["permissions"])
            checks.append((check, key))
            form.attach(check, 0, 1 + index, 2, 1)
        dialog.get_content_area().append(form)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                try:
                    security.save_role(name.get_text(), [k for c, k in checks if c.get_active()], role_id)
                except (ValueError, sqlite3.IntegrityError) as exc:
                    self.owner.notify(f"Не сохранено: {exc}", error=True)
                    return
                self.refresh_accounts()
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    def delete_roles(self):
        for role_id in self.role_table.selected():
            try:
                security.delete_role(role_id)
            except ValueError as exc:
                self.owner.notify(str(exc), error=True)
        self.refresh_accounts()

    def _security_settings(self):
        policy = security.load_policy()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        form = _form()
        validity = _field(form, 0, "Срок действия пароля, дней (0 — без ограничения)",
                          Gtk.SpinButton.new_with_range(0, 3650, 1))
        validity.set_value(policy["password_validity_days"])
        warn = _field(form, 1, "Предупреждать за, дней", Gtk.SpinButton.new_with_range(0, 90, 1))
        warn.set_value(policy["warn_before_days"])
        lock = _field(form, 2, "Автоблокировка клиента после бездействия, мин (0 — выкл)",
                      Gtk.SpinButton.new_with_range(0, 240, 1))
        lock.set_value(policy["auto_lock_minutes"])
        attempts = _field(form, 3, "Неудачных попыток входа до блокировки", Gtk.SpinButton.new_with_range(0, 20, 1))
        attempts.set_value(policy["max_failed_attempts"])
        lock_minutes = _field(form, 4, "Длительность блокировки, мин", Gtk.SpinButton.new_with_range(1, 1440, 1))
        lock_minutes.set_value(policy["lock_minutes"])
        min_length = _field(form, 5, "Минимальная длина пароля", Gtk.SpinButton.new_with_range(6, 64, 1))
        min_length.set_value(policy["min_password_length"])
        login = Gtk.CheckButton(label="Запрашивать вход при запуске клиента")
        login.set_active(policy["require_login"])
        form.attach(login, 0, 6, 2, 1)
        box.append(form)

        def save():
            if login.get_active() and not security.has_users():
                self.owner.notify("Сначала задайте пароль администратора", error=True)
                self.owner._show_lock_screen("setup")
                return
            security.save_policy({"password_validity_days": validity.get_value_as_int(),
                                  "warn_before_days": warn.get_value_as_int(),
                                  "auto_lock_minutes": lock.get_value_as_int(),
                                  "max_failed_attempts": attempts.get_value_as_int(),
                                  "lock_minutes": lock_minutes.get_value_as_int(),
                                  "min_password_length": min_length.get_value_as_int(),
                                  "require_login": login.get_active()})
            alarms.log_operation(self.owner.session.username, "Изменение настроек безопасности")
            self.owner.notify("Настройки безопасности сохранены")

        box.append(_toolbar(W.button("Сохранить", save, "red-button")))
        return box

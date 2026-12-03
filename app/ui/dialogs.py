from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from PyQt6.QtCore import QEvent, QObject, QUrl, Qt
from PyQt6.QtGui import QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config import APP_AUTHOR, Settings, app_version, normalize_domain
from ..sessions import STATE_BLOCKED, STATE_EXHAUSTED, STATE_TITLES, Session, format_count, human_age, human_tokens
from ..web import human_size


def _copy(text: str, button: QPushButton, hint: QLabel) -> None:
    QGuiApplication.clipboard().setText(text)
    hint.setText("Скопировано в буфер обмена")
    button.setText("Скопировано ✓")


class _WheelGuard(QObject):
    """Let the mouse wheel change a value only after the widget was clicked.

    Without this, scrolling the settings page with the cursor over a combo box
    or spin box silently changes that value instead of scrolling the page. When
    the widget does not have focus, the wheel is forwarded to the scroll area.
    """

    def __init__(self, scroll=None, parent=None):
        super().__init__(parent)
        self.scroll = scroll

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.Wheel and not obj.hasFocus():
            target = self.scroll.viewport() if self.scroll is not None else None
            if target is not None:
                QApplication.sendEvent(target, event)
            return True
        return super().eventFilter(obj, event)


def _guard_wheel(widget, scroll=None) -> _WheelGuard:
    widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    guard = _WheelGuard(scroll, widget)
    widget.installEventFilter(guard)
    return guard


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, data_dir, parent=None, sessions=None):
        super().__init__(parent)
        self._settings = settings
        self._data_dir = data_dir
        self._sessions = list(sessions or [])
        self.setWindowTitle("Настройки")
        self.setMinimumWidth(640)
        self.resize(680, 780)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(10)

        # The dialog grew past a laptop screen once the API section arrived;
        # keep the buttons pinned and scroll the settings themselves.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        root = QVBoxLayout(body)
        root.setContentsMargins(0, 0, 8, 0)
        root.setSpacing(10)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        site = QGroupBox("Сайт")
        site_form = QFormLayout(site)
        self.domain = QLineEdit(settings.domain)
        self.domain.setPlaceholderText("chat.deepseek.com")
        site_form.addRow("Домен", self.domain)
        site_hint = QLabel(
            "Можно указать без https:// — адрес нормализуется автоматически. "
            "При смене домена уже загруженные сессии будут перезагружены."
        )
        site_hint.setObjectName("sectionHint")
        site_hint.setWordWrap(True)
        site_form.addRow(site_hint)
        root.addWidget(site)

        startup = QGroupBox("Запуск")
        startup_box = QVBoxLayout(startup)
        self.load_last = QCheckBox("Открывать последнюю сессию при запуске")
        self.load_last.setChecked(settings.load_last_session)
        self.load_all = QCheckBox("Загружать все сессии при запуске (больше ОЗУ)")
        self.load_all.setChecked(settings.load_all_sessions)
        self.load_all.toggled.connect(self._sync_startup_checks)
        startup_box.addWidget(self.load_last)
        startup_box.addWidget(self.load_all)
        root.addWidget(startup)

        self.festive = None
        if datetime.now().month in (12, 1):
            festive = QGroupBox("Новогоднее оформление")
            festive_box = QVBoxLayout(festive)
            self.festive = QCheckBox("Гирлянда сверху и падающие снежинки")
            self.festive.setChecked(bool(getattr(settings, "festive_effects", True)))
            festive_box.addWidget(self.festive)
            root.addWidget(festive)

        limits = QGroupBox("Лимиты и предупреждения")
        lim_form = QFormLayout(limits)
        self.context_limit_auto = QCheckBox(
            "Брать контекстное окно с сайта (точные данные модели)"
        )
        self.context_limit_auto.setChecked(getattr(settings, "context_limit_auto", True))
        lim_form.addRow(self.context_limit_auto)

        self.context_limit = QSpinBox()
        self.context_limit.setRange(8, 2000)
        self.context_limit.setValue(max(8, int(round(settings.context_limit / 1000))))
        self.context_limit.setSuffix(" тыс. токенов")
        lim_form.addRow("Запасное окно", self.context_limit)
        self.context_limit_auto.toggled.connect(
            lambda on: self.context_limit.setEnabled(not on)
        )
        self.context_limit.setEnabled(not self.context_limit_auto.isChecked())

        self.threshold = QSpinBox()
        self.threshold.setRange(30, 99)
        self.threshold.setValue(int(round(settings.context_warn * 100)))
        self.threshold.setSuffix(" %")
        lim_form.addRow("Порог предупреждения", self.threshold)

        self.poll = QSpinBox()
        self.poll.setRange(3, 120)
        self.poll.setValue(settings.poll_seconds)
        self.poll.setSuffix(" с")
        lim_form.addRow("Проверять страницу каждые", self.poll)

        self.detect = QCheckBox("Распознавать сообщения сайта о лимите и ошибки 429")
        self.detect.setChecked(settings.detect_limits)
        lim_form.addRow(self.detect)

        self.auto_reset = QCheckBox("Автоматически сбрасывать статус и счётчик сессии")
        self.auto_reset.setChecked(settings.auto_reset_status)
        lim_form.addRow(self.auto_reset)

        self.auto_reset_hours = QSpinBox()
        self.auto_reset_hours.setRange(1, 72)
        self.auto_reset_hours.setValue(max(1, int(settings.auto_reset_hours)))
        self.auto_reset_hours.setSuffix(" ч")
        self.auto_reset_hours.setToolTip(
            "Через сколько часов после блокировки или переноса сессия снова станет активной. "
            "Если сайт сообщил точное время сброса, оно имеет приоритет."
        )
        lim_form.addRow("Сбрасывать «перенесена» через", self.auto_reset_hours)

        self.auto_transfer = QCheckBox("Переносить контекст автоматически при заполнении")
        self.auto_transfer.setChecked(settings.auto_transfer)
        lim_form.addRow(self.auto_transfer)

        self.auto_transfer_percent = QSpinBox()
        self.auto_transfer_percent.setRange(30, 99)
        self.auto_transfer_percent.setValue(max(30, min(99, int(settings.auto_transfer_percent))))
        self.auto_transfer_percent.setSuffix(" %")
        lim_form.addRow("Порог автопереноса", self.auto_transfer_percent)

        self.auto_reset.toggled.connect(self.auto_reset_hours.setEnabled)
        self.auto_reset_hours.setEnabled(self.auto_reset.isChecked())
        self.auto_transfer.toggled.connect(self.auto_transfer_percent.setEnabled)
        self.auto_transfer_percent.setEnabled(self.auto_transfer.isChecked())

        lim_hint = QLabel(
            "Точный размер контекста и квоту последнего хода приложение читает из "
            "IndexedDB сайта (те же цифры, что в popover «Quota used»). Контекстное "
            "окно берётся из настроек модели на сайте (сейчас 1 048 576 токенов); "
            "запасное значение включается, если галочка выше снята. Когда порог "
            "достигнут, сессия помечается ⚠ "
            "и предлагается перенос. Настоящие лимиты сайта (сообщение о квоте, "
            "сброс, HTTP 429) приложение тоже читает со страницы. "
            "Автосброс возвращает сессию в работу после указанного срока; "
            "автоперенос один раз упаковывает контекст и открывает его в другой сессии."
        )
        lim_hint.setObjectName("sectionHint")
        lim_hint.setWordWrap(True)
        lim_form.addRow(lim_hint)
        root.addWidget(limits)

        api = QGroupBox("API (бета)")
        api_form = QFormLayout(api)
        self.api_enabled = QCheckBox("Включить локальный OpenAI-совместимый API")
        self.api_enabled.setChecked(bool(getattr(settings, "api_enabled", False)))
        api_form.addRow(self.api_enabled)

        host_row = QHBoxLayout()
        self.api_host = QComboBox()
        self.api_host.addItem("Только этот ПК (127.0.0.1)", "127.0.0.1")
        self.api_host.addItem("Локальная сеть (0.0.0.0)", "0.0.0.0")
        index = self.api_host.findData(str(getattr(settings, "api_host", "127.0.0.1")))
        self.api_host.setCurrentIndex(max(0, index))
        self.api_port = QSpinBox()
        self.api_port.setRange(1024, 65535)
        self.api_port.setValue(int(getattr(settings, "api_port", 8765) or 8765))
        host_row.addWidget(self.api_host, 1)
        host_row.addWidget(QLabel("порт"))
        host_row.addWidget(self.api_port)
        api_form.addRow("Адрес", host_row)

        key_row = QHBoxLayout()
        self.api_key = QLineEdit(str(getattr(settings, "api_key", "") or ""))
        self.api_key.setPlaceholderText("Ключ доступа (Bearer)")
        key_row.addWidget(self.api_key, 1)
        gen_btn = QPushButton("Новый")
        gen_btn.clicked.connect(self._generate_key)
        copy_btn = QPushButton("Копировать")
        copy_btn.clicked.connect(
            lambda: QGuiApplication.clipboard().setText(self.api_key.text())
        )
        key_row.addWidget(gen_btn)
        key_row.addWidget(copy_btn)
        api_form.addRow("Ключ", key_row)

        self.api_require_key = QCheckBox("Требовать ключ (Authorization: Bearer …)")
        self.api_require_key.setChecked(bool(getattr(settings, "api_require_key", True)))
        api_form.addRow(self.api_require_key)

        self.api_model = QLineEdit(str(getattr(settings, "api_model", "deepseek-web")))
        api_form.addRow("Имя модели", self.api_model)

        self.api_session = QComboBox()
        self.api_session.addItem("Авто — свободная сессия", "auto")
        for session in self._sessions:
            state = STATE_TITLES.get(session.status, session.status)
            self.api_session.addItem(f"{session.name} ({state})", session.id)
        idx = self.api_session.findData(str(getattr(settings, "api_session_id", "auto")))
        self.api_session.setCurrentIndex(max(0, idx))
        api_form.addRow("Сессия", self.api_session)

        swap_row = QHBoxLayout()
        self.api_swap = QCheckBox("Переключать недоступную сессию")
        self.api_swap.setChecked(bool(getattr(settings, "api_swap_on_unavailable", True)))
        self.api_strategy = QComboBox()
        self.api_strategy.addItem("Наименее заполненную", "least_used")
        self.api_strategy.addItem("Текущую", "current")
        self.api_strategy.addItem("Всегда новую", "new")
        idx = self.api_strategy.findData(str(getattr(settings, "api_swap_strategy", "least_used")))
        self.api_strategy.setCurrentIndex(max(0, idx))
        swap_row.addWidget(self.api_swap)
        swap_row.addWidget(self.api_strategy, 1)
        api_form.addRow(swap_row)

        self.api_reuse = QCheckBox("Продолжать тот же чат (только новый вопрос)")
        self.api_reuse.setChecked(bool(getattr(settings, "api_reuse_chat", True)))
        api_form.addRow(self.api_reuse)

        self.api_auto_transfer = QCheckBox(
            "Не использовать сессию после порога автопереноса (выше)"
        )
        self.api_auto_transfer.setChecked(bool(getattr(settings, "api_auto_transfer", True)))
        api_form.addRow(self.api_auto_transfer)

        self.api_max_output = QSpinBox()
        self.api_max_output.setRange(0, 1_000_000)
        self.api_max_output.setSingleStep(512)
        self.api_max_output.setValue(int(getattr(settings, "api_max_output_tokens", 8192) or 0))
        self.api_max_output.setSuffix(" токенов")
        self.api_max_output.setToolTip("0 — без ограничения. При превышении ответ останавливается.")
        api_form.addRow("Макс. ответ", self.api_max_output)

        self.api_daily = QSpinBox()
        self.api_daily.setRange(0, 100_000_000)
        self.api_daily.setSingleStep(100_000)
        self.api_daily.setValue(int(getattr(settings, "api_daily_token_limit", 0) or 0))
        self.api_daily.setSuffix(" токенов/сутки")
        self.api_daily.setToolTip("0 — без дневного лимита.")
        api_form.addRow("Дневной лимит", self.api_daily)

        self.api_rpm = QSpinBox()
        self.api_rpm.setRange(0, 10000)
        self.api_rpm.setValue(int(getattr(settings, "api_rpm", 0) or 0))
        self.api_rpm.setSuffix(" запросов/мин")
        api_form.addRow("Скорость", self.api_rpm)

        self.api_timeout = QSpinBox()
        self.api_timeout.setRange(30, 1800)
        self.api_timeout.setValue(int(getattr(settings, "api_timeout", 300) or 300))
        self.api_timeout.setSuffix(" с")
        api_form.addRow("Таймаут ответа", self.api_timeout)

        api_warning = QLabel(
            "🧪 Бета-функция. Совместимо с opencode, Cline, Continue и другими "
            "клиентами, которые умеют OpenAI-совместимый API.\n\n"
            "⚠ Пока API обрабатывает запрос, BigSeek управляет выбранной сессией: "
            "курсор мыши может перемещаться, по полю ввода выполняется клик, а "
            "текст вопроса вводится в поле сам. Не работайте в этой сессии вручную "
            "и не переключайте её, пока ответ не завершится."
        )
        api_warning.setObjectName("apiWarning")
        api_warning.setWordWrap(True)
        api_form.addRow(api_warning)

        api_hint_text = (
            "API работает, пока открыто приложение и в выбранной сессии выполнен вход. "
            "Пример для opencode.json (для других клиентов — тот же baseURL и ключ):\n"
            "{\n"
            '  "provider": {\n'
            '    "bigseek": {\n'
            '      "npm": "@ai-sdk/openai-compatible",\n'
            '      "name": "BigSeek",\n'
            '      "options": {\n'
            '        "baseURL": "http://127.0.0.1:8765/v1",\n'
            '        "apiKey": "<ключ из поля выше>"\n'
            "      },\n"
            '      "models": {"deepseek-web": {"name": "DeepSeek Web"}}\n'
            "    }\n"
            "  }\n"
            "}"
        )
        api_hint = QPlainTextEdit(api_hint_text)
        api_hint.setReadOnly(True)
        api_hint.setFixedHeight(170)
        api_hint.setObjectName("sectionHint")
        api_form.addRow(api_hint)
        root.addWidget(api)

        data_row = QHBoxLayout()
        path_label = QLabel(str(data_dir))
        path_label.setObjectName("sectionHint")
        path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        open_btn = QPushButton("Открыть папку данных")
        open_btn.setObjectName("ghost")
        open_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(data_dir)))
        )
        data_row.addWidget(path_label, 1)
        data_row.addWidget(open_btn)
        root.addLayout(data_row)

        about = QGroupBox("О программе")
        about_box = QVBoxLayout(about)
        about_text = QLabel(
            f"BigSeek Desktop {app_version()} — обёртка браузера для chat.deepseek.com "
            f"с изолированными профилями, переносом контекста и счётчиком токенов.\n"
            f"Разработчик: {APP_AUTHOR}"
        )
        about_text.setObjectName("sectionHint")
        about_text.setWordWrap(True)
        about_box.addWidget(about_text)
        root.addWidget(about)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

        self._wheel_guards = [
            _guard_wheel(widget, scroll)
            for widget in self.findChildren(QComboBox) + self.findChildren(QSpinBox)
        ]

        self._sync_startup_checks(self.load_all.isChecked())

    def _sync_startup_checks(self, all_checked: bool) -> None:
        self.load_last.setEnabled(not all_checked)

    def _generate_key(self) -> None:
        import secrets

        self.api_key.setText("bs-" + secrets.token_urlsafe(24))

    def result_settings(self) -> Settings:
        return replace(
            self._settings,
            domain=normalize_domain(self.domain.text()),
            load_last_session=self.load_last.isChecked(),
            load_all_sessions=self.load_all.isChecked(),
            context_limit=self.context_limit.value() * 1000,
            context_limit_auto=self.context_limit_auto.isChecked(),
            context_warn=self.threshold.value() / 100.0,
            detect_limits=self.detect.isChecked(),
            auto_reset_status=self.auto_reset.isChecked(),
            auto_reset_hours=self.auto_reset_hours.value(),
            auto_transfer=self.auto_transfer.isChecked(),
            auto_transfer_percent=self.auto_transfer_percent.value(),
            festive_effects=(
                self.festive.isChecked()
                if self.festive is not None
                else bool(getattr(self._settings, "festive_effects", True))
            ),
            poll_seconds=self.poll.value(),
            api_enabled=self.api_enabled.isChecked(),
            api_host=str(self.api_host.currentData() or "127.0.0.1"),
            api_port=self.api_port.value(),
            api_key=self.api_key.text().strip(),
            api_require_key=self.api_require_key.isChecked(),
            api_model=self.api_model.text().strip() or "deepseek-web",
            api_session_id=str(self.api_session.currentData() or "auto"),
            api_swap_on_unavailable=self.api_swap.isChecked(),
            api_swap_strategy=str(self.api_strategy.currentData() or "least_used"),
            api_reuse_chat=self.api_reuse.isChecked(),
            api_auto_transfer=self.api_auto_transfer.isChecked(),
            api_max_output_tokens=self.api_max_output.value(),
            api_daily_token_limit=self.api_daily.value(),
            api_rpm=self.api_rpm.value(),
            api_timeout=self.api_timeout.value(),
        )


class SessionManagerDialog(QDialog):
    def __init__(self, window, parent=None):
        super().__init__(parent)
        self.window = window
        self.setWindowTitle("Менеджер сессий")
        self.resize(880, 480)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        intro = QLabel(
            "Каждая сессия — полностью изолированный профиль браузера: свои cookies, "
            "localStorage и кэш. Поэтому в разных сессиях можно держать разные аккаунты."
        )
        intro.setObjectName("sectionHint")
        intro.setWordWrap(True)
        root.addWidget(intro)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Сессия", "Статус", "Контекст", "Сегодня", "Данные", "Активность"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 6):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.doubleClicked.connect(lambda _idx: self._open_selected())
        root.addWidget(self.table, 1)

        grid = QHBoxLayout()
        grid.setSpacing(8)
        for text, handler in (
            ("Перейти", self._open_selected),
            ("Переименовать", self._rename_selected),
            ("Очистить данные сайта", self._clear_selected),
            ("Сбросить счётчик токенов", self._reset_tokens_selected),
            ("Сбросить статус", self._reset_status_selected),
        ):
            btn = QPushButton(text)
            btn.clicked.connect(handler)
            grid.addWidget(btn)
        grid.addStretch(1)
        delete_btn = QPushButton("Удалить сессию")
        delete_btn.setObjectName("danger")
        delete_btn.clicked.connect(self._delete_selected)
        grid.addWidget(delete_btn)
        root.addLayout(grid)

        bottom = QHBoxLayout()
        new_btn = QPushButton("＋ Новая сессия")
        new_btn.setObjectName("primary")
        new_btn.clicked.connect(self._create_session)
        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.accept)
        bottom.addWidget(new_btn)
        bottom.addStretch(1)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        self.refresh()

    def _selected_session(self) -> Session | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        return self.window.store.get(item.data(Qt.ItemDataRole.UserRole))

    def refresh(self) -> None:
        current = self._selected_session()
        keep_id = current.id if current else None
        sessions = self.window.store.sessions
        self.table.setRowCount(len(sessions))
        for row, s in enumerate(sessions):
            state = self.window.effective_state(s)
            name_item = QTableWidgetItem(s.name)
            name_item.setData(Qt.ItemDataRole.UserRole, s.id)
            self.table.setItem(row, 0, name_item)
            status_text = STATE_TITLES.get(state, state)
            if state == STATE_BLOCKED and s.status_reason:
                status_text += f" — {s.status_reason}"
            self.table.setItem(row, 1, QTableWidgetItem(status_text))
            context_limit = self.window.context_limit_for(s)
            context_text = (
                f"≈{format_count(s.used_context_tokens)} / {human_tokens(context_limit)}"
                if s.context_tokens > 0
                else "—"
            )
            self.table.setItem(row, 2, QTableWidgetItem(context_text))
            self.table.setItem(row, 3, QTableWidgetItem(f"{s.usage_count} сообщ."))
            size = human_size(self.window.profile_size_bytes(s.id))
            self.table.setItem(row, 4, QTableWidgetItem(size))
            self.table.setItem(row, 5, QTableWidgetItem(human_age(s.last_used)))
            if s.id == keep_id:
                self.table.selectRow(row)
        if self.table.currentRow() < 0 and self.table.rowCount() > 0:
            self.table.selectRow(0)

    def _create_session(self) -> None:
        self.window.create_session()
        self.refresh()

    def _open_selected(self) -> None:
        s = self._selected_session()
        if s:
            self.window.activate_session(s.id)
            self.accept()

    def _rename_selected(self) -> None:
        s = self._selected_session()
        if not s:
            return
        self.window.rename_session(s.id)
        self.refresh()

    def _clear_selected(self) -> None:
        s = self._selected_session()
        if s:
            self.window.clear_session_data(s.id)
            self.refresh()

    def _reset_tokens_selected(self) -> None:
        s = self._selected_session()
        if s:
            self.window.reset_context(s.id)
            self.refresh()

    def _reset_status_selected(self) -> None:
        s = self._selected_session()
        if s:
            self.window.reset_status(s.id)
            self.refresh()

    def _delete_selected(self) -> None:
        s = self._selected_session()
        if s:
            self.window.delete_session(s.id)
            self.refresh()
            if self.table.rowCount() == 0:
                self.accept()


class TransferDialog(QDialog):
    """Chooses where to move the context. The actual move is automatic."""

    def __init__(self, window, source_sid: str, parent=None):
        super().__init__(parent)
        self.window = window
        self.source_sid = source_sid
        self.auto_mode = False
        self.final_target_sid: str | None = None
        session = window.store.get(source_sid)
        if session is None:
            session = Session(id=source_sid, name=source_sid)
        self.source = session
        self.setWindowTitle("Автоперенос контекста")
        self.resize(780, 480)

        compact, resume = window.prompts_for(source_sid)
        self._compact_text = compact
        self._resume_text = resume

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        title = QLabel(f"Перенос из сессии «{session.name}»")
        title.setStyleSheet("font-size: 16px; font-weight: 700;")
        root.addWidget(title)
        status = QLabel(
            f"Статус: {STATE_TITLES.get(window.effective_state(session), '')} · "
            f"≈{format_count(session.used_context_tokens)} из "
            f"{human_tokens(window.settings.context_limit)} токенов · "
            f"{session.usage_count} сообщений сегодня"
        )
        status.setObjectName("sectionHint")
        status.setWordWrap(True)
        root.addWidget(status)

        info = QLabel(
            "Приложение само отправит промт сжатия в эту сессию, дождётся ответа ассистента, "
            "вырежет блок между строками ===КОНСПЕКТ=== и ===КОНЕЦ=== и отправит его первым "
            "сообщением в новый чат выбранной сессии. Руками ничего копировать не нужно."
        )
        info.setObjectName("bannerText")
        info.setWordWrap(True)
        root.addWidget(info)

        warn = QLabel(
            "В целевой сессии всегда открывается новый чат, поэтому конспект не попадёт "
            "в старую переписку. Будет отправлено по одному сообщению в каждой сессии — "
            "это расходует лимит. Обе сессии должны быть открыты и с выполненным входом; "
            "если сайт попросит капчу, решите её в открывшемся окне."
        )
        warn.setObjectName("sectionHint")
        warn.setWordWrap(True)
        root.addWidget(warn)

        target_row = QHBoxLayout()
        target_row.addWidget(QLabel("Куда переносим:"))
        self.target = QComboBox()
        for sid, label in window.available_targets(source_sid):
            self.target.addItem(label, sid)
        self.target.addItem("＋ Создать новую сессию", None)
        _guard_wheel(self.target)
        target_row.addWidget(self.target, 1)
        self.mark_source = QCheckBox("Пометить старую как «перенесена»")
        self.mark_source.setChecked(True)
        target_row.addWidget(self.mark_source)
        root.addLayout(target_row)

        self.show_prompts = QCheckBox("Показать промты для ручного переноса")
        self.show_prompts.toggled.connect(self._toggle_prompts)
        root.addWidget(self.show_prompts)

        self.manual_box = self._build_manual_box()
        self.manual_box.hide()
        root.addWidget(self.manual_box, 1)

        self.hint = QLabel("")
        self.hint.setObjectName("sectionHint")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)

        buttons = QHBoxLayout()
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        go = QPushButton("Перенести автоматически")
        go.setObjectName("primary")
        go.clicked.connect(self._go)
        buttons.addStretch(1)
        buttons.addWidget(close)
        buttons.addWidget(go)
        root.addLayout(buttons)

    def _build_manual_box(self) -> QWidget:
        box = QGroupBox("Ручной перенос")
        lay = QVBoxLayout(box)

        actions = QHBoxLayout()
        copy_compact = QPushButton("Копировать промт сжатия")
        copy_compact.clicked.connect(self._copy_compact)
        copy_resume = QPushButton("Копировать промт продолжения")
        copy_resume.clicked.connect(self._copy_resume)
        open_target = QPushButton("Открыть целевую сессию")
        open_target.clicked.connect(self._manual_go)
        actions.addWidget(copy_compact)
        actions.addWidget(copy_resume)
        actions.addStretch(1)
        actions.addWidget(open_target)
        lay.addLayout(actions)

        for title, text in (
            ("Промт сжатия — отправить в старой сессии", self._compact_text),
            ("Промт продолжения — отправить в новой сессии", self._resume_text),
        ):
            label = QLabel(title)
            label.setObjectName("sectionHint")
            lay.addWidget(label)
            edit = QPlainTextEdit()
            edit.setPlainText(text)
            edit.setReadOnly(True)
            edit.setMinimumHeight(90)
            lay.addWidget(edit)
        return box

    def _toggle_prompts(self, visible: bool) -> None:
        self.manual_box.setVisible(visible)
        if visible:
            self.resize(self.width(), 760)
        else:
            self.resize(self.width(), 480)

    def _copy_compact(self) -> None:
        QGuiApplication.clipboard().setText(self._compact_text)
        self.hint.setText("Промт сжатия скопирован. Отправьте его в старой сессии.")

    def _copy_resume(self) -> None:
        QGuiApplication.clipboard().setText(self._resume_text)
        self.hint.setText("Промт продолжения скопирован. Вставьте его в новой сессии.")

    def _go(self) -> None:
        self.final_target_sid = self.target.currentData()
        self.auto_mode = True
        self.accept()

    def _manual_go(self) -> None:
        target_sid = self.target.currentData()
        QGuiApplication.clipboard().setText(self._resume_text)
        if self.mark_source.isChecked():
            self.window.mark_transferred(self.source_sid)
        if target_sid is None:
            target_sid = self.window.create_session().id
        self.window.activate_session(target_sid)
        self.accept()

"""Settings dialog — scan roots, exclusions, indexing, maintenance."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.core import database as db
from app.core.config import AppConfig, save_config
from app.core.index_status import IndexState, format_status_line, read_index_status
from app.utils.file_utils import format_size, format_timestamp


def _circle_pixmap(color: str, size: int) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(0, 0, size, size)
    p.end()
    return pm


class SettingsDialog(QDialog):
    rebuild_requested = Signal()
    reindex_requested = Signal()
    config_changed = Signal()
    appearance_preview = Signal(str, str, int)  # theme, accent, font scale

    def __init__(
        self,
        config: AppConfig,
        db_path: Path,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Налаштування")
        self.resize(780, 700)
        self.config = config
        self.db_path = db_path

        layout = QVBoxLayout(self)

        self.status_banner = QLabel("")
        self.status_banner.setObjectName("statusLabel")
        self.status_banner.setWordWrap(True)
        self.status_banner.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        # Unbounded wrap + long indexer paths was measured at banner_h≈480 in a 640
        # dialog, crushing the tabs (NTFS GroupBox looked "missing").
        self.status_banner.setMaximumHeight(72)
        self.status_banner.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        layout.addWidget(self.status_banner, 0)

        self._tabs = QTabWidget()
        layout.addWidget(self._tabs, 1)

        self._tabs.addTab(self._build_appearance_tab(), "Вигляд")
        self._tabs.addTab(self._build_folders_tab(), "Папки")
        self._tabs.addTab(self._build_exclusions_tab(), "Виключення")
        self._tabs.addTab(self._build_indexing_tab(), "Індексація")
        self._ntfs_tab_index = self._tabs.addTab(self._build_ntfs_tab(), "NTFS")
        self._tabs.addTab(self._build_agent_tab(), "Фоновий агент")
        self._tabs.addTab(self._build_database_tab(), "База даних")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Зберегти")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Скасувати")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons, 0)

        self._reload_roots()
        self._reload_db_info()
        self._refresh_status_banner()

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(1000)
        self._status_timer.timeout.connect(self._on_status_tick)
        self._status_timer.start()

    def _build_folders_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        self.roots_list = QListWidget()
        layout.addWidget(self.roots_list)

        row = QHBoxLayout()
        btn_add = QPushButton("Додати…")
        btn_add.clicked.connect(self._add_root)
        btn_remove = QPushButton("Видалити")
        btn_remove.clicked.connect(self._remove_root)
        btn_toggle = QPushButton("Увімк./Вимк.")
        btn_toggle.clicked.connect(self._toggle_root)
        btn_scan = QPushButton("Оновити індекс")
        btn_scan.setObjectName("primaryButton")
        btn_scan.clicked.connect(self.reindex_requested.emit)
        self.btn_scan = btn_scan
        row.addWidget(btn_add)
        row.addWidget(btn_remove)
        row.addWidget(btn_toggle)
        row.addStretch(1)
        row.addWidget(btn_scan)
        layout.addLayout(row)
        return w

    def _build_exclusions_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        layout.addWidget(QLabel("Каталоги (по одному на рядок):"))
        self.excl_dirs = QLineEdit(", ".join(self.config.excluded_directories))
        self.excl_dirs.setPlaceholderText("$RECYCLE.BIN, .git, node_modules")
        layout.addWidget(self.excl_dirs)

        layout.addWidget(QLabel("Розширення:"))
        self.excl_ext = QLineEdit(", ".join(self.config.excluded_extensions))
        layout.addWidget(self.excl_ext)

        layout.addWidget(QLabel("Маски імен файлів:"))
        self.excl_pat = QLineEdit(", ".join(self.config.excluded_patterns))
        layout.addWidget(self.excl_pat)

        hint = QLabel("Зміни застосуються під час наступної індексації.")
        hint.setObjectName("hintLabel")
        layout.addWidget(hint)
        layout.addStretch(1)
        return w

    def _build_indexing_tab(self) -> QWidget:
        outer = QWidget()
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)

        ntfs_hint = QLabel(
            "Швидкий індекс NTFS винесено на окрему вкладку «NTFS»."
        )
        ntfs_hint.setObjectName("hintLabel")
        ntfs_hint.setWordWrap(True)
        layout.addWidget(ntfs_hint)
        btn_ntfs = QPushButton("Відкрити вкладку NTFS…")
        btn_ntfs.clicked.connect(self._goto_ntfs_tab)
        layout.addWidget(btn_ntfs)

        form = QFormLayout()
        layout.addLayout(form)

        self.spin_max_mb = QSpinBox()
        self.spin_max_mb.setRange(1, 2000)
        self.spin_max_mb.setValue(self.config.max_content_file_size_mb)
        self.spin_max_mb.setSuffix(" МБ")
        form.addRow("Макс. розмір для content:", self.spin_max_mb)

        self.spin_batch = QSpinBox()
        self.spin_batch.setRange(100, 50000)
        self.spin_batch.setValue(self.config.batch_size)
        form.addRow("Розмір batch:", self.spin_batch)

        self.spin_workers = QSpinBox()
        self.spin_workers.setRange(0, 32)
        self.spin_workers.setValue(self.config.worker_threads)
        self.spin_workers.setSpecialValueText("Авто")
        form.addRow("Потоки парсингу:", self.spin_workers)
        workers_hint = QLabel(
            f"0 = авто (зараз {self.config.resolved_worker_threads()} з "
            f"{__import__('os').cpu_count() or '?'} ядер). "
            "Парсинг DOCX/XLSX/PDF іде паралельно; запис у БД — в одному потоці."
        )
        workers_hint.setObjectName("hintLabel")
        workers_hint.setWordWrap(True)
        form.addRow("", workers_hint)

        self.spin_limit = QSpinBox()
        self.spin_limit.setRange(10, 5000)
        self.spin_limit.setValue(self.config.search_limit)
        form.addRow("Кількість результатів:", self.spin_limit)

        self.spin_debounce = QSpinBox()
        self.spin_debounce.setRange(50, 1000)
        self.spin_debounce.setValue(self.config.search_debounce_ms)
        self.spin_debounce.setSuffix(" мс")
        form.addRow("Debounce пошуку:", self.spin_debounce)

        self.spin_min_chars = QSpinBox()
        self.spin_min_chars.setRange(1, 10)
        self.spin_min_chars.setValue(getattr(self.config, "search_min_chars", 3))
        form.addRow("Мін. символів для пошуку:", self.spin_min_chars)

        self.chk_auto = QCheckBox("Автоматична індексація при запуску")
        self.chk_auto.setChecked(self.config.auto_index_on_start)
        form.addRow(self.chk_auto)
        layout.addStretch(1)

        scroll.setWidget(w)
        outer_layout.addWidget(scroll)
        return outer

    # --- «Вигляд» ------------------------------------------------------------

    def _build_appearance_tab(self) -> QWidget:
        from app.gui.styles import (
            ACCENT_LABELS,
            ACCENT_PRESETS,
            FONT_SCALE_LABELS,
            FONT_SCALES,
            THEME_CHOICES,
            normalize_font_scale,
        )

        self._orig_appearance = (
            self.config.theme or "light",
            getattr(self.config, "accent_color", "blue") or "blue",
            normalize_font_scale(getattr(self.config, "ui_font_scale", 100)),
        )
        self._theme_value, self._accent_value, self._scale_value = self._orig_appearance

        outer = QWidget()
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setSpacing(4)

        theme_box = QGroupBox("Тема")
        theme_row = QHBoxLayout(theme_box)
        theme_row.setSpacing(10)
        self._theme_group = QButtonGroup(self)
        self._theme_group.setExclusive(True)
        self._theme_cards: dict[str, QToolButton] = {}
        for key, label in THEME_CHOICES:
            card = QToolButton()
            card.setText(label)
            card.setObjectName("themeCard")
            card.setCheckable(True)
            card.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            card.clicked.connect(lambda _=False, k=key: self._on_theme_picked(k))
            self._theme_group.addButton(card)
            self._theme_cards[key] = card
            theme_row.addWidget(card)
        layout.addWidget(theme_box)

        accent_box = QGroupBox("Колір акценту")
        accent_row = QHBoxLayout(accent_box)
        accent_row.setSpacing(10)
        self._accent_group = QButtonGroup(self)
        self._accent_group.setExclusive(True)
        self._accent_buttons: dict[str, QToolButton] = {}
        for key, (color, _hover, _soft, _sel) in ACCENT_PRESETS.items():
            sw = QToolButton()
            sw.setObjectName("accentSwatch")
            sw.setCheckable(True)
            sw.setFixedSize(36, 36)
            sw.setIcon(QIcon(_circle_pixmap(color, 22)))
            sw.setIconSize(QSize(22, 22))
            sw.setToolTip(ACCENT_LABELS.get(key, key))
            sw.setCursor(Qt.CursorShape.PointingHandCursor)
            sw.clicked.connect(lambda _=False, k=key: self._on_accent_picked(k))
            self._accent_group.addButton(sw)
            self._accent_buttons[key] = sw
            accent_row.addWidget(sw)
        self.lbl_accent_name = QLabel("")
        self.lbl_accent_name.setObjectName("hintLabel")
        accent_row.addSpacing(6)
        accent_row.addWidget(self.lbl_accent_name)
        accent_row.addStretch(1)
        layout.addWidget(accent_box)

        font_box = QGroupBox("Розмір шрифту")
        font_col = QVBoxLayout(font_box)
        font_bar = QFrame()
        font_bar.setObjectName("modeBar")
        font_bar_layout = QHBoxLayout(font_bar)
        font_bar_layout.setContentsMargins(3, 3, 3, 3)
        font_bar_layout.setSpacing(2)
        self._scale_group = QButtonGroup(self)
        self._scale_group.setExclusive(True)
        self._scale_buttons: dict[int, QPushButton] = {}
        for scale in FONT_SCALES:
            b = QPushButton(f"{FONT_SCALE_LABELS[scale]} · {scale}%")
            b.setObjectName("modeButton")
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, s=scale: self._on_scale_picked(s))
            self._scale_group.addButton(b)
            self._scale_buttons[scale] = b
            font_bar_layout.addWidget(b)
        font_row = QHBoxLayout()
        font_row.addWidget(font_bar)
        font_row.addStretch(1)
        font_col.addLayout(font_row)
        font_hint = QLabel("Швидко в головному вікні: Ctrl+=  збільшити · Ctrl+-  зменшити · Ctrl+0  скинути")
        font_hint.setObjectName("hintLabel")
        font_hint.setWordWrap(True)
        font_col.addWidget(font_hint)
        layout.addWidget(font_box)

        preview_box = QGroupBox("Попередній перегляд")
        pv = QVBoxLayout(preview_box)
        pv.setSpacing(8)
        sample_field = QLineEdit("звіт ext:pdf")
        sample_field.setObjectName("searchField")
        sample_field.setReadOnly(True)
        pv.addWidget(sample_field)
        sample_card = QFrame()
        sample_card.setObjectName("previewCard")
        sc = QVBoxLayout(sample_card)
        sc.setContentsMargins(12, 10, 12, 10)
        sc.setSpacing(2)
        s_name = QLabel("Квартальний звіт 2026.pdf")
        s_name.setObjectName("resultName")
        s_path = QLabel(r"D:\Документи\Бухгалтерія")
        s_path.setObjectName("resultPathLink")
        s_meta = QLabel("pdf · 1.2 МБ · сьогодні")
        s_meta.setObjectName("resultMeta")
        for lbl in (s_name, s_path, s_meta):
            sc.addWidget(lbl)
        pv.addWidget(sample_card)
        sample_row = QHBoxLayout()
        s_chk = QCheckBox("Прапорець")
        s_chk.setChecked(True)
        sample_row.addWidget(s_chk)
        s_spin = QSpinBox()
        s_spin.setValue(42)
        sample_row.addWidget(s_spin)
        s_btn = QPushButton("Основна дія")
        s_btn.setObjectName("primaryButton")
        sample_row.addWidget(s_btn)
        sample_row.addStretch(1)
        pv.addLayout(sample_row)
        layout.addWidget(preview_box)

        layout.addWidget(self._build_about_box())
        layout.addStretch(1)

        scroll.setWidget(w)
        outer_layout.addWidget(scroll)
        self._sync_appearance_controls()
        return outer

    def _build_about_box(self) -> QGroupBox:
        from app import __version__ as pkg_version
        from app.update.session import installed_display_version

        box = QGroupBox("Про програму")
        form = QFormLayout(box)
        ver = installed_display_version(pkg_version, getattr(self.config, "version", None))
        self.lbl_version = QLabel(f"LocalSearch {ver}")
        form.addRow("Версія:", self.lbl_version)

        self.combo_reveal = QComboBox()
        self.combo_reveal.addItem("Як у Windows", "windows")
        self.combo_reveal.addItem("Arke", "arke")
        self.combo_reveal.addItem("Автоматично", "auto")
        current = getattr(self.config, "reveal_with", "windows") or "windows"
        index = self.combo_reveal.findData(current)
        self.combo_reveal.setCurrentIndex(index if index >= 0 else 0)
        form.addRow("Показувати файл у:", self.combo_reveal)
        self.edit_arke = QLineEdit(getattr(self.config, "arke_exe", "") or "")
        self.edit_arke.setPlaceholderText(r"%LOCALAPPDATA%\Programs\Arke\arke.exe")
        form.addRow("Шлях до Arke:", self.edit_arke)
        self.chk_arke_tab = QCheckBox("У новій вкладці")
        self.chk_arke_tab.setChecked(bool(getattr(self.config, "arke_new_tab", False)))
        form.addRow("", self.chk_arke_tab)
        self.chk_arke_folder = QCheckBox("Пошук у поточній папці Arke")
        self.chk_arke_folder.setChecked(bool(getattr(self.config, "arke_folder_search", False)))
        self.chk_arke_folder.setToolTip("Кнопка «Папка Arke» обмежує пошук активною вкладкою")
        form.addRow("", self.chk_arke_folder)
        arke_btns = QHBoxLayout()
        btn_check_arke = QPushButton("Перевірити Arke")
        btn_check_arke.clicked.connect(self._check_arke)
        arke_btns.addWidget(btn_check_arke)
        arke_btns.addStretch(1)
        form.addRow("", arke_btns)

        self.config.update_source = "github"
        form.addRow("Канал оновлень:", QLabel("GitHub Releases"))

        self.edit_github_repo = QLineEdit(getattr(self.config, "github_repo", "") or "")
        self.edit_github_repo.setPlaceholderText("owner/LocalSearch")
        self.edit_github_repo.setToolTip("Репозиторій для GitHub Releases (owner/name)")
        form.addRow("GitHub repo:", self.edit_github_repo)

        upd_row = QHBoxLayout()
        btn_upd = QPushButton("Перевірити оновлення")
        btn_upd.clicked.connect(self._check_updates)
        btn_dl = QPushButton("Сторінка завантаження…")
        btn_dl.clicked.connect(self._open_installer_page)
        upd_row.addWidget(btn_upd)
        upd_row.addWidget(btn_dl)
        upd_row.addStretch(1)
        form.addRow("", upd_row)
        return box

    def _sync_appearance_controls(self) -> None:
        from app.gui.styles import ACCENT_LABELS, theme_swatch_pixmap

        for key, card in self._theme_cards.items():
            card.setIcon(QIcon(theme_swatch_pixmap(key, self._accent_value)))
            card.setIconSize(QSize(88, 54))
            card.setChecked(key == self._theme_value)
        for key, btn in self._accent_buttons.items():
            btn.setChecked(key == self._accent_value)
        self.lbl_accent_name.setText(ACCENT_LABELS.get(self._accent_value, ""))
        for scale, btn in self._scale_buttons.items():
            btn.setChecked(scale == self._scale_value)

    def _preview_appearance(self) -> None:
        self._sync_appearance_controls()
        self.appearance_preview.emit(self._theme_value, self._accent_value, self._scale_value)

    def _on_theme_picked(self, key: str) -> None:
        self._theme_value = key
        self._preview_appearance()

    def _on_accent_picked(self, key: str) -> None:
        self._accent_value = key
        self._preview_appearance()

    def _on_scale_picked(self, scale: int) -> None:
        self._scale_value = scale
        self._preview_appearance()

    def reject(self) -> None:
        if (self._theme_value, self._accent_value, self._scale_value) != self._orig_appearance:
            self.appearance_preview.emit(*self._orig_appearance)
        super().reject()

    def _check_updates(self) -> None:
        parent = self.parent()
        if parent is not None and hasattr(parent, "check_updates_now"):
            parent.check_updates_now(quiet_if_current=False)
            return
        from PySide6.QtWidgets import QMessageBox

        from app.update.gui_updates import (
            UpdateCheckSignals,
            check_updates_async,
            prompt_and_apply_update,
            should_check_updates,
        )

        if not should_check_updates(self.config):
            QMessageBox.information(
                self,
                "Оновлення",
                "Канал оновлень не налаштовано.\n"
                "Вкажіть репозиторій GitHub (owner/name).",
            )
            return
        signals = UpdateCheckSignals(self)

        def on_found(manifest: dict) -> None:
            prompt_and_apply_update(self, self.config, manifest)

        def on_none() -> None:
            from app import __version__ as pkg_version
            from app.update.session import installed_display_version

            shown = installed_display_version(pkg_version, getattr(self.config, "version", None))
            QMessageBox.information(
                self,
                "Оновлення",
                f"Встановлена актуальна версія ({shown or '?'}).",
            )

        def on_error(msg: str) -> None:
            QMessageBox.warning(self, "Оновлення", f"Перевірка не вдалася:\n{msg}")

        signals.found.connect(on_found)
        signals.none.connect(on_none)
        signals.error.connect(on_error)
        check_updates_async(self.config, signals)

    def _check_arke(self) -> None:
        from app.integrations.arke import commands_supported, find_arke_exe

        exe = find_arke_exe(self.edit_arke.text().strip() or None)
        if exe is None:
            QMessageBox.warning(
                self,
                "Arke",
                "arke.exe не знайдено. Вкажіть абсолютний шлях або встановіть Arke.",
            )
            return
        try:
            ok = commands_supported(exe)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Arke", f"{exe}\nПомилка: {exc}")
            return
        if ok:
            QMessageBox.information(self, "Arke", f"Знайдено:\n{exe}\nПротокол v1 підтримується.")
        else:
            QMessageBox.warning(
                self,
                "Arke",
                f"Знайдено:\n{exe}\nКоманда commands не підтвердила підтримку API.",
            )

    def _open_installer_page(self) -> None:
        from app.update.gui_updates import open_installer_download_page

        open_installer_download_page(self.config)

    def _goto_ntfs_tab(self) -> None:
        idx = getattr(self, "_ntfs_tab_index", -1)
        if idx >= 0 and hasattr(self, "_tabs"):
            self._tabs.setCurrentIndex(idx)

    def _build_ntfs_tab(self) -> QWidget:
        """Dedicated tab so NTFS controls cannot be scrolled/squeezed away."""
        w = QWidget()
        layout = QVBoxLayout(w)
        intro = QLabel(
            "Окрема вкладка: увімкнення швидкого індексу за іменами файлів через NTFS."
        )
        intro.setObjectName("hintLabel")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        ntfs = self._build_ntfs_group()
        ntfs.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum
        )
        layout.addWidget(ntfs)
        layout.addStretch(1)
        return w

    def _build_ntfs_group(self) -> QGroupBox:
        """NTFS MFT/USN opt-in controls (shared; widgets created once)."""
        if getattr(self, "_ntfs_group", None) is not None:
            return self._ntfs_group

        ntfs = QGroupBox("Швидкий індекс NTFS (MFT / USN)")
        ntfs_layout = QVBoxLayout(ntfs)
        self.chk_ntfs_fast = QCheckBox(
            "Швидкий індекс NTFS (потрібні права адміністратора)"
        )
        self.chk_ntfs_fast.setChecked(bool(getattr(self.config, "ntfs_fast_index", False)))
        ntfs_layout.addWidget(self.chk_ntfs_fast)
        self.chk_ntfs_usn = QCheckBox(
            "Живі оновлення через USN journal (elevated helper)"
        )
        self.chk_ntfs_usn.setChecked(bool(getattr(self.config, "ntfs_usn_live", False)))
        ntfs_layout.addWidget(self.chk_ntfs_usn)
        ntfs_hint = QLabel(
            "Elevated-процес читає лише імена/метадані з NTFS (не вміст файлів). "
            "Без адміна індексатор лишається на scandir + watchdog. "
            "Встановлення створює задачу Планувальника «LocalSearchMftHelper» з /RL HIGHEST."
        )
        ntfs_hint.setObjectName("hintLabel")
        ntfs_hint.setWordWrap(True)
        ntfs_layout.addWidget(ntfs_hint)
        try:
            from app.indexer.mft_service import is_helper_installed, is_helper_running

            status_txt = (
                f"Helper: "
                f"{'встановлено' if is_helper_installed() else 'не встановлено'}"
                f" · {'працює' if is_helper_running() else 'не запущений'}"
            )
        except Exception:
            status_txt = "Helper: статус невідомий"
        self.lbl_mft_helper = QLabel(status_txt)
        ntfs_layout.addWidget(self.lbl_mft_helper)
        ntfs_btns = QHBoxLayout()
        btn_inst = QPushButton("Встановити helper…")
        btn_inst.clicked.connect(self._install_mft_helper)
        btn_un = QPushButton("Видалити helper…")
        btn_un.clicked.connect(self._uninstall_mft_helper)
        ntfs_btns.addWidget(btn_inst)
        ntfs_btns.addWidget(btn_un)
        ntfs_btns.addStretch(1)
        ntfs_layout.addLayout(ntfs_btns)
        self._ntfs_group = ntfs
        return ntfs

    def _build_agent_tab(self) -> QWidget:
        from app.agent.autostart import is_autostart_enabled
        from app.utils.windows_search import get_wsearch_status

        w = QWidget()
        layout = QVBoxLayout(w)

        form = QFormLayout()
        self.chk_agent_autostart = QCheckBox("Запускати агент разом із Windows")
        self.chk_agent_autostart.setChecked(self.config.agent_autostart)
        form.addRow(self.chk_agent_autostart)

        self.chk_hide_close = QCheckBox("При закритті ховати вікно (агент лишається)")
        self.chk_hide_close.setChecked(self.config.hide_to_tray_on_close)
        form.addRow(self.chk_hide_close)

        self.edit_hotkey = QLineEdit(self.config.agent_hotkey)
        self.edit_hotkey.setPlaceholderText("Ctrl+Shift+Space")
        form.addRow("Глобальна клавіша:", self.edit_hotkey)

        self.spin_scan_interval = QSpinBox()
        self.spin_scan_interval.setRange(5, 1440)
        self.spin_scan_interval.setValue(self.config.agent_scan_interval_minutes)
        self.spin_scan_interval.setSuffix(" хв")
        form.addRow("Інтервал фонового scan:", self.spin_scan_interval)

        self.chk_watcher = QCheckBox("Слідкувати за змінами файлів (watchdog)")
        self.chk_watcher.setChecked(self.config.agent_watcher_enabled)
        form.addRow(self.chk_watcher)

        self.spin_debounce_watch = QSpinBox()
        self.spin_debounce_watch.setRange(10, 600)
        self.spin_debounce_watch.setValue(self.config.agent_watcher_debounce_seconds)
        self.spin_debounce_watch.setSuffix(" с")
        form.addRow("Debounce watcher:", self.spin_debounce_watch)

        self.spin_cooldown = QSpinBox()
        self.spin_cooldown.setRange(30, 3600)
        self.spin_cooldown.setValue(self.config.agent_scan_cooldown_seconds)
        self.spin_cooldown.setSuffix(" с")
        form.addRow("Мін. пауза між scan:", self.spin_cooldown)

        layout.addLayout(form)

        ntfs_hint = QLabel(
            "Швидкий індекс NTFS (MFT/USN): окрема вкладка «NTFS» у Налаштуваннях."
        )
        ntfs_hint.setObjectName("hintLabel")
        ntfs_hint.setWordWrap(True)
        layout.addWidget(ntfs_hint)

        btn_row = QHBoxLayout()
        btn_start_agent = QPushButton("Запустити агент зараз")
        btn_start_agent.clicked.connect(self._start_agent_now)
        btn_row.addWidget(btn_start_agent)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        auto_hint = QLabel(
            f"Автозапуск у реєстрі зараз: "
            f"{'увімкнено' if is_autostart_enabled() else 'вимкнено'}."
        )
        auto_hint.setObjectName("hintLabel")
        auto_hint.setWordWrap(True)
        layout.addWidget(auto_hint)

        # Windows Search
        ws = QGroupBox("Windows Search (щоб не дублювати індексацію)")
        ws_layout = QVBoxLayout(ws)
        status = get_wsearch_status()
        self.lbl_wsearch = QLabel(
            f"Служба WSearch: {status.state} · старт: {status.start_type}"
        )
        ws_layout.addWidget(self.lbl_wsearch)
        hint = QLabel(
            "Рекомендовано виключити папки LocalSearch з індексу Windows. "
            "Повне вимкнення служби погіршить пошук у Провіднику/Пуск."
        )
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        ws_layout.addWidget(hint)
        ws_btns = QHBoxLayout()
        btn_excl = QPushButton("Виключити папки LocalSearch…")
        btn_excl.clicked.connect(self._exclude_windows_search)
        btn_dis = QPushButton("Вимкнути Windows Search…")
        btn_dis.clicked.connect(self._disable_windows_search)
        btn_en = QPushButton("Увімкнути Windows Search…")
        btn_en.clicked.connect(self._enable_windows_search)
        ws_btns.addWidget(btn_excl)
        ws_btns.addWidget(btn_dis)
        ws_btns.addWidget(btn_en)
        ws_layout.addLayout(ws_btns)
        layout.addWidget(ws)
        layout.addStretch(1)
        return w

    def _start_agent_now(self) -> None:
        import subprocess
        import sys
        from app.core.config import get_project_root

        py = sys.executable
        if py.lower().endswith("python.exe"):
            from pathlib import Path

            pyw = Path(py).with_name("pythonw.exe")
            if pyw.exists():
                py = str(pyw)
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
        subprocess.Popen(
            [py, "-m", "app.agent"],
            cwd=str(get_project_root()),
            creationflags=flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        QMessageBox.information(
            self,
            "Агент",
            "Агент запущено у фоні (іконка в треї).",
        )

    def _install_mft_helper(self) -> None:
        reply = QMessageBox.question(
            self,
            "NTFS helper",
            "Встановити elevated задачу LocalSearchMftHelper?\n\n"
            "Потрібен UAC. Helper читає лише метадані NTFS (імена, зміни),\n"
            "не вміст файлів. Увімкне швидкий індекс і USN live updates.",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            from app.indexer.mft_service import (
                install_helper,
                is_helper_installed,
                is_helper_running,
            )

            result = install_helper()
            if result.get("indexing") != "mft":
                self.chk_ntfs_fast.setChecked(False)
                self.chk_ntfs_usn.setChecked(False)
                self.lbl_mft_helper.setText(
                    "Helper: звичайна індексація · " + str(result.get("message") or "")
                )
                QMessageBox.warning(
                    self,
                    "NTFS helper",
                    str(result.get("message") or "Залишено звичайну індексацію."),
                )
                return
            self.chk_ntfs_fast.setChecked(True)
            self.chk_ntfs_usn.setChecked(True)
            installed = is_helper_installed()
            running = is_helper_running()
            self.lbl_mft_helper.setText(
                "Helper: "
                f"{'встановлено' if installed else 'не встановлено'}"
                f" · {'працює' if running else 'не запущений'}"
            )
            if installed:
                QMessageBox.information(
                    self,
                    "NTFS helper",
                    "Задачу LocalSearchMftHelper створено.\n"
                    + (
                        "Helper запущено."
                        if running
                        else "Якщо ще не працює — перезайдіть у Windows або натисніть «Встановити» знову."
                    ),
                )
            else:
                QMessageBox.warning(
                    self,
                    "NTFS helper",
                    "UAC пройшов, але задачу не знайдено. Спробуйте ще раз від імені адміністратора.",
                )
        except PermissionError:
            QMessageBox.warning(
                self,
                "NTFS helper",
                "UAC скасовано — задачу не створено.\n"
                "Натисніть «Встановити helper…» ще раз і підтвердіть запит Windows.",
            )
            self.lbl_mft_helper.setText("Helper: не встановлено · UAC скасовано")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "NTFS helper", f"Помилка: {exc}")
            self.lbl_mft_helper.setText(f"Helper: помилка ({exc})")

    def _uninstall_mft_helper(self) -> None:
        reply = QMessageBox.question(
            self,
            "NTFS helper",
            "Видалити задачу LocalSearchMftHelper і вимкнути USN live?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            from app.indexer.mft_service import uninstall_helper

            uninstall_helper()
            self.chk_ntfs_usn.setChecked(False)
            self.lbl_mft_helper.setText("Helper: не встановлено")
            QMessageBox.information(self, "NTFS helper", "Helper видалено.")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "NTFS helper", f"Помилка: {exc}")

    def _exclude_windows_search(self) -> None:
        reply = QMessageBox.question(
            self,
            "Windows Search",
            "Виключити всі папки LocalSearch з індексу Windows Search?\n"
            "Потрібне підтвердження UAC.",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        from app.utils.windows_search import run_exclude_script_elevated

        with db.db_connection(self.db_path) as conn:
            roots = [r.path for r in db.list_scan_roots(conn)]
        if not roots:
            QMessageBox.information(self, "Windows Search", "Немає папок для виключення.")
            return
        run_exclude_script_elevated(roots)
        QMessageBox.information(
            self,
            "Windows Search",
            "Запит на виключення надіслано (підтвердіть UAC, якщо з’явиться).",
        )

    def _disable_windows_search(self) -> None:
        reply = QMessageBox.warning(
            self,
            "Вимкнути Windows Search",
            "Це зупинить службу WSearch на всьому ПК.\n"
            "Пошук у Провіднику/меню Пуск може погіршитися.\n\nПродовжити?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        from app.utils.windows_search import disable_windows_search_service, get_wsearch_status

        disable_windows_search_service()
        st = get_wsearch_status()
        self.lbl_wsearch.setText(f"Служба WSearch: {st.state} · старт: {st.start_type}")

    def _enable_windows_search(self) -> None:
        from app.utils.windows_search import enable_windows_search_service, get_wsearch_status

        enable_windows_search_service()
        st = get_wsearch_status()
        self.lbl_wsearch.setText(f"Служба WSearch: {st.state} · старт: {st.start_type}")

    def _build_database_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        box = QGroupBox("Інформація")
        form = QFormLayout(box)
        self.lbl_db_path = QLabel(str(self.db_path))
        self.lbl_db_path.setWordWrap(True)
        self.lbl_db_media = QLabel("—")
        self.lbl_db_size = QLabel("—")
        self.lbl_file_count = QLabel("—")
        self.lbl_content_count = QLabel("—")
        self.lbl_last_scan = QLabel("—")
        form.addRow("Шлях до БД:", self.lbl_db_path)
        form.addRow("Тип диска:", self.lbl_db_media)
        form.addRow("Розмір БД:", self.lbl_db_size)
        form.addRow("Файлів у індексі:", self.lbl_file_count)
        form.addRow("З проіндексованим вмістом:", self.lbl_content_count)
        form.addRow("Останнє успішне сканування:", self.lbl_last_scan)
        layout.addWidget(box)

        loc = QGroupBox("Розташування індексу")
        loc_layout = QVBoxLayout(loc)
        hint = QLabel(
            "Краще тримати базу на HDD — менше знос SSD. "
            "Логи лишаються в AppData."
        )
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        loc_layout.addWidget(hint)
        self.lbl_hdd_hint = QLabel("")
        self.lbl_hdd_hint.setObjectName("hintLabel")
        self.lbl_hdd_hint.setWordWrap(True)
        loc_layout.addWidget(self.lbl_hdd_hint)
        row = QHBoxLayout()
        btn_choose = QPushButton("Обрати папку…")
        btn_choose.clicked.connect(self._choose_db_folder)
        btn_suggest = QPushButton("На рекомендований HDD…")
        btn_suggest.clicked.connect(self._move_db_to_suggested_hdd)
        row.addWidget(btn_choose)
        row.addWidget(btn_suggest)
        row.addStretch(1)
        loc_layout.addLayout(row)
        layout.addWidget(loc)
        self._refresh_db_location_hints()

        maint = QGroupBox("Обслуговування")
        m_layout = QVBoxLayout(maint)
        btn_rebuild = QPushButton("Перебудувати індекс…")
        btn_rebuild.clicked.connect(self._confirm_rebuild)
        btn_fts = QPushButton("Перебудувати FTS")
        btn_fts.clicked.connect(self._rebuild_fts)
        btn_vacuum = QPushButton("VACUUM")
        btn_vacuum.clicked.connect(self._vacuum)
        btn_integrity = QPushButton("Перевірка цілісності")
        btn_integrity.clicked.connect(self._integrity)
        m_layout.addWidget(btn_rebuild)
        m_layout.addWidget(btn_fts)
        m_layout.addWidget(btn_vacuum)
        m_layout.addWidget(btn_integrity)
        layout.addWidget(maint)
        layout.addStretch(1)
        return w

    def _refresh_db_location_hints(self) -> None:
        try:
            from app.utils.drive_media import list_fixed_drives, media_label_for_path

            self.lbl_db_media.setText(media_label_for_path(self.db_path))
            parts = []
            for d in list_fixed_drives()[:6]:
                free_gb = d.free_bytes / (1024**3)
                parts.append(f"{d.letter}: {d.media_label}, вільно {free_gb:.0f} ГБ")
            self.lbl_hdd_hint.setText(
                "Диски: " + " · ".join(parts) if parts else "Немає даних про диски."
            )
        except Exception:
            self.lbl_db_media.setText("—")
            self.lbl_hdd_hint.setText("")

    def _relocate_database(self, dest: Path) -> bool:
        from app.gui.db_migrate import run_database_relocate
        from app.indexer.indexer import is_indexer_running

        dest = Path(dest)
        if dest.resolve() == Path(self.db_path).resolve():
            return True
        if is_indexer_running():
            QMessageBox.warning(
                self,
                "База даних",
                "Індексатор працює. Зупиніть індексацію перед перенесенням бази.",
            )
            return False
        reply = QMessageBox.question(
            self,
            "База даних",
            f"Перенести індекс сюди?\n{dest}",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False

        def on_ok(new_path: Path) -> None:
            self.db_path = new_path
            self.config.database_path = str(new_path)
            self.config.hdd_index_offer_done = True
            save_config(self.config)
            self.lbl_db_path.setText(str(self.db_path))
            self._refresh_db_location_hints()
            self.config_changed.emit()
            QMessageBox.information(self, "База даних", f"Базу перенесено:\n{new_path}")
            # Heavy COUNT(*) after dialog — keeps OK responsive on large indexes
            from PySide6.QtCore import QTimer

            QTimer.singleShot(50, self._reload_db_info)

        def on_fail(msg: str) -> None:
            QMessageBox.warning(self, "База даних", f"Помилка: {msg}")

        run_database_relocate(
            self, self.db_path, dest, on_success=on_ok, on_failure=on_fail
        )
        return True

    def _choose_db_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Папка для індексної бази (file_cache.db)"
        )
        if not folder:
            return
        dest = Path(folder) / "file_cache.db"
        self._relocate_database(dest)

    def _move_db_to_suggested_hdd(self) -> None:
        from app.utils.drive_media import suggest_hdd_index_path

        suggested = suggest_hdd_index_path()
        if suggested is None:
            QMessageBox.information(
                self,
                "База даних",
                "Підхожого HDD з вільним місцем не знайдено "
                "(потрібен фіксований диск із seek penalty і ≥2 ГБ вільно).",
            )
            return
        self._relocate_database(suggested)

    def _on_status_tick(self) -> None:
        self._refresh_status_banner()
        # Keep DB stats fresh while indexing
        if self.status_banner.property("statusState") == "running":
            self._reload_db_info()
            self._reload_roots()

    def _refresh_status_banner(self) -> None:
        try:
            with db.db_connection(self.db_path, readonly=False) as conn:
                info = read_index_status(conn)
            self.status_banner.setText(format_status_line(info))
            state = {
                IndexState.RUNNING: "running",
                IndexState.READY: "ready",
                IndexState.NEEDS_SCAN: "warn",
                IndexState.NEEDS_FOLDERS: "warn",
                IndexState.ERROR: "error",
            }.get(info.state, "idle")
            self.status_banner.setProperty("statusState", state)
            self.status_banner.style().unpolish(self.status_banner)
            self.status_banner.style().polish(self.status_banner)
            if hasattr(self, "btn_scan"):
                self.btn_scan.setEnabled(info.state != IndexState.RUNNING)
                self.btn_scan.setText(
                    "Індексація…" if info.state == IndexState.RUNNING else "Оновити індекс"
                )
        except Exception:
            self.status_banner.setText("Не вдалося прочитати стан індексу")

    def _reload_roots(self) -> None:
        self.roots_list.clear()
        with db.db_connection(self.db_path) as conn:
            for root in db.list_scan_roots(conn):
                status = "✓" if root.enabled else "✗"
                text = f"{status}  {root.path}"
                if root.last_scan_completed:
                    text += f"  ·  {format_timestamp(root.last_scan_completed)}  ·  {root.file_count} файлів"
                item = QListWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, root.id)
                self.roots_list.addItem(item)

    def _reload_db_info(self) -> None:
        try:
            size = self.db_path.stat().st_size if self.db_path.exists() else 0
            self.lbl_db_size.setText(format_size(size))
            with db.db_connection(self.db_path, readonly=True) as conn:
                stats = db.get_db_stats(conn)
            self.lbl_file_count.setText(str(stats["file_count"]))
            self.lbl_content_count.setText(str(stats["content_indexed_count"]))
            ts = stats.get("last_successful_scan")
            self.lbl_last_scan.setText(
                format_timestamp(int(ts)) if ts and str(ts).isdigit() else "—"
            )
        except Exception as exc:  # noqa: BLE001
            self.lbl_db_size.setText(f"помилка: {exc}")

    def _add_root(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Оберіть папку для індексації")
        if not path:
            return
        with db.db_connection(self.db_path) as conn:
            db.add_scan_root(conn, path)
        self._reload_roots()

    def _selected_root_id(self) -> int | None:
        item = self.roots_list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _remove_root(self) -> None:
        root_id = self._selected_root_id()
        if root_id is None:
            return
        reply = QMessageBox.question(
            self,
            "Видалити папку",
            "Видалити папку зі списку індексації та очистити її записи з індексу?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        with db.db_connection(self.db_path) as conn:
            db.delete_scan_root(conn, root_id, delete_files=True)
        self._reload_roots()
        self._reload_db_info()

    def _toggle_root(self) -> None:
        root_id = self._selected_root_id()
        if root_id is None:
            return
        with db.db_connection(self.db_path) as conn:
            root = db.get_scan_root(conn, root_id)
            if root:
                db.update_scan_root_enabled(conn, root_id, not root.enabled)
        self._reload_roots()

    def _confirm_rebuild(self) -> None:
        reply = QMessageBox.warning(
            self,
            "Перебудувати індекс",
            "Це очистить кеш індексу і виконає повне повторне сканування.\n"
            "Файли користувача НЕ будуть видалені.\n\nПродовжити?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.rebuild_requested.emit()

    def _rebuild_fts(self) -> None:
        with db.db_connection(self.db_path) as conn:
            db.rebuild_fts(conn)
        QMessageBox.information(self, "FTS", "FTS-індекс перебудовано.")

    def _vacuum(self) -> None:
        path = self.db_path
        conn = db.connect(path)
        try:
            conn.isolation_level = None
            conn.execute("VACUUM")
        finally:
            conn.close()
        self._reload_db_info()
        QMessageBox.information(self, "VACUUM", "Оптимізацію завершено.")

    def _integrity(self) -> None:
        with db.db_connection(self.db_path, readonly=True) as conn:
            result = db.integrity_check(conn)
        QMessageBox.information(self, "Цілісність", f"Результат: {result}")

    def _parse_csv_list(self, text: str) -> list[str]:
        return [p.strip() for p in text.replace(";", ",").split(",") if p.strip()]

    def _save(self) -> None:
        self.config.excluded_directories = self._parse_csv_list(self.excl_dirs.text())
        self.config.excluded_extensions = self._parse_csv_list(self.excl_ext.text())
        self.config.excluded_patterns = self._parse_csv_list(self.excl_pat.text())
        self.config.max_content_file_size_mb = self.spin_max_mb.value()
        self.config.batch_size = self.spin_batch.value()
        self.config.worker_threads = self.spin_workers.value()
        self.config.search_limit = self.spin_limit.value()
        self.config.search_debounce_ms = self.spin_debounce.value()
        self.config.search_min_chars = self.spin_min_chars.value()
        self.config.auto_index_on_start = self.chk_auto.isChecked()
        self.config.theme = self._theme_value
        self.config.accent_color = self._accent_value
        self.config.ui_font_scale = self._scale_value
        self.config.update_source = "github"
        if hasattr(self, "edit_github_repo"):
            self.config.github_repo = self.edit_github_repo.text().strip().strip("/")
        if hasattr(self, "combo_reveal"):
            self.config.reveal_with = str(self.combo_reveal.currentData() or "windows")
            self.config.arke_exe = self.edit_arke.text().strip()
            self.config.arke_new_tab = self.chk_arke_tab.isChecked()
            self.config.arke_folder_search = self.chk_arke_folder.isChecked()
        # Agent
        self.config.agent_autostart = self.chk_agent_autostart.isChecked()
        self.config.hide_to_tray_on_close = self.chk_hide_close.isChecked()
        self.config.agent_hotkey = self.edit_hotkey.text().strip() or "Ctrl+Shift+Space"
        self.config.agent_scan_interval_minutes = self.spin_scan_interval.value()
        self.config.agent_watcher_enabled = self.chk_watcher.isChecked()
        self.config.agent_watcher_debounce_seconds = self.spin_debounce_watch.value()
        self.config.agent_scan_cooldown_seconds = self.spin_cooldown.value()
        self.config.ntfs_fast_index = self.chk_ntfs_fast.isChecked()
        self.config.ntfs_usn_live = self.chk_ntfs_usn.isChecked()
        if self.config.ntfs_fast_index:
            self.config.metadata_backend = "mft"
        else:
            self.config.metadata_backend = "scandir"
        save_config(self.config)
        try:
            from app.agent.autostart import disable_autostart, enable_autostart

            if self.config.agent_autostart:
                enable_autostart()
            else:
                disable_autostart()
        except Exception:
            pass
        self.config_changed.emit()
        self.accept()

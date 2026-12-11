"""Qt Widgets application for the GS1 DataMatrix workspace."""
import json
from dataclasses import replace
import os
from pathlib import Path
import platform

from PySide6.QtCore import QObject, QRunnable, QSettings, QSize, Qt, QThreadPool, QTimer, Signal, qVersion
from PySide6.QtGui import QAction, QFont, QFontDatabase, QGuiApplication, QImage, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSplitter,
    QStackedWidget, QTabWidget, QTableView, QTextBrowser, QToolButton, QVBoxLayout, QWidget,
)

import desktop_backend as backend
import gs1_core as gs1
from label_export import LabelOptions, import_codes
from qt_export import ExportDialog, choice, millimeters
from qt_models import CodeFilter, CodeModel
from qt_style import apply_style, svg_icon


THEMES = {"system": "Системная", "light": "Светлая", "dark": "Тёмная"}
IMPORT_SUFFIXES = {".txt", ".csv", ".tsv"}


def user_settings():
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    return QSettings(str(root / "PROJECTZ GS1 DataMatrix" / "qt-settings.ini"), QSettings.Format.IniFormat)


def widget_layout(widget, direction=QVBoxLayout, margins=(0, 0, 0, 0), gap=8):
    layout = direction(widget)
    layout.setContentsMargins(*margins)
    layout.setSpacing(gap)
    return layout


def text_label(text, style=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    if style:
        label.setObjectName(style)
    return label


class PreviewSignals(QObject):
    finished = Signal(int, object, object, str, str)


class PreviewTask(QRunnable):
    def __init__(self, revision, item, options):
        super().__init__()
        self.revision = revision
        self.item = item
        self.options = options
        self.signals = PreviewSignals()

    def run(self):
        try:
            image, payload, aim = backend.preview(self.item, self.options)
            detail = (f"Формат: DataMatrix\nAIM: {aim}\n"
                      f"Тип: GS1\nFNC1 в начале · Два ASCII GS (29)\n"
                      f"Считанные данные совпадают с исходными.\n\n{gs1.visible_payload(payload)}")
        except Exception as error:
            self.signals.finished.emit(self.revision, None, None, "", str(error))
        else:
            self.signals.finished.emit(self.revision, image, payload, detail, "")


class BatchSignals(QObject):
    finished = Signal(object, str)


class BatchTask(QRunnable):
    def __init__(self, items, load, select):
        super().__init__()
        self.items = items
        self.load = load
        self.select = select
        self.signals = BatchSignals()

    def run(self):
        try:
            items = [replace(item) for item in self.items]
            added, note, errors = self.load()
            items.extend(added)
            for row, item in enumerate(items, 1):
                item.row_no = row
            reports, duplicates = backend.verify_items(items)
            result = items, reports, duplicates, self.select, note, errors
        except Exception as error:
            self.signals.finished.emit(None, str(error))
        else:
            self.signals.finished.emit(result, "")


class LabelCanvas(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setObjectName("Canvas")
        self.setWidgetResizable(False)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(145)
        self.label = text_label("Выберите корректный код", "CanvasImage")
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setMargin(8)
        self.setWidget(self.label)
        self.image = None
        self.zoom = 0
        self.dimensions = None

    def set_image(self, image, label_options=None, message="Выберите корректный код"):
        self.image = None
        if image is not None:
            rgb = image.convert("RGB")
            data = rgb.tobytes()
            pixels = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
            self.image = QPixmap.fromImage(pixels.copy())
        self.dimensions = label_options
        if self.image is None:
            self.label.setPixmap(QPixmap())
            self.label.setText(message)
            self.label.adjustSize()
        else:
            self.refresh()

    def refresh(self):
        if self.image is None:
            return
        if not self.zoom:
            size = self.viewport().size() - QSize(24, 24)
        else:
            scale = (96 / self.dimensions.dpi) * self.zoom / 100
            size = QSize(round(self.image.width() * scale), round(self.image.height() * scale))
        if size.width() < 1 or size.height() < 1:
            return
        self.label.setPixmap(self.image.scaled(size, Qt.AspectRatioMode.KeepAspectRatio,
                                              Qt.TransformationMode.FastTransformation))
        self.label.adjustSize()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = user_settings()
        self.old_options = self._read_old_options()
        self.setWindowTitle(f"PROJECTZ GS1 DataMatrix {gs1.APP_VERSION}")
        self.setMinimumSize(820, 590)
        self.resize(1140, 750)
        self.setAcceptDrops(True)
        self.theme = self.settings.value("appearance/theme", "system")
        if self.theme not in THEMES:
            self.theme = "system"
        self.compact = self.settings.value("appearance/compact", False, bool)
        self.icons = []
        self.items_model = CodeModel(self)
        self.filter_model = CodeFilter(self)
        self.filter_model.setSourceModel(self.items_model)
        self.preview_pool = QThreadPool(self)
        self.preview_pool.setMaxThreadCount(1)
        self.preview_revision = 0
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.setInterval(175)
        self.preview_timer.timeout.connect(self.queue_preview)
        self.preview_payload = None
        self.export_dialog = None
        self.batch_task = None
        self.build_ui()
        self.apply_theme()
        self.restore_ui()
        self.refresh_stats()
        QApplication.instance().styleHints().colorSchemeChanged.connect(self.system_theme_changed)

    def _read_old_options(self):
        path = Path(self.settings.fileName()).with_name("settings.json")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                options = data.get("options")
                if isinstance(options, dict):
                    return options
        except (OSError, ValueError):
            pass
        return {}

    def option(self, key):
        default = gs1.SETTINGS_DEFAULTS[key]
        previous = self.old_options.get(key, default)
        if type(default) is float and type(previous) is int:
            previous = float(previous)
        if type(previous) is not type(default):
            previous = default
        return self.settings.value(f"options/{key}", previous, type=type(default))

    def button(self, label, icon, callback, *, primary=False, quiet=False):
        button = QPushButton(label)
        button.clicked.connect(callback)
        if primary:
            button.setObjectName("Primary")
        if quiet:
            button.setProperty("quiet", True)
        self.icons.append((button, icon, primary))
        return button

    def build_ui(self):
        workspace = QWidget()
        workspace.setObjectName("Workspace")
        layout = widget_layout(workspace, gap=0)
        self.setCentralWidget(workspace)

        top = QWidget()
        top.setObjectName("Top")
        topbar = widget_layout(top, QHBoxLayout, (16, 8, 16, 8), 8)
        topbar.addWidget(text_label("PROJECTZ GS1 DataMatrix", "Title"))
        topbar.addWidget(text_label(gs1.APP_VERSION, "Muted"))
        topbar.addStretch()
        self.theme_button = self.button("Тема", "theme", lambda: None)
        self.theme_menu = QMenu(self.theme_button)
        self.theme_actions = {}
        for value, title in THEMES.items():
            action = self.theme_menu.addAction(title)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, mode=value: self.set_theme(mode))
            self.theme_actions[value] = action
        self.theme_button.setMenu(self.theme_menu)
        topbar.addWidget(self.button("Настройки", "settings", self.show_settings))
        topbar.addWidget(self.theme_button)
        topbar.addWidget(self.button("Справка", "help", self.show_help))
        layout.addWidget(top)

        toolbar = QWidget()
        toolbar.setObjectName("Toolbar")
        bar = widget_layout(toolbar, QHBoxLayout, (16, 8, 16, 8), 8)
        self.paste_button = self.button("Вставить", "paste", self.paste)
        self.import_button = self.button("Импорт", "import", self.choose_import)
        bar.addWidget(self.paste_button)
        bar.addWidget(self.import_button)
        self.check_button = self.button("Проверить", "check", self.verify)
        self.clear_button = self.button("Очистить", "clear", self.clear)
        bar.addWidget(self.check_button)
        bar.addWidget(self.clear_button)
        bar.addStretch()
        self.export_button = self.button("Экспорт", "export", self.open_export, primary=True)
        bar.addWidget(self.export_button)
        layout.addWidget(toolbar)

        content = QWidget()
        content_area = widget_layout(content, margins=(16, 8, 16, 12), gap=8)
        stats = QHBoxLayout()
        stats.setSpacing(16)
        self.stat_values = []
        for title, color in (("Всего", "StatValue"), ("Корректные", "Success"),
                             ("Ошибки", "Error"), ("Дубликаты", "Warning")):
            block = QWidget()
            block_layout = widget_layout(block, QHBoxLayout, gap=6)
            block_layout.addWidget(text_label(title, "StatLabel"))
            value = text_label("0", color)
            value.setMinimumWidth(18)
            block_layout.addWidget(value)
            self.stat_values.append(value)
            stats.addWidget(block)
        self.stat_values[-1].setToolTip("Повторные корректные коды входят в общий список и экспорт.")
        stats.addStretch()
        content_area.addLayout(stats)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(9)
        self.splitter.addWidget(self.build_table())
        self.splitter.addWidget(self.build_sidebar())
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([675, 410])
        content_area.addWidget(self.splitter, 1)
        layout.addWidget(content, 1)

        footer = QWidget()
        footer.setObjectName("Bottom")
        footer_area = widget_layout(footer, QHBoxLayout, (16, 6, 16, 6))
        self.status = text_label("Готово к работе", "Muted")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedWidth(140)
        self.progress.hide()
        footer_area.addWidget(self.status, 1)
        footer_area.addWidget(self.progress)
        layout.addWidget(footer)
        self.paste_shortcut = QAction(self)
        self.paste_shortcut.setShortcut(QKeySequence("Ctrl+Shift+V"))
        self.paste_shortcut.triggered.connect(self.paste)
        self.addAction(self.paste_shortcut)

    def build_table(self):
        panel = QWidget()
        panel.setMinimumWidth(455)
        area = widget_layout(panel, gap=8)
        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setAcceptDrops(False)
        self.search.setPlaceholderText("Поиск по кодам и подписям")
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(160)
        self.search_timer.timeout.connect(lambda: self.filter_model.set_query(self.search.text()))
        self.search.textChanged.connect(lambda _: self.search_timer.start())
        self.status_filter = choice(("Все статусы", "Готов", "Ошибка", "Дубликат"), "Все статусы")
        self.status_filter.currentIndexChanged.connect(
            lambda index: self.filter_model.set_status(self.status_filter.currentText() if index else "")
        )
        self.manual_button = self.button("Ручной ввод", "edit", self.toggle_manual)
        self.manual_button.setCheckable(True)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.status_filter)
        filters.addWidget(self.manual_button)
        area.addLayout(filters)
        self.manual = QWidget()
        manual_area = widget_layout(self.manual)
        self.editor = QPlainTextEdit()
        self.editor.setAcceptDrops(False)
        self.editor.setPlaceholderText("Один код на строку. Код и подпись можно разделить табуляцией.")
        self.editor.setFixedHeight(88)
        manual_area.addWidget(self.editor)
        self.add_manual_button = self.button("Добавить в список", "check", self.add_manual)
        manual_area.addWidget(self.add_manual_button, alignment=Qt.AlignmentFlag.AlignRight)
        self.manual.hide()
        area.addWidget(self.manual)

        self.table_stack = QStackedWidget()
        self.table = QTableView()
        self.table.setModel(self.filter_model)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setMinimumSectionSize(35)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.row_menu)
        self.table.selectionModel().currentRowChanged.connect(self.select_row)
        self.items_model.dataChanged.connect(
            lambda first, last, roles: self.update_thumbnail()
            if first.column() == 3 and first.row() <= self.source_index().row() <= last.row() else None
        )
        self.filter_model.rowsInserted.connect(self.update_empty)
        self.filter_model.rowsRemoved.connect(self.update_empty)
        self.table_stack.addWidget(self.table)
        empty = QWidget()
        empty.setObjectName("Sidebar")
        empty_area = widget_layout(empty, margins=(16, 16, 16, 16))
        empty_area.addStretch()
        self.empty_text = text_label("", "Muted")
        self.empty_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_text.setWordWrap(True)
        empty_area.addWidget(self.empty_text)
        empty_area.addStretch()
        self.table_stack.addWidget(empty)
        area.addWidget(self.table_stack, 1)
        return panel

    def build_sidebar(self):
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setMinimumWidth(320)
        box = widget_layout(sidebar, margins=(12, 12, 12, 12), gap=8)
        header = QHBoxLayout()
        header.addWidget(text_label("Предпросмотр", "Heading"), 1)
        self.zoom = choice(("По размеру окна", "50%", "100%", "150%", "200%"), "По размеру окна")
        self.zoom.currentIndexChanged.connect(self.change_zoom)
        header.addWidget(self.zoom)
        box.addLayout(header)
        self.canvas = LabelCanvas()
        box.addWidget(self.canvas, 1)
        self.size_summary = text_label("", "Muted")
        box.addWidget(self.size_summary)
        self.check_summary = text_label("Выберите строку для проверки изображения", "Muted")
        self.check_summary.setWordWrap(True)
        box.addWidget(self.check_summary)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        controls = QWidget()
        controls.setObjectName("Sidebar")
        lower = widget_layout(controls)
        lower.addWidget(text_label("Параметры этикетки", "Heading"))
        form = QFormLayout()
        form.setVerticalSpacing(6)
        self.preset = choice(tuple(gs1.LABEL_PRESETS), self.option("preset"))
        self.width = millimeters(self.option("width"), 10000)
        self.height = millimeters(self.option("height"), 10000)
        for dimension in (self.width, self.height):
            dimension.setMinimum(0.01)
            dimension.setMinimumWidth(81)
            dimension.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.dpi = choice(tuple(map(str, gs1.LABEL_DPI)), str(self.option("dpi")))
        self.show_caption = QCheckBox("Печатать подпись")
        self.show_caption.setChecked(self.option("show_caption"))

        dims = QWidget()
        sizes = widget_layout(dims, QHBoxLayout, gap=6)
        self.width.setAccessibleName("Ширина")
        self.height.setAccessibleName("Высота")
        sizes.addWidget(self.width, 1)
        sizes.addWidget(text_label("×", "Muted"))
        sizes.addWidget(self.height, 1)
        form.addRow("Шаблон", self.preset)
        form.addRow("Размер", dims)
        printing = QWidget()
        printing_row = widget_layout(printing, QHBoxLayout, gap=8)
        printing_row.addWidget(self.dpi)
        printing_row.addWidget(self.show_caption, 1)
        form.addRow("DPI", printing)
        lower.addLayout(form)
        self.preset.currentTextChanged.connect(self.set_preset)
        self.width.valueChanged.connect(self.update_thumbnail)
        self.height.valueChanged.connect(self.update_thumbnail)
        self.dpi.currentTextChanged.connect(self.update_thumbnail)
        self.show_caption.toggled.connect(self.update_thumbnail)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.copy_code_button = self.button("Код", "copy", self.copy_code)
        self.copy_code_button.setToolTip("Копировать фактический код с двумя ASCII GS")
        self.copy_structure_button = self.button("Структура", "copy", self.copy_structure)
        self.copy_structure_button.setToolTip("Копировать человекочитаемую структуру")
        self.details_button = self.button("Проверка", "chevron", self.toggle_details)
        self.details_button.setCheckable(True)
        self.details_button.setToolTip("Показать подробности проверки")
        actions.addWidget(self.copy_code_button)
        actions.addWidget(self.copy_structure_button)
        actions.addWidget(self.details_button)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAcceptDrops(False)
        self.details.setFixedHeight(106)
        self.details.hide()
        lower.addWidget(self.details)
        scroll.setWidget(controls)
        height = max(142, controls.sizeHint().height() + 4)
        scroll.setFixedHeight(height)
        self.details_button.toggled.connect(
            lambda expanded: self.resize_details_area(scroll, height, expanded)
        )
        box.addWidget(scroll)
        box.addLayout(actions)
        self.set_copy_enabled(False)
        self.update_thumbnail()
        return sidebar

    def set_preset(self, name):
        value = gs1.LABEL_PRESETS.get(name)
        if value:
            self.width.setValue(value[0])
            self.height.setValue(value[1])

    def label_options(self):
        return LabelOptions(self.width.value(), self.height.value(), int(self.dpi.currentText()),
                            self.show_caption.isChecked())

    def change_zoom(self, index):
        self.canvas.zoom = (0, 50, 100, 150, 200)[index]
        self.canvas.refresh()

    def toggle_manual(self, expanded):
        self.manual.setVisible(expanded)
        if expanded:
            self.editor.setFocus()

    def paste(self):
        if self.batch_task is not None:
            return
        text = QApplication.clipboard().text()
        if text:
            self.queue_text(text)
        else:
            self.status.setText("В буфере обмена нет текста.")

    def add_manual(self):
        if self.batch_task is None and self.queue_text(self.editor.toPlainText()):
            self.editor.clear()

    def queue_text(self, text):
        if not text.strip():
            self.status.setText("Список для добавления пуст.")
            return False

        def load():
            items = backend.read_code_list(text)
            return items, f"Добавлено строк: {len(items)}", []

        self.start_batch(load, len(self.items_model.items), "Проверка кодов…")
        return True

    def choose_import(self):
        names, _ = QFileDialog.getOpenFileNames(
            self, "Импорт кодов", str(gs1.default_export_directory()), "Файлы кодов (*.txt *.csv *.tsv)"
        )
        if names:
            self.import_paths([Path(name) for name in names])

    def import_paths(self, paths):
        if self.batch_task is not None:
            return

        def load():
            items, errors = [], []
            for path in paths:
                try:
                    items.extend(import_codes(path, backend.read_code_list, normalize=lambda value: value))
                except (OSError, UnicodeError, ValueError) as error:
                    errors.append(f"{path.name}: {error}")
            return items, f"Импортировано строк: {len(items)}", errors

        self.start_batch(load, len(self.items_model.items), "Чтение файлов и проверка кодов…")

    def accepted_paths(self, event):
        if self.batch_task is not None:
            return []
        return [Path(url.toLocalFile()) for url in event.mimeData().urls()
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMPORT_SUFFIXES]

    def dragEnterEvent(self, event):
        if self.accepted_paths(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = self.accepted_paths(event)
        if paths:
            self.import_paths(paths)
            event.acceptProposedAction()

    def clear(self):
        self.editor.clear()
        self.replace_items([], [], set())
        self.status.setText("Список очищен")

    def verify(self):
        source = self.source_index()
        row = source.row() if source.isValid() else 0
        self.start_batch(lambda: ([], "Проверка списка завершена", []), row, "Проверка списка…")

    def start_batch(self, load, select, note, items=None):
        if self.batch_task is not None:
            return
        if items is None:
            items = self.items_model.items
        self.batch_task = BatchTask(items, load, select)
        self.batch_task.signals.finished.connect(self.batch_finished)
        self.status.setText(note)
        self.progress.setRange(0, 0)
        self.progress.show()
        self.refresh_stats()
        QThreadPool.globalInstance().start(self.batch_task)

    def batch_finished(self, result, error):
        self.batch_task = None
        self.progress.hide()
        if error:
            self.refresh_stats()
            self.status.setText(error)
            return
        items, reports, duplicates, select, note, errors = result
        self.replace_items(items, reports, duplicates, select)
        self.status.setText(note)
        if errors:
            QMessageBox.warning(self, "Импорт", "\n".join(errors))

    def replace_items(self, items, reports, duplicates, select=0):
        self.items_model.replace(items, reports, duplicates)
        self.refresh_stats()
        if self.filter_model.rowCount():
            item = self.filter_model.mapFromSource(self.items_model.index(select, 0))
            self.table.setCurrentIndex(item if item.isValid() else self.filter_model.index(0, 0))
        else:
            self.select_row(self.table.currentIndex(), self.table.currentIndex())

    def refresh_stats(self):
        items = self.items_model.items
        correct = self.items_model.correct_count
        for label, value in zip(self.stat_values, (len(items), correct, len(items) - correct,
                                                  len(self.items_model.duplicates))):
            label.setText(str(value))
        ready = self.batch_task is None
        self.export_button.setEnabled(ready and bool(correct))
        self.check_button.setEnabled(ready and bool(items))
        self.clear_button.setEnabled(ready and bool(items))
        for button in (self.paste_button, self.import_button, self.add_manual_button):
            button.setEnabled(ready)
        trigger = QAbstractItemView.EditTrigger
        self.table.setEditTriggers(trigger.DoubleClicked | trigger.EditKeyPressed if ready else trigger.NoEditTriggers)
        self.update_empty()

    def update_empty(self, *_args):
        empty = self.filter_model.rowCount() == 0
        self.table_stack.setCurrentIndex(int(empty))
        self.empty_text.setText(
            "По заданным условиям ничего не найдено." if self.items_model.items else
            "Вставьте коды, откройте файл или перетащите сюда TXT, CSV или TSV."
        )

    def source_index(self):
        return self.filter_model.mapToSource(self.table.currentIndex())

    def selected_item(self):
        source = self.source_index()
        if source.isValid():
            return self.items_model.items[source.row()]
        return None

    def select_row(self, current, previous):
        self.preview_revision += 1
        self.preview_pool.clear()
        self.preview_timer.stop()
        self.preview_payload = None
        self.set_copy_enabled(False)
        source = self.filter_model.mapToSource(current)
        if not source.isValid():
            self.canvas.set_image(None)
            self.show_check("Выберите строку для проверки изображения", "", "Muted")
            return
        item = self.items_model.items[source.row()]
        report = "\n".join(self.items_model.messages[source.row()])
        if item.status != "Готов":
            self.canvas.set_image(None, message="Предпросмотр недоступен")
            self.show_check("Код не прошёл проверку", report, "Error")
            return
        self.canvas.set_image(None, message="Создание предпросмотра…")
        self.show_check("Проверка изображения…", report, "Muted")
        self.preview_timer.start()

    def queue_preview(self):
        item = self.selected_item()
        if item is None or item.status != "Готов":
            return
        options = self.label_options()
        try:
            gs1.label_pixel_size(options.width, options.height, options.dpi)
        except ValueError as error:
            self.canvas.set_image(None, message="Предпросмотр недоступен")
            self.show_check("Проверьте размеры этикетки", str(error), "Error")
            return
        dpi = max(1, min(options.dpi, int(1600 * 25.4 / max(options.width, options.height))))
        task = PreviewTask(self.preview_revision, replace(item), replace(options, dpi=dpi))
        task.signals.finished.connect(self.preview_finished)
        self.preview_pool.start(task)

    def preview_finished(self, revision, image, payload, detail, error):
        if revision != self.preview_revision:
            return
        if error:
            self.canvas.set_image(None, message="Предпросмотр недоступен")
            self.show_check("Ошибка проверки этикетки", error, "Error")
            return
        self.preview_payload = payload
        self.show_check("DataMatrix проверен", detail, "Success")
        self.set_copy_enabled(True)
        self.canvas.set_image(image, replace(self.label_options(), dpi=max(1, round(image.width * 25.4 / self.width.value()))))

    def show_check(self, summary, details, color):
        self.check_summary.setObjectName(color)
        self.check_summary.setText(summary)
        self.check_summary.style().unpolish(self.check_summary)
        self.check_summary.style().polish(self.check_summary)
        self.details.setPlainText(details)
        self.details_button.setEnabled(bool(details))

    def toggle_details(self, expanded):
        self.details.setVisible(expanded)

    def resize_details_area(self, scroll, height, expanded):
        scroll.setFixedHeight(height + 58 if expanded else height)
        if expanded:
            QTimer.singleShot(0, lambda: scroll.ensureWidgetVisible(self.details, 0, 0))

    def update_thumbnail(self, *_):
        options = self.label_options()
        self.size_summary.setText(f"{options.width:g} × {options.height:g} мм  ·  {options.dpi} DPI")
        self.preview_revision += 1
        self.preview_pool.clear()
        self.preview_timer.start()

    def set_copy_enabled(self, enabled):
        self.copy_code_button.setEnabled(enabled)
        self.copy_structure_button.setEnabled(enabled)

    def copy_code(self):
        if self.preview_payload:
            clipboard = QApplication.clipboard()
            clipboard.setText(self.preview_payload)
            if clipboard.text() == self.preview_payload and self.preview_payload.count(gs1.GS) == 2:
                self.status.setText("Код скопирован с двумя разделителями ASCII GS")
            else:
                self.status.setText("Не удалось подтвердить содержимое буфера обмена.")

    def copy_structure(self):
        if self.preview_payload:
            QApplication.clipboard().setText(gs1.visible_payload(self.preview_payload))
            self.status.setText("Структура кода скопирована")

    def row_menu(self, position):
        index = self.table.indexAt(position)
        if not index.isValid() or self.batch_task is not None:
            return
        self.table.setCurrentIndex(index)
        menu = QMenu(self)
        copy_code = menu.addAction("Копировать код", self.copy_code)
        structure = menu.addAction("Копировать структуру", self.copy_structure)
        copy_code.setEnabled(bool(self.preview_payload))
        structure.setEnabled(bool(self.preview_payload))
        caption = self.filter_model.index(index.row(), 3)
        menu.addAction("Изменить подпись", lambda: self.table.edit(caption))
        row = self.filter_model.mapToSource(index).row()
        menu.addAction("Удалить строку", lambda: self.remove_row(row))
        menu.exec(self.table.viewport().mapToGlobal(position))

    def remove_row(self, row):
        items = self.items_model.items.copy()
        del items[row]
        self.start_batch(lambda: ([], "Строка удалена", []),
                         max(0, min(row, len(items) - 1)), "Обновление списка…", items=items)

    def open_export(self):
        items = [item for item in self.items_model.items if item.status == "Готов"]
        if not items:
            return
        options = {key: self.option(key) for key in ("pdf_mode", "pdf_position", "pdf_margin", "pdf_gap")}
        options["format"] = self.settings.value("export/format", "PDF")
        options["directory"] = self.settings.value("export/directory", str(gs1.default_export_directory()))
        dialog = ExportDialog(items, self.label_options(), options, self.canvas.image, self)
        self.export_dialog = dialog
        dialog.exportProgress.connect(self.update_export_progress)
        dialog.exportFinished.connect(self.export_finished)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            result = dialog.result_options
            self.settings.setValue("export/format", result.format)
            directory = result.path.parent if result.format == "PDF" else result.path
            self.settings.setValue("export/directory", str(directory.absolute()))
        for key, control in (("pdf_mode", dialog.mode), ("pdf_position", dialog.position),
                             ("pdf_margin", dialog.margin), ("pdf_gap", dialog.gap)):
            value = control.currentText() if isinstance(control, QComboBox) else control.value()
            self.settings.setValue(f"options/{key}", value)
        self.progress.hide()
        self.export_dialog = None
        dialog.deleteLater()

    def update_export_progress(self, count, total):
        self.progress.setRange(0, total)
        self.progress.setValue(count)
        self.progress.show()
        self.status.setText(f"Экспорт: {count} из {total}")

    def export_finished(self, message):
        self.progress.hide()
        self.status.setText(message)

    def show_settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Настройки")
        area = widget_layout(dialog, margins=(16, 16, 16, 16), gap=12)
        form = QFormLayout()
        theme = choice(tuple(THEMES.values()), THEMES[self.theme])
        compact = QCheckBox("Компактные строки таблицы")
        compact.setChecked(self.compact)
        form.addRow("Цветовая тема", theme)
        form.addRow("Таблица", compact)
        area.addLayout(form)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.button(QDialogButtonBox.StandardButton.Ok).setText("Применить")
        actions.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        area.addWidget(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.set_theme(tuple(THEMES)[theme.currentIndex()])
            self.compact = compact.isChecked()
            self.set_row_height()

    def show_help(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Справка — PROJECTZ GS1 DataMatrix")
        dialog.resize(640, 480)
        layout = widget_layout(dialog, margins=(16, 16, 16, 16), gap=12)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        guide = QTextBrowser()
        guide.setHtml("""
            <p><b>Добавьте коды.</b> Вставьте их из буфера обмена или откройте файл TXT, CSV
            или TSV через «Импорт» либо перетащите его в окно. В TXT и TSV используйте один
            код на строку, отделяя подпись табуляцией. В CSV код находится в первой колонке,
            подпись — во второй.</p>
            <p><b>Проверьте коды.</b> При добавлении проверка запускается автоматически.
            Чтобы проверить список повторно, нажмите «Проверить». Программа локально
            считывает сгенерированный GS1 DataMatrix и сверяет данные. Ошибки и дубликаты
            отмечаются в таблице.</p>
            <p><b>Настройте этикетку.</b> Выберите размер и DPI, проверьте предпросмотр.
            Чтобы изменить подпись, дважды щёлкните по ней в таблице.</p>
            <p><b>Экспортируйте этикетки.</b> Нажмите «Экспорт» и выберите PNG, PDF или ZPL.
            В экспорт входят все корректные строки, включая дубликаты и строки,
            скрытые фильтром.</p>
        """)
        tabs.addTab(guide, "Как пользоваться")

        about = QTextBrowser()
        about.setOpenExternalLinks(True)
        about.setHtml(f"""
            <h3>PROJECTZ GS1 DataMatrix {gs1.APP_VERSION}</h3>
            <p><b>Разработчик</b> — deadanarchist1983<br>
            <b>Инструменты разработки</b> — OpenAI Codex и ChatGPT</p>
            <p><a href="https://github.com/deadanarchist1983/datamatrix">Репозиторий проекта</a></p>
            <h4>Компоненты сборки</h4>
            <ul>
              <li>Python {platform.python_version()} и PySide6 / Qt Widgets {qVersion()} — интерфейс.</li>
              <li>Rust — обработка GS1, компоновка этикеток и экспорт PNG, PDF и ZPL.</li>
              <li><a href="https://github.com/zint/zint">Zint</a> (BSD-3-Clause) — генерация GS1 DataMatrix.</li>
              <li>ZXing-C++ (Apache-2.0) — считывание DataMatrix и проверка данных.</li>
              <li>Liberation Sans — шрифт подписи на этикетке.</li>
              <li>PyInstaller 6.22.3 — упаковка Windows x64 в единый EXE.</li>
            </ul>
        """)
        tabs.addTab(about, "О программе")

        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        actions.button(QDialogButtonBox.StandardButton.Close).setText("Закрыть")
        actions.rejected.connect(dialog.reject)
        layout.addWidget(actions)
        dialog.exec()

    def set_theme(self, mode):
        self.theme = mode
        self.apply_theme()

    def apply_theme(self):
        palette = apply_style(QApplication.instance(), self.theme)
        for widget, icon, primary in self.icons:
            widget.setIcon(svg_icon(icon, "#FFFFFF" if primary else palette["text"]))
        self.items_model.set_colors(palette)
        for mode, action in self.theme_actions.items():
            action.setChecked(mode == self.theme)

    def system_theme_changed(self, _):
        if self.theme == "system":
            QTimer.singleShot(0, self.apply_theme)

    def set_row_height(self):
        self.table.verticalHeader().setDefaultSectionSize(27 if self.compact else 35)

    def restore_ui(self):
        for key, restore in (("geometry", self.restoreGeometry),
                             ("splitter", self.splitter.restoreState),
                             ("header", self.table.horizontalHeader().restoreState)):
            value = self.settings.value(f"window/{key}")
            if value:
                restore(value)
            elif key == "header":
                metrics = self.table.fontMetrics()
                widths = (
                    42, metrics.horizontalAdvance("0" * 14) + 26, 148, 160,
                    max(112, metrics.horizontalAdvance("Дубликат") + 48),
                )
                for column, width in enumerate(widths):
                    self.table.setColumnWidth(column, width)
        self.set_row_height()

    def closeEvent(self, event):
        if self.batch_task is not None or (self.export_dialog and self.export_dialog.task):
            event.ignore()
            return
        self.preview_timer.stop()
        self.preview_revision += 1
        self.preview_pool.clear()
        self.preview_pool.waitForDone()
        options = self.label_options()
        for key, value in {
            "preset": self.preset.currentText(), "width": options.width, "height": options.height,
            "dpi": options.dpi, "show_caption": options.show_caption,
        }.items():
            self.settings.setValue(f"options/{key}", value)
        for key, state in (("geometry", self.saveGeometry()),
                           ("splitter", self.splitter.saveState()),
                           ("header", self.table.horizontalHeader().saveState())):
            self.settings.setValue(f"window/{key}", state)
        self.settings.setValue("appearance/theme", self.theme)
        self.settings.setValue("appearance/compact", self.compact)
        self.settings.sync()
        super().closeEvent(event)


def main():
    app = QApplication([])
    app.setApplicationName("PROJECTZ GS1 DataMatrix")
    app.setApplicationVersion(gs1.APP_VERSION)
    app.setStyle("Fusion")
    try:
        backend.initialize()
    except (OSError, ValueError, RuntimeError) as error:
        QMessageBox.critical(None, "PROJECTZ GS1 DataMatrix", f"Не удалось загрузить ядро GS1.\n{error}")
        return 1
    installed = set(QFontDatabase.families())
    family = next((name for name in ("Segoe UI Variable", "Segoe UI Variable Text", "Segoe UI")
                   if name in installed), app.font().family())
    app.setFont(QFont(family, 10))
    window = MainWindow()
    window.show()
    return app.exec()

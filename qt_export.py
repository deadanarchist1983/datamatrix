"""Qt export dialog, layout preview, and cancellable background task."""
from dataclasses import replace
from pathlib import Path
from threading import Event, Lock

from PySide6.QtCore import QObject, QRectF, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

import gs1_core as gs1
from desktop_backend import export_labels, pdf_layout
from label_export import ExportCancelled, ExportOptions


class ExportSignals(QObject):
    progress = Signal(int)
    finished = Signal(str, object)
    committing = Signal()


class ExportTask(QRunnable):
    def __init__(self, items, options):
        super().__init__()
        self.items = [replace(item) for item in items]
        self.options = options
        self.cancelled = Event()
        self.signals = ExportSignals()
        self.lock = Lock()
        self.committing = False

    def request_cancel(self):
        with self.lock:
            if self.committing:
                return False
            self.cancelled.set()
            return True

    def begin_commit(self):
        with self.lock:
            if self.cancelled.is_set():
                return False
            self.committing = True
        self.signals.committing.emit()
        return True

    def run(self):
        try:
            result = export_labels(self.items, self.options, self.signals.progress.emit,
                                   self.cancelled.is_set, self.begin_commit)
        except ExportCancelled:
            self.signals.finished.emit("cancelled", "")
        except Exception as error:
            self.signals.finished.emit("error", str(error))
        else:
            self.signals.finished.emit("success", result)


class PdfPreview(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Canvas")
        self.setMinimumHeight(240)
        self.layout_data = None
        self.count = 0
        self.thumbnail = None

    def set_layout(self, layout, count):
        self.layout_data = layout
        self.count = count
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().color(self.palette().ColorRole.Window))
        layout = self.layout_data
        if layout is None:
            return
        width, height = layout.page
        scale = min((self.width() - 24) / width, (self.height() - 24) / height)
        paper = QRectF((self.width() - width * scale) / 2, (self.height() - height * scale) / 2,
                       width * scale, height * scale)
        painter.fillRect(paper, QColor("#FFFFFF"))
        painter.setPen(QPen(QColor("#94A3B8"), 1))
        painter.drawRect(paper)
        for slot in range(min(self.count, layout.capacity, 300)):
            x, y, w, h = layout.rectangle(slot)
            rect = QRectF(paper.x() + x * scale, paper.y() + (height - y - h) * scale,
                          w * scale, h * scale)
            painter.fillRect(rect, QColor("#EAF2FF"))
            if self.thumbnail is not None:
                painter.drawPixmap(rect, self.thumbnail, QRectF(self.thumbnail.rect()))
            painter.drawRect(rect)


def choice(values, value):
    box = QComboBox()
    box.addItems(values)
    box.setCurrentIndex(max(0, box.findText(value)))
    return box


def millimeters(value, maximum=50.0):
    box = QDoubleSpinBox()
    box.setRange(0.0, maximum)
    box.setDecimals(2)
    box.setSingleStep(0.5)
    box.setSuffix(" мм")
    box.setValue(value)
    return box


class ExportDialog(QDialog):
    exportProgress = Signal(int, int)
    exportFinished = Signal(str)

    def __init__(self, items, label, options, thumbnail=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Экспорт этикеток")
        self.resize(540, 550)
        self.items, self.label = items, label
        self.task = None
        self.result_options = None
        self.format = choice(("PDF", "PNG", "ZPL"), options["format"])
        self.mode = choice(gs1.PDF_MODES, options["pdf_mode"])
        self.position = choice(gs1.PDF_POSITIONS, options["pdf_position"])
        self.margin = millimeters(options["pdf_margin"])
        self.gap = millimeters(options["pdf_gap"])
        path = Path(options["directory"])
        self.directory = path if path.is_dir() else gs1.default_export_directory()
        self.path = QLineEdit()
        self.browse = QPushButton("Обзор…")
        self.browse.clicked.connect(self.choose_path)
        location = QHBoxLayout()
        location.setContentsMargins(0, 0, 0, 0)
        location.addWidget(self.path, 1)
        location.addWidget(self.browse)

        self.form = QFormLayout()
        self.form.addRow("Формат", self.format)
        self.form.addRow("Страницы PDF", self.mode)
        self.form.addRow("Выравнивание", self.position)
        self.form.addRow("Поля", self.margin)
        self.form.addRow("Отступ между этикетками", self.gap)
        self.form.addRow("Место сохранения", location)
        self.preview = PdfPreview()
        self.preview.thumbnail = thumbnail
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, len(items))
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.save = QPushButton("Экспортировать")
        self.save.setObjectName("Primary")
        self.save.clicked.connect(self.start_export)
        self.cancel = QPushButton("Закрыть")
        self.cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.save)
        area = QVBoxLayout(self)
        area.setContentsMargins(16, 16, 16, 16)
        area.setSpacing(12)
        area.addLayout(self.form)
        area.addWidget(self.preview, 1)
        area.addWidget(self.summary)
        area.addWidget(self.progress)
        area.addLayout(buttons)

        self.format.currentTextChanged.connect(self.set_default_path)
        for control in (self.mode, self.position):
            control.currentTextChanged.connect(self.refresh_layout)
        for control in (self.margin, self.gap):
            control.valueChanged.connect(self.refresh_layout)
        self.set_default_path()

    def set_default_path(self, *_):
        path = self.directory
        if self.format.currentText() == "PDF":
            path /= f"GS1_DataMatrix_{self.label.width:g}x{self.label.height:g}.pdf"
        self.path.setText(str(path))
        self.refresh_layout()

    def options(self):
        fmt = self.format.currentText()
        location = self.path.text().strip()
        path = Path(location).expanduser()
        if fmt == "PDF" and path.suffix.lower() != ".pdf":
            path = path.with_name(path.name + ".pdf") if path.name else path
        return ExportOptions(fmt, path, self.label, self.mode.currentText(),
                             self.position.currentText(), self.margin.value(), self.gap.value())

    def refresh_layout(self, *_):
        options = self.options()
        is_pdf = options.format == "PDF"
        a4 = is_pdf and options.pdf_mode != gs1.PDF_MODES[0]
        for widget, visible in ((self.mode, is_pdf), (self.position, a4), (self.margin, a4),
                                (self.gap, a4 and options.pdf_mode == gs1.PDF_MODES[2])):
            self.form.setRowVisible(widget, visible)
        self.preview.setVisible(is_pdf)
        self.save.setEnabled(True)
        if not is_pdf:
            self.summary.setText(f"Этикеток: {len(self.items)}")
            return
        try:
            layout = pdf_layout(options)
        except ValueError as error:
            self.preview.set_layout(None, 0)
            self.summary.setText(str(error))
            self.save.setEnabled(False)
        else:
            pages = (len(self.items) + layout.capacity - 1) // layout.capacity
            self.preview.set_layout(layout, len(self.items))
            self.summary.setText(
                f"Этикеток: {len(self.items)}  ·  Страниц: {pages}  ·  Сетка: {layout.columns} × {layout.rows}"
            )

    def choose_path(self):
        options = self.options()
        if options.format == "PDF":
            selected, _ = QFileDialog.getSaveFileName(self, "Сохранить PDF", str(options.path), "PDF (*.pdf)",
                options=QFileDialog.Option.DontConfirmOverwrite)
        else:
            selected = QFileDialog.getExistingDirectory(self, "Папка экспорта", str(options.path))
        if selected:
            self.path.setText(selected)
            self.directory = Path(selected).parent if options.format == "PDF" else Path(selected)

    def start_export(self):
        options = self.options()
        destination = options.path.parent if options.format == "PDF" else options.path
        if not self.path.text().strip() or not destination.is_dir():
            self.summary.setText("Укажите существующую папку для сохранения.")
            return
        self.task = ExportTask(self.items, options)
        self.result_options = options
        self.set_controls_enabled(False)
        self.cancel.setText("Отменить")
        self.progress.setValue(0)
        self.progress.show()
        self.set_progress(0)
        self.task.signals.progress.connect(self.set_progress)
        self.task.signals.committing.connect(self.show_commit)
        self.task.signals.finished.connect(self.task_finished)
        QThreadPool.globalInstance().start(self.task)

    def set_controls_enabled(self, enabled):
        for widget in (self.format, self.mode, self.position, self.margin, self.gap,
                       self.path, self.browse, self.save):
            widget.setEnabled(enabled)

    def set_progress(self, done):
        total = len(self.items)
        self.progress.setValue(done)
        self.summary.setText(f"Обработано {done} из {total}")
        self.exportProgress.emit(done, total)

    def show_commit(self):
        self.cancel.setEnabled(False)
        self.summary.setText("Сохранение файлов…")

    def task_finished(self, state, message):
        self.task = None
        self.cancel.setEnabled(True)
        self.cancel.setText("Закрыть")
        self.set_controls_enabled(True)
        self.progress.hide()
        if state == "success":
            summary = f"Сохранено: {message.succeeded}. Ошибок: {len(message.errors)}."
            if message.files and self.result_options.format == "PDF":
                summary += f" {message.files[0].name}"
            self.exportFinished.emit(summary)
            if message.errors:
                from PySide6.QtWidgets import QMessageBox

                box = QMessageBox(self)
                box.setWindowTitle("Результат экспорта")
                box.setText(summary)
                box.setDetailedText("\n".join(f"Строка {row}: {reason}" for row, reason in message.errors))
                box.exec()
            if message.files:
                self.accept()
            else:
                self.summary.setText(summary)
        else:
            result = "Экспорт отменён." if state == "cancelled" else f"Ошибка экспорта. {message}"
            self.summary.setText(result)
            self.exportFinished.emit(result)

    def reject(self):
        if self.task is not None:
            if self.task.request_cancel():
                self.cancel.setEnabled(False)
                self.summary.setText("Отмена экспорта…")
            else:
                self.show_commit()
        else:
            super().reject()

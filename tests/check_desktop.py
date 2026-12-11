from pathlib import Path
from tempfile import TemporaryDirectory
import os
import shutil
import subprocess
import time

from PIL import Image

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

import gs1_core as gs1
from desktop_backend import export_labels
from label_export import ExportCancelled, ExportOptions, LabelOptions
from qt_app import MainWindow
from qt_export import ExportDialog


def wait(app, ready, seconds=35):
    deadline = time.monotonic() + seconds
    while not ready():
        app.processEvents()
        if time.monotonic() > deadline:
            raise RuntimeError("Timed out")
        time.sleep(.02)
    app.processEvents()


with TemporaryDirectory() as folder:
    root = Path(folder)
    os.environ["LOCALAPPDATA"] = folder
    app = QApplication([])
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    app.processEvents()
    assert not window.items_model.items
    raw = [gs1.DEFAULT_CODE.replace("5n2wdl(iVFd8(", f"TEST-V5-{index:03}") for index in range(4)]
    app.clipboard().setText(f"{raw[0]}\n{raw[0]}\nwrong")
    window.paste()
    wait(app, lambda: window.batch_task is None)
    assert [int(x.text()) for x in window.stat_values] == [3, 2, 1, 1]
    window.search.setText("wrong")
    wait(app, lambda: window.filter_model.rowCount() == 1)
    window.search.clear()
    wait(app, lambda: window.filter_model.rowCount() == 3)
    window.status_filter.setCurrentIndex(3)
    assert window.filter_model.rowCount() == 1
    window.status_filter.setCurrentIndex(0)
    window.filter_model.sort(0, Qt.SortOrder.DescendingOrder)
    assert window.filter_model.index(0, 0).data() == 3
    window.manual_button.click()
    assert window.manual.isVisible()
    window.editor.setPlainText(f"{raw[1]}\tручная подпись")
    window.add_manual()
    wait(app, lambda: window.batch_task is None)
    window.manual_button.click()
    source = root / "codes.csv"
    source.write_text(f'Код;Подпись\n"{raw[2]}";третья\n"{raw[3]}";четвёртая\n', encoding="utf-8-sig")
    window.import_paths([source])
    wait(app, lambda: window.batch_task is None)
    assert [int(x.text()) for x in window.stat_values] == [6, 5, 1, 1]
    assert window.items_model.items[-1].caption == "четвёртая"
    window.table.setCurrentIndex(window.filter_model.mapFromSource(window.items_model.index(0, 0)))
    wait(app, lambda: window.preview_payload is not None)
    window.copy_code()
    assert app.clipboard().text() == window.preview_payload
    assert app.clipboard().text().count(gs1.GS) == 2
    before = window.canvas.image.toImage()
    window.set_theme("dark")
    app.processEvents()
    assert window.canvas.image.toImage() == before
    window.details_button.click()
    assert window.details.isVisible()
    window.zoom.setCurrentIndex(4)
    app.processEvents()
    assert window.canvas.label.pixmap().width() > 0
    window.table.setColumnWidth(1, 163)
    window.splitter.setSizes([570, 480])
    window.compact = True
    window.set_row_height()
    window.width.setValue(61)
    window.height.setValue(34)

    items = [item for item in window.items_model.items if item.status == "Готов"]
    options = {"format": "PDF", "directory": folder, "pdf_mode": gs1.PDF_MODES[2],
               "pdf_position": gs1.PDF_POSITIONS[0], "pdf_margin": 12, "pdf_gap": 5}
    label = LabelOptions(58, 30, 300, True)
    dialog = ExportDialog(items[:4], label, options, window.canvas.image, window)
    dialog.show()
    app.processEvents()
    assert dialog.preview.layout_data.capacity >= 4
    dialog.path.setText(str(root / "test.pdf"))
    dialog.start_export()
    wait(app, lambda: dialog.task is None)
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert (root / "test.pdf").read_bytes().startswith(b"%PDF-")

    single = ExportOptions("PDF", root / "single.pdf", label, gs1.PDF_MODES[0], gs1.PDF_POSITIONS[0], 0, 0)
    result = export_labels(items[:4], single, lambda n: None, lambda: False)
    assert result.succeeded == 4
    assert result.files[0].read_bytes().count(b"/Type /Page /Parent") == 4
    ghostscript = shutil.which("gs")
    if ghostscript:
        subprocess.run(
            [ghostscript, "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pnggray",
             "-r300", f"-sOutputFile={root}/label-%02d.png", str(result.files[0])],
            check=True, timeout=30,
        )
        for index, item in enumerate(items[:4], 1):
            with Image.open(root / f"label-{index:02d}.png") as image:
                gs1.decode_and_verify(image, gs1.build_expected_payload(item.source_code))

    for fmt in ("PNG", "ZPL"):
        directory = root / fmt
        directory.mkdir()
        config = ExportOptions(fmt, directory, label, gs1.PDF_MODES[0], gs1.PDF_POSITIONS[0], 12, 5)
        export_labels(items[:2], config, lambda n: None, lambda: False)
        assert len(list(directory.glob(f"*.{fmt.lower()}"))) == 2

    cancelled = root / "cancelled.pdf"
    config = ExportOptions("PDF", cancelled, label, gs1.PDF_MODES[0], gs1.PDF_POSITIONS[0], 12, 5)
    values = []
    try:
        export_labels(items, config, values.append, lambda: bool(values))
    except ExportCancelled:
        pass
    else:
        raise AssertionError("Cancellation was ignored")
    assert not cancelled.exists() and not list(root.glob(".gs1-export-*"))

    window.preview_pool.waitForDone()
    sizes = window.splitter.sizes()
    window.close()
    window = MainWindow()
    window.show()
    app.processEvents()
    assert window.theme == "dark" and window.compact
    assert window.table.columnWidth(1) == 163
    assert abs(window.splitter.sizes()[0] - sizes[0]) <= 3
    assert window.width.value() == 61 and window.height.value() == 34
    assert not window.items_model.items
    window.close()
print("6.0 UI, clipboard, import, filters, themes, settings, GS1 preview, PDF/PNG/ZPL and cancellation passed.")

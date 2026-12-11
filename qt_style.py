"""Fluent-inspired palette, stylesheet, and shared monochrome SVG icons."""
import re
from pathlib import Path

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer


LIGHT = {
    "background": "#F2F4F8", "surface": "#FFFFFF", "text": "#172033",
    "muted": "#526079", "line": "#DCE3EF", "hover": "#EDF2FB",
    "selected": "#DFEAFF", "alternate": "#F7F9FD", "header": "#F1F5FB",
    "canvas": "#E9EEF6", "disabled": "#69768D",
    "successText": "#166534", "errorText": "#B91C1C", "warningText": "#92400E",
}
DARK = {
    "background": "#111827", "surface": "#1F2937", "text": "#F1F5FA",
    "muted": "#B1BED1", "line": "#344155", "hover": "#29374B",
    "selected": "#30476A", "alternate": "#232F40", "header": "#253246",
    "canvas": "#141E2D", "disabled": "#9AA8BE",
    "successText": "#86EFAC", "errorText": "#FCA5A5", "warningText": "#FCD34D",
}
COLORS = {"accent": "#2563EB", "success": "#16A34A", "error": "#DC2626", "warning": "#D97706"}
STYLESHEET = Path(__file__).with_name("theme.qss").read_text(encoding="utf-8")
PATHS = {
    "paste": "M8 5H5v16h14V5h-3 M9 3h6v5H9z M8 12h8m-8 4h6",
    "import": "M3 7h7l2 2h9v10H3z M12 3v10m-3-3 3 3 3-3",
    "check": "M4 12l5 5L20 6",
    "clear": "M4 6h16M9 6V3h6v3m3 0-1 15H7L6 6m4 4v7m4-7v7",
    "export": "M12 3v12m-4-4 4 4 4-4M4 16v5h16v-5",
    "settings": "M4 7h16M4 17h16M8 4v6m8 4v6",
    "theme": "M12 2a10 10 0 1 0 10 10A8 8 0 0 1 12 2z",
    "help": "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zm-3-13a3 3 0 1 1 4 3c-1 .5-1 1-1 2m0 3v.1",
    "edit": "M4 6h16M4 12h16M4 18h10",
    "copy": "M8 8h12v12H8zM16 8V4H4v12h4",
    "ready": "M5 12l4 4 10-10",
    "error": "M6 6l12 12M18 6 6 18",
    "duplicate": "M8 8h11v11H8zM15 8V4H4v11h4",
    "chevron": "m6 9 6 6 6-6",
}


def svg_icon(name, color):
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path d="{PATHS[name]}" fill="none" stroke="{color}" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    icon = QIcon()
    for scale in (1, 2):
        image = QPixmap(18 * scale, 18 * scale)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        renderer.render(painter)
        painter.end()
        image.setDevicePixelRatio(scale)
        icon.addPixmap(image)
    return icon


def apply_style(application, mode):
    dark = mode == "dark" or (
        mode == "system" and application.styleHints().colorScheme() == Qt.ColorScheme.Dark
    )
    colors = (DARK if dark else LIGHT) | COLORS
    palette = application.style().standardPalette()
    for role, key in {
        QPalette.ColorRole.Window: "background", QPalette.ColorRole.Base: "surface",
        QPalette.ColorRole.AlternateBase: "alternate", QPalette.ColorRole.WindowText: "text",
        QPalette.ColorRole.Text: "text", QPalette.ColorRole.ButtonText: "text",
        QPalette.ColorRole.Button: "surface", QPalette.ColorRole.Highlight: "selected",
        QPalette.ColorRole.HighlightedText: "text", QPalette.ColorRole.PlaceholderText: "muted",
    }.items():
        palette.setColor(role, QColor(colors[key]))
    application.setPalette(palette)
    application.setStyleSheet(re.sub(r"@(\w+)", lambda match: colors[match[1]], STYLESHEET))
    return colors

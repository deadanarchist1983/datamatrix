"""Table roles and filters for the code workspace."""
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QColor

from qt_style import svg_icon


class CodeModel(QAbstractTableModel):
    headers = ("№", "GTIN", "Серийный номер", "Подпись", "Статус")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = []
        self.messages = []
        self.duplicates = set()
        self.icons = {}
        self.colors = {}
        self.values = []
        self.search_values = []
        self.correct_count = 0

    def replace(self, items, messages, duplicates):
        size = len(self.items)
        prefix_matches = len(items) >= size and items[:size] == self.items
        if prefix_matches and len(items) == size:
            return
        if prefix_matches:
            self.beginInsertRows(QModelIndex(), size, len(items) - 1)
        else:
            self.beginResetModel()
            self.values.clear()
            self.search_values.clear()
            self.correct_count = 0
            size = 0
        self.items = items
        self.messages, self.duplicates = messages, duplicates
        for row in range(size, len(items)):
            self.values.append(None)
            self.search_values.append(None)
            self._cache_row(row)
            self.correct_count += items[row].status == "Готов"
        if prefix_matches:
            self.endInsertRows()
        else:
            self.endResetModel()

    def _cache_row(self, row):
        item = self.items[row]
        parts = item.parts
        self.values[row] = (
            item.row_no, parts.gtin if parts else "", parts.serial if parts else "",
            item.caption, self.status(row),
        )
        self.search_values[row] = tuple(str(value).casefold() for value in (*self.values[row], item.source_code))

    def status(self, row):
        return "Дубликат" if row in self.duplicates else self.items[row].status

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row, column = index.row(), index.column()
        item = self.items[row]
        status = self.status(row)
        value = self.values[row][column]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return value
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == 4:
                detail = "\n".join(self.messages[row])
                return f"{status}\n{detail}"
            return str(value) or (item.source_code if column == 2 and not item.parts else None)
        if column == 4:
            if role == Qt.ItemDataRole.DecorationRole:
                return self.icons.get(status)
            if role == Qt.ItemDataRole.ForegroundRole:
                return self.colors.get(status)
        return None

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and index.column() == 3:
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role):
        if not index.isValid() or index.column() != 3 or role != Qt.ItemDataRole.EditRole:
            return False
        self.items[index.row()].caption = str(value).strip()
        self._cache_row(index.row())
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole])
        return True

    def set_colors(self, palette):
        roles = {
            "Готов": ("ready", "success"),
            "Ошибка": ("error", "error"),
            "Дубликат": ("duplicate", "warning"),
        }
        self.icons = {status: svg_icon(icon, palette[color]) for status, (icon, color) in roles.items()}
        self.colors = {status: QColor(palette[color + "Text"]) for status, (_, color) in roles.items()}
        if self.items:
            self.dataChanged.emit(self.index(0, 4), self.index(len(self.items) - 1, 4))


class CodeFilter(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.query = ""
        self.status = ""
        self.setSortCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    def set_query(self, text):
        self.query = text.strip().casefold()
        self.invalidateFilter()

    def set_status(self, value):
        self.status = value
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        model = self.sourceModel()
        if self.status and model.status(row) != self.status:
            return False
        return not self.query or any(self.query in value for value in model.search_values[row])

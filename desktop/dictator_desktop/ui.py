from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHeaderView, QHBoxLayout, QLabel, QScrollArea, QStyle,
    QStyledItemDelegate, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)


INK = "#162421"
MUTED = "#53645e"
ACCENT = "#28564a"
SURFACE = "#ffffff"
LINE = "#dce5e0"
BACKGROUND = "#f5f7f6"
SELECTION = "#cde2d6"

# FFmpeg probes the contents. Keep files with uncommon or missing extensions selectable.
MEDIA_FILTERS = (
    "Все файлы (*);;"
    "Аудио (*.mp3 *.m4a *.m4b *.aac *.wav *.flac *.ogg *.oga *.opus *.wma *.aif *.aiff *.amr *.caf *.mka *.webm);;"
    "Видео (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.wmv *.mpeg *.mpg *.ts *.m2ts *.3gp *.flv *.vob *.mts *.ogv)"
)


def apply_theme(app: QApplication) -> None:
    # Fusion otherwise inherits the system palette, even when the window uses light surfaces.
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    app.setStyle("Fusion")
    palette = QPalette()
    role = QPalette.ColorRole
    for key, color in {
        role.Window: BACKGROUND,
        role.WindowText: INK,
        role.Base: SURFACE,
        role.AlternateBase: BACKGROUND,
        role.Text: INK,
        role.Button: SURFACE,
        role.ButtonText: INK,
        role.ToolTipBase: SURFACE,
        role.ToolTipText: INK,
        role.PlaceholderText: MUTED,
        role.Highlight: SELECTION,
        role.HighlightedText: INK,
        role.Accent: ACCENT,
        role.Link: ACCENT,
        role.LinkVisited: ACCENT,
        role.BrightText: SURFACE,
        role.Light: SURFACE,
        role.Midlight: LINE,
        role.Mid: "#75897f",
        role.Dark: "#465e54",
        role.Shadow: INK,
    }.items():
        palette.setColor(key, QColor(color))
    for key in (role.WindowText, role.Text, role.ButtonText, role.PlaceholderText):
        palette.setColor(QPalette.ColorGroup.Disabled, key, QColor(MUTED))
    app.setPalette(palette)


STYLE = """
QMainWindow, QStackedWidget#pages, QDialog { background: #f5f7f6; }
QWidget { color: #162421; }
QLabel[muted="true"] { color: #53645e; }
QLabel#pageTitle { font-size: 30px; font-weight: 700; }
QLabel#cardTitle { font-size: 21px; font-weight: 600; }
QLabel#sectionTitle { font-size: 15px; font-weight: 600; }
QLabel#panelTitle { font-size: 17px; font-weight: 600; }
QLabel#panelIcon { background: #e7f2eb; border-radius: 9px; }
QLabel#loginCode { font-size: 30px; font-weight: 700; color: #28564a; letter-spacing: 5px; }
QLabel#loginError { color: #a53131; }
QFrame#switcher { background: #eef3ef; border-radius: 10px; }
QPushButton#method { background: transparent; border-color: transparent; color: #53645e; padding: 7px; }
QPushButton#method:checked { background: white; color: #21483e; border-color: #d3e2d9; }
QPushButton#method:focus { border-color: #4b7869; }
QLabel#small { font-size: 12px; }
QLabel#percent { color: #28564a; font-weight: 600; }
QFrame#rail { background: #182b26; }
QLabel#brand { color: #f4faf6; font-size: 22px; font-weight: 700; }
QLabel#railActivity { color: #cfdfd7; font-size: 12px; }
QLabel#recordingTime { font-family: "Consolas", "DejaVu Sans Mono", monospace; font-size: 58px; font-weight: 600; }
QLabel#liveStatus { color: #bc343e; font-size: 16px; font-weight: 600; }
QFrame#railRule { background: #3a5047; }
QFrame#dictionaryDivider { background: #dce5e0; }
QFrame#brandMark { background: #365b4e; border-radius: 9px; }
QFrame#surface { background: white; border: 1px solid #dce5e0; border-radius: 14px; }
QFrame#upload { background: white; border: 1px dashed #a8bdb2; border-radius: 16px; }
QFrame#upload[dragOver="true"] { background: #e8f1ec; border: 2px solid #28564a; }
QPushButton {
    background: white; border: 1px solid #cbd9d1; border-radius: 8px;
    color: #162421; padding: 8px 13px; font-weight: 600;
}
QPushButton:hover { background: #edf3ee; border-color: #9fb6a9; }
QPushButton:pressed { background: #e2ece5; }
QPushButton:focus { border-color: #4b7869; }
QPushButton:disabled { background: #eef2ef; border-color: #dde6df; color: #6a7b72; }
QPushButton#primary { background: #28564a; border-color: #28564a; color: white; }
QPushButton#primary:hover { background: #21483e; }
QPushButton#primary:pressed { background: #193b32; }
QPushButton#primary:focus { border-color: #76a28f; }
QPushButton#primary:disabled { background: #e3ebe5; border-color: #d3e0d7; color: #5e7267; }
QPushButton#nav {
    background: transparent; color: #e0ece4; text-align: left;
    border: 1px solid transparent; padding: 11px 12px;
}
QPushButton#nav:hover { background: #294239; }
QPushButton#nav:checked { background: #365b4e; color: white; }
QPushButton#nav:focus { border-color: #80a694; }
QPushButton#back {
    background: transparent; color: #28564a; border: 1px solid transparent; padding: 6px 6px;
}
QPushButton#back:hover { background: #e8f1eb; }
QPushButton#back:focus { border-color: #4b7869; }
QPushButton#danger { background: transparent; color: #943d36; border: 1px solid transparent; }
QPushButton#danger:hover { background: #f7eae7; }
QPushButton#danger:focus { border-color: #b77369; }
QPushButton#filePicker { background: #28564a; border: 6px solid #e0ede7; padding: 0; border-radius: 56px; }
QPushButton#filePicker:hover { background: #21483e; border-color: #c1dfce; }
QPushButton#filePicker:pressed { background: #193b32; }
QPushButton#filePicker:disabled { background: #98aca3; }
QPushButton#record { background: #d73240; border: 6px solid #fbe0e2; color: white;
    border-radius: 56px; padding: 0; font-size: 23px; font-weight: 700; }
QPushButton#record:hover { background: #c52634; border-color: #f7cbd0; }
QPushButton#record:pressed { background: #a9202c; }
QPushButton#record:disabled { background: #bf8286; border-color: #f4e3e4; }
QPushButton#stop { background: #c62c39; color: white; border-color: #c62c39; }
QPushButton#stop:hover { background: #a9202c; }
QPushButton#stop:focus { border-color: #cb8e83; }
QLineEdit {
    background: white; border: 1px solid #cbd9d1; border-radius: 8px; padding: 8px 11px;
    selection-background-color: #cde2d6; selection-color: #162421;
}
QLineEdit:focus { border-color: #4b7869; }
QCheckBox { spacing: 7px; }
QCheckBox:disabled { color: #53645e; }
QCheckBox::indicator, QListWidget::indicator {
    width: 14px; height: 14px; border-radius: 3px; border: 1px solid #53645e;
    background: white;
}
QCheckBox::indicator:hover, QListWidget::indicator:hover { border-color: #28564a; }
QCheckBox::indicator:checked, QListWidget::indicator:checked {
    background: #28564a; border-color: #28564a; image: url("@icons@/check.png");
}
QCheckBox::indicator:disabled, QListWidget::indicator:disabled {
    background: #f3f6f4; border-color: #75897f;
}
QCheckBox::indicator:checked:disabled, QListWidget::indicator:checked:disabled {
    background: #53645e; border-color: #53645e;
}
QComboBox {
    background: white; color: #162421; border: 1px solid #cbd9d1; border-radius: 8px;
    padding: 8px 32px 8px 11px;
}
QComboBox:focus, QComboBox:hover { border-color: #4b7869; }
QComboBox::drop-down { border: none; width: 30px; }
QComboBox::down-arrow { width: 13px; height: 13px; image: url("@icons@/chevron-down.png"); }
QComboBox:disabled { background: #f3f6f4; color: #53645e; }
QComboBox QAbstractItemView, QMenu {
    background: white; color: #162421; border: 1px solid #9fb6a9;
    selection-background-color: #cde2d6; selection-color: #162421;
}
QMenu::item { padding: 7px 14px; }
QMenu::item:selected { background: #cde2d6; color: #162421; }
QMenu::item:disabled { color: #53645e; }
QListWidget { background: white; border: 0; outline: 0; }
QTableWidget {
    background: white; alternate-background-color: #f5f8f6; border: 1px solid #dce5e0;
    selection-background-color: #cde2d6; selection-color: #162421;
}
QTableWidget::item { padding: 0 8px; }
QHeaderView::section {
    background: #eaf0ec; color: #364d43; font-weight: 600; padding: 8px;
    border: 0; border-bottom: 1px solid #dce5e0;
}
QTextBrowser { background: white; border: 0; selection-background-color: #cde2d6; selection-color: #162421; }
QPlainTextEdit {
    background: #f7f9f8; border: 1px solid #dce5e0; border-radius: 9px;
    padding: 9px; selection-background-color: #cde2d6; selection-color: #162421;
}
QPlainTextEdit:focus { border-color: #548474; }
QProgressBar { background: #e5eee8; border: 0; border-radius: 3px; }
QProgressBar::chunk { background: #346d5b; border-radius: 3px; }
QScrollBar:vertical { width: 9px; background: transparent; margin: 3px 1px; }
QScrollBar::handle:vertical { background: #bccbc1; min-height: 28px; border-radius: 3px; }
QScrollBar::handle:vertical:hover { background: #91a69a; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
""".replace("@icons@", Path(__file__).with_name("icons").as_posix())

def catalog_table(name, columns):
    table = QTableWidget(0, len(columns))
    table.setAccessibleName(name)
    table.setHorizontalHeaderLabels(columns)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(34)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return table


def catalog_selection(table):
    item = table.item(table.currentRow(), 0)
    return item.data(Qt.ItemDataRole.UserRole) if item else None


def fill_catalog_table(table, rows, selected=None):
    if selected is None:
        selected = catalog_selection(table)
    table.blockSignals(True)
    table.setRowCount(len(rows))
    current = 0
    for row, (identifier, cells) in enumerate(rows):
        if identifier == selected:
            current = row
        for column, value in enumerate(cells):
            item = QTableWidgetItem(str(value))
            if column == 0:
                item.setData(Qt.ItemDataRole.UserRole, identifier)
            table.setItem(row, column, item)
    if rows:
        table.setCurrentCell(current, 0)
    table.blockSignals(False)


STROKES = {
    "people": (((9, 4), (6, 6), (6, 10), (9, 12), (12, 10), (12, 6), (9, 4)),
               ((2, 20), (2, 18), (5, 15), (13, 15), (16, 18), (16, 20)),
               ((16, 5), (18, 7), (18, 10), (16, 12)), ((18, 15), (21, 17), (21, 20))),
    "display": (((3, 4), (21, 4), (21, 17), (3, 17), (3, 4)), ((12, 17), (12, 21)), ((8, 21), (16, 21))),
    "sync": (((3, 10), (5, 6), (9, 4), (14, 4), (18, 6), (20, 10)), ((15, 10), (20, 10), (20, 5)),
             ((21, 14), (19, 18), (15, 20), (10, 20), (6, 18), (4, 14)), ((9, 14), (4, 14), (4, 19))),
    "settings": (((3, 6), (7, 6)), ((11, 6), (21, 6)), ((7, 4), (11, 4), (11, 8), (7, 8), (7, 4)),
                 ((3, 12), (14, 12)), ((18, 12), (21, 12)), ((14, 10), (18, 10), (18, 14), (14, 14), (14, 10)),
                 ((3, 18), (6, 18)), ((10, 18), (21, 18)), ((6, 16), (10, 16), (10, 20), (6, 20), (6, 16))),
    "stop": (((5, 5), (19, 5), (19, 19), (5, 19), (5, 5)),),
    "pause": (((8, 5), (8, 19)), ((16, 5), (16, 19))),
    "play": (((6, 4), (19, 12), (6, 20), (6, 4)),),
    "brand": (((4, 10), (4, 14)), ((9, 6), (9, 18)), ((14, 3), (14, 21)), ((19, 8), (19, 16))),
    "add": (((5, 12), (19, 12)), ((12, 5), (12, 19))),
    "history": (((6, 4), (19, 4), (19, 20), (6, 20), (6, 4)), ((9, 9), (16, 9)), ((9, 14), (16, 14))),
    "folder": (((3, 6), (9, 6), (11, 8), (21, 8), (21, 19), (3, 19), (3, 6)),),
    "book": (((12, 6), (8, 4), (3, 4), (3, 18), (8, 18), (12, 20),
              (16, 18), (21, 18), (21, 4), (16, 4), (12, 6), (12, 20)),),
    "microphone": (((9, 5), (10, 4), (14, 4), (15, 5), (15, 13), (14, 14), (10, 14), (9, 13), (9, 5)),
                   ((6, 11), (6, 14), (8, 17), (12, 18), (16, 17), (18, 14), (18, 11)),
                   ((12, 18), (12, 21)), ((8, 21), (16, 21))),
    "upload": (((12, 16), (12, 3)), ((7, 8), (12, 3), (17, 8)), ((4, 15), (4, 20), (20, 20), (20, 15))),
    "file": (((6, 3), (14, 3), (19, 8), (19, 21), (6, 21), (6, 3)), ((14, 3), (14, 8), (19, 8))),
    "back": (((20, 12), (4, 12)), ((11, 5), (4, 12), (11, 19))),
    "copy": (((8, 8), (20, 8), (20, 20), (8, 20), (8, 8)), ((4, 16), (4, 4), (16, 4))),
    "trash": (((4, 6), (20, 6)), ((9, 6), (9, 3), (15, 3), (15, 6)), ((6, 6), (7, 21), (17, 21), (18, 6))),
    "next": (((9, 5), (15, 12), (9, 19)),),
}


def application_icon() -> QIcon:
    return QIcon(str(Path(__file__).with_name("icons") / "app.png"))


def tray_icon(variant="white") -> QIcon:
    if variant == "app":
        return application_icon()
    result = QIcon()
    for size in (16, 18, 20, 22, 24, 32, 36, 40, 44, 48, 64):
        image = QPixmap(size, size)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(INK if variant == "dark" else SURFACE))
        width = round(size / 7)
        for i, fraction in enumerate((.38, .68, 1, .52)):
            height = round((size - 2) * fraction)
            left = round((i + .5) * size / 4 - width / 2)
            painter.drawRoundedRect(QRectF(left, (size - height) / 2, width, height), width / 2, width / 2)
        painter.end()
        result.addPixmap(image)
    return result


def preferences_page(title):
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(38, 30, 28, 16)
    outer.setSpacing(18)
    heading = QLabel(title)
    heading.setObjectName("pageTitle")
    outer.addWidget(heading)
    scroll = QScrollArea()
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    content = QWidget()
    content.setMaximumWidth(980)
    layout = QVBoxLayout(content)
    layout.setContentsMargins(0, 0, 10, 8)
    layout.setSpacing(14)
    scroll.setWidget(content)
    outer.addWidget(scroll, 1)
    return page, layout


def preference_section(layout, title, symbol, action=None):
    panel = QFrame()
    panel.setObjectName("surface")
    column = QVBoxLayout(panel)
    column.setContentsMargins(21, 16, 21, 18)
    column.setSpacing(12)
    header = QHBoxLayout()
    header.setSpacing(10)
    glyph = QLabel()
    glyph.setFixedSize(32, 32)
    glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
    glyph.setObjectName("panelIcon")
    glyph.setPixmap(icon(symbol).pixmap(21))
    header.addWidget(glyph)
    heading = QLabel(title)
    heading.setObjectName("panelTitle")
    header.addWidget(heading, 1)
    if action is not None:
        header.addWidget(action)
    column.addLayout(header)
    layout.addWidget(panel)
    return panel, column


def icon(name: str, color: str = ACCENT) -> QIcon:
    pixmap = QPixmap(72, 72)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(3, 3)
    painter.setPen(QPen(QColor(color), 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin))
    for stroke in STROKES[name]:
        painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in stroke]))
    painter.end()
    return QIcon(pixmap)


class DropArea(QFrame):
    clicked = Signal()
    file_dropped = Signal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("upload")

    @staticmethod
    def local_file(event):
        urls = event.mimeData().urls()
        return urls[0].toLocalFile() if len(urls) == 1 and urls[0].isLocalFile() else ""

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def dragEnterEvent(self, event):
        if self.local_file(event):
            self.highlight(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.highlight(False)
        event.accept()

    def dropEvent(self, event):
        self.highlight(False)
        path = self.local_file(event)
        if path:
            event.acceptProposedAction()
            self.file_dropped.emit(path)
        else:
            event.ignore()

    def highlight(self, active: bool) -> None:
        self.setProperty("dragOver", active)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()


class HistoryRow(QStyledItemDelegate):
    def __init__(self, parent):
        super().__init__(parent)
        self.file_icon = icon("file")
        self.mic_icon = icon("microphone")
        self.next_icon = icon("next", MUTED)

    def sizeHint(self, option, index):
        return QSize(300, 74)

    def paint(self, painter, option, index):
        painter.save()
        rect = option.rect
        active = option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver)
        if active:
            painter.fillRect(rect, QColor("#eaf2ed"))
        painter.setPen(QColor(LINE))
        painter.drawLine(rect.left() + 16, rect.bottom(), rect.right() - 16, rect.bottom())

        marker = QRect(rect.left() + 18, rect.center().y() - 19, 38, 38)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#eaf2ed" if not active else "#dcebe1"))
        painter.drawRoundedRect(QRectF(marker), 9, 9)
        note, info, status, meeting = index.data(Qt.ItemDataRole.UserRole + 1)
        symbol = self.mic_icon if meeting else self.file_icon
        symbol.paint(painter, marker.adjusted(9, 9, -9, -9))
        self.next_icon.paint(painter, QRect(rect.right() - 37, rect.center().y() - 8, 16, 16))

        start = rect.left() + 70
        primary = QRect(start, rect.top() + (14 if note else 0), max(1, rect.width() - 276), 24 if note else rect.height())
        font = painter.font()
        font.setPixelSize(15)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(INK))
        title = painter.fontMetrics().elidedText(index.data(), Qt.TextElideMode.ElideRight, primary.width())
        painter.drawText(primary, Qt.AlignmentFlag.AlignVCenter, title)

        font.setPixelSize(12)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(MUTED))
        if note:
            secondary = QRect(start, rect.top() + 39, primary.width(), 18)
            painter.drawText(secondary, Qt.AlignmentFlag.AlignVCenter,
                             painter.fontMetrics().elidedText(note, Qt.TextElideMode.ElideRight, secondary.width()))
        right = rect.right() - 50
        painter.drawText(QRect(right - 150, rect.top() + 12, 150, 21),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, info)
        ready = status == "Расшифровано"
        badge = QRect(right - painter.fontMetrics().horizontalAdvance(status) - 18, rect.top() + 36,
                      painter.fontMetrics().horizontalAdvance(status) + 18, 22)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#e5f3eb" if ready else "#fff0d9"))
        painter.drawRoundedRect(QRectF(badge), 6, 6)
        painter.setPen(QColor("#245c45" if ready else "#834e10"))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, status)
        painter.restore()

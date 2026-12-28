from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QComboBox, QFrame, QStyle, QStyledItemDelegate


INK = "#162421"
MUTED = "#53645e"
ACCENT = "#28564a"
SURFACE = "#ffffff"
LINE = "#dce5e0"

STYLE = """
QMainWindow, QStackedWidget#pages { background: #f5f7f6; }
QWidget { color: #162421; }
QLabel[muted="true"] { color: #53645e; }
QLabel#pageTitle { font-size: 30px; font-weight: 700; }
QLabel#cardTitle { font-size: 21px; font-weight: 600; }
QLabel#sectionTitle { font-size: 15px; font-weight: 600; }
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
QLineEdit#historySearch {
    background: white; border: 1px solid #cbd9d1; border-radius: 8px; padding: 8px 11px;
    selection-background-color: #cde2d6; selection-color: #162421;
}
QLineEdit#historySearch:focus { border-color: #4b7869; }
QComboBox { background: white; border: 1px solid #cbd9d1; border-radius: 8px; padding: 8px 11px; }
QComboBox:focus { border-color: #4b7869; }
QComboBox::drop-down { border: none; width: 30px; }
QComboBox::down-arrow { image: none; }
QComboBox:disabled { background: #f3f6f4; color: #53645e; }
QListWidget { background: white; border: 0; outline: 0; }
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
"""

STROKES = {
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


class DeviceChoice(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(MUTED), 1.5))
        painter.translate(self.width() - 18, self.height() / 2)
        painter.drawPolyline(QPolygonF([QPointF(-4, -2), QPointF(0, 2), QPointF(4, -2)]))
        painter.end()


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

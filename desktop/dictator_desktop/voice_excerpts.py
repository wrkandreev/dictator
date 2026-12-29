"""Review the portions of a recording used to build a single voice sample."""

from html import escape

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from .speakers import MAX_SAMPLE_MS, MIN_SAMPLE_MS, SOURCE_LABELS, sample_duration
from .team_ui import action, text_label


def split_excerpts(intervals):
    """Keep long utterances fully available, avoiding tiny trailing fragments."""
    result = []
    for source, start, end in intervals:
        duration = end - start
        pieces = (duration + MAX_SAMPLE_MS - 1) // MAX_SAMPLE_MS
        for i in range(pieces):
            result.append([source, start + duration * i // pieces, start + duration * (i + 1) // pieces])
    return result


def preferred_excerpts(intervals):
    """Prefer uninterrupted speech regardless of the row clicked in the transcript."""
    remaining = MAX_SAMPLE_MS
    selected = set()
    for i, (_, start, end) in sorted(enumerate(intervals), key=lambda pair: pair[1][2] - pair[1][1], reverse=True):
        if end - start <= remaining:
            selected.add(i)
            remaining -= end - start
    return selected


def excerpt_labels(document, speaker, intervals):
    sources = {source for source, _, _ in intervals}
    rows = {source: [] for source in sources}
    for row in document["rows"]:
        if row["source"] in sources and row["speaker"] == speaker and not row.get("echo"):
            rows[row["source"]].append(row)
    positions = dict.fromkeys(sources, 0)
    for source, start, end in intervals:
        while rows[source][positions[source]]["end"] <= start:
            positions[source] += 1
        quote = rows[source][positions[source]]["text"]
        seconds = start // 1000
        time = f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}"
        length = f"{(end - start) / 1000:g}".replace(".", ",")
        track = f"  ·  {SOURCE_LABELS[source]}" if len(sources) > 1 else ""
        yield f"{time}  ·  {length} с{track}" + (f"  ·  {quote}" if quote else ""), quote


class VoiceExcerpts(QWidget):
    changed = Signal()
    preview = Signal(str, int, int)

    def __init__(self, document, speaker, intervals, index):
        super().__init__()
        self.intervals = split_excerpts(intervals)
        self.defaults = preferred_excerpts(self.intervals)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.summary = text_label(style="sectionTitle")
        layout.addWidget(self.summary)
        self.items = QListWidget()
        self.items.setAccessibleName("Фрагменты голоса")
        self.items.setStyleSheet("QListWidget::item { padding: 6px 4px; }")
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setTextElideMode(Qt.TextElideMode.ElideRight)
        for label, quote in excerpt_labels(document, speaker, self.intervals):
            item = QListWidgetItem(label)
            item.setToolTip(escape(quote))
            self.items.addItem(item)
        anchor = document["rows"][index]["start"] if index is not None else self.intervals[0][1]
        closest = min(range(len(self.intervals)), key=lambda i: abs(self.intervals[i][1] - anchor))
        self.items.setCurrentRow(closest)
        layout.addWidget(self.items, 1)
        controls = QHBoxLayout()
        controls.addWidget(action("Прослушать фрагмент", self.listen))
        controls.addStretch()
        controls.addWidget(action("Снять все", lambda: self.mark(set())))
        controls.addWidget(action("Подобрать заново", lambda: self.mark(self.defaults)))
        layout.addLayout(controls)
        self.items.itemChanged.connect(self.update_selection)
        self.mark(self.defaults)

    def listen(self):
        index = self.items.currentRow()
        if index >= 0:
            self.preview.emit(*self.intervals[index])

    def mark(self, indices):
        with QSignalBlocker(self.items):
            for i in range(self.items.count()):
                state = Qt.CheckState.Checked if i in indices else Qt.CheckState.Unchecked
                self.items.item(i).setCheckState(state)
        self.update_selection()

    def update_selection(self):
        self.selected = [interval for i, interval in enumerate(self.intervals)
                         if self.items.item(i).checkState() == Qt.CheckState.Checked]
        total = sample_duration(self.selected)
        self.valid = MIN_SAMPLE_MS <= total <= MAX_SAMPLE_MS
        seconds = f"{total / 1000:g}".replace(".", ",")
        self.summary.setText(f"Выбрано {len(self.selected)} из {len(self.intervals)}   ·   Всего {seconds} с   ·   Нужно 8–30 с")
        self.changed.emit()

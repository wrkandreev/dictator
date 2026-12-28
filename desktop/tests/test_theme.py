import unittest

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QVBoxLayout

from dictator_desktop.ui import STYLE, apply_theme


def luminance(color: QColor) -> float:
    return sum(weight * (value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4)
               for weight, value in zip((.2126, .7152, .0722), color.getRgbF()[:3]))


class ThemeTests(unittest.TestCase):
    def test_popup_text_and_selection_contrast_after_a_dark_system_palette(self):
        app = QApplication.instance() or QApplication([])
        original_palette = app.palette()
        original_scheme = app.styleHints().colorScheme()
        original_style = app.style().name()
        self.addCleanup(app.setPalette, original_palette)
        self.addCleanup(app.setStyle, original_style)
        self.addCleanup(app.styleHints().setColorScheme, original_scheme)

        role = QPalette.ColorRole
        dark = QPalette(original_palette)
        for key in (role.Window, role.Base, role.Button, role.Highlight):
            dark.setColor(key, QColor("#17211f"))
        for key in (role.WindowText, role.Text, role.ButtonText, role.HighlightedText):
            dark.setColor(key, QColor("#edf2ef"))
        app.setPalette(dark)
        apply_theme(app)

        dialog = QDialog()
        self.addCleanup(dialog.close)
        dialog.setStyleSheet(STYLE)
        layout = QVBoxLayout(dialog)
        combo = QComboBox()
        combo.addItems(["Микрофон", "Переговорная"])
        layout.addWidget(combo)
        dialog.show()
        combo.showPopup()
        self.addCleanup(combo.hidePopup)
        app.processEvents()
        popup = combo.view().palette()
        self.assertGreater(luminance(popup.color(role.Base)), .9)
        for foreground, background in ((role.Text, role.Base), (role.HighlightedText, role.Highlight)):
            text, fill = sorted(map(luminance, (popup.color(foreground), popup.color(background))))
            self.assertGreaterEqual((fill + .05) / (text + .05), 4.5)

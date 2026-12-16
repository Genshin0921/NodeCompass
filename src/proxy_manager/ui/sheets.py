"""Shared daylight surface for the purchase, provisioning and QR dialogs."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
    QScrollArea, QVBoxLayout, QWidget,
)

from .glass import paint_daylight, symbol
from .motion import Reveal, light_buttons
from .workspace import theme


class GlassDialog(QDialog):
    def __init__(self, parent, title, icon, width=590, *, compact=False):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.preferred_width = width
        shell = QVBoxLayout(self)
        shell.setContentsMargins(*((8, 8, 8, 8) if compact else (16, 16, 16, 16)))
        self.surface = QFrame()
        self.surface.setProperty("role", "card")
        shell.addWidget(self.surface)
        inner = QVBoxLayout(self.surface)
        inner.setContentsMargins(*((9, 12, 9, 9) if compact else (22, 20, 22, 18)))
        inner.setSpacing(8 if compact else 16)
        heading = QHBoxLayout()
        heading.setSpacing(10)
        heading.addWidget(symbol(icon, 24))
        label = QLabel(title)
        label.setProperty("role", "sectionTitle")
        label.setWordWrap(True)
        heading.addWidget(label, 1)
        inner.addLayout(heading)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        fields = QWidget()
        self.body = QVBoxLayout(fields)
        self.body.setContentsMargins(0, 2, 0 if compact else 6, 2)
        self.body.setSpacing(6 if compact else 12)
        self.compact = compact
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(fields)
        inner.addWidget(self.scroll, 1)
        self.footer = QVBoxLayout()
        inner.addLayout(self.footer)
        self.reveal = Reveal(self.surface)

    def paintEvent(self, event):
        paint_daylight(self)

    def showEvent(self, event):
        super().showEvent(event)
        self.reveal.play()

    def finish_design(self, primary):
        primary.setProperty("role", "primary")
        self.setStyleSheet(theme() + """
            QLabel[role="notice"] {background:#eaf4ff; color:#265883; border-radius:11px; padding:10px;}
            QLabel#qr {background:white; border:1px solid #dceafa; border-radius:16px; padding:0px;}
            QScrollArea QWidget#qt_scrollarea_viewport {background:transparent;}
            QSpinBox::up-button, QSpinBox::down-button {background:#e8f3ff; width:22px; border-radius:6px; margin:2px;}
            QSpinBox::up-button:hover, QSpinBox::down-button:hover {background:#cce5ff;}
            QLineEdit, QAbstractSpinBox, QComboBox {min-height:23px;}
        """)
        light_buttons(self)
        self.ensurePolished()
        fields = self.scroll.widget()
        width = max(self.preferred_width, self.minimumSizeHint().width())
        inset = 36 if self.compact else 80
        height = max(fields.sizeHint().height(), fields.heightForWidth(width - inset))
        self.resize(width, min(height + (87 if self.compact else 155) + self.footer.sizeHint().height(),
                               self.screen().availableGeometry().height()-86))


def select_supplier(parent, accounts):
    dialog = GlassDialog(parent, "购买 ISP 代理", "购买", 360)
    vendors = QComboBox()
    vendors.addItems(list(accounts))
    dialog.body.addWidget(QLabel("选择供应商"))
    dialog.body.addWidget(vendors)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
    ok.setText("下一步")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    dialog.footer.addWidget(buttons)
    dialog.finish_design(ok)
    result = dialog.exec()
    vendor = vendors.currentText()
    dialog.deleteLater()
    return vendor, result == QDialog.DialogCode.Accepted

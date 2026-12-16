from pathlib import Path
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QGraphicsDropShadowEffect, QLabel, QTableView, QHeaderView
from .glass import PATHS, GlassRail, RowDelegate, glyph, paint_daylight

from PySide6.QtWidgets import QButtonGroup, QFrame, QHBoxLayout, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from proxy_manager.branding import APP_NAME, application_version

from .cards import text_label
from .motion import Reveal, light_buttons
from PySide6.QtWidgets import QTabWidget


class Workspace(QWidget):
    def paintEvent(self, event):
        paint_daylight(self)

    def __init__(self, pages, *, navigation_labels=None):
        super().__init__()
        self.setObjectName("workspace")
        shell = QHBoxLayout(self)
        shell.setContentsMargins(12, 12, 0, 10)
        shell.setSpacing(0)

        self.rail = rail = GlassRail()
        shadow = QGraphicsDropShadowEffect(rail)
        shadow.setColor(QColor(39, 119, 202, 52))
        shadow.setBlurRadius(22)
        shadow.setOffset(0, 6)
        rail.setGraphicsEffect(shadow)
        rail.setObjectName("sidebar")
        rail.setFixedWidth(164)
        navigation = QVBoxLayout(rail)
        navigation.setContentsMargins(9, 22, 9, 18)
        navigation.setSpacing(7)
        brand = text_label(APP_NAME, "brand")
        identity = QHBoxLayout()
        logo = QLabel()
        image = QPixmap(str(Path(__file__).resolve().parents[1] / "assets" / "app.png"))
        logo.setPixmap(image.scaled(30, 30, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        identity.addSpacing(9)
        identity.addWidget(logo)
        identity.addWidget(brand, 1)
        navigation.addLayout(identity)
        navigation.addSpacing(19)
        shell.addWidget(rail)

        body = QWidget()
        content = QVBoxLayout(body)
        content.setContentsMargins(16, 5, 18, 4)
        content.setSpacing(12)
        self.heading = text_label("", "pageTitle")
        self.header = QHBoxLayout()
        self.header.addWidget(self.heading, 1)
        content.addLayout(self.header)
        self.stack = QStackedWidget()
        content.addWidget(self.stack, 1)
        shell.addWidget(body, 1)

        self.navigation = QButtonGroup(self)
        self.titles = tuple(title for title, _ in pages)
        navigation_labels = navigation_labels or {}
        for index, (title, page) in enumerate(pages):
            if index == len(pages) - 2:
                navigation.addStretch()
            button = QPushButton(navigation_labels.get(title, title))
            button.setCheckable(True)
            if button.text() in PATHS:
                button.setIcon(glyph(button.text()))
                button.setIconSize(QSize(20, 20))
            button.setProperty("role", "navigation")
            self.navigation.addButton(button, index)
            navigation.addWidget(button)
            self.stack.addWidget(page)
        version = application_version()
        self.version_label = text_label(f"v{version}" if version else "版本未知", "appVersion")
        self.version_label.setAccessibleName(f"节点罗盘版本 {version}" if version else "节点罗盘版本未知")
        navigation.addWidget(self.version_label)

        self.reveal = Reveal(self.stack)
        self.stack.currentChanged.connect(self.reveal.play)
        for tabs in self.stack.findChildren(QTabWidget):
            tabs.currentChanged.connect(self.reveal.play)
        self.navigation.idClicked.connect(self.stack.setCurrentIndex)
        self.stack.currentChanged.connect(self.select)
        self.select(0)
        for table in self.stack.findChildren(QTableView):
            if isinstance(table, QHeaderView):
                continue
            table.setShowGrid(False)
            table.setItemDelegate(RowDelegate(table))
            table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            table.verticalHeader().setDefaultSectionSize(36)
            table.horizontalHeader().setMinimumHeight(38)
            table.setHorizontalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        for action in self.stack.findChildren(QPushButton):
            verb = action.text()[:2]
            primary = verb in ("购买", "添加", "保存")
            if primary:
                action.setProperty("role", "primary")
            if verb in ("刷新", "购买", "添加", "同步", "导出", "查看"):
                action.setIcon(glyph("刷新" if verb == "同步" else verb,
                                     "#ffffff" if primary else "#29466a", 16))
        self.setStyleSheet(theme())
        light_buttons(self)

    def select(self, index):
        button = self.navigation.button(index)
        if button is not None:
            self.rail.motion.move(button)
            button.setChecked(True)
            self.heading.setText(self.titles[index])


def theme():
    arrow = Path(__file__).resolve().parents[1] / "assets" / "arrow.svg"
    return WORKSPACE_STYLE.replace("__ARROW__", arrow.as_posix()).replace("__UP__", arrow.with_name("arrow-up.svg").as_posix())


WORKSPACE_STYLE = """
QWidget#workspace, QLabel, QAbstractButton, QLineEdit, QComboBox, QAbstractSpinBox, QTabBar, QTableView, QHeaderView, QListWidget {font-family: "Noto Sans SC", "Source Han Sans SC", "Microsoft YaHei UI"; font-size: 14px;}
QStackedWidget, QScrollArea, #dashboard, QScrollArea > QWidget > QWidget {background: transparent; border: none;}
QLabel, QGroupBox, QCheckBox, QRadioButton {color:#192637;}
QLabel[role="brand"] {font-size:18px; font-weight:600;}
QLabel[role="pageTitle"] {font-size:25px; font-weight:600;}
QLabel[role="sectionTitle"], QLabel[role="cardTitle"] {font-size:17px; font-weight:600;}
QLabel[role="metric"] {font-size:28px; font-weight:500;}
QLabel[role="reading"] {font-size:15px; font-weight:500;}
QLabel[role="rx"], QLabel[role="tx"] {font-size:21px; font-weight:600;}
#workspace QLabel[role="rx"] {color:#075edd;}
#workspace QLabel[role="tx"] {color:#007961;}
#workspace QLabel[role="muted"], #workspace QLabel[role="appVersion"] {color:#536580; font-size:13px;}
QLabel[role="appVersion"] {padding:10px 0 0 15px;}
QFrame[role="card"], QWidget[role="surface"], QStackedWidget[role="surface"], QTabWidget::pane {
    background:rgba(255,255,255,215); border:1px solid rgba(255,255,255,240); border-radius:17px;
}
QPushButton, QTabBar::tab {
    color:#162942; background:qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #ffffff,stop:1 #e8f2ff);
    border:1px solid #c3d8ef; border-radius:14px; padding:6px 13px; min-height:20px;
}
QPushButton:hover, QTabBar::tab:hover {background:#e3f0ff;border-color:#85b7f4;}
QPushButton:pressed {background:#cfe3fd;}
QPushButton:disabled {color:#708199; background:#edf2f9; border-color:#e3ebf6;}
QPushButton[role="navigation"] {
    background:transparent;text-align:left; padding:10px 13px; min-height:22px;
    border:1px solid transparent; border-radius:21px; font-size:15px;
}
QPushButton[role="navigation"]:hover {background:rgba(255,255,255,155);}
QPushButton[role="navigation"]:checked, QPushButton[role="primary"]:enabled, QTabBar::tab:selected {
    background:qlineargradient(x1:0,y1:0,x2:0.3,y2:1,stop:0 #62b3ff,stop:0.24 #2684f9,stop:0.85 #106ae3,stop:1 #348aff);
    border:1px solid #cdeaff; color:white; font-weight:600;
}
QPushButton[role="primary"]:enabled:hover {background:#075ecf;}
QPushButton[role="primary"]:enabled:pressed {background:#064998;}
QPushButton:focus, QPushButton[role="navigation"]:focus, QPushButton[role="primary"]:focus {border-color:#0955c6;}
QProgressBar[role="usage"] {border:0;border-radius:4px;background:#e8eff9;min-height:8px;max-height:8px;}
QProgressBar[role="usage"]::chunk {background:#1477fc;border-radius:4px;}
QTabWidget::pane {padding:9px; margin-top:7px;}
QTabBar::tab {margin:1px 3px 2px 0; padding:6px 19px; border-radius:16px;}
QGroupBox {background:rgba(255,255,255,175);border:1px solid #dce8f5;
    border-radius:14px; margin-top:9px; padding:15px 10px 6px 10px;}
QGroupBox::title {subcontrol-origin:margin;left:14px;padding:0 5px;font-weight:600;}
QLineEdit, QComboBox, QSpinBox, QDateEdit {
    background:#fafcff; color:#182940; border:1px solid #bacde2; border-radius:9px; min-height:24px;
    padding:3px 8px; selection-background-color:#1464d9; selection-color:white;
}
QComboBox::drop-down {border:none; width:23px;}
QSpinBox::up-arrow {image:url("__UP__"); width:11px;height:11px;}
QSpinBox::down-arrow {image:url("__ARROW__"); width:11px;height:11px;}
QComboBox::down-arrow {image:url("__ARROW__"); width:14px;height:14px;}
QComboBox QAbstractItemView {background:white;color:#172537;selection-background-color:#1464d9;selection-color:white;}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDateEdit:focus {border-color:#1173fa;}
QTableView {
    background:#fcfdff;color:#172334;alternate-background-color:#f7faff;
    border:1px solid #e3edf8; border-radius:12px;
    selection-background-color:#d5eaff;selection-color:#0a417f;
}
QHeaderView::section, QTableCornerButton::section {background:#eaf2fc;color:#24344a;padding:4px;border:none;font-weight:600;}
QScrollBar:vertical {background:transparent;width:10px;margin:0;}
QScrollBar:horizontal {background:transparent;height:10px;margin:0;}
QScrollBar::handle {background:#b7cbe2;border-radius:4px;min-height:24px;min-width:24px;}
QScrollBar::handle:hover {background:#789bc3;}
QScrollBar::add-line, QScrollBar::sub-line {height:0;width:0;}
QScrollBar::add-page, QScrollBar::sub-page {background:transparent;}
QSplitter::handle {background:transparent;width:12px;}
"""

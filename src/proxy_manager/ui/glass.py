"""Daylight desktop surfaces. No external assets or background capture."""
from PySide6.QtCore import Qt, QRectF, QSize, QPointF
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QFrame, QLabel, QStyledItemDelegate

PATHS = {
    "总览": "M3 18a10 10 0 1 1 18 0H3Z M12 14l5-6 M12 14h.1",
    "ISP代理": "M10 7l-4 7M14 7l4 7M9 5a3 3 0 1 0 6 0a3 3 0 1 0-6 0M2 17a3 3 0 1 0 6 0a3 3 0 1 0-6 0M16 17a3 3 0 1 0 6 0a3 3 0 1 0-6 0",
    "3X-UI": "M4 4h16q2 0 2 2v9q0 2-2 2H4q-2 0-2-2V6q0-2 2-2M12 17v4M8 21h8",
    "VPS": "M3 4h18v6H3ZM3 14h18v6H3ZM16 7h.1M18.5 7h.1M16 17h.1M18.5 17h.1",
    "虚拟卡": "M4 4h16q2 0 2 2v12q0 2-2 2H4q-2 0-2-2V6q0-2 2-2M2 9h20M6 15h4",
    "历史记录": "M3 5v5h5M3 10a9 9 0 1 1 1 7M12 7v5l4 2",
    "系统设置": "M9 3l3-1 3 1 1 2 3 1 2 3-1 3 1 3-2 3-3 1-1 2-3 1-3-1-1-2-3-1-2-3 1-3-1-3 2-3 3-1ZM8 12a4 4 0 1 0 8 0a4 4 0 1 0-8 0",
    "CPU": "M5 5h14v14H5ZM9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3",
    "内存": "M2 5h20v12H2ZM6 9v4M10 9v4M14 9v4M18 9v4M6 17v3M12 17v3M18 17v3",
    "交换空间": "M7 20V4L3 8M7 4l4 4M17 4v16l-4-4M17 20l4-4",
    "存储": "M4 6a8 3.5 0 1 0 16 0a8 3.5 0 1 0-16 0v12a8 3.5 0 0 0 16 0V6M4 12a8 3.5 0 0 0 16 0",
    "刷新": "M21 4v6h-6M21 10a9 9 0 1 0-2 8",
    "添加": "M12 4v16M4 12h16",
    "购买": "M2 3h3l3 13h11l3-9H6M10 20h.5M18 20h.5",
    "导出": "M12 2v13l-4-4M12 15l4-4M3 15v5h18v-5",
    "查看": "M10 10m-7 0a7 7 0 1 0 14 0a7 7 0 1 0-14 0M15 15l6 6",
    "有效": "M2 12a10 10 0 1 0 20 0a10 10 0 1 0-20 0M7 12l3 3 7-7",
}


def glyph(name, color="#17263b", size=19):
    icon = QIcon()
    for state, ink in ((QIcon.State.Off, color), (QIcon.State.On, "#ffffff")):
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
               f'<path d="{PATHS[name]}" fill="none" stroke="{ink}" stroke-width="1.7" '
               'stroke-linejoin="round" stroke-linecap="round"/></svg>')
        pix = QPixmap(size * 2, size * 2)
        pix.fill(Qt.GlobalColor.transparent)
        with QPainter(pix) as painter:
            QSvgRenderer(svg.encode()).render(painter)
        pix.setDevicePixelRatio(2)
        icon.addPixmap(pix, QIcon.Mode.Normal, state)
    return icon


def symbol(name, size=19):
    label = QLabel()
    label.setPixmap(glyph(name, "#0876fa", size).pixmap(QSize(size, size), 2.0))
    label.setFixedSize(size, size)
    return label


def paint_daylight(widget):
    w, h = widget.width(), widget.height()
    with QPainter(widget) as p:
        p.fillRect(widget.rect(), QColor("#f4f8ff"))
        for x, y, radius, tint in ((.02, .24, .56, "#b8daff"), (.97, .05, .47, "#d4e4ff"),
                                    (.18, 1, .46, "#baf6f3"), (.91, 1, .62, "#b6d2ff")):
            glow = QRadialGradient(w*x, h*y, max(w, h)*radius)
            glow.setColorAt(0, QColor(tint))
            glow.setColorAt(1, QColor(255, 255, 255, 0))
            p.fillRect(widget.rect(), glow)


class GlassRail(QFrame):
    def __init__(self):
        super().__init__()
        from .motion import RailMotion
        self.motion = RailMotion(self)

    def paintEvent(self, event):
        rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            wash = QLinearGradient(rect.topLeft(), rect.bottomRight())
            for pos, tint in [(0, "#aaffffff"), (.48, "#46eef8ff"), (1, "#68ccefff")]:
                wash.setColorAt(pos, QColor(tint))
            p.setBrush(wash)
            p.setPen(QPen(QColor(255, 255, 255, 218), 1.5))
            p.drawRoundedRect(rect, 26, 26)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 75), 4))
            p.drawRoundedRect(rect.adjusted(3, 3, -3, -3), 23, 23)
            self.motion.paint(p)


class Trend(QFrame):
    """Bounded, in-memory UI trace. Missing samples break the line."""
    def __init__(self):
        super().__init__()
        self.samples = []
        self.setMinimumSize(36, 30)
        self.setMaximumHeight(64)

    def sample(self, stamp, value):
        if stamp is None:
            self.samples.clear()
        elif not self.samples or self.samples[-1][0] != stamp:
            self.samples = self.samples[-89:] + [(stamp, value)]
        else:
            return
        self.update()

    def paintEvent(self, event):
        if len(self.samples) < 2:
            return
        start = self.samples[0][0]
        span = self.samples[-1][0] - start
        if span <= 0:
            return
        values = [v for _, v in self.samples if v is not None]
        if not values:
            return
        lo, hi = min(values), max(values)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(QColor("#1576f8"), 1.6))
            prev = None
            for t, value in self.samples:
                if value is None:
                    prev = None
                    continue
                x = (t - start) / span * (self.width() - 2) + 1
                y = self.height() - 5 - (value - lo) / max(1, hi - lo) * (self.height() - 10)
                if prev and 0 < t - prev[0] <= 12:
                    p.drawLine(prev[1], QPointF(x, y))
                prev = (t, QPointF(x, y))


class RowDelegate(QStyledItemDelegate):
    # Native painting preserves per-cell colours and the selection priority.
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        painter.save()
        painter.setPen(QColor("#e4edf8"))
        painter.drawLine(option.rect.bottomLeft(), option.rect.bottomRight())
        painter.restore()


def bank_card(size=42):
    pix = QPixmap(size*2, int(size*1.3))
    pix.fill(Qt.GlobalColor.transparent)
    with QPainter(pix) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        wash = QLinearGradient(0, 0, size*2, size)
        wash.setColorAt(0, QColor("#304f86"))
        wash.setColorAt(.7, QColor("#102141"))
        wash.setColorAt(1, QColor("#213d68"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(wash)
        p.drawRoundedRect(QRectF(pix.rect()), 9, 9)
        p.setBrush(QColor("#f4cd7b"))
        p.drawRoundedRect(10, 15, 17, 13, 3, 3)
    pix.setDevicePixelRatio(2)
    return QIcon(pix)

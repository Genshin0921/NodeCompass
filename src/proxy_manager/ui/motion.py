"""Short-lived Qt transitions. Never take screenshots of a previous page."""
import ctypes
import math
import sys

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QVariantAnimation, QEasingCurve
from PySide6.QtGui import QColor, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QGraphicsEffect, QPushButton, QTabWidget, QWidget


def motion_enabled():
    if sys.platform == "win32":
        enabled = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return bool(enabled.value)
    return True


def timeline(owner, duration, callback):
    animation = QVariantAnimation(owner)
    animation.setDuration(duration)
    animation.setStartValue(0.0)
    animation.setEndValue(1.0)
    animation.valueChanged.connect(callback)
    return animation


class Reveal(QGraphicsEffect):
    """Paint only live contents, with normal geometry and hit testing afterwards."""
    def __init__(self, target):
        super().__init__(target)
        self.setEnabled(False)
        self.phase = 1.
        self.clock = timeline(self, 200, self.step)
        self.clock.finished.connect(self.stop)
        target.setGraphicsEffect(self)

    def play(self, *_):
        source = self.sender()
        if isinstance(source, QTabWidget) and not source.isVisible():
            return
        self.stop()
        if not motion_enabled() or not self.parent().isVisible():
            return
        self.step(0.)
        self.setEnabled(True)
        self.clock.start()

    def stop(self):
        self.clock.stop()
        self.setEnabled(False)

    def step(self, value):
        self.phase = value
        self.update()

    def draw(self, painter):
        # The outgoing widget is already hidden by Qt. The first phase is
        # intentionally empty; protected text is never carried into a new view.
        t = self.phase
        center = self.sourceBoundingRect().center()
        scale = 1 - .035 * (1 - t) ** 3
        painter.save()
        painter.translate(center)
        painter.scale(scale, scale)
        painter.translate(-center)
        painter.setOpacity(1 - (1 - max(0., (t - .5) / .5)) ** 3)
        self.drawSource(painter)
        painter.restore()


class Glint(QWidget):
    """Pointer-transparent highlight with press/release feedback."""
    def __init__(self, button):
        super().__init__(button)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setGeometry(button.rect())
        self.hide()
        self.strength = 0.
        self.clock = timeline(self, 150, self.step)
        self.clock.setEasingCurve(QEasingCurve.Type.OutCubic)
        button.installEventFilter(self)
        button.pressed.connect(self.press)
        button.released.connect(self.release)

    def step(self, value):
        self.strength = value
        self.setVisible(value > 0)
        self.update()

    def animate(self, end):
        self.clock.stop()
        if not motion_enabled():
            self.step(0.)
            return
        start = self.strength
        self.clock.setStartValue(start)
        self.clock.setEndValue(end)
        self.clock.start()

    def press(self):
        self.animate(1.)

    def release(self):
        self.animate(.45 if self.parent().underMouse() else 0.)

    def eventFilter(self, button, event):
        kind = event.type()
        if kind == QEvent.Type.Resize:
            self.setGeometry(button.rect())
        elif kind in (QEvent.Type.Hide, QEvent.Type.EnabledChange):
            self.clock.stop()
            self.step(0.)
        elif kind == QEvent.Type.Enter and button.isEnabled():
            self.animate(.45)
        elif kind == QEvent.Type.Leave:
            self.animate(0.)
        return False

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            inset = 1 + max(0, self.strength - .45) * 3
            rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
            p.setPen(QPen(QColor(114, 187, 255, int(235*self.strength)), 1.4))
            p.setBrush(QColor(104, 178, 255, int(46*self.strength)))
            p.drawRoundedRect(rect, rect.height()/2, rect.height()/2)


def light_buttons(parent):
    for button in parent.findChildren(QPushButton):
        Glint(button)


class RailMotion:
    def __init__(self, rail):
        self.rail = rail
        self.button = None
        self.position = None
        self.clock = timeline(rail, 220, self.step)
        self.clock.finished.connect(self.reset)

    def move(self, button):
        old, self.button = self.button, button
        if not old or old is button or not self.rail.isVisible() or not motion_enabled():
            return
        self.clock.stop()
        self.origin = self.position if self.position is not None else old.geometry().center().y()
        self.destination = button.geometry().center().y()
        self.clock.start()

    def step(self, t):
        # Fast launch, two small rebounds near the selected row.
        d = self.destination - self.origin
        bounce = math.sin(max(0., t-.58)*math.pi*9.5) * (1-t)*12
        self.position = self.origin + d*(1-(1-t)**4) + bounce
        self.rail.update()

    def reset(self):
        self.position = None
        self.rail.update()

    def paint(self, painter):
        if self.position is None:
            return
        t = self.clock.currentValue()
        stretch = 1 + 1.8*math.sin(math.pi*t)
        point = QPointF(7, self.position)
        glow = QRadialGradient(point, 10)
        glow.setColorAt(0, QColor("#269afa"))
        glow.setColorAt(1, QColor(27, 138, 251, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(point, 10, 10)
        painter.setBrush(QColor("#0874f1"))
        painter.drawEllipse(point, 4/math.sqrt(stretch), 4*stretch)

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QObject, QPropertyAnimation, Qt
from PySide6.QtWidgets import QAbstractItemView, QApplication


class SmoothWheelScroll(QObject):
    """Animate vertical mouse-wheel steps on a pixel-scrolling item view."""

    def __init__(self, view):
        super().__init__(view)
        view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.bar = view.verticalScrollBar()
        self.animation = QPropertyAnimation(self.bar, b"value", self)
        self.animation.setDuration(180)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.pixels_per_line = max(26, view.fontMetrics().lineSpacing())
        self.bar.sliderPressed.connect(self.animation.stop)
        self.bar.actionTriggered.connect(self.animation.stop)
        self.bar.rangeChanged.connect(self.animation.stop)
        view.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Hide:
            self.animation.stop()
        if event.type() != QEvent.Type.Wheel:
            return False
        if event.modifiers() != Qt.KeyboardModifier.NoModifier:
            self.animation.stop()
            return False

        pixel = event.pixelDelta()
        if not pixel.isNull():
            self.animation.stop()
            if abs(pixel.y()) > abs(pixel.x()):
                current = self.bar.value()
                self.bar.setValue(current - pixel.y())
                if self.bar.value() != current:
                    event.accept()
                    return True
            return False

        angle = event.angleDelta()
        if abs(angle.y()) <= abs(angle.x()):
            return False
        lines = QApplication.wheelScrollLines()
        if lines <= 0:
            return False

        current = self.bar.value()
        distance = -angle.y() * lines * self.pixels_per_line / 120
        target = current
        if self.animation.state() == QAbstractAnimation.State.Running:
            previous = self.animation.endValue()
            if (previous - current) * distance > 0:
                target = previous
        target = min(self.bar.maximum(), max(self.bar.minimum(), round(target + distance)))
        self.animation.stop()
        if target == current:
            return False
        self.animation.setStartValue(current)
        self.animation.setEndValue(target)
        self.animation.start()
        event.accept()
        return True

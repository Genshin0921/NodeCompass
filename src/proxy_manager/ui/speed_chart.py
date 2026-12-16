"""Animated dashboard and VPS chart. Only the viewport and drawing change between polls."""
from bisect import bisect_left
from datetime import datetime

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

from .vps_charts import TrafficChart


def _slope(points, index):
    if index == 0 or index == len(points) - 1:
        return 0
    a, b, c = points[index - 1:index + 2]
    if not a.x() < b.x() < c.x():
        return 0
    left = (b.y() - a.y()) / (b.x() - a.x())
    right = (c.y() - b.y()) / (c.x() - b.x())
    return 2 * left * right / (left + right) if left * right > 0 else 0


class SpeedChart(TrafficChart):
    def __init__(self, *args, **kwargs):
        self._view = self._target = None
        super().__init__(*args, colors=("#0a70ff", "#009678"), grid=True, **kwargs)
        self._hover = None
        self.setMouseTracking(True)
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(950)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.animation.valueChanged.connect(self._frame)

    def update_series(self, points, gap_seconds, *, bounds=None):
        self._cache_key = None
        super().update_series(points, gap_seconds, bounds=bounds)
        self.setToolTip("")  # Keep the accessible summary, suppress Qt's delayed popup.
        if not hasattr(self, "animation"):
            return
        self.animation.stop()
        if not self.bounds or not (self.rx or self.tx):
            self._view = self._target = None
            return
        peak = max(v for segment in self.rx + self.tx for _, v in segment)
        self._target = (*self.bounds, max(0.01, peak * 1.12))
        # Animate live windows only. Range changes and long histories redraw once.
        if (self.isVisible() and self._view and gap_seconds
                and self.bounds[1] - self.bounds[0] <= 3601
                and abs(self.bounds[0] - self._view[0]) <= gap_seconds
                and 0 < self.bounds[1] - self._view[1] <= gap_seconds):
            self._origin = self._view
            self.animation.start()
        else:
            self._view = self._target

    def _frame(self, t):
        self._view = tuple(a + (b - a) * t for a, b in zip(self._origin, self._target))
        self.update()

    def mouseMoveEvent(self, event):
        self._hover = event.position()
        self.update()

    def leaveEvent(self, event):
        self._hover = None
        self.update()
        super().leaveEvent(event)

    def _reading(self, stamp, tolerance):
        # Snap within a continuous segment only. Isolated points have a small hit area.
        start, end, _ = self._view
        values = {}
        for direction, segments in enumerate((self.rx, self.tx)):
            for segment in segments:
                if segment[0][0] - tolerance <= stamp <= segment[-1][0] + tolerance:
                    pos = bisect_left(segment, (stamp,))
                    for t, value in segment[max(0, pos - 1):pos + 1]:
                        if start <= t <= end:
                            values.setdefault(t, [None, None])[direction] = value
        if not values:
            return stamp, None, None
        nearest = min(values, key=lambda t: abs(t - stamp))
        return nearest, *values[nearest]

    def _draw_hover(self, p, area):
        if self._hover is None or not area.contains(self._hover):
            return
        start, end, ceiling = self._view
        scale = max(1, end - start) / area.width()
        cursor_time = start + (self._hover.x() - area.left()) * scale
        stamp, down, up = self._reading(cursor_time, min(3 * scale, 1))
        x = area.left() + (stamp - start) / scale
        p.setClipping(False)
        p.setPen(QPen(QColor("#7999c0"), 1, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
        crosses_day = datetime.fromtimestamp(start).date() != datetime.fromtimestamp(end).date()
        fmt = "%m-%d %H:%M:%S" if crosses_day else "%H:%M:%S"
        rows = [(datetime.fromtimestamp(stamp).strftime(fmt), None)]
        for index, value in ((1, up), (0, down)):
            color = self.colors[index]
            if value is not None:
                y = area.bottom() - value / ceiling * area.height()
                p.setPen(QPen(QColor("white"), 1.5))
                p.setBrush(color)
                p.drawEllipse(QPointF(x, y), 4, 4)
            reading = f"{value:,.2f} Mbps" if value is not None else "未采集"
            rows.append((f"{self.legend[index]}  {reading}", color))

        metrics = p.fontMetrics()
        line = metrics.height() + 5
        width = max(metrics.horizontalAdvance(label) for label, _ in rows) + 42
        height = line * len(rows) + 14
        anchor = max(x, self._hover.x()) + 14
        if anchor + width > self.width() - 4:
            anchor = min(x, self._hover.x()) - width - 14
        left = max(4, min(anchor, self.width() - width - 4))
        top = max(4, min(self._hover.y() - height / 2, self.height() - height - 4))
        box = QRectF(left, top, width, height)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(24, 52, 90, 24))
        p.drawRoundedRect(box.translated(0, 3), 9, 9)
        p.setPen(QColor("#c8d9ed"))
        glass = QLinearGradient(box.topLeft(), box.bottomRight())
        glass.setColorAt(0, QColor(255, 255, 255, 248))
        glass.setColorAt(1, QColor(225, 241, 255, 245))
        p.setBrush(glass)
        p.drawRoundedRect(box, 9, 9)
        for i, (label, color) in enumerate(rows):
            y = top + 7 + line * i
            if color:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(color)
                p.drawEllipse(QPointF(left + 15, y + line / 2), 4, 4)
            p.setPen(QColor("#183451" if color else "#526987"))
            p.drawText(QRectF(left + (26 if color else 11), y, width - 30, line),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)

    def hideEvent(self, event):
        self._hover = None
        self.animation.stop()
        self._view = self._target
        super().hideEvent(event)

    def paintEvent(self, event):
        if not self._view:
            return super().paintEvent(event)
        key = (self._view, self.width(), self.height(), self.devicePixelRatioF(), self.font().key())
        if self._cache_key != key:
            scale = self.devicePixelRatioF()
            self._plot = QPixmap(self.size() * scale)
            self._plot.setDevicePixelRatio(scale)
            self._plot.fill(Qt.GlobalColor.transparent)
            self._area = self._render_plot()
            self._cache_key = key
        with QPainter(self) as p:
            p.drawPixmap(0, 0, self._plot)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._draw_hover(p, self._area)

    def _render_plot(self):
        start, end, ceiling = self._view
        with QPainter(self._plot) as p:
            p.setFont(self.font())
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            labels = [f"{ceiling * i / 4:.3g}" for i in range(5)]
            left = max(p.fontMetrics().horizontalAdvance(s) for s in labels) + 14
            area = QRectF(left, 35, max(1, self.width() - left - 38), max(1, self.height() - 66))
            muted = QColor("#526987")
            p.setPen(muted)
            p.drawText(6, 18, self.unit)
            legend_width = max(p.fontMetrics().horizontalAdvance(s) for s in self.legend) + 42
            for i, (label, color) in enumerate(zip(self.legend, self.colors)):
                x = self.width() - legend_width * (2 - i)
                p.setPen(QPen(color, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(x, 13, x + 15, 13)
                p.setPen(muted)
                p.drawText(x + 23, 18, label)
            for i, label in enumerate(labels):
                y = area.bottom() - area.height() * i / 4
                p.drawText(3, round(y + 4), label)
                p.setPen(QPen(QColor("#dce6f4"), 1, Qt.PenStyle.DashLine))
                p.drawLine(QPointF(left, y), QPointF(area.right(), y))
                p.setPen(muted)
            long_range = end - start >= 86400
            fmt = "%m-%d %H:%M" if long_range else "%H:%M:%S"
            label_width = p.fontMetrics().horizontalAdvance(datetime.fromtimestamp(end).strftime(fmt)) + 10
            ticks = max(1, min(5, int(area.width() / (label_width + 8))))
            for i in range(ticks + 1):
                stamp = datetime.fromtimestamp(start + (end - start) * i / ticks)
                x = left + area.width() * i / ticks
                label_x = max(0, min(x - label_width / 2, self.width() - label_width))
                p.drawText(QRectF(label_x, area.bottom() + 5, label_width, 22),
                           Qt.AlignmentFlag.AlignCenter, stamp.strftime(fmt))
            p.setClipRect(area.adjusted(-5, -5, 5, 5))
            for color, segments in zip(self.colors, (self.rx, self.tx)):
                gradient = QLinearGradient(area.topLeft(), area.bottomLeft())
                for pos, alpha in ((0, 54), (1, 3)):
                    tint = QColor(color)
                    tint.setAlpha(alpha)
                    gradient.setColorAt(pos, tint)
                for segment in segments:
                    pixels = []
                    for index, (stamp, value) in enumerate(segment):
                        if stamp > end:
                            if index != len(segment) - 1 or not pixels:
                                break
                            # Reveal only the new edge, leaving measured data untouched.
                            old_stamp, old_value = segment[-2]
                            t = (end - old_stamp) / (stamp - old_stamp)
                            stamp, value = end, old_value + t * (value - old_value)
                        x = left + (stamp - start) * area.width() / max(1, end - start)
                        pixels.append(QPointF(x, area.bottom() - value / ceiling * area.height()))
                    if not pixels:
                        continue
                    path = QPainterPath(pixels[0])
                    slope = 0
                    for i in range(1, len(pixels)):
                        a, b = pixels[i - 1], pixels[i]
                        width = (b.x() - a.x()) / 3
                        next_slope = _slope(pixels, i)
                        path.cubicTo(a.x() + width, a.y() + slope * width,
                                     b.x() - width, b.y() - next_slope * width, b.x(), b.y())
                        slope = next_slope
                    first, previous = pixels[0].x(), pixels[-1]
                    x = previous.x()
                    fill = QPainterPath(path)
                    fill.lineTo(x, area.bottom())
                    fill.lineTo(first, area.bottom())
                    p.save()
                    p.setClipRect(area.adjusted(-4, -4, 0, 2), Qt.ClipOperation.IntersectClip)
                    p.fillPath(fill, gradient)
                    p.setPen(QPen(color, 2))
                    p.drawPath(path)
                    p.restore()
                    if x <= area.right() + 0.01 and (len(segment) == 1 or segment is segments[-1]):
                        p.setPen(QPen(QColor("white"), 1.5))
                        p.setBrush(color)
                        p.drawEllipse(previous, 3.6, 3.6)
                        p.setBrush(Qt.BrushStyle.NoBrush)
            return area

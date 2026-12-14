from proxy_manager.ui.cards import display_gb
from proxy_manager.ui.panel_inventory import _bytes
from proxy_manager.ui.vps_charts import RING_REMAINING, RING_UNKNOWN, RING_USED, UsageRing


def test_display_gb_preserves_existing_byte_scale():
    assert display_gb(2**30) == _bytes(2**30) == "1.00 GB"
    assert display_gb(1024 * 2**30) == "1,024.00 GB"
    assert _bytes(2**20) == "1.00 MB"
    assert display_gb(None) == "—"


def test_traffic_ring_paints_used_grey_and_remaining_blue(qtbot):
    ring = UsageRing()
    qtbot.addWidget(ring)
    ring.resize(128, 128)
    ring.show()

    def colors():
        image = ring.grab().toImage()
        scale = image.devicePixelRatio()
        return tuple(image.pixelColor(round(x * scale), round(y * scale)).name()
                     for x, y in ((102, 26), (11, 64)))

    ring.show_usage(None)
    assert colors() == (RING_UNKNOWN, RING_UNKNOWN)
    ring.show_usage(25)
    assert colors() == (RING_USED, RING_REMAINING)
    assert "剩余 75.0%" in ring.toolTip()


def test_speed_chart_animates_only_visible_updates_and_keeps_gaps(qtbot):
    from proxy_manager.ui.dashboard import Dashboard
    from proxy_manager.storage.vps_repository import ChartPoint

    dashboard = Dashboard()
    qtbot.addWidget(dashboard)
    chart = dashboard.chart
    chart.setParent(None)
    qtbot.addWidget(chart)
    chart.resize(650, 235)
    points = [ChartPoint(100, 1, 2), ChartPoint(105, 3, 1)]
    chart.update_series(points, 12, bounds=(45, 105))
    chart.show()
    points.append(ChartPoint(110, 20, 1))
    chart.update_series(points, 12, bounds=(50, 110))
    chart.animation.setCurrentTime(chart.animation.duration() // 2)
    assert 105 < chart._view[1] < 110
    assert chart.rx[-1][-1] == (110, 20)
    assert not chart.grab().isNull()
    chart.hide()
    assert chart._view == chart._target
    assert chart.animation.state() == chart.animation.State.Stopped
    points.extend([ChartPoint(115, None, None), ChartPoint(120, 1, 0)])
    chart.update_series(points, 12, bounds=(60, 120))
    assert len(chart.rx) == len(chart.tx) == 2
    assert not chart.grab().isNull()
    assert _bytes(1024) == "1.00 KB"


def test_speed_hover_snaps_to_real_samples_and_clears_on_leave(qtbot):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    from proxy_manager.ui.speed_chart import SpeedChart
    from proxy_manager.storage.vps_repository import ChartPoint

    chart = SpeedChart("Mbps", legend=("下载", "上传"))
    qtbot.addWidget(chart)
    chart.resize(650, 240)
    chart.update_series([ChartPoint(100, 1, 2), ChartPoint(105, 3, 0),
                         ChartPoint(110, None, None), ChartPoint(115, None, 4),
                         ChartPoint(120, 5, 6)], 12, bounds=(100, 120))
    assert chart.hasMouseTracking() and not chart.toolTip()
    assert chart._reading(103, 0.1) == (105, 3, 0)
    assert chart._reading(110, 0.1) == (110, None, None)
    assert chart._reading(115, 0.1) == (115, None, 4)
    assert chart._reading(120, 0.1) == (120, 5, 6)
    chart.show()
    base = chart.grab().toImage()
    for pos in (QPointF(80, 40), QPointF(330, 120), QPointF(600, 200)):
        QApplication.sendEvent(chart, QMouseEvent(
            QEvent.Type.MouseMove, pos, chart.mapToGlobal(pos), Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        assert chart._hover == pos
        assert chart.grab().toImage() != base
    QApplication.sendEvent(chart, QEvent(QEvent.Type.Leave))
    assert chart._hover is None
    assert chart.grab().toImage() == base

from time import time
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from proxy_manager.provider.kiwivm_client import KiwiVMEndpoint
from proxy_manager.provider.panel_client import parse_status
from proxy_manager.storage.repositories import Repository
from proxy_manager.storage.vps_repository import ChartPoint
from proxy_manager.ui.glass import Trend
from proxy_manager.ui.main_window import MainWindow


def test_trend_retains_only_recent_distinct_samples(qtbot):
    trend = Trend()
    qtbot.addWidget(trend)
    for stamp in range(120):
        trend.sample(stamp, stamp)
    trend.sample(119, 12)
    assert len(trend.samples) == 90 and trend.samples[0][0] == 30
    trend.sample(120, None)
    trend.sample(145, 0)
    assert trend.samples[-2:] == [(120, None), (145, 0)]
    trend.sample(None, None)
    assert not trend.samples


def test_workspace_pages_render_with_mocked_credentials(qtbot, database, monkeypatch):
    store = Mock(load=Mock(return_value=None))
    for module, cls in (("panel_monitor", "PanelCredentialStore"), ("pages.kripicard", "CredentialStore")):
        monkeypatch.setattr(f"proxy_manager.ui.{module}.{cls}", lambda **_: store)
    w = MainWindow(Repository(database), store, Mock())
    qtbot.addWidget(w)
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    w.show()
    now = time()
    status = parse_status({"success": True, "obj": {
        "cpu": 12, "netIO": {"up": 250000, "down": 500000},
        "tcpCount": 33, "udpCount": 7, "panelVersion": "3.7.0",
        "mem": {"current": 2**29, "total": 2**30},
        "xray": {"state": "running", "version": "v26.7.28"},
    }})
    points = [ChartPoint(now-i*5, 5+i%4, 1+i%3) for i in reversed(range(40))]
    for point in points:
        w.dashboard.show_panel(SimpleNamespace(credentials=True, status=status, points=points,
                                               message="3X-UI", stamp=point.timestamp))
    w.panel.stamp = now
    assert len(w.dashboard.trends["CPU"].samples) == len(points)
    billing = {"multiplier": 1, "raw_used_bytes": 360*2**30, "raw_quota_bytes": 1000*2**30}
    w.dashboard.show_billing(SimpleNamespace(profile=SimpleNamespace(veid="test"),
        latest_kiwi={KiwiVMEndpoint.SERVICE_INFO: (now, {"billing": billing})}, renewal_date="2027-01-08"))
    assert w.dashboard.billing_ring.usage == 36
    w.vps.tabs.setCurrentIndex(2)
    w.settings.setCurrentWidget(w.isp_connections)
    w.isp_connections.selector.setCurrentText("Proxy-Cheap")
    w.vps.bandwidth.show_data(points, points[-1], "采集中", (1000, 2000))
    page = w.kripicard
    page.start_job = Mock()
    page.show_cards((SimpleNamespace(
        name="DEMO", card_id="fixture", card_type="TEST CARD", created_at="2026-11-09T00:00:00Z",
        last4="0001", expiry="01/30", brand="", status="active",
        balance=SimpleNamespace(amount=None, source="confirmed", as_of=""),
    ),))
    for width, height in ((1280, 820), (1000, 630)):
        w.resize(width, height)
        for index in range(7):
            button = w.workspace.navigation.button(index)
            assert not button.icon().isNull()
            button.click()
            if index == 4:
                page.cards.setCurrentRow(0)
                page.card_number.setText("0000 0000 0000 0001")
                page.cvv.setText("000")
                page.detail_status.clear()
                assert page.detail.isVisible()
                QApplication.processEvents()
            QApplication.processEvents()
            assert w.tabs.currentIndex() == index
            qtbot.waitUntil(lambda: not w.workspace.reveal.isEnabled())
            assert not w.grab().isNull()

            assert w.workspace.navigation.checkedId() == index
            assert w.dashboard.system_stamp.isVisible() == (index == 0)
            if index == 3:
                assert w.vps.bandwidth.chart.isVisible()
            if index == 5:
                assert page.card_number.text() == page.cvv.text() == "接口未提供"

def test_fast_navigation_finishes_at_last_page(qtbot, monkeypatch):
    from PySide6.QtWidgets import QWidget
    from proxy_manager.ui.workspace import Workspace

    monkeypatch.setattr("proxy_manager.ui.motion.motion_enabled", lambda: True)
    w = Workspace([(name, QWidget()) for name in ("总览", "ISP代理", "VPS")])
    qtbot.addWidget(w)
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    w.show()
    for i in (1, 0, 2, 1):
        w.navigation.button(i).click()
    assert w.reveal.isEnabled()
    qtbot.waitUntil(lambda: not w.reveal.isEnabled() and w.rail.motion.position is None
                    and w.rail.motion.clock.currentTime() == 220)
    assert w.heading.text() == "ISP代理"
    assert w.stack.currentIndex() == 1


def test_sheets_respect_disabled_motion_and_keep_actions_visible(qtbot, monkeypatch):
    from proxy_manager.ui.panel_add_client import AddPanelClientDialog
    from proxy_manager.ui.isp_purchase_dialog import ISPPurchaseDialog
    from proxy_manager.ui.cheap_purchase_dialog import CheapPurchaseDialog
    from proxy_manager.ui.motion import Glint

    monkeypatch.setattr("proxy_manager.ui.motion.motion_enabled", lambda: False)
    inbound = SimpleNamespace(remark="test", id=1, protocol="vless", supports_vision=True)
    for dialog in (AddPanelClientDialog(None, [inbound], []),
                   ISPPurchaseDialog(None, Mock(), Mock(), Mock()),
                   CheapPurchaseDialog(None, Mock(), Mock(), Mock())):
        qtbot.addWidget(dialog)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        if hasattr(dialog, "buy"):
            assert dialog.width() <= 500
        dialog.resize(dialog.width(), 370)
        dialog.show()
        assert not dialog.reveal.isEnabled()
        assert dialog.scroll.verticalScrollBar().maximum() > 0
        action = getattr(dialog, "buy", None) or dialog.submit
        assert action.isVisible() and not dialog.scroll.isAncestorOf(action)
        assert dialog.rect().contains(action.mapTo(dialog, action.rect().center()))
        assert action.findChild(Glint) is not None
        dialog.close()

def test_proxy_detail_sheet_preserves_fields_and_masks_password(qtbot):
    from PySide6.QtWidgets import QLabel
    from proxy_manager.ui.proxy_details_dialog import ProxyDetailsDialog
    from proxy_manager.ui.sheets import GlassDialog

    row = SimpleNamespace(profile_id="cheap:test", address="192.0.2.1", port_http=8080,
                          port_socks=1080, username="example", password_encrypted=b"dummy",
                          country="US", region="备注", tag="ISP-1", provider_id=101,
                          order_id=321, status="Active", expires_on="2027-01-01")
    dialog = ProxyDetailsDialog(row)
    qtbot.addWidget(dialog)
    assert isinstance(dialog, GlassDialog)
    values = {label.text() for label in dialog.findChildren(QLabel)}
    assert {"连接信息", "归属地与标签", "订单信息", "已加密保存", "192.0.2.1",
            "8080", "1080", "ISP-1", "321", "备注"} <= values
    assert not any("dummy" in value for value in values)


def test_subscription_modules_at_fractional_scaling(qtbot):
    import qrcode
    from proxy_manager.ui.panel_inventory import subscription_qr

    endpoint = "https://example.invalid/demo"
    code = qrcode.QRCode(border=4)
    code.add_data(endpoint)
    code.make(fit=True)
    matrix = code.get_matrix()
    for density in (1, 1.25, 2):
        pixmap = subscription_qr(endpoint, 350, density)
        image = pixmap.toImage()
        assert abs(pixmap.deviceIndependentSize().width() - 350) < 1
        step = image.width() / len(matrix)
        for y, row in enumerate(matrix):
            for x, dark in enumerate(row):
                color = image.pixelColor(int((x+.5)*step), int((y+.5)*step))
                assert color.red() == (0 if dark else 255)

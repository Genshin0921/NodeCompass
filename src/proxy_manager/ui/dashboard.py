from time import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from proxy_manager.services.expiry import COLORS, FILTERS
from proxy_manager.provider.kiwivm_client import KiwiVMEndpoint
from .glass import Trend, symbol
from .cards import card, display_gb, text_label
from .vps_charts import UsageRing
from .speed_chart import SpeedChart
from .vps_views import billing_values, local_stamp, percentage, renewal_text


def count_text(value, formatting="{}"):
    return formatting.format(value) if value is not None else "—"


def network_rate(bytes_per_second):
    return bytes_per_second * 8 / 1_000_000 if bytes_per_second is not None else None


class Dashboard(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content.setObjectName("dashboard")
        self.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 2, 8, 2)
        layout.setSpacing(14)

        reminders = QFrame()
        reminders.setProperty("role", "card")
        bar = QHBoxLayout(reminders)
        bar.setContentsMargins(14, 7, 14, 7)
        self.expiry_buttons = {}
        for mode, title in FILTERS:
            button = QPushButton()
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip("点击查看对应代理。按本机日期计算，7 天内包含 3 天内及今天到期的代理。")
            button.setStyleSheet(f"color:{COLORS.get(mode, '#145399')};font-weight:600;")
            self.expiry_buttons[mode] = button
            bar.addWidget(button, 1)
        self.show_expiry({})
        layout.addWidget(reminders)
        strip = QFrame()
        strip.setProperty("role", "card")
        metrics = QHBoxLayout(strip)
        metrics.setContentsMargins(16, 10, 16, 10)
        self.trends = {}
        metrics.setSpacing(12)
        self.metrics = {}
        for title, caption in (("CPU", "处理器使用率"), ("内存", "已用 / 总量"),
                               ("交换空间", "交换空间总量"), ("存储", "已用 / 总量")):
            if self.metrics:
                line = QFrame()
                line.setFixedWidth(1)
                line.setStyleSheet("background:#dce7f5;max-width:1px;")
                metrics.addWidget(line)
            stack = QVBoxLayout()
            stack.setSpacing(3)
            heading = QHBoxLayout()
            heading.addWidget(symbol(title))
            heading.addWidget(text_label(title, "cardTitle"), 1)
            stack.addLayout(heading)
            value = text_label("—", "metric")
            detail = text_label(caption, "muted")
            row = QHBoxLayout()
            value.setWordWrap(False)
            self.trends[title] = Trend()
            row.addWidget(value)
            row.addWidget(self.trends[title], 1)
            stack.addLayout(row)
            stack.addWidget(detail)
            self.metrics[title] = (value, detail, caption)
            metrics.addLayout(stack, 1)
        layout.addWidget(strip)
        self.system_stamp = text_label("", "muted")
        self.system_stamp.setWordWrap(False)
        self.system_stamp.setAlignment(Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self.system_stamp)

        panels = QHBoxLayout()
        panels.setSpacing(12)
        speed, speed_layout = card("整体速度", "3X-UI · 面板整体收发速率")
        self.speed = text_label("", "reading")
        self.speed.setTextFormat(Qt.TextFormat.RichText)
        self.panel_status = text_label("", "muted")
        self.configure_panel = QPushButton("配置 3X-UI 面板")
        self.chart = SpeedChart("最近 15 分钟内 · Mbps", legend=("下载", "上传"))
        self.chart.setMinimumHeight(185)
        self._chart_points = None
        speed_layout.addWidget(self.speed)
        speed_layout.addWidget(self.chart, 1)
        speed_layout.addWidget(self.panel_status)
        speed_layout.addWidget(self.configure_panel, alignment=Qt.AlignmentFlag.AlignLeft)
        panels.addWidget(speed, 2)

        billing, billing_layout = card("VPS 流量", "KiwiVM · 当前计费周期")
        self.used = text_label("—", "reading")
        self.used.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.billing_ring = UsageRing()
        self.configure_vps = QPushButton("配置 VPS 连接")
        self.billing_summary = text_label("", "muted")
        self.billing_stamp = text_label("", "muted")
        self.renewal = text_label(renewal_text(None), "reading")
        billing_layout.addWidget(self.configure_vps, alignment=Qt.AlignmentFlag.AlignLeft)
        billing_layout.addWidget(self.billing_ring, 1)
        billing_layout.addWidget(self.used)
        billing_layout.addWidget(self.billing_summary)
        billing_layout.addWidget(self.billing_stamp)
        billing_layout.addWidget(self.renewal)
        panels.addWidget(billing, 1)
        layout.addLayout(panels, 1)

        details = QHBoxLayout()
        details.setSpacing(12)
        sockets, sockets_layout = card("连接数", "3X-UI · 打开的套接字")
        self.socket_count = text_label("—", "metric")
        summary = QHBoxLayout()
        summary.addWidget(self.socket_count)
        sockets_layout.addLayout(summary)
        self.socket_details = text_label("TCP — · UDP —", "muted")
        self.socket_details.setWordWrap(False)
        summary.addWidget(self.socket_details)
        self.socket_trend = Trend()
        summary.addWidget(self.socket_trend, 2)
        details.addWidget(sockets, 3)
        services, service_layout = card("面板与 Xray")
        self.x_ui = text_label("", "reading")
        self.xray = text_label("", "reading")
        self.system_details = QPushButton("查看客户端")
        versions = QVBoxLayout()
        versions.addWidget(self.x_ui)
        versions.addWidget(self.xray)
        service_layout.addLayout(versions)
        service_title = QHBoxLayout()
        service_title.addWidget(service_layout.takeAt(0).widget(), 1)
        service_title.addWidget(self.system_details)
        service_layout.insertLayout(0, service_title)
        details.addWidget(services, 2)
        layout.addLayout(details)

    def show_panel(self, monitor):
        connected = monitor.credentials is not None
        status = monitor.status
        self.configure_panel.setVisible(not connected)
        self.system_details.setVisible(connected)
        self.speed.setVisible(connected)
        self.chart.setVisible(connected)
        self.panel_status.setText(monitor.message)
        self.system_stamp.setVisible(monitor.stamp is not None)
        self.system_stamp.setText(f"3X-UI · 最近成功更新 {local_stamp(monitor.stamp)}")
        if status:
            capacities = (status.memory, status.swap, status.disk)
            readings = [(status.cpu, None)] + [
                (item.percent, f"{display_gb(item.used)} / {display_gb(item.total)}" if item.total is not None else None)
                for item in capacities
            ]
            down = count_text(network_rate(status.download), "{:.2f}")
            up = count_text(network_rate(status.upload), "{:.2f}")
            self.speed.setText(
                f'<span style="color:#095fd9;font-size:18px">↓ 下载 {down} Mbps</span>'
                f' &nbsp;&nbsp; <span style="color:#007961;font-size:18px">↑ 上传 {up} Mbps</span>')
            self.socket_count.setText(count_text(status.sockets))
            self.socket_details.setText(f"TCP {count_text(status.tcp)} · UDP {count_text(status.udp)}")
            self.x_ui.setText(f"3X-UI  {status.panel_version or '—'}")
            xray_state = {"running": "运行中", "stop": "已停止", "error": "错误"}.get(status.xray_state, "—")
            self.xray.setText(f"Xray  {status.xray_version or '—'}  ·  {xray_state}")
        else:
            readings = [(None, None)] * len(self.metrics)
            self.speed.setText("下载  — Mbps     上传  — Mbps")
            self.socket_count.setText("—")
            self.socket_details.setText("TCP — · UDP —")
            self.x_ui.setText("3X-UI  —")
            self.xray.setText("Xray  —")
        stamp = monitor.stamp if connected else None
        self.socket_trend.sample(stamp, status.sockets if status else None)
        for (title, (value, detail, caption)), (reading, description) in zip(self.metrics.items(), readings):
            self.trends[title].sample(stamp, reading)
            value.setText(percentage(reading))
            detail.setText(description or caption)
        if self._chart_points is not monitor.points:
            self._chart_points = monitor.points
            now = time()
            first = monitor.points[0].timestamp if monitor.points else now
            start = max(now - 900, min(now - 60, first))
            self.chart.update_series(monitor.points, 12, bounds=(start, now))

    def show_expiry(self, counts):
        for mode, title in FILTERS:
            label = title if mode else "ISP 代理"
            self.expiry_buttons[mode].setText(f"{label}   {counts.get(mode, 0)}")

    def show_billing(self, panel):
        service_stamp, service = panel.latest_kiwi.get(KiwiVMEndpoint.SERVICE_INFO, (None, {}))
        billing = service.get("billing") or {}
        if not any(value is not None for value in billing.values()):
            service_stamp, live = panel.latest_kiwi.get(KiwiVMEndpoint.LIVE_SERVICE_INFO, (None, {}))
            billing = live.get("service", {}).get("billing") or {}
        configured = bool(panel.profile.veid)
        self.configure_vps.setVisible(not configured)
        self.billing_ring.setVisible(configured)
        self.billing_stamp.setVisible(bool(billing))
        self.used.setVisible(bool(billing))
        _, _, _, usage = billing_values(billing)
        used = billing.get("raw_used_bytes")
        quota = billing.get("raw_quota_bytes")
        remaining = max(0, quota - used) if quota is not None and used is not None else None
        self.used.setText(f"已用 {display_gb(used)}")
        self.billing_ring.show_usage(usage)
        self.billing_summary.setText(
            f"剩余 {display_gb(remaining)} · 额度 {display_gb(quota)}"
            if billing else "暂无计费数据" if configured else "填写 KiwiVM VEID 和 API Key 后查看流量。"
        )
        self.billing_stamp.setText(
            f"下次重置  {local_stamp(billing.get('reset_timestamp'))}\n"
            f"最近更新  {local_stamp(service_stamp)}\nGB 显示与 KiwiVM 口径一致（1 GB = 2³⁰ 字节）"
        )
        self.renewal.setText(renewal_text(panel.renewal_date))

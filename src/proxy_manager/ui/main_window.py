from collections.abc import Callable
from datetime import date
from ctypes.wintypes import MSG
from pathlib import Path
from threading import Event

from win32gui import RegisterWindowMessage

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QIcon
from .sheets import select_supplier
from PySide6.QtWidgets import QFileDialog, QMainWindow, QMenu, QMessageBox, QSystemTrayIcon, QTabWidget

from proxy_manager.branding import APP_NAME
from proxy_manager.provider.errors import ProviderError
from proxy_manager.security.credentials import CredentialError, CredentialStore
from proxy_manager.services.cheap_checkout import CheapCheckout
from proxy_manager.ui.cheap_purchase_dialog import CheapPurchaseDialog
from proxy_manager.ui.pages.provider_settings import MESSAGES as CHEAP_MESSAGES
from proxy_manager.services.expiry import counts
from proxy_manager.services.export import ExportService
from proxy_manager.services.geoip import GeoIP
from proxy_manager.services.isp_checkout import ISPCheckout
from proxy_manager.services.proxy_query import ProxyQuery
from proxy_manager.services.sync import SyncResult, SyncService
from proxy_manager.storage.repositories import Repository
from proxy_manager.ui.dashboard import Dashboard
from proxy_manager.ui.isp_purchase_dialog import ISPPurchaseDialog
from proxy_manager.ui.pages.history import HistoryPage
from proxy_manager.ui.pages.kripicard import KripiCardPage
from proxy_manager.ui.pages.geo_settings import GeoSettings
from proxy_manager.ui.pages.general_settings import GeneralSettings
from proxy_manager.ui.pages.overview import OverviewPage
from proxy_manager.ui.pages.settings import SettingsPage
from proxy_manager.ui.pages.provider_settings import ProviderSettings, ProxyCheapSettings
from proxy_manager.ui.pages.proxies import ProxiesPage
from proxy_manager.ui.panel_monitor import PanelMonitor
from proxy_manager.ui.vps_panel import VpsPanel
from proxy_manager.ui.workers import Worker
from proxy_manager.ui.workspace import Workspace


UPGRADE_EXIT_MESSAGE = RegisterWindowMessage("NodeCompass.ExitForUpgrade.v1")
UPGRADE_EXIT_ACK = 1


SYNC_ERRORS = {
    "timeout": "请求超时",
    "transport_error": "无法连接 Proxy-Seller",
    "business_error": "Proxy-Seller 返回业务错误，请检查 API Key 或账户权限",
    "invalid_response": "Proxy-Seller 响应不符合已知格式",
    "inconsistent_pagination": "分页数据不一致",
    "duplicate_proxy_id": "供应商返回重复的代理 ID",
    "rate_limited": "请求受限，请稍后重试",
    "password_encryption_failed": "代理密码加密失败",
    "database_write_failed": "本地数据库写入失败",
    "sync_in_progress": "同步已在运行",
    "invalid_key": "API Key 格式无效",
}


def sync_error_label(reason: str | None) -> str:
    if reason and reason.startswith("cheap_"):
        code = reason.removeprefix("cheap_")
        if code in {"response", "invalid_response"}:
            return "Proxy-Cheap · 无法识别代理列表或代理字段格式"
        return "Proxy-Cheap · " + CHEAP_MESSAGES.get(code, {
            "empty_list": "未返回静态住宅代理，已保留旧列表",
            "duplicate_proxy_id": "代理 ID 重复",
            "order_rejected": "请求未获批准，请检查权限",
        }.get(code, "响应格式无法确认"))
    if reason and reason.startswith("http_error_"):
        return f"Proxy-Seller 返回 HTTP {reason.removeprefix('http_error_')}"
    return SYNC_ERRORS.get(reason, "本地操作失败")


class MainWindow(QMainWindow):
    exit_ready = Signal()

    def __init__(self, repository: Repository, credentials: CredentialStore, sync: SyncService,
                 *, retention_enabled: bool = False, startup=None):
        super().__init__()
        self.repository = repository
        self.credentials = credentials
        self.sync = sync
        self.export_service = ExportService(repository)
        self.credential = None
        self.key_read_failed = False
        try:
            self.credential = credentials.load()
        except CredentialError:
            self.key_read_failed = True
        self.worker: Worker | None = None
        self.job_timer = QTimer(self)
        self.job_timer.setInterval(50)
        self.job_timer.timeout.connect(self.job_finished)
        self.cancel: Event | None = None
        self.on_done: Callable[[object], None] | None = None
        self.startup_cards_pending = False

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(str(Path(__file__).resolve().parents[1] / "assets" / "app.png")))
        self.tray = None
        self.exit_requested = False
        self.upgrade_exit_requested = False
        self.resize(1280, 820)
        self.setMinimumSize(1000, 630)
        directory = Path(repository.database.engine.url.database).parent
        self.data_path = directory
        self.geo = GeoIP(directory)
        self.proxies = ProxiesPage(ProxyQuery(repository), geo=self.geo)
        self.overview = OverviewPage()
        self.proxies.layout().addWidget(self.overview)
        self.history = HistoryPage()
        self.kripicard = KripiCardPage(self.start_job, directory=directory)
        self.isp_settings = SettingsPage(directory)
        self.vps = VpsPanel(repository.database, retention_enabled=retention_enabled)
        self.panel = PanelMonitor(
            geo=self.geo, ssh_context=self.geo_ssh_context, provisioning=(directory, self.panel_proxy_choices),
        )
        self.geo_settings = GeoSettings(self.geo)
        self.general_settings = GeneralSettings(directory, startup)
        self.general_settings.add_geo(self.geo_settings)
        self.proxy_cheap = ProxyCheapSettings(self.start_job)
        self.proxy_cheap.check_finished.connect(self.statusBar().showMessage)
        self.cheap_keys = None
        self.load_cheap_keys()
        self.proxy_cheap.credentials_changed.connect(self.cheap_changed)
        self.vps_connections = ProviderSettings({"搬瓦工": self.vps.settings})
        self.isp_connections = ProviderSettings(
            {"Proxy-Seller": self.isp_settings, "Proxy-Cheap": self.proxy_cheap}, default="Proxy-Seller")
        self.card_connections = ProviderSettings({"KripiCard": self.kripicard.settings})
        self.settings = QTabWidget()
        self.settings.addTab(self.general_settings, "常规")
        self.settings.addTab(self.vps_connections, "VPS 连接")
        self.settings.addTab(self.isp_connections, "ISP 代理连接")
        self.settings.addTab(self.panel.settings, "3X-UI 面板连接")
        self.settings.addTab(self.card_connections, "虚拟卡连接")
        self.geo_settings.changed.connect(self.refresh_geo)
        self.dashboard = Dashboard()
        for mode, button in self.dashboard.expiry_buttons.items():
            button.clicked.connect(lambda checked=False, key=mode: self.open_expiry(key))
        self.expiry_timer = QTimer(self, interval=60000)
        self.expiry_timer.timeout.connect(self.check_reminders)
        self.expiry_timer.timeout.connect(self.geo_settings.flush_names)
        self.workspace = Workspace((("总览", self.dashboard), ("ISP代理", self.proxies), ("3X-UI", self.panel),
                                    ("搬瓦工VPS", self.vps), ("KripiCard", self.kripicard),
                                    ("历史记录", self.history), ("系统设置", self.settings)),
                                   navigation_labels={"搬瓦工VPS": "VPS", "KripiCard": "虚拟卡"})
        self.tabs = self.workspace.stack
        self.workspace.header.addWidget(self.dashboard.system_stamp)
        self.tabs.currentChanged.connect(self.update_stamp_visibility)
        self.tabs.currentChanged.connect(
            lambda index: self.panel.inventory.set_linked_active(self.tabs.widget(index) is self.proxies))
        self.panel.inventory.proxy_links_changed.connect(self.proxies.update_panel_links)
        self.vps.billing_changed.connect(self.refresh_billing)
        self.panel.changed.connect(self.refresh_panel)
        self.dashboard.system_details.clicked.connect(lambda: self.tabs.setCurrentWidget(self.panel))
        self.dashboard.configure_panel.clicked.connect(lambda: self.open_settings(self.panel.settings))
        self.dashboard.configure_vps.clicked.connect(lambda: self.open_settings(self.vps.settings))
        self.isp_settings.save_requested.connect(self.save_key)
        self.isp_settings.delete_requested.connect(self.delete_key)
        self.setCentralWidget(self.workspace)
        self.proxies.vendor.currentIndexChanged.connect(self.update_buttons)
        self.proxies.sync_requested.connect(self.start_sync)
        self.proxies.expiry_changed.connect(self.reload)
        self.proxies.custom_requested.connect(self.open_custom_proxy)
        self.proxies.purchase_requested.connect(self.open_isp_purchase)
        self.proxies.cancel_requested.connect(self.cancel_sync)
        self.proxies.export_requested.connect(self.start_export)
        self.proxies.annotation_status.connect(self.annotation_finished)
        self.reload()
        self.refresh_billing()
        self.refresh_panel()
        self.update_buttons()

    def open_settings(self, page) -> None:
        for group in (self.vps_connections, self.isp_connections, self.card_connections):
            if group.select_page(page):
                page = group
                break
        self.settings.setCurrentWidget(page)
        self.tabs.setCurrentWidget(self.settings)

    def refresh_on_startup(self) -> None:
        self.expiry_timer.start()
        self.panel.start()
        self.panel.inventory.refresh_on_startup()
        self.vps.refresh_on_startup()
        self.startup_cards_pending = True
        self.start_sync("all")
        if self.worker is None:
            self.check_reminders()
        self.load_startup_cards()

    def load_startup_cards(self) -> None:
        if self.startup_cards_pending and self.worker is None:
            self.startup_cards_pending = False
            self.kripicard.load_cards()

    def refresh_billing(self) -> None:
        self.dashboard.show_billing(self.vps)

    def refresh_geo(self) -> None:
        self.proxies.refresh_geo()
        self.panel.inventory.repaint_geo()

    def open_custom_proxy(self):
        from .custom_proxy import CustomProxyDialog

        dialog = CustomProxyDialog(self, self.repository)
        if dialog.exec():
            self.reload()
            self.statusBar().showMessage("自定义代理已保存，可在 3X-UI 添加客户端时选择。")
        dialog.deleteLater()

    def panel_proxy_choices(self):
        return list(self.proxies.all_rows)

    def load_cheap_keys(self):
        try:
            self.cheap_keys = self.proxy_cheap.store.load()
        except CredentialError:
            self.cheap_keys = None
            self.statusBar().showMessage("无法读取 Proxy-Cheap 凭证，请在设置中重新保存。")

    def cheap_changed(self):
        self.load_cheap_keys()
        self.reload()
        self.update_buttons()

    def accounts(self, vendor=""):
        accounts = {"Proxy-Seller": self.credential, "Proxy-Cheap": self.cheap_keys}
        return {name: keys for name, keys in accounts.items() if keys and (not vendor or name == vendor)}

    def geo_ssh_context(self):
        profile = self.vps.repo.active()
        return profile, self.vps.repo.trusted(profile.endpoint) if profile.endpoint else None

    def update_stamp_visibility(self) -> None:
        self.dashboard.system_stamp.setVisible(self.tabs.currentWidget() is self.dashboard
                                               and self.panel.stamp is not None)

    def refresh_panel(self) -> None:
        self.dashboard.show_panel(self.panel)
        self.update_stamp_visibility()
        status = self.panel.status
        self.vps.show_panel_versions(status.panel_version if status else None,
                                     status.xray_version if status else None)

    @property
    def profile_id(self) -> str | None:
        return self.credential.profile_id if self.credential else None

    def reload(self) -> None:
        self.proxies.reload(self.profile_id, self.cheap_keys.profile_id if self.cheap_keys else None)
        self.refresh_history()
        self.expiry_day = date.today()
        self.dashboard.show_expiry(counts(self.proxies.all_rows, self.expiry_day))

    def open_expiry(self, mode):
        self.proxies.show_expiry(mode)
        self.tabs.setCurrentWidget(self.proxies)

    def check_reminders(self):
        if self.exit_requested or self.upgrade_exit_requested:
            return
        today = date.today()
        if today != self.expiry_day:
            self.reload()
        settings = self.general_settings
        if not settings.expiry_notify.isChecked() or settings.preferences.value("expiry_day") == today.isoformat():
            return
        summary = counts(self.proxies.all_rows, today)
        if not (summary["week"] or summary["expired"]):
            return
        if QSystemTrayIcon.supportsMessages() and self.show_tray():
            self.tray.showMessage("ISP 代理到期提醒",
                                  f"7 天内到期 {summary['week']} 条，其中 3 天内 {summary['soon']} 条。"
                                  f"已过期 {summary['expired']} 条。")
            settings.preferences.setValue("expiry_day", today.isoformat())
            settings.preferences.sync()

    def refresh_history(self) -> None:
        profiles = [account.profile_id for account in self.accounts().values()]
        runs = [run for profile in profiles for run in self.repository.sync_history(profile)]
        runs.sort(key=lambda run: run.id, reverse=True)
        successes = [self.repository.latest_success(profile) for profile in profiles]
        latest_success = max(filter(None, successes), key=lambda run: run.id, default=None)
        self.overview.refresh(bool(profiles), self.proxies.all_rows, runs, latest_success)
        self.history.refresh(runs, self.repository.operations(), sync_error_label)

    def save_key(self) -> None:
        if self.worker is not None:
            return
        key = self.isp_settings.key_input.text().strip()
        if self.credential is not None and key and self.credential.key != key:
            if not self.confirm_key_action("替换 API Key", "替换后，应用将为新 Key 创建独立的本地数据视图。继续？"):
                return
        try:
            self.credential = self.credentials.save(key)
        except ProviderError:
            self.record_key_action("key_save", "failed", "请输入有效的 API Key。")
            return
        except CredentialError:
            self.record_key_action("key_save", "failed", "保存失败，请检查 Windows 凭证管理器。")
            return
        self.key_read_failed = False
        self.isp_settings.key_input.clear()
        self.record_key_action("key_save", "success", "API Key 已保存。请在 ISP 代理页开始同步。")

    def delete_key(self) -> None:
        if self.worker is not None or not self.confirm_key_action(
            "移除 API Key", "将移除 Windows 凭证中保存的 API Key。继续？",
        ):
            return
        try:
            self.credentials.delete()
        except CredentialError:
            self.record_key_action("key_delete", "failed", "移除失败，请检查 Windows 凭证管理器。")
            return
        self.credential = None
        self.key_read_failed = False
        self.isp_settings.key_input.clear()
        self.record_key_action("key_delete", "success", "已移除本地 API Key。")

    def confirm_key_action(self, title: str, message: str) -> bool:
        choice = QMessageBox.question(
            self, title, message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return choice == QMessageBox.StandardButton.Yes

    def record_key_action(self, action: str, outcome: str, message: str) -> None:
        self.update_buttons()
        try:
            self.repository.log_operation(action, outcome)
            self.reload()
        except Exception:
            message += " 本地记录更新失败。"
        self.statusBar().showMessage(message)

    def update_buttons(self) -> None:
        busy = self.worker is not None
        has_key = self.credential is not None
        self.proxies.set_busy(busy, bool(self.accounts(self.proxies.vendor.currentData())), self.cancel is not None)
        self.kripicard.set_busy(busy)
        self.proxy_cheap.setEnabled(not busy)
        self.isp_settings.update_state(has_key, busy, self.key_read_failed)

    def open_isp_purchase(self) -> None:
        accounts = self.accounts(self.proxies.vendor.currentData())
        if self.worker is not None or not accounts:
            return
        vendor = next(iter(accounts))
        if len(accounts) > 1:
            vendor, ok = select_supplier(self, accounts)
            if not ok:
                return
        if vendor == "Proxy-Cheap":
            checkout = CheapCheckout(self.data_path, self.cheap_keys)
            dialog = CheapPurchaseDialog(self, checkout, self.start_job,
                                         lambda outcome: self.audit_isp_purchase(outcome, "cheap_purchase"))
            dialog.load()
            if dialog.exec() == dialog.DialogCode.Accepted:
                self.start_sync(vendor)
                QMessageBox.information(self, "Proxy-Cheap 订单已提交",
                                        f"订单 {dialog.order_id}。已启动同步，若仍在分配请稍后再次同步。")
            dialog.deleteLater()
            return
        checkout = ISPCheckout(self.data_path, self.credential)
        dialog = ISPPurchaseDialog(self, checkout, self.start_job, self.audit_isp_purchase)
        dialog.load()
        result = dialog.exec()
        dialog.deleteLater()
        if result == ISPPurchaseDialog.DialogCode.Accepted:
            self.start_sync("Proxy-Seller")

    def audit_isp_purchase(self, outcome, action="isp_purchase") -> None:
        try:
            self.repository.log_operation(action, outcome)
            self.refresh_history()
        except Exception:
            self.statusBar().showMessage("无法更新本地购买操作日志。")

    def start_sync(self, vendor=None) -> None:
        accounts = self.accounts("" if vendor == "all" else vendor or self.proxies.vendor.currentData())
        if not accounts or self.worker is not None:
            return
        cancel = Event()
        self.cancel = cancel

        def work():
            results = {}
            for name, credential in accounts.items():
                if cancel.is_set():
                    results[name] = SyncResult("cancelled")
                    continue
                try:
                    results[name] = self.sync.run(credential, cancel)
                except Exception:
                    results[name] = SyncResult("failed", reason="local_error")
            return results

        self.start_job(work, self.sync_finished, "正在同步 " + "、".join(accounts) + "…")

    def cancel_sync(self) -> None:
        if self.cancel is not None:
            self.cancel.set()
            self.proxies.cancel_button.setEnabled(False)
            self.statusBar().showMessage("正在取消同步…")

    def sync_finished(self, results) -> None:
        self.reload()
        if self.expiry_timer.isActive():
            self.check_reminders()
        self.panel.inventory.request_link_refresh()
        self.statusBar().showMessage("    ".join(
            f"{name} · {self.sync_message(result)}" for name, result in results.items()))

    @staticmethod
    def sync_message(result: SyncResult):
        if result.outcome == "success":
            message = f"同步完成，共 {result.count} 条"
        elif result.outcome == "cancelled":
            message = "同步已取消，已保留上次数据。"
        else:
            message = f"同步失败，已保留上次数据。{sync_error_label(result.reason)}"
        return message

    def start_export(self) -> None:
        rows = list(self.proxies.model.rows)
        if not rows or self.worker is not None:
            return
        dialog = QFileDialog(self, "导出当前筛选结果")
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setFileMode(QFileDialog.FileMode.AnyFile)
        dialog.setNameFilters(["CSV (*.csv)", "TXT (*.txt)"])
        dialog.setDefaultSuffix("csv")
        dialog.filterSelected.connect(
            lambda selected: dialog.setDefaultSuffix("txt" if selected.startswith("TXT") else "csv")
        )
        dialog.selectFile("proxies")
        if not dialog.exec():
            return
        path = Path(dialog.selectedFiles()[0])
        if path.suffix.lower() not in {".txt", ".csv"}:
            self.statusBar().showMessage("请选择 CSV 或 TXT 文件。")
            return
        self.start_job(lambda: self.export_service.run(path, rows), self.export_finished, "正在导出…")

    def annotation_finished(self, message: str) -> None:
        self.refresh_history()
        self.statusBar().showMessage(message)

    def export_finished(self, count: int) -> None:
        self.refresh_history()
        self.statusBar().showMessage(f"已导出 {count} 条代理记录。")

    def start_job(self, job, on_done, message: str) -> None:
        if self.worker is not None:
            return
        self.on_done = on_done
        self.worker = Worker(job)
        self.job_timer.start()
        self.statusBar().showMessage(message)
        self.update_buttons()
        self.worker.start()

    def job_finished(self) -> None:
        worker = self.worker
        if worker is None or worker.is_alive():
            return
        self.job_timer.stop()
        on_done = self.on_done
        self.worker = None
        self.on_done = None
        self.cancel = None
        self.update_buttons()
        try:
            if not worker.failed:
                on_done(worker.result)
                return
        except Exception:
            pass
        finally:
            if self.upgrade_exit_requested:
                QTimer.singleShot(0, self, self.request_exit)
            elif self.startup_cards_pending:
                QTimer.singleShot(0, self, self.load_startup_cards)
        try:
            self.refresh_history()
        except Exception:
            pass
        self.statusBar().showMessage("操作失败，请检查本地数据目录和凭证。")

    def restore_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def show_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable() or self.windowIcon().isNull():
            return False
        if self.tray is None:
            tray = self.tray = QSystemTrayIcon(self.windowIcon(), self)
            tray.setToolTip(APP_NAME)
            menu = self.tray_menu = QMenu(self)
            menu.addAction(f"打开{APP_NAME}", self.restore_window)
            menu.addAction("退出软件", self.request_exit)
            tray.setContextMenu(menu)
            tray.activated.connect(self.tray_activated)
            tray.messageClicked.connect(self.restore_window)
            tray.messageClicked.connect(lambda: self.tabs.setCurrentWidget(self.dashboard))
        self.tray.show()
        return True

    def tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.restore_window()

    def nativeEvent(self, event_type, message):
        if (event_type == b"windows_generic_MSG"
                and UPGRADE_EXIT_MESSAGE
                and MSG.from_address(int(message)).message == UPGRADE_EXIT_MESSAGE):
            self.upgrade_exit_requested = True
            if self.worker is None:
                QTimer.singleShot(0, self, self.request_exit)
            return True, UPGRADE_EXIT_ACK
        return super().nativeEvent(event_type, message)

    def request_exit(self):
        self.exit_requested = True
        self.close()

    def closeEvent(self, event) -> None:
        if (not self.exit_requested and self.general_settings.close_behavior == "tray" and self.show_tray()):
            event.ignore()
            self.hide()
            return
        if self.worker is not None:
            if self.exit_requested:
                self.restore_window()
                self.exit_requested = False
            self.statusBar().showMessage("请等待当前操作完成。同步操作可以取消。")
            event.ignore()
            return
        # An asynchronous shutdown retry is still an exit, never a tray action.
        self.exit_requested = True
        geo_stopped = self.geo_settings.shutdown()
        if not geo_stopped:
            self.statusBar().showMessage("正在等待归属地数据库导入完成…")
            event.ignore()
            QTimer.singleShot(150, self, self.close)
            return
        panel_stopped = self.panel.shutdown()
        vps_stopped = self.vps.shutdown()
        if not (panel_stopped and vps_stopped):
            self.statusBar().showMessage("正在停止监控后台任务…")
            event.ignore()
            QTimer.singleShot(150, self, self.close)
            return
        self.expiry_timer.stop()
        self.geo_settings.flush_names()
        self.geo.close()
        if self.tray is not None:
            self.tray.hide()
        super().closeEvent(event)
        self.exit_ready.emit()

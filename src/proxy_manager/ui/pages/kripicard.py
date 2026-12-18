from datetime import datetime, timedelta, timezone
from html import escape
from threading import Event
from time import monotonic

from PySide6.QtCore import QSettings, QSize, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QSplitter, QStackedWidget, QStyleOptionViewItem, QStyledItemDelegate, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from proxy_manager.provider.errors import ProviderError
from proxy_manager.provider.kripicard import API_ROOT, KripiCardClient, monthly_spending, parse_time
from proxy_manager.security.credentials import CredentialError, CredentialStore
from ..glass import bank_card, symbol
from ..smooth_scroll import SmoothWheelScroll
from ..vps_views import plain


MESSAGES = {
    "invalid_key": "请输入有效的 KripiCard API Key。",
    "auth": "KripiCard 拒绝了身份验证，请核对 API Key 和账户权限。",
    "rejected": "KripiCard 未批准这次查询，请核对账户权限或卡片状态。",
    "redirect": "接口返回了重定向，查询已停止。",
    "rate": "KripiCard 暂时限制了查询，请稍后再试。",
    "timeout": "KripiCard 查询超时，已重试一次。",
    "connect_timeout": "KripiCard 连接超时，已重试一次。请检查虚拟卡连接方式。",
    "read_timeout": "KripiCard 响应超时，已重试一次。请稍后刷新。",
    "network": "无法连接 KripiCard，请检查网络。",
}
CARD_STATUS = {"active": "有效", "frozen": "冻结", "freezed": "冻结", "pending": "待处理",
               "refunded": "已退款", "inactive": "未启用", "terminated": "已注销", "deleted": "已删除"}
TRANSACTION_STATUS = {"success": "成功", "failed": "失败", "pending": "待处理", "declined": "已拒绝"}
TRANSACTION_TYPES = {"authorize": "授权", "capture": "扣款", "decline": "拒绝",
                     "reversal": "撤销", "otp": "验证码验证",
                     "refund": "退款", "fund": "充值"}
TRANSACTION_REASONS = {
    "authorization placed - awaiting settlement": "已授权，等待结算",
    "card verification": "卡片验证",
    "verification": "卡片验证",
    "insufficient funds": "余额不足",
    "insufficient balance": "余额不足",
    "balance insufficient": "余额不足",
    "approved": "已批准",
    "approved or completed successfully": "已批准或处理成功",
    "card expired": "卡片已过期",
    "expired card": "卡片已过期",
    "card frozen": "卡片已冻结",
    "card blocked": "卡片已被停用",
    "invalid card number": "卡号无效",
    "invalid cvv": "CVV 无效",
    "incorrect cvv": "CVV 不正确",
    "limit exceeded": "超过交易限额",
    "transaction not permitted": "不允许此交易",
    "do not honor": "发卡机构拒绝交易",
    "suspected fraud": "疑似欺诈交易",
    "authentication required": "需要身份验证",
    "authentication failed": "身份验证失败",
    "declined": "交易被拒绝",
    "processing error": "交易处理出错",
}
EMPTY = "接口未提供"
BEIJING = timezone(timedelta(hours=8))
CARD_COLORS = {"active": "#15653d", "deleted": "#a72a30"}


class CardListDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        foreground = index.data(Qt.ItemDataRole.ForegroundRole)
        if option.rect.width() and option.rect.width() < 290:
            option.features &= ~QStyleOptionViewItem.ViewItemFeature.HasDecoration
        if isinstance(foreground, QBrush):
            option.palette.setBrush(QPalette.ColorRole.HighlightedText, foreground)


def _message(reason):
    return MESSAGES.get(reason, "KripiCard 返回了无法识别的响应。")


def _transaction_reason(reason, code):
    normalized_reason = " ".join(reason.strip().casefold().rstrip(".。").replace("–", "-").replace("—", "-").split())
    normalized_code = " ".join(code.casefold().replace("_", " ").replace("-", " ").split())
    return TRANSACTION_REASONS.get(normalized_reason) or TRANSACTION_REASONS.get(normalized_code) or reason or code


def _balance_display(balance):
    if balance.amount is None:
        return "暂不可用"
    source = {"confirmed": "已确认", "stored": "历史记录", "cached": "缓存"}.get(balance.source)
    timestamp = balance.as_of
    return " · ".join(filter(None, (f"{balance.amount:f} USD", source, timestamp)))


class KripiCardSettings(QWidget):
    credentials_changed = Signal(bool)

    def __init__(self, store, directory=None):
        super().__init__()
        self.store = store
        self.preferences = (QSettings(str(directory / "kripicard.ini"), QSettings.Format.IniFormat, self)
                            if directory is not None else None)
        self.connection = QComboBox()
        self.connection.addItem("跟随系统代理", "system")
        self.connection.addItem("直接连接", "direct")
        if self.preferences and self.preferences.value("connection") == "direct":
            self.connection.setCurrentIndex(1)
        self.connection.currentIndexChanged.connect(self.save_connection)
        self.key = QLineEdit(placeholderText="输入新密钥，留空保留已保存的密钥")
        self.key.setMaxLength(512)
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.save_key = QPushButton("保存 API Key")
        self.clear_key = QPushButton("移除 API Key")
        self.status = plain()
        self.status.setWordWrap(True)
        actions = QHBoxLayout()
        for button in (self.save_key, self.clear_key):
            actions.addWidget(button)
        actions.addStretch()
        layout = QFormLayout(self)
        layout.addRow("API 地址", plain(API_ROOT))
        layout.addRow("连接方式", self.connection)
        layout.addRow(plain("仅用于虚拟卡，切换后自动保存。未设置系统代理时直接连接。"))
        layout.addRow("API Key", self.key)
        layout.addRow(actions)
        layout.addRow(self.status)
        self.save_key.clicked.connect(self.save)
        self.clear_key.clicked.connect(self.remove)

    def save_connection(self):
        if self.preferences is not None:
            self.preferences.setValue("connection", self.connection.currentData())
            self.preferences.sync()
            if self.preferences.status() != QSettings.Status.NoError:
                self.status.setText("无法保存连接方式，本次运行仍会使用当前选择。")
                return
        self.status.setText("虚拟卡连接方式已更新，下次查询生效。")

    def save(self):
        value = self.key.text().strip()
        if not value:
            self.status.setText("请先输入 KripiCard API Key。")
            return
        try:
            self.store.save(value)
        except (ProviderError, CredentialError):
            self.status.setText("无法保存 API Key，请检查格式或 Windows 凭证管理器。")
            return
        self.key.clear()
        self.status.setText("API Key 已保存在 Windows 凭证管理器。")
        self.credentials_changed.emit(True)

    def remove(self):
        try:
            self.store.delete()
        except CredentialError:
            self.status.setText("无法移除 API Key。")
            return
        self.key.clear()
        self.status.setText("已移除本机保存的 API Key。")
        self.credentials_changed.emit(False)

    def hideEvent(self, event):
        self.key.clear()
        super().hideEvent(event)


class KripiCardPage(QWidget):
    def __init__(self, start_job, *, store=None, client_factory=None, directory=None):
        super().__init__()
        self.start_job = start_job
        self.store = store if store is not None else CredentialStore(target="ProxyManager/KripiCard/v1")
        self.client_factory = client_factory
        self.job_busy = False
        self.app_busy = False
        self.generation = 0
        self.detail_epoch = 0
        self.selected_card = None
        self.card_rows = ()
        self.summary_cancel = Event()

        self.settings = KripiCardSettings(self.store, directory)
        self.settings.credentials_changed.connect(self.credentials_changed)
        self.refresh = QPushButton("刷新卡片")
        self.cards = QListWidget()
        self.cards.setItemDelegate(CardListDelegate(self.cards))
        self.card_scroll = SmoothWheelScroll(self.cards)
        self.cards.setMinimumWidth(240)
        self.cards.setIconSize(QSize(40, 26))
        self.card_icon = bank_card()
        self.cards.setSpacing(3)
        self.cards.setWordWrap(False)
        self.cards.setStyleSheet(
            "QListWidget { background: transparent; border: 0; }"
            "QListWidget::item { border: 1px solid transparent; border-radius: 12px; "
            "background: #f9fbff; padding: 5px; }"
            "QListWidget::item:selected { background: #ddebff; border-color: #a7cdfb; }"
        )
        self.status = plain()
        self.status.setWordWrap(True)
        self.detail_stack = QStackedWidget()
        self.detail_stack.setProperty("role", "surface")
        empty = plain("请在左侧选择一张卡片")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail_stack.addWidget(empty)
        self.detail = QWidget()
        self.detail_stack.addWidget(self.detail)
        self.detail_status = plain()
        self.detail_status.setWordWrap(True)
        self.detail_status.setProperty("role", "muted")
        self.transaction_status = plain()
        self.transaction_status.setWordWrap(True)
        face = QFrame()
        face.setObjectName("KripiCardFace")
        face.setStyleSheet(
            "QFrame#KripiCardFace { border: 1px solid #3c5c88; border-radius: 16px;"
            " background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #253f78, stop:0.44 #102242, stop:0.48 #335084, stop:0.49 #16294f, stop:1 #0b1937); }"
            "QFrame#KripiCardFace QLabel { color: #eef6ff; background: transparent; }"
            "QFrame#KripiCardFace QLabel[cardCaption=true] { color: #b5cbe5; }"
        )
        face_layout = QVBoxLayout(face)
        face_layout.setContentsMargins(20, 13, 20, 14)
        self.card_type = plain("虚拟卡")
        self.brand = plain()
        self.brand.setStyleSheet("font-size: 17px; font-weight: bold;")
        self.card_status = plain(EMPTY)
        face_header = QHBoxLayout()
        face_header.addWidget(self.card_type, 1)
        face_header.addWidget(self.card_status)
        face_header.addWidget(self.brand)
        face_layout.addLayout(face_header)
        self.card_number = plain(EMPTY)
        self.card_number.setStyleSheet("font-size: 21px; font-weight: 500;")
        self.card_number.setWordWrap(True)
        number_caption = plain("卡号")
        number_caption.setProperty("cardCaption", True)
        face_layout.addWidget(number_caption)
        face_layout.addWidget(self.card_number)
        self.holder = plain(EMPTY)
        self.holder.setWordWrap(True)
        self.expiry = plain(EMPTY)
        self.cvv = plain(EMPTY)
        self.balance = plain(EMPTY)
        self.balance.setProperty("role", "reading")
        face_fields = QHBoxLayout()
        for title, value in (("持卡人", self.holder), ("有效期", self.expiry), ("CVV", self.cvv)):
            field = QVBoxLayout()
            caption = plain(title)
            caption.setProperty("cardCaption", True)
            field.addWidget(caption)
            field.addWidget(value)
            face_fields.addLayout(field, 2 if value is self.holder else 1)
        face_layout.addLayout(face_fields)
        self.card_id = plain(EMPTY)
        self.card_id.setWordWrap(True)
        self.created_at = plain(EMPTY)
        self.created_at.setWordWrap(True)
        metadata = QFormLayout()
        metadata.addRow("可用余额", self.balance)
        metadata.addRow("创建时间", self.created_at)
        metadata.addRow("卡片 ID", self.card_id)
        self.balance.setWordWrap(True)
        self.card_id.setMinimumWidth(110)
        self.history_label = plain("最近交易")
        self.refresh_transactions = QPushButton("刷新交易")
        self.refresh_transactions.clicked.connect(self.load_transactions)
        self.table = QTableWidget(0, 6)
        self.transaction_scroll = SmoothWheelScroll(self.table)
        self.table.setHorizontalHeaderLabels(("时间（北京时间）", "类型", "商户", "金额", "状态", "原因"))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(5, 108)
        self.table.verticalHeader().hide()
        for column, width in enumerate((168, 72, 118, 106, 65)):
            self.table.setColumnWidth(column, width)
        detail_layout = QVBoxLayout(self.detail)
        profile = QHBoxLayout()
        profile.setSpacing(16)
        profile.addWidget(face, 3)
        profile.addLayout(metadata, 2)
        detail_layout.addLayout(profile)
        self.history_label.setProperty("role", "sectionTitle")
        detail_layout.addWidget(self.detail_status)
        transaction_header = QHBoxLayout()
        transaction_header.addWidget(self.history_label, 1)
        transaction_header.addWidget(self.refresh_transactions)
        detail_layout.addLayout(transaction_header)
        detail_layout.addWidget(self.transaction_status)
        detail_layout.addWidget(self.table, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        ribbon = QFrame()
        ribbon.setProperty("role", "card")
        summary = QHBoxLayout(ribbon)
        summary.setContentsMargins(4, 3, 4, 3)
        self.summary_values = []
        for title in ("卡片总数", "有效", "总余额", "本月支出"):
            frame = QFrame()
            if self.summary_values:
                separator = QFrame()
                separator.setFixedWidth(1)
                separator.setStyleSheet("background:#dae5f4")
                summary.addWidget(separator)
            box = QVBoxLayout(frame)
            box.setContentsMargins(12, 7, 12, 7)
            box.setSpacing(2)
            figure, caption = plain("—"), plain()
            figure.setStyleSheet("font-size: 23px; font-weight: 600;")
            figure.setWordWrap(True)
            caption.setProperty("role", "muted")
            caption.setWordWrap(True)
            header = QHBoxLayout()
            header.addWidget(symbol({"卡片总数":"虚拟卡", "有效":"有效", "总余额":"存储", "本月支出":"导出"}[title]))
            header.addWidget(plain(title), 1)
            box.addLayout(header)
            box.addWidget(figure)
            box.addWidget(caption, 1)
            summary.addWidget(frame, 1)
            self.summary_values.append((figure, caption))
        layout.addWidget(ribbon)
        list_panel = QFrame()
        list_panel.setProperty("role", "card")
        list_layout = QVBoxLayout(list_panel)
        list_header = QHBoxLayout()
        list_header.addWidget(plain("卡片列表"), 1)
        list_header.addWidget(self.refresh)
        list_layout.addLayout(list_header)
        list_layout.addWidget(self.cards, 1)
        list_layout.addWidget(self.status)
        splitter = QSplitter()
        splitter.setHandleWidth(12)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(list_panel)
        splitter.addWidget(self.detail_stack)
        splitter.setSizes((320, 660))
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)
        self.refresh.clicked.connect(self.load_cards)
        self.cards.currentRowChanged.connect(self.select_card)
        self.set_busy(False)

    def credentials_changed(self, saved):
        self.reset_cards()
        if saved:
            self.load_cards()
        else:
            self.status.setText("请在系统设置 → KripiCard 连接中保存 API Key。")

    def set_busy(self, busy):
        self.app_busy = busy
        available = not self.app_busy and not self.job_busy
        for widget in (self.settings.connection, self.settings.save_key, self.settings.clear_key, self.refresh, self.cards):
            widget.setEnabled(available)
        self.refresh_transactions.setEnabled(available and self.selected_card is not None)

    def load_cards(self):
        if self.app_busy or self.job_busy:
            return
        self.run(lambda client: client.list_cards(), self.show_cards, "正在读取卡片…")

    def reset_cards(self):
        self.generation += 1
        self.summary_cancel.set()
        self.card_rows = ()
        with QSignalBlocker(self.cards):
            self.cards.clear()
        for figure, caption in self.summary_values:
            figure.setText("—")
            caption.clear()
        self.close_details()

    def run(self, task, finished, message, *, status=None):
        if self.job_busy or self.app_busy:
            return
        status = self.status if status is None else status
        try:
            stored = self.store.load()
        except CredentialError:
            status.setText("无法读取已保存的 API Key。")
            return
        key = stored.key if stored else ""
        if not key:
            status.setText("请在系统设置 → KripiCard 连接中保存 API Key。")
            return
        generation = self.generation
        detail_epoch = self.detail_epoch
        self.job_busy = True
        self.set_busy(self.app_busy)
        status.setText(message)

        system_proxy = self.settings.connection.currentData() == "system"

        def work():
            try:
                with (self.client_factory(key) if self.client_factory else
                      KripiCardClient(key, use_system_proxy=system_proxy)) as client:
                    return task(client)
            except ProviderError as error:
                return error.kind
            except Exception:
                return "response"

        def done(result):
            self.job_busy = False
            self.set_busy(self.app_busy)
            detail_job = status in (self.detail_status, self.transaction_status)
            if generation != self.generation or (detail_job and detail_epoch != self.detail_epoch):
                return
            if isinstance(result, str):
                status.setText(_message(result))
            else:
                finished(result)
            self.set_busy(self.app_busy)

        self.start_job(work, done, message)

    def show_cards(self, cards):
        self.reset_cards()
        self.card_rows = cards
        for i, card in enumerate(cards):
            stamp = parse_time(card.created_at)
            identity = " · ".join(filter(None, (f"•••• {card.last4}" if card.last4 else "", card.expiry)))
            amount = f"US${card.balance.amount:,.2f}" if card.balance.amount is not None else "暂不可用"
            status = card.status.casefold()
            state = CARD_STATUS.get(status, card.status or "—")
            created = stamp.strftime("%Y-%m-%d") if stamp else "—"
            item = QListWidgetItem(f"{i + 1:02d}  {card.name or '虚拟卡'}\n"
                                   f"{identity or '—'}   ·   {state}\n"
                                   f"{amount}   ·   {created}")
            lines = "<br>".join(map(escape, item.text().splitlines()))
            item.setToolTip(f"<qt>{lines}</qt>")
            item.setIcon(self.card_icon)
            item.setSizeHint(QSize(0, 80))
            if status in CARD_COLORS:
                item.setForeground(QColor(CARD_COLORS[status]))
            self.cards.addItem(item)
        active = sum(card.status.casefold() == "active" for card in cards)
        self.set_summary(0, str(len(cards)), f"{active} 张有效")
        self.set_summary(1, str(active), f"占卡片 {active / len(cards):.0%}" if cards else "共 0 张卡片")
        amounts = [card.balance.amount for card in cards if card.balance.amount is not None]
        missing = len(cards) - len(amounts)
        self.set_summary(2, f"US${sum(amounts):,.2f}" if amounts or not cards else "—",
                         f"已知余额小计 · {missing} 张暂不可用" if missing else "全部卡片 · USD")
        self.status.setText("单击卡片行查看详情。" if cards else "账户未返回卡片。")
        self.summary_cancel = Event()
        cancel = self.summary_cancel
        if not cards:
            self.show_spending((0, 0, 0))
            return
        self.set_summary(3, "—", "正在汇总交易记录…")

        def read_spending(client):
            deadline = monotonic() + 25
            amount = count = checked = 0
            now = datetime.now(BEIJING)
            for card in cards:
                if cancel.is_set() or monotonic() >= deadline:
                    break
                try:
                    history = client.transactions(card)
                except ProviderError as error:
                    if error.kind in {"auth", "rate", "redirect", "network", "timeout", "connect_timeout", "read_timeout"}:
                        break
                    continue
                result = monthly_spending((history,), now)
                if result is not None:
                    subtotal, transactions = result
                    amount += subtotal
                    count += transactions
                    checked += 1
            return amount, count, checked

        self.run(read_spending, self.show_spending, "正在汇总本月支出…")

    def set_summary(self, index, value, caption):
        figure, note = self.summary_values[index]
        figure.setText(value)
        note.setText(caption)

    def show_spending(self, result):
        self.status.setText("单击卡片行查看详情。" if self.card_rows else "账户未返回卡片。")
        amount, count, checked = result
        total = len(self.card_rows)
        if total and not checked:
            self.set_summary(3, "—", "交易数据不完整")
        else:
            scope = f" · {checked}/{total} 张卡小计" if checked < total else ""
            self.set_summary(3, f"US${amount:,.2f}", f"{count} 笔成功商户授权{scope} · 北京时间")

    def select_card(self, row):
        if self.app_busy or self.job_busy or not 0 <= row < len(self.card_rows):
            return
        self.detail_epoch += 1
        self.clear_details()
        card = self.selected_card = self.card_rows[row]
        self.detail_stack.setCurrentWidget(self.detail)
        self.brand.setText(card.brand)
        self.card_type.setText(card.card_type if card.card_type.casefold() not in {"", "virtual"} else "虚拟卡")
        self.card_id.setText(card.card_id)
        stamp = parse_time(card.created_at)
        self.created_at.setText(stamp.strftime("%Y-%m-%d %H:%M:%S") + " 北京时间" if stamp else EMPTY)
        self.holder.setText(card.name or EMPTY)
        self.expiry.setText(card.expiry or EMPTY)
        self.card_status.setText(CARD_STATUS.get(card.status.casefold(), card.status or EMPTY))
        self.balance.setText(_balance_display(card.balance))

        def read(client):
            details = history = None
            detail_error = history_error = None
            try:
                details = client.get_card(card, reveal=True)
            except ProviderError as error:
                detail_error = error.kind
            try:
                history = client.transactions(card)
            except ProviderError as error:
                history_error = error.kind
            return details, history, detail_error, history_error

        self.run(read, self.show_card, "正在查看卡片和交易记录…", status=self.detail_status)

    def show_card(self, result):
        details, history, detail_error, history_error = result
        notes = []
        if details is not None:
            card = self.selected_card
            self.expiry.setText(details.expiry or card.expiry or EMPTY)
            number = details.secrets.number
            self.card_number.setText(" ".join(number[i:i + 4] for i in range(0, len(number), 4)) or EMPTY)
            self.cvv.setText(details.secrets.cvv or EMPTY)
            status = details.status or card.status
            self.card_status.setText(CARD_STATUS.get(status.casefold(), status or EMPTY))
            if details.balance.amount is not None:
                self.balance.setText(_balance_display(details.balance))
            if details.secrets_pending:
                notes.append("卡面信息尚未就绪，可稍后刷新卡片列表再查看。")
        elif detail_error:
            notes.append("卡片详情 " + _message(detail_error))
        if history is not None:
            self.show_transactions(history)
            if (details is None or details.balance.amount is None) and history.balance.amount is not None:
                self.balance.setText(_balance_display(history.balance))
        elif history_error:
            self.transaction_status.setText(_message(history_error))
        self.detail_status.setText(" ".join(notes))

    def load_transactions(self):
        card = self.selected_card
        if card is not None:
            self.run(lambda client: client.transactions(card), self.show_transactions,
                     "正在刷新当前卡片的交易…", status=self.transaction_status)

    def show_transactions(self, history):
        self.table.setRowCount(len(history.rows))
        for i, row in enumerate(history.rows):
            amount = f"{row.amount:f} {row.currency}".strip() if row.amount is not None else "—"
            reason = _transaction_reason(row.reason, row.reason_code)
            stamp = parse_time(row.date)
            local_date = stamp.strftime("%Y-%m-%d %H:%M:%S") if stamp else "—"
            for j, value in enumerate((local_date, TRANSACTION_TYPES.get(row.kind.casefold(), row.kind),
                                       row.merchant, amount, TRANSACTION_STATUS.get(row.status, row.status),
                                       reason)):
                item = QTableWidgetItem(value or "—")
                if j == 4 and row.status in TRANSACTION_STATUS:
                    item.setForeground(QColor({"success": "#007440", "pending": "#995400"}.get(row.status, "#b22b36")))
                if j == 2 and value:
                    item.setToolTip(f"<qt>{escape(value)}</qt>")
                elif j == 5 and value:
                    original = row.reason or row.reason_code
                    tooltip = escape(value) if value == original else f"{escape(value)}<br>{escape(original)}"
                    item.setToolTip(f"<qt>{tooltip}</qt>")
                if j == 3:
                    item.setToolTip(amount)
                self.table.setItem(i, j, item)
        self.history_label.setText(f"最近交易 · {len(history.rows)} 条")
        self.transaction_status.setText("接口仅返回部分记录" if history.partial else "")

    def clear_details(self):
        self.selected_card = None
        self.brand.clear()
        for label in (self.card_number, self.cvv, self.holder, self.expiry, self.card_status, self.balance,
                      self.card_id, self.created_at):
            label.setText(EMPTY)
        self.table.setRowCount(0)
        self.history_label.setText("最近交易")
        self.detail_status.clear()
        self.transaction_status.clear()
        self.set_busy(self.app_busy)

    def close_details(self):
        self.detail_epoch += 1
        self.detail_stack.setCurrentIndex(0)
        with QSignalBlocker(self.cards):
            self.cards.setCurrentRow(-1)
        self.clear_details()

    def hideEvent(self, event):
        self.close_details()
        super().hideEvent(event)

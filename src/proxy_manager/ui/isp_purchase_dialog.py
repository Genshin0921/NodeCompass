from PySide6.QtCore import Qt
from .sheets import GlassDialog
from PySide6.QtWidgets import (
    QComboBox, QDialogButtonBox, QFormLayout, QHBoxLayout, QLineEdit, QMessageBox,
    QPushButton, QSpinBox,
)

from proxy_manager.display_labels import purchase_country_label, rental_period_label
from proxy_manager.provider.errors import ProviderError
from proxy_manager.provider.isp_purchase import ISPOrder, ISPQuote
from proxy_manager.services.isp_checkout import CompletedPurchase
from .vps_views import plain


MESSAGES = {
    "order_input": "请选择国家和租期，并填写实际用途。",
    "coupon_rejected": "供应商拒绝了此优惠券。请核对有效期、使用条件，或清空后重新报价。",
    "coupon_no_discount": "这张优惠券没有降低当前订单价格。请换券，或清空后重新报价。",
    "order_target": "供应商未接受该用途。可选用账户已用过的真实用途。",
    "order_rejected": "供应商拒绝了请求，请核对账户权限、选项和库存。",
    "insufficient_balance": "账户余额不足。",
    "quote_changed": "报价已变化，请重新试算并确认金额。",
    "rate_limited": "供应商暂时限制请求，请稍后重试。",
    "timeout": "请求超时，请稍后重试。",
    "transport_error": "无法通过 HTTPS 连接 Proxy-Seller。",
    "order_pending": "有一笔购买结果待核对。请先到 Proxy-Seller 网页检查订单和余额。",
    "order_unknown": "供应商可能已扣款。请先到 Proxy-Seller 网页核对订单和余额，再处理这笔待核对订单。",
    "receipt_mismatch": "供应商返回的扣款金额和确认金额有差异。请核对网页订单和余额。",
    "order_local": "无法保存本地购买记录，请检查应用数据目录。",
}


def _confirm(parent, title, message, action):
    box = QMessageBox(QMessageBox.Icon.Question, title, message, QMessageBox.StandardButton.Cancel, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    proceed = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    return box.clickedButton() is proceed


def _amount(value, currency):
    return f"{value:f} {currency}"


class ISPPurchaseDialog(GlassDialog):
    def __init__(self, parent, checkout, start_job, audit):
        super().__init__(parent, "购买 Proxyseller ISP 代理", "购买", 490)
        self.checkout, self.start_job, self.audit = checkout, start_job, audit
        self.pending = checkout.pending.exists()
        self.busy = False
        self.ready = False
        self.approved = None
        self.receipt = None
        self.country = QComboBox()
        self.period = QComboBox()
        self.quantity = QSpinBox()
        self.quantity.setRange(1, 99999)
        self.target = QComboBox()
        self.target.setEditable(True)
        self.target.lineEdit().setMaxLength(120)
        self.target.lineEdit().setPlaceholderText("选择已有用途，或填写真实用途")
        self.coupon = QLineEdit(placeholderText="选填")
        self.coupon.setMaxLength(120)
        coupon_row = QHBoxLayout()
        coupon_row.addWidget(self.coupon, 1)
        self.apply_coupon = QPushButton("应用优惠券")
        coupon_row.addWidget(self.apply_coupon)
        form = QFormLayout()
        form.addRow("国家", self.country)
        form.addRow("租期", self.period)
        form.addRow("数量", self.quantity)
        form.addRow("用途", self.target)
        form.addRow("支付方式", plain("账户余额"))
        form.addRow("优惠券", coupon_row)
        self.quote_label = plain()
        self.quote_label.setWordWrap(True)
        self.status = plain()
        self.status.setWordWrap(True)
        self.check = QPushButton("获取报价")
        self.buy = QPushButton("确认购买并扣款")
        self.resolve = QPushButton("我已在网页核对订单")
        self.sync = QPushButton("同步已分配代理")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.close_button = buttons.button(QDialogButtonBox.StandardButton.Close)
        self.close_button.setText("关闭")
        buttons.rejected.connect(self.reject)
        actions = QHBoxLayout()
        for button in (self.check, self.buy):
            actions.addWidget(button)
        actions.addStretch()
        layout = self.body
        self.last_order_note = plain()
        self.last_order_note.setWordWrap(True)
        self.last_order_note.hide()
        layout.addWidget(self.last_order_note)
        layout.addLayout(form)
        self.quote_label.setProperty("role", "reading")
        layout.addWidget(self.quote_label)
        layout.addWidget(self.status)
        self.footer.addWidget(self.resolve)
        self.footer.addWidget(self.sync)
        self.footer.addLayout(actions)
        actions.addWidget(buttons)

        self.check.clicked.connect(self.load_quote)
        self.apply_coupon.clicked.connect(self.load_coupon)
        self.buy.clicked.connect(self.confirm_purchase)
        self.resolve.clicked.connect(self.resolve_purchase)
        self.sync.clicked.connect(self.accept)
        self.country.currentIndexChanged.connect(self.invalidate_quote)
        self.period.currentIndexChanged.connect(self.invalidate_quote)
        self.quantity.valueChanged.connect(self.invalidate_quote)
        self.target.currentTextChanged.connect(self.invalidate_quote)
        self.coupon.textChanged.connect(self.invalidate_quote)
        self.update_buttons()
        self.finish_design(self.buy)

    def load(self):
        if self.pending:
            self.status.setText(MESSAGES["order_pending"])
            return
        self.run(lambda: (self.checkout.catalog(), self.checkout.last_order()), self.show_catalog,
                 "正在读取购买选项…")

    def run(self, action, finished, text, *, paid=False):
        if self.busy:
            return
        self.status.setText(text)
        self.busy = True
        self.update_buttons()

        def work():
            try:
                return action()
            except ProviderError as error:
                return error.kind
            except Exception:
                return "order_unknown" if paid else "invalid_response"

        def done(result):
            self.busy = False
            self.pending = self.checkout.pending.exists()
            finished(result)
            self.update_buttons()

        self.start_job(work, done, text)

    def show_catalog(self, result):
        if isinstance(result, str):
            self.show_error(result)
            return
        catalog, last_order = result
        self.country.clear()
        self.period.clear()
        self.target.clear()
        self.country.addItem("请选择国家", None)
        for code, label in catalog.countries:
            self.country.addItem(purchase_country_label(code, label), code)
        self.period.addItem("请选择租期", None)
        for code, label in catalog.periods:
            self.period.addItem(rental_period_label(code, label), code)
        self.target.addItems(catalog.targets)
        self.target.setCurrentIndex(-1)
        self.ready = True
        self.status.setText("新用途可能需要供应商审核后才分配代理。")
        self.last_order_note.setVisible(last_order is not None)
        if last_order is not None:
            self.restore_order(last_order)

    def restore_order(self, order):
        country_index = self.country.findData(order.country)
        period_index = self.period.findData(order.period)
        self.country.setCurrentIndex(max(0, country_index))
        self.period.setCurrentIndex(max(0, period_index))
        self.target.setEditText(order.target)
        self.coupon.setText(order.coupon)
        country = self.country.itemText(country_index) if country_index >= 0 else purchase_country_label(order.country)
        period = self.period.itemText(period_index) if period_index >= 0 else rental_period_label(order.period)
        self.last_order_note.setText(
            f"上次购买成功  {country} · {period} · {order.target} · "
            + ("已带出优惠券" if order.coupon else "未用优惠券")
        )
        self.status.setText(
            "上次的国家或租期当前不可选，请重新选择后获取报价。"
            if country_index < 0 or period_index < 0 else "已带出上次购买选项，请重新获取报价。"
        )

    def order(self):
        if not self.country.currentData() or not self.period.currentData():
            raise ProviderError("order_input")
        order = ISPOrder(self.country.currentData(), self.period.currentData(), self.quantity.value(),
                         self.target.currentText().strip(), self.coupon.text().strip())
        order.payload()
        return order

    def invalidate_quote(self):
        if self.approved is not None:
            self.approved = None
            self.quote_label.clear()
            self.status.setText("订单选项已更改，请重新获取报价。")
        self.update_buttons()

    def load_coupon(self):
        if not self.coupon.text().strip():
            self.coupon.setFocus()
            self.status.setText("请输入优惠券。")
            return
        self.load_quote()

    def load_quote(self):
        if not self.check.isEnabled():
            return
        self.invalidate_quote()
        try:
            order = self.order()
        except ProviderError as error:
            self.show_error(error.kind)
            return
        self.run(lambda: self.checkout.quote(order), lambda result: self.show_quote(order, result), "正在试算优惠和应付金额…")

    def show_quote(self, order, result):
        if not isinstance(result, ISPQuote):
            self.show_error(result)
            return
        self.approved = (order, result)
        currency = result.currency
        rows = [
            f"未用券金额  {_amount(result.base_total, currency)}",
            f"优惠  {_amount(result.coupon_savings, currency)}",
            f"应付  {_amount(result.total, currency)}",
            f"当前余额  {_amount(result.balance, currency)}",
        ]
        self.quote_label.setText("\n".join(rows))
        if result.balance < result.total:
            self.show_error("insufficient_balance")
        elif result.warning:
            self.status.setText("供应商对此报价附有提示，请先在网页核对报价和购买条件。")
        else:
            self.status.setText("报价已更新。确认购买前会再核对金额。")

    def confirm_purchase(self):
        if not self.buy.isEnabled():
            return
        order, quote = self.approved
        accepted = _confirm(
            self, "确认余额扣款",
            f"{self.country.currentText()} · {self.period.currentText()} · {order.quantity} 个 ISP 代理\n"
            f"用途  {order.target}\n"
            f"优惠  {_amount(quote.coupon_savings, quote.currency)}\n"
            f"应付  {_amount(quote.total, quote.currency)}\n"
            f"余额  {_amount(quote.balance, quote.currency)}",
            "确认扣款",
        )
        if accepted:
            self.approved = None
            self.run(lambda: self.checkout.checkout(order, quote), self.show_receipt, "正在复核报价并提交订单…", paid=True)

    def show_receipt(self, result):
        if isinstance(result, CompletedPurchase):
            self.receipt = result.receipt
            self.audit("success")
            text = f"订单 {self.receipt.order_id} 已提交。供应商分配 IP 后，可同步到代理列表。"
            if not result.remembered:
                text += " 本机未能保存本次购买选项。"
            self.status.setText(text)
            return
        self.approved = None
        self.quote_label.clear()
        self.audit("unknown" if self.pending else "failed")
        self.show_error(result)

    def resolve_purchase(self):
        if not self.pending or self.busy:
            return
        if not _confirm(self, "解除购买暂停",
                        "请确认你已在 Proxy-Seller 网页核对最近订单和账户余额。解除暂停会允许再次下单。",
                        "已核对，解除暂停"):
            return
        try:
            self.checkout.clear_pending()
        except ProviderError as error:
            self.show_error(error.kind)
            return
        self.pending = False
        self.update_buttons()
        self.load()

    def show_error(self, kind):
        self.status.setText(MESSAGES.get(kind, "供应商响应无法确认，请检查网页或稍后重试。"))

    def update_buttons(self):
        can_edit = self.ready and not self.busy and not self.pending and self.receipt is None
        for field in (self.country, self.period, self.quantity, self.target, self.coupon):
            field.setEnabled(can_edit)
        self.check.setEnabled(can_edit)
        self.apply_coupon.setEnabled(can_edit)
        self.buy.setEnabled(can_edit and self.approved is not None
                            and self.approved[1].balance >= self.approved[1].total
                            and not self.approved[1].warning)
        self.resolve.setVisible(self.pending and not self.busy)
        self.sync.setVisible(self.receipt is not None)
        self.close_button.setEnabled(not self.busy)

    def reject(self):
        if not self.busy:
            super().reject()

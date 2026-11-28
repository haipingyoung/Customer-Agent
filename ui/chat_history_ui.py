"""跨平台聚合聊天记录。"""
import html
import time

from PyQt6.QtCore import Qt, QTimer, QObject, QRunnable, QThreadPool, pyqtSignal, QSize
from PyQt6.QtWidgets import (QWidget, QFrame, QHBoxLayout, QVBoxLayout, QLabel, QListWidget,
                             QListWidgetItem, QTextBrowser, QSplitter)
from qfluentwidgets import ComboBox, PushButton

from service.chat_history import ChatHistoryService, platform_label
from service.chat_order_status import OrderState, query_order_state


def display_content(content, kind):
    labels = {"image": "图片", "video": "视频", "emotion": "表情", "goods_card": "商品卡片", "goods_inquiry": "商品咨询", "goods_spec": "商品规格", "order_info": "订单信息"}
    if kind in {"image", "video", "emotion"}:
        return f"[{labels[kind]}]"
    if kind in labels:
        return f"[{labels[kind]}] {content}"
    return content


class _OrderSignals(QObject):
    finished = pyqtSignal(object, object)


class _OrderWorker(QRunnable):
    def __init__(self, key, manager):
        super().__init__()
        self.key = key
        self.manager = manager
        self.signals = _OrderSignals()

    def run(self):
        try:
            result = query_order_state(self.key, self.manager)
        except Exception:
            result = OrderState("unknown", "订单查询失败，请稍后重试")
        self.signals.finished.emit(self.key, result)


class ChatHistoryUI(QWidget):
    ORDER_CACHE_SECONDS = 300

    def __init__(self, parent=None, service=None):
        super().__init__(parent)
        self.setObjectName("ChatHistoryUI")
        self.service = service or ChatHistoryService()
        self._shops = []
        self._platform_names = {}
        self._order_cache = {}
        self._order_workers = {}
        self._list_signature = None
        self._filter_signature = None
        self._rendered_key = None
        self._rendered_messages = None
        self._build_ui()
        self.timer = QTimer(self)
        self.timer.setInterval(5000)
        self.timer.timeout.connect(self._refresh_if_visible)
        self.timer.start()
        self.refresh()

    def _build_ui(self):
        self.setStyleSheet("""
            QWidget#ChatHistoryUI { background: #f3f6f7; color: #23343c; font-family: 'Microsoft YaHei UI'; }
            QLabel { color: #263b43; }
            QLabel#pageTitle { font-size: 23px; font-weight: 700; color: #172f37; }
            QLabel#muted { color: #778d94; font-size: 12px; }
            QLabel#sectionTitle { font-size: 15px; font-weight: 700; color: #243e46; }
            QLabel#customerTitle { font-size: 18px; font-weight: 700; color: #203a42; }
            QLabel#fieldLabel { font-size: 12px; font-weight: 600; color: #687e85; }
            QFrame#surface { background: #ffffff; border: 1px solid #e0e9eb; border-radius: 10px; }
            QFrame#orderPanel { background: #f1f8f7; border: 1px solid #dbece8; border-radius: 8px; }
            QListWidget#conversations { background: #ffffff; border: none; outline: 0; }
            QListWidget#conversations::item { border: none; border-bottom: 1px solid #eef3f3; }
            QListWidget#conversations::item:selected { background: #e6f4f2; }
            QListWidget#conversations::item:hover:!selected { background: #f5f9f9; }
            QTextBrowser#messages { background: #f7fafb; border: none; border-top: 1px solid #edf2f3; }
            QSplitter::handle { background: transparent; }
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(14)
        heading = QHBoxLayout()
        heading_text = QVBoxLayout()
        heading_text.setSpacing(3)
        page_title = QLabel("聊天记录")
        page_title.setObjectName("pageTitle")
        heading_text.addWidget(page_title)
        subtitle = QLabel("集中查看各平台的客户会话与订单状态")
        subtitle.setObjectName("muted")
        heading_text.addWidget(subtitle)
        heading.addLayout(heading_text)
        heading.addStretch()
        self.refresh_button = PushButton("刷新记录")
        heading.addWidget(self.refresh_button)
        root.addLayout(heading)

        filter_box = QFrame()
        filter_box.setObjectName("surface")
        filters = QHBoxLayout(filter_box)
        filters.setContentsMargins(16, 11, 16, 11)
        filters.setSpacing(10)
        platform_text = QLabel("平台")
        platform_text.setObjectName("fieldLabel")
        filters.addWidget(platform_text)
        self.platform_combo = ComboBox()
        self.platform_combo.setMinimumWidth(150)
        filters.addWidget(self.platform_combo)
        filters.addSpacing(12)
        shop_text = QLabel("店铺")
        shop_text.setObjectName("fieldLabel")
        filters.addWidget(shop_text)
        self.shop_combo = ComboBox()
        self.shop_combo.setMinimumWidth(260)
        filters.addWidget(self.shop_combo)
        filters.addStretch()
        self.filter_hint = QLabel("与账号管理同步")
        self.filter_hint.setObjectName("muted")
        filters.addWidget(self.filter_hint)
        root.addWidget(filter_box)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(12)
        list_panel = QFrame()
        list_panel.setObjectName("surface")
        list_layout = QVBoxLayout(list_panel)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(0)
        list_header = QHBoxLayout()
        list_header.setContentsMargins(17, 16, 17, 12)
        title = QLabel("会话")
        title.setObjectName("sectionTitle")
        list_header.addWidget(title)
        list_header.addStretch()
        self.count_label = QLabel("0 个会话")
        self.count_label.setObjectName("muted")
        list_header.addWidget(self.count_label)
        list_layout.addLayout(list_header)
        self.conversation_list = QListWidget()
        self.conversation_list.setObjectName("conversations")
        self.conversation_list.setMinimumWidth(315)
        self.conversation_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        list_layout.addWidget(self.conversation_list)
        splitter.addWidget(list_panel)

        right = QFrame()
        right.setObjectName("surface")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        detail_header = QVBoxLayout()
        detail_header.setContentsMargins(22, 16, 22, 14)
        detail_header.setSpacing(5)
        self.title = QLabel("选择一个会话")
        self.title.setObjectName("customerTitle")
        self.title.setWordWrap(True)
        detail_header.addWidget(self.title)
        self.details_label = QLabel("查看客户消息和店铺信息")
        self.details_label.setObjectName("muted")
        self.details_label.setWordWrap(True)
        detail_header.addWidget(self.details_label)
        right_layout.addLayout(detail_header)

        order_wrap = QHBoxLayout()
        order_wrap.setContentsMargins(20, 0, 20, 14)
        self.order_panel = QFrame()
        self.order_panel.setObjectName("orderPanel")
        order_layout = QHBoxLayout(self.order_panel)
        order_layout.setContentsMargins(14, 10, 14, 10)
        order_text = QVBoxLayout()
        order_text.setSpacing(3)
        self.order_label = QLabel("下单状态  待查询")
        self.order_label.setStyleSheet("font-weight: 700; color: #486b70;")
        self.order_detail = QLabel("选择会话后查询")
        self.order_detail.setObjectName("muted")
        self.order_detail.setWordWrap(True)
        order_text.addWidget(self.order_label)
        order_text.addWidget(self.order_detail)
        order_layout.addLayout(order_text, 1)
        self.order_refresh_button = PushButton("重新查询")
        self.order_refresh_button.setEnabled(False)
        order_layout.addWidget(self.order_refresh_button)
        order_wrap.addWidget(self.order_panel)
        right_layout.addLayout(order_wrap)
        self.messages_view = QTextBrowser()
        self.messages_view.setObjectName("messages")
        self.messages_view.setOpenExternalLinks(False)
        self.messages_view.document().setDocumentMargin(22)
        right_layout.addWidget(self.messages_view, 1)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([355, 800])
        root.addWidget(splitter, 1)

        self.platform_combo.currentIndexChanged.connect(self._platform_changed)
        self.shop_combo.currentIndexChanged.connect(self.refresh_conversations)
        self.conversation_list.currentItemChanged.connect(self._show_conversation)
        self.refresh_button.clicked.connect(self.refresh)
        self.order_refresh_button.clicked.connect(lambda: self._request_order(force=True))

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def _refresh_if_visible(self):
        if self.isVisible():
            self.refresh()

    def _name(self, channel):
        return self._platform_names.get(channel, platform_label(channel))

    def _shop_label(self, channel, shop_id, name):
        return f"{self._name(channel)}  /  {name or '未命名店铺'}（{shop_id}）"

    def refresh(self):
        platform = self.platform_combo.currentData()
        shop = self.shop_combo.currentData()
        self._shops = self.service.shops()
        self._platform_names = self.service.platform_names()
        signature = (tuple(tuple(row) for row in self._shops), tuple(sorted(self._platform_names.items())))
        if signature != self._filter_signature:
            self._filter_signature = signature
            self.platform_combo.blockSignals(True)
            self.platform_combo.clear()
            self.platform_combo.addItem("所有平台")
            self.platform_combo.setItemData(0, None)
            for channel in sorted({row[0] for row in self._shops}, key=self._name):
                self.platform_combo.addItem(self._name(channel))
                self.platform_combo.setItemData(self.platform_combo.count() - 1, channel)
            index = self.platform_combo.findData(platform)
            self.platform_combo.setCurrentIndex(max(index, 0))
            self.platform_combo.blockSignals(False)
            self._fill_shops(shop)
        self.refresh_conversations()

    def _fill_shops(self, selected=None):
        channel = self.platform_combo.currentData()
        self.shop_combo.blockSignals(True)
        self.shop_combo.clear()
        self.shop_combo.addItem("所有店铺")
        self.shop_combo.setItemData(0, None)
        for platform, shop_id, name in self._shops:
            if channel and channel != platform:
                continue
            self.shop_combo.addItem(self._shop_label(platform, shop_id, name))
            self.shop_combo.setItemData(self.shop_combo.count() - 1, (platform, shop_id))
        index = self.shop_combo.findData(selected)
        self.shop_combo.setCurrentIndex(max(index, 0))
        self.shop_combo.blockSignals(False)

    def _platform_changed(self, index):
        self._fill_shops()
        self.refresh_conversations()

    def _conversation_widget(self, row):
        key = row["key"]
        card = QWidget()
        card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        card.setStyleSheet("background: transparent; border: none;")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(11)
        avatar = QLabel((row["customer_name"] or "客")[:1].upper())
        avatar.setFixedSize(36, 36)
        avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        avatar.setStyleSheet("background:#dcefeb; color:#236f6d; font-size:15px; font-weight:700; border-radius:18px;")
        layout.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)
        content = QVBoxLayout()
        content.setSpacing(4)
        top = QHBoxLayout()
        name = QLabel(row["customer_name"][:20])
        name.setStyleSheet("font-size:13px; font-weight:700; color:#253d43;")
        top.addWidget(name, 1)
        date = QLabel(row["timestamp"].strftime("%m-%d %H:%M"))
        date.setStyleSheet("font-size:11px; color:#84999e;")
        top.addWidget(date)
        content.addLayout(top)
        shop = QLabel(self._shop_label(key[0], key[1], row["shop_name"]))
        shop.setStyleSheet("font-size:11px; color:#39777a;")
        content.addWidget(shop)
        preview = display_content(row["content"], row["message_type"]).replace("\n", " ")[:35]
        last = QLabel(preview)
        last.setStyleSheet("font-size:12px; color:#85969a;")
        content.addWidget(last)
        layout.addLayout(content, 1)
        return card

    def refresh_conversations(self, *args):
        selected = self.conversation_list.currentItem()
        selected_key = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        shop = self.shop_combo.currentData()
        channel = shop[0] if shop else self.platform_combo.currentData()
        conversations = self.service.conversations(channel, shop[1] if shop else None)
        self.count_label.setText(f"{len(conversations)} 个会话")
        signature = (tuple((r["key"], r["customer_name"], r["shop_name"], r["content"], r["message_type"], r["timestamp"]) for r in conversations), tuple(sorted(self._platform_names.items())))
        if signature != self._list_signature:
            self._list_signature = signature
            self.conversation_list.blockSignals(True)
            self.conversation_list.clear()
            selected_item = None
            for row in conversations:
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, row["key"])
                item.setData(Qt.ItemDataRole.UserRole + 1, row)
                item.setSizeHint(QSize(300, 88))
                self.conversation_list.addItem(item)
                self.conversation_list.setItemWidget(item, self._conversation_widget(row))
                if row["key"] == selected_key:
                    selected_item = item
            if selected_item is None and self.conversation_list.count():
                selected_item = self.conversation_list.item(0)
            self.conversation_list.setCurrentItem(selected_item)
            self.conversation_list.blockSignals(False)
        self._show_conversation(self.conversation_list.currentItem(), None)

    def _show_conversation(self, current, previous):
        if current is None:
            self._rendered_key = None
            self._rendered_messages = None
            self.title.setText("暂无聊天记录" if not self.conversation_list.count() else "选择一个会话")
            self.details_label.setText("启动自动回复后，新接收和发送的消息会显示在这里")
            self.messages_view.clear()
            self.order_label.setText("下单状态  待查询")
            self.order_detail.setText("选择会话后查询")
            self.order_refresh_button.setEnabled(False)
            return
        key = current.data(Qt.ItemDataRole.UserRole)
        row = current.data(Qt.ItemDataRole.UserRole + 1)
        self.title.setText(row["customer_name"])
        self.details_label.setText(f'{self._shop_label(key[0], key[1], row["shop_name"])}    客户 ID：{key[3]}    账号 ID：{key[2]}')
        self.order_refresh_button.setEnabled(True)
        messages = self.service.messages(key)
        changed_conversation = key != self._rendered_key
        if changed_conversation or messages != self._rendered_messages:
            self._render_messages(messages, changed_conversation)
            self._rendered_key = key
            self._rendered_messages = messages
        if self.isVisible():
            self._request_order()
        elif changed_conversation:
            self.order_label.setText("下单状态  待查询")
            self.order_detail.setText("打开页面后自动查询")

    def _render_messages(self, messages, changed_conversation):
        parts = []
        for msg in messages:
            outgoing = msg["direction"] == "out"
            label = "客服" if outgoing else "客户"
            value = html.escape(display_content(msg["content"], msg["message_type"])).replace("\n", "<br>")
            align = "right" if outgoing else "left"
            background = "#d8efeb" if outgoing else "#ffffff"
            parts.append(f'<p align="{align}" style="color:#8a9ca1; font-size:11px; margin-top:14px;">{label}　{msg["timestamp"]:%Y-%m-%d %H:%M:%S}</p><table align="{align}" width="75%" cellspacing="0" cellpadding="10"><tr><td bgcolor="{background}" style="color:#263e44;">{value}</td></tr></table>')
        bar = self.messages_view.verticalScrollBar()
        previous = bar.value()
        was_bottom = previous >= bar.maximum() - 5
        self.messages_view.setHtml("".join(parts))
        bar.setValue(bar.maximum() if changed_conversation or was_bottom else previous)

    def _request_order(self, force=False):
        item = self.conversation_list.currentItem()
        if not item:
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        cached = self._order_cache.get(key)
        if cached and not force and time.monotonic() - cached[0] < self.ORDER_CACHE_SECONDS:
            self._display_order(cached[1])
            return
        if key in self._order_workers:
            self.order_label.setText("下单状态  查询中")
            self.order_detail.setText("正在获取平台订单信息")
            return
        self.order_label.setText("下单状态  查询中")
        self.order_detail.setText("正在获取平台订单信息")
        worker = _OrderWorker(key, getattr(self.service, "manager", None))
        self._order_workers[key] = worker
        worker.signals.finished.connect(self._order_finished)
        QThreadPool.globalInstance().start(worker)

    def _order_finished(self, key, result):
        self._order_workers.pop(key, None)
        self._order_cache[key] = (time.monotonic(), result)
        item = self.conversation_list.currentItem()
        if item and item.data(Qt.ItemDataRole.UserRole) == key:
            self._display_order(result)

    def _display_order(self, result):
        labels = {"ordered": ("已下单", "#197968"), "none": ("暂无订单", "#687e85"), "unknown": ("待核实", "#ac7427")}
        label, color = labels.get(result.state, labels["unknown"])
        self.order_label.setText(f"下单状态  {label}")
        self.order_label.setStyleSheet(f"font-weight: 700; color: {color};")
        suffix = f'  ·  {result.checked_at:%H:%M} 查询' if result.checked_at else ""
        self.order_detail.setText(result.detail + suffix)

import os
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt

from bridge.context import ChannelType, Context, ContextType
from database.db_manager import DatabaseManager
from service.chat_history import ChatHistoryService
from ui.chat_history_ui import ChatHistoryUI

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_app = None


@pytest.fixture
def history(tmp_path):
    db = DatabaseManager(str(tmp_path / "test.db"))
    db.add_channel("douyin", "抖音")
    db.add_shop("pinduoduo", "same", "同名店铺", "")
    db.add_shop("douyin", "same", "同名店铺", "")
    db.add_account("pinduoduo", "same", "account", "客服", "")
    db.add_account("douyin", "same", "account", "客服", "")
    service = ChatHistoryService(db)
    yield service
    db.dispose()


def context(channel, message_id, text, timestamp, *, customer="customer", to_uid="", nickname="小王"):
    return Context.create_pinduoduo_context(
        channel_type=channel, content=text, msg_id=message_id, shop_id="same", user_id="account",
        from_uid=customer, to_uid=to_uid, nickname=nickname, shop_name="同名店铺",
        timestamp=str(timestamp), user_msg_type=ContextType.TEXT,
    )


def test_aggregation_is_sorted_scoped_and_deduplicated(history):
    a = context(ChannelType.PINDUODUO, "1", "你好", 1700000000)
    b = context(ChannelType.DOUYIN, "1", "抖音", 1700000001)
    assert history.record(a, "in")
    assert not history.record(a, "in")
    assert history.record(b, "in")
    # A different customer and account/platform remain independent.
    assert history.record(context(ChannelType.PINDUODUO, "2", "另一个", 1700000002, customer="other"), "in")
    rows = history.conversations()
    assert [x["content"] for x in rows] == ["另一个", "抖音", "你好"]
    assert len(history.conversations("douyin", "same")) == 1
    assert len(history.conversations("pinduoduo", "same")) == 2
    assert history.messages(rows[-1]["key"])[0]["content"] == "你好"


def test_pdd_merchant_uses_recipient_for_conversation(history):
    assert history.record(context(ChannelType.PINDUODUO, "1", "问", 1700000000), "in")
    assert history.record(context(ChannelType.PINDUODUO, "2", "答", 1700000001, customer="merchant", to_uid="customer"), "out")
    rows = history.conversations()
    assert len(rows) == 1
    assert [m["content"] for m in history.messages(rows[0]["key"])] == ["问", "答"]


def test_window_filters_and_shows_history(history):
    global _app
    _app = QApplication.instance() or QApplication([])
    history.record(context(ChannelType.PINDUODUO, "1", "拼多多内容", 1700000000), "in")
    history.record(context(ChannelType.DOUYIN, "1", "抖音内容", 1700000001), "in")
    view = ChatHistoryUI(service=history)
    try:
        assert view.platform_combo.currentText() == "所有平台"
        assert view.shop_combo.currentText() == "所有店铺"
        assert view.conversation_list.count() == 2
        labels = [view.shop_combo.itemText(i) for i in range(view.shop_combo.count())]
        assert any("拼多多" in label and "同名店铺" in label for label in labels)
        assert any("抖音" in label and "同名店铺" in label for label in labels)
        view.platform_combo.setCurrentIndex(view.platform_combo.findData("douyin"))
        assert view.conversation_list.count() == 1
        view.conversation_list.setCurrentRow(0)
        assert "抖音内容" in view.messages_view.toPlainText()
        view.platform_combo.setCurrentIndex(0)
        view.shop_combo.setCurrentIndex(view.shop_combo.findData(("pinduoduo", "same")))
        assert view.conversation_list.count() == 1
        view.conversation_list.setCurrentRow(0)
        assert "拼多多内容" in view.messages_view.toPlainText()
    finally:
        view.close()


def test_only_successful_sent_reply_is_archived(monkeypatch):
    import asyncio
    from unittest.mock import Mock
    from Message.handlers.ai_handler import AIReplyHandler
    import bridge.sender
    import service.chat_history

    saved = Mock()
    sender = Mock()
    monkeypatch.setattr(bridge.sender, "get_sender", lambda channel: sender)
    monkeypatch.setattr(service.chat_history, "archive_context", saved)
    handler = AIReplyHandler(bot=Mock())
    ctx = context(ChannelType.DOUYIN, "1", "问题", 1700000000)
    metadata = {"shop_id": "same", "user_id": "account", "from_uid": "customer"}
    sender.send_text.return_value = {"success": False}
    assert not asyncio.run(handler._send_reply(ctx, "您好", metadata))
    saved.assert_not_called()
    sender.send_text.return_value = {"success": True}
    assert asyncio.run(handler._send_reply(ctx, "您好", metadata))
    saved.assert_called_once_with(ctx, "out", content="您好", source="sent")


def test_timestamp_formats_and_missing_customer_are_handled(history):
    from datetime import datetime
    from service.chat_history import _timestamp
    assert _timestamp("1700000000") == _timestamp("1700000000000") == _timestamp("1700000000000000")
    assert not history.record(context(ChannelType.DOUYIN, "1", "消息", 1700000000, customer=""), "in")
    assert history.conversations() == []


def test_knowledge_shop_query_includes_platform_after_session_closed(history):
    from database.knowledge_service import KnowledgeService
    from service.chat_history import shop_label
    knowledge = KnowledgeService.__new__(KnowledgeService)
    knowledge.session_factory = history.manager.Session
    shops = knowledge.get_all_shops()
    labels = [shop_label(shop.channel.channel_name, shop.shop_name, shop.shop_id) for shop in shops]
    assert len(labels) == 2
    assert any("拼多多" in label for label in labels)
    assert any("抖音" in label for label in labels)


def test_filters_follow_account_management_and_channel_changes(history):
    global _app
    _app = QApplication.instance() or QApplication([])
    view = ChatHistoryUI(service=history)
    try:
        db = history.manager
        db.add_channel("future_market", "未来平台")
        db.add_shop("future_market", "f1", "同名店铺", "")
        view.refresh()
        assert view.platform_combo.findData("future_market") == -1
        db.add_account("future_market", "f1", "a", "客服", "")
        view.refresh()
        index = view.platform_combo.findData("future_market")
        assert index >= 0 and view.platform_combo.itemText(index) == "未来平台"
        view.platform_combo.setCurrentIndex(index)
        assert view.shop_combo.findData(("future_market", "f1")) >= 0
        db.update_shop_info("future_market", "f1", shop_name="新店名")
        view.refresh()
        assert "新店名" in view.shop_combo.itemText(view.shop_combo.findData(("future_market", "f1")))
        db.delete_account("future_market", "f1", "a")
        view.refresh()
        assert view.platform_combo.findData("future_market") == -1
        assert view.platform_combo.currentData() is None
    finally:
        view.close()


def test_order_status_queries_are_scoped_and_never_assume_unknown_is_empty(monkeypatch):
    from unittest.mock import Mock
    from service.chat_order_status import query_order_state
    from Channel.pinduoduo.utils.API import order_query
    manager = Mock()
    manager.get_account.return_value = {"user_id": "merchant"}
    api = Mock()
    factory = Mock(return_value=api)
    monkeypatch.setattr(order_query, "OrderQuery", factory)
    key = ("pinduoduo", "shop-1", "merchant", "12345")
    api.get_buyer_orders_by_uid.return_value = {"success": True, "orders": [{"order_status_desc": "待发货"}], "total": 1}
    state = query_order_state(key, manager)
    assert state.state == "ordered" and "待发货" in state.detail
    factory.assert_called_once_with(shop_id="shop-1", user_id="merchant")
    api.get_buyer_orders_by_uid.assert_called_once_with("12345", page=1, page_size=10, show_history=True)
    api.get_buyer_orders_by_uid.return_value = {"success": True, "orders": [], "total": 0}
    assert query_order_state(key, manager).state == "none"
    for response in ({"success": False}, {"success": True}, {"success": True, "orders": [], "total": 2}):
        api.get_buyer_orders_by_uid.return_value = response
        assert query_order_state(key, manager).state == "unknown"
    assert query_order_state(("douyin", "shop-1", "merchant", "12345"), manager).state == "unknown"
    assert query_order_state(("future_market", "shop-1", "merchant", "12345"), manager).state == "unknown"
    assert query_order_state(("pinduoduo", "shop-1", "merchant", "invalid"), manager).state == "unknown"


def test_order_result_from_previous_selection_cannot_replace_current(history):
    global _app
    _app = QApplication.instance() or QApplication([])
    from service.chat_order_status import OrderState
    history.record(context(ChannelType.PINDUODUO, "1", "拼多多", 1700000000), "in")
    history.record(context(ChannelType.DOUYIN, "1", "抖音", 1700000001), "in")
    view = ChatHistoryUI(service=history)
    try:
        current = view.conversation_list.currentItem().data(Qt.ItemDataRole.UserRole)
        other = view.conversation_list.item(1).data(Qt.ItemDataRole.UserRole)
        assert current != other
        view._display_order(OrderState("unknown", "当前客户"))
        view._order_finished(other, OrderState("ordered", "其他客户"))
        assert "当前客户" in view.order_detail.text()
        assert "已下单" not in view.order_label.text()
    finally:
        view.close()


def test_selected_customer_order_is_queried_in_background(history, monkeypatch):
    global _app
    import time
    import ui.chat_history_ui as chat_ui
    from service.chat_order_status import OrderState
    _app = QApplication.instance() or QApplication([])
    calls = []
    def query(key, manager):
        calls.append(key)
        return OrderState("ordered", "查询到 1 笔订单 · 待发货")
    monkeypatch.setattr(chat_ui, "query_order_state", query)
    history.record(context(ChannelType.PINDUODUO, "1", "你好", 1700000000, customer="12345"), "in")
    view = ChatHistoryUI(service=history)
    view.show()
    try:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and "已下单" not in view.order_label.text():
            _app.processEvents()
            time.sleep(0.01)
        assert "已下单" in view.order_label.text()
        assert "待发货" in view.order_detail.text()
        assert calls == [("pinduoduo", "same", "account", "12345")]
        view.refresh()
        _app.processEvents()
        assert len(calls) == 1  # routine refresh uses the cached result
    finally:
        view.close()

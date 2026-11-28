"""按会话身份查询订单，未知状态绝不当成未下单。"""
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class OrderState:
    state: str
    detail: str
    checked_at: datetime | None = None


def query_order_state(key, manager=None):
    channel, shop_id, account_id, customer_id = key
    if channel == "douyin":
        return OrderState("unknown", "抖音暂不能可靠关联客户与订单，请在平台核实")
    if channel != "pinduoduo":
        return OrderState("unknown", "该平台的订单查询尚未接入")
    if not str(customer_id).isdigit():
        return OrderState("unknown", "客户 ID 无法用于订单查询，请在平台核实")
    try:
        if manager is None:
            from database.db_manager import get_db_manager
            manager = get_db_manager()
        if not manager.get_account(channel, shop_id, account_id):
            return OrderState("unknown", "账号已移除或不可用，无法查询订单")
        from Channel.pinduoduo.utils.API.order_query import OrderQuery
        result = OrderQuery(shop_id=shop_id, user_id=account_id).get_buyer_orders_by_uid(
            customer_id, page=1, page_size=10, show_history=True
        )
        checked = datetime.now()
        if not isinstance(result, dict) or result.get("success") is not True:
            return OrderState("unknown", "订单查询失败，请检查账号登录状态后重试", checked)
        orders = result.get("orders")
        if not isinstance(orders, list):
            return OrderState("unknown", "平台返回的订单数据不完整", checked)
        total_value = result.get("total")
        try:
            total = int(total_value) if total_value is not None else len(orders)
        except (TypeError, ValueError):
            return OrderState("unknown", "平台返回的订单数量无法确认", checked)
        if total < 0 or (total > 0 and not orders):
            return OrderState("unknown", "平台返回的订单数据不完整", checked)
        if total or orders:
            statuses = list(dict.fromkeys(str(order.get("order_status_desc") or "").strip()
                                          for order in orders if isinstance(order, dict)))
            statuses = [status for status in statuses if status and status != "未知状态"]
            detail = f"查询到 {max(total, len(orders))} 笔订单（含历史订单）"
            if statuses:
                detail += " · " + "、".join(statuses[:3])
            return OrderState("ordered", detail, checked)
        return OrderState("none", "平台未查询到该客户的订单", checked)
    except Exception:
        return OrderState("unknown", "订单查询失败，请检查账号登录状态后重试", datetime.now())

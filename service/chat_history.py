"""聊天归档：与可压缩的 AI 上下文分开，按平台和店铺隔离。"""
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from bridge.context import _context_value, channel_value, ContextType
from database.models import Account, ChatRecord, Shop, Channel
from utils.logger_loguru import get_logger

logger = get_logger("ChatHistory")
PLATFORMS = {"pinduoduo": "拼多多", "douyin": "抖音", "taobao": "淘宝", "jingdong": "京东", "kuaishou": "快手", "xiaohongshu": "小红书"}


def platform_label(channel):
    return PLATFORMS.get(channel, channel or "未知平台")


def shop_label(channel, name, shop_id):
    return f"{platform_label(channel)} · {name or '未命名店铺'}（{shop_id}）"


def _timestamp(value):
    if value:
        try:
            number = float(value)
            if number > 1e14:
                number /= 1_000_000
            elif number > 1e11:
                number /= 1000
            return datetime.fromtimestamp(number)
        except (ValueError, TypeError, OverflowError, OSError):
            try:
                return datetime.fromisoformat(str(value)).astimezone().replace(tzinfo=None) if "T" in str(value) and ("+" in str(value) or str(value).endswith("Z")) else datetime.fromisoformat(str(value))
            except ValueError:
                pass
    return datetime.now()


class ChatHistoryService:
    def __init__(self, manager=None):
        if manager is None:
            from database.db_manager import get_db_manager
            manager = get_db_manager()
        self.manager = manager
        ChatRecord.__table__.create(manager.engine, checkfirst=True)

    def record(self, context, direction, *, content=None, source="platform"):
        channel = channel_value(context.channel_type)
        shop_id = _context_value(context, "shop_id")
        account_id = _context_value(context, "user_id")
        if channel == "pinduoduo" and direction == "out" and source == "platform":
            customer_id = _context_value(context, "to_uid")
        else:
            customer_id = _context_value(context, "from_uid")
        if not all((channel, shop_id, account_id, customer_id)) or channel == "unknown":
            return False
        value = str((context.content if content is None else content) or "")
        if not value.strip():
            return False
        msg_id = _context_value(context, "msg_id") if source == "platform" else ""
        stamp = _timestamp(_context_value(context, "timestamp")) if source == "platform" else datetime.now()
        kind = str(getattr(context.type, "value", context.type)) if source == "platform" else "text"
        if channel == "pinduoduo" and kind == "mall_cs":
            kind = {"1": "image", "5": "emotion", "14": "video"}.get(_context_value(context, "pdd_type"), kind)
        try:
            with self.manager.session_scope() as session:
                # Platform echo of a successfully sent AI reply: preserve one copy.
                if direction == "out" and source == "platform":
                    echo = session.scalar(select(ChatRecord.id).where(
                        ChatRecord.channel == channel, ChatRecord.shop_id == shop_id,
                        ChatRecord.account_id == account_id, ChatRecord.customer_id == customer_id,
                        ChatRecord.direction == "out", ChatRecord.source == "sent",
                        ChatRecord.content == value,
                        ChatRecord.timestamp.between(stamp - timedelta(seconds=30), stamp + timedelta(seconds=30)),
                    ).limit(1))
                    if echo:
                        return False
                session.add(ChatRecord(channel=channel, shop_id=shop_id,
                    shop_name=_context_value(context, "shop_name"), account_id=account_id,
                    customer_id=customer_id, customer_name=_context_value(context, "nickname") if direction == "in" else "",
                    direction=direction, message_type=kind, content=value,
                    message_id=msg_id or None, timestamp=stamp, source=source))
            return True
        except IntegrityError:
            return False
        except Exception as exc:
            logger.warning(f"聊天记录保存失败: {type(exc).__name__}")
            return False

    def shops(self):
        """Only shops currently represented in account management, not stale archives."""
        with self.manager.session_scope() as session:
            rows = session.execute(
                select(Channel.channel_name, Shop.shop_id, Shop.shop_name)
                .join(Shop, Shop.channel_id == Channel.id)
                .join(Account, Account.shop_id == Shop.id).distinct()
            ).all()
            return sorted(rows, key=lambda x: (platform_label(x[0]), x[2], x[1]))

    def platform_names(self):
        """Display names from the same channels used by account management."""
        with self.manager.session_scope() as session:
            rows = session.execute(select(Channel.channel_name, Channel.description)
                .join(Shop, Shop.channel_id == Channel.id)
                .join(Account, Account.shop_id == Shop.id).distinct()).all()
            return {name: PLATFORMS.get(name) or description or name for name, description in rows}

    def conversations(self, channel=None, shop_id=None):
        with self.manager.session_scope() as session:
            rank = func.row_number().over(partition_by=(ChatRecord.channel, ChatRecord.shop_id, ChatRecord.account_id, ChatRecord.customer_id), order_by=(ChatRecord.timestamp.desc(), ChatRecord.id.desc())).label("rank")
            stmt = select(ChatRecord.id, rank)
            if channel:
                stmt = stmt.where(ChatRecord.channel == channel)
            if shop_id:
                stmt = stmt.where(ChatRecord.shop_id == shop_id)
            ranked = stmt.subquery()
            earlier = aliased(ChatRecord)
            customer_name = (select(earlier.customer_name).where(
                earlier.channel == ChatRecord.channel, earlier.shop_id == ChatRecord.shop_id,
                earlier.account_id == ChatRecord.account_id, earlier.customer_id == ChatRecord.customer_id,
                earlier.customer_name != "",
            ).order_by(earlier.timestamp.desc(), earlier.id.desc()).limit(1).scalar_subquery())
            records = session.execute(select(ChatRecord, customer_name).join(ranked, ChatRecord.id == ranked.c.id).where(ranked.c.rank == 1).order_by(ChatRecord.timestamp.desc(), ChatRecord.id.desc())).all()
            shop_names = {(c, sid): name for c, sid, name in session.execute(
                select(Channel.channel_name, Shop.shop_id, Shop.shop_name).join(Shop, Shop.channel_id == Channel.id)
            )}
            result = []
            for row, customer_name in records:
                name = customer_name or row.customer_id
                result.append(dict(key=(row.channel, row.shop_id, row.account_id, row.customer_id), customer_name=name, shop_name=shop_names.get((row.channel, row.shop_id), row.shop_name), content=row.content, message_type=row.message_type, timestamp=row.timestamp))
            return result

    def messages(self, key):
        channel, shop_id, account_id, customer_id = key
        with self.manager.session_scope() as session:
            rows = session.scalars(select(ChatRecord).where(ChatRecord.channel == channel, ChatRecord.shop_id == shop_id, ChatRecord.account_id == account_id, ChatRecord.customer_id == customer_id).order_by(ChatRecord.timestamp, ChatRecord.id)).all()
            return [dict(direction=r.direction, content=r.content, message_type=r.message_type, timestamp=r.timestamp) for r in rows]


def archive_context(context, direction, **kwargs):
    """归档失败不得影响收发消息。"""
    try:
        return ChatHistoryService().record(context, direction, **kwargs)
    except Exception as exc:
        logger.warning(f"聊天记录服务不可用: {type(exc).__name__}")
        return False

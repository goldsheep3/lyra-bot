"""分服成绩来源。查询偏好只影响读取和标准汇总。"""

from sqlalchemy import func, select

from ..utils.constants import DEFAULT_PROVIDER
from ..utils.enums import Server
from . import _models as db


def provider_column(server: Server):
    return {Server.JP: db.MaiUser.jp_default_provider, Server.CN: db.MaiUser.cn_default_provider}[server]


def default_provider_expr(aid: int, server: Server):
    """非关联子查询，未建档的目标使用该服初始来源，不创建用户。"""
    stmt = select(provider_column(server)).where(db.MaiUser.aid == aid).correlate(None)
    return func.coalesce(stmt.scalar_subquery(), DEFAULT_PROVIDER[server])


def validate_provider(provider: str) -> None:
    if not provider or provider != provider.strip() or len(provider) > 16:
        raise ValueError("Invalid score provider")

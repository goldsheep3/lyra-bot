from typing import Optional

from nonebot.adapters import Bot, Event
from nonebot_plugin_datastore import create_session
from nonebot_plugin_locales.models import PlatformBinding, UserAccount
from sqlalchemy import select
from nonebot_plugin_locales import find_user_id, get_aid
from nonebot.adapters.onebot.v11 import Event as OneBotV11Event
from nonebot.adapters.telegram import Event as TGEvent

from .. import network
from ..utils.enums import Server, ServerScope, SLevelSource


_map_base = {
    ServerScope.ALL: ["全服"],
    ServerScope.JP:  ["日服", "日"],
    ServerScope.CN:  ["国服", "简中服", "国", "简中"],
}


class ArgsParser:
    _map: dict[str, ServerScope] = {
        alias: scope
        for scope, aliases in _map_base.items()
        for alias in aliases
    }

    def __init__(self, args_text: str):
        self.args_text = args_text
        self._args = args_text.split()

        self._user: Optional[int] = None
        self._user_parsed: bool = False

        self._server: Optional[Server] = None
        self._scope: Optional[ServerScope] = None
        self._source: Optional[SLevelSource] = None
        self._server_parsed: bool = False

    def get_qq(self) -> Optional[int]:
        if self._user_parsed:
            return self._user

        for arg in self._args:
            if arg.isascii() and arg.isdigit():
                self._user = int(arg)
                break
        self._user_parsed = True
        return self._user

    def _server_parse(self):
        for arg in self._args:
            try:
                server = Server.parse(arg)
            except ValueError:
                pass
            else:
                self._server = server
                self._scope = ServerScope.parse(server)
                self._source = SLevelSource.parse(server)
                break
            
            try:
                scope = ServerScope.parse(arg)
            except ValueError:
                pass
            else:
                self._scope = scope
                self._server = None
                self._source = None
                break

            try:
                source = SLevelSource.parse(arg)
            except ValueError:
                pass
            else:
                self._source = source
                self._server = None
                self._scope = None
                break

        self._server_parsed = True

    def get_server(self) -> Optional[Server]:
        if self._server_parsed:
            return self._server
        self._server_parse()
        return self._server

    def get_scope(self) -> Optional[ServerScope]:
        if self._server_parsed:
            return self._scope
        self._server_parse()
        return self._scope

    def get_source(self) -> Optional[SLevelSource]:
        if self._server_parsed:
            return self._source
        self._server_parse()
        return self._source


async def actor_aid(bot: Bot, event: Event) -> int:
    return await get_aid(bot, event)


async def _lookup_target_aid(platform: str, user_id: str) -> int:
    # locales v0.2.0 的 get_aid 会建号，显式代查只读当前有效绑定。
    stmt = (
        select(PlatformBinding.aid)
        .join(UserAccount, UserAccount.aid == PlatformBinding.aid)
        .where(PlatformBinding.platform == platform, PlatformBinding.user_id == user_id)
    )
    async with create_session() as session:
        aid = await session.scalar(stmt)
    if aid is None:
        raise ValueError("Unknown query target")
    return aid


async def query_aid(bot: Bot, event: Event, args: ArgsParser) -> int:
    """代查优先解析平台提及，其次按 QQ 号解析文本参数，未指定时查询本人。"""
    platform = "onebot v11"
    target = None
    if isinstance(event, OneBotV11Event):
        for segment in event.get_message():
            if segment.type == "at":
                target = str(segment.data.get("qq", ""))
                break
    elif isinstance(event, TGEvent):
        message = getattr(getattr(event, "telegram_model", None), "message", None)
        for entity in getattr(message, "entities", None) or getattr(event, "entities", None) or ():
            if entity.type == "text_mention":
                platform = "telegram"
                target = str(getattr(getattr(entity, "user", None), "id", ""))
                break
            if entity.type == "mention":
                raise ValueError("Telegram usernames cannot be resolved to user IDs")
    else:
        raise ValueError("Unsupported platform")
    if target is None:
        qq = args.get_qq()
        if qq is None:
            return await actor_aid(bot, event)
        target = str(qq)
    if not target.isascii() or not target.isdigit() or not 0 < int(target) < 2**63:
        raise ValueError("Invalid target")
    return await _lookup_target_aid(platform, str(int(target)))


async def avatar_for(aid: int) -> bytes | None:
    qq = await find_user_id(aid, "onebot v11")
    return await network.get_qq_avatar(qq, spec=100) if qq else None

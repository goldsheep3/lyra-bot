from typing import Optional

from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import Event as OneBotV11Event
from nonebot.adapters.telegram import Event as TGEvent

from .. import services, utils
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

    def get_user(self) -> Optional[int]:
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


async def get_or_create_maiuser(event: Event, target_id: int | None = None) -> utils.MaiUser:
    if isinstance(event, OneBotV11Event):
        qq = target_id if target_id is not None else int(event.get_user_id())
        return await services.user.get_or_create_from_qq(qq=qq)
    elif isinstance(event, TGEvent):
        tg_id = target_id if target_id is not None else int(event.get_user_id())
        return await services.user.get_or_create_from_telegram(tg_id=tg_id)
    else:
        raise ValueError("Unsupported event type")

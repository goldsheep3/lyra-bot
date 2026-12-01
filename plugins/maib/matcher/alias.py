import re
from typing import Literal, Optional

from nonebot import on_regex
from nonebot.params import RegexGroup
from nonebot.internal.matcher import Matcher
from nonebot.adapters import Event

# -- platform adapter --
from nonebot.adapters.onebot.v11 import (Event as OneBotV11Event,)

from nonebot.adapters.telegram import (Event as TGEvent,)

from .. import services
from . import Reply, reply
from .context import get_or_create_maiuser


# 设置乐曲别名
mai_alias = on_regex(r"^(添加|删除)别名\s+(?:(?:id)?(\d+)\s+)?([^\s]+)$", priority=5, block=True)


@mai_alias.handle()
async def mai_alias_handled(event: Event, matcher: Matcher, groups: tuple = RegexGroup(), reply: Reply = reply):
    """处理命令: 添加别名 id11451 xxx / 添加别名 xxx（从回复取 ID）"""
    action, shortid, alias = groups

    # 从命令或回复中解析 short_id
    short_id: Optional[int] = None
    if shortid:
        short_id = int(shortid)
    else:
        # 从回复消息中提取 ID
        if isinstance(event, OneBotV11Event):
            if reply_msg := getattr(event, "reply", None):
                match = re.search(r"(\d+)", str(reply_msg.message))
                if match:
                    short_id = int(match.group(1))
        elif isinstance(event, TGEvent):
            if reply_to_message := getattr(event, "reply_to_message", None):
                replied = str(getattr(reply_to_message, "text", "")) or str(getattr(reply_to_message, "caption", ""))
                match = re.search(r"(\d+)", replied)
                if match:
                    short_id = int(match.group(1))

    if short_id is None:
        await matcher.finish(await reply("info.invalid_id"))
        return

    maiuser = await get_or_create_maiuser(event)
    qq = maiuser.user_id
    if qq is None:
        await matcher.finish(await reply("link.get_more_info"))
        return

    msg = ""
    if action in ("添加",):
        try:
            await services.alias.add_alias(short_id, alias, qq=qq)
        except services.alias.AliasNotFoundSongError:
            msg = await reply("info.invalid_id")
        except services.alias.AliasExistsError:
            msg = await reply("alias.add.already_exists")
        except services.alias.AliasError:
            msg = await reply("alias.add.failed.unknown")
        else:
            msg = await reply("alias.add.success",
                              shortid=str(short_id), alias=alias)

    elif action in ("删除",):
        try:
            await services.alias.remove_alias(short_id, alias, qq=qq)
        except services.alias.AliasNotFoundSongError:
            msg = await reply("info.invalid_id")
        except services.alias.AliasNotExistsError:
            msg = await reply("alias.remove.not_found")
        except services.alias.AliasNotOwnerError:
            msg = await reply("alias.remove.not_owner")
        except services.alias.AliasError:
            msg = await reply("alias.remove.failed.unknown")
        else:
            msg = await reply("alias.remove.success",
                              shortid=str(short_id), alias=alias)

    else:
        msg = await reply("alias.invalid_command")

    await matcher.finish(msg)
    return

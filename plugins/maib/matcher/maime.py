from nonebot import logger, on_regex
from nonebot.adapters import Bot, Event
from nonebot.internal.matcher import Matcher
from nonebot.params import RegexDict

from nonebot_plugin_locales import get_aid

from .. import services
from . import Reply, reply


maime_link = on_regex(
    r"^/?(?:绑定|link|bind)\s*(?:aime|卡号|卡片)\s*(?P<access>\d{4}(?:[\s-]?\d{4}){4})\s*$",
    priority=5,
    block=True,
)
maime_unlink = on_regex(
    r"^/?(?:解绑|unlink|unbind)\s*(?:aime|卡号|卡片)\s*(?P<access>\d{4}(?:[\s-]?\d{4}){4})\s*$",
    priority=5,
    block=True,
)
maime_lost = on_regex(
    r"^/?(?:挂失|捡到|拾获|查询|find)\s*(?:aime|卡号|卡片)\s*"
    r"(?P<access>\d{4}(?:[\s-]?\d{4}){4}|\d{4})\s*$",
    priority=5,
    block=True,
)
maime_list = on_regex(
    r"^/?(?:查看|list)\s*(?:aime|卡号|卡片)\s*(?P<full>完整|full)?\s*$",
    priority=5,
    block=True
)


@maime_link.handle()
async def aime_link(
    bot: Bot,
    event: Event,
    matcher: Matcher,
    groups: dict = RegexDict(),
    reply: Reply = reply,
):
    """处理命令: 绑定(aime|卡号|卡片) <aime卡号>。"""
    access: str = groups.get("access", "")
    aid = await get_aid(bot, event)

    try:
        await services.aime.link(access, aid=aid)
    except services.aime.AimeAlreadyLinkedSelfError:
        await matcher.finish(await reply("maime.link.error.linked_self"))
    except services.aime.AimeAlreadyLinkedError:
        await matcher.finish(await reply("maime.link.error.linked"))
    except Exception:
        logger.exception("Unexpected error when linking Aime")
        await matcher.finish(await reply("maime.link.error.unknown"))
    else:
        await matcher.finish(await reply("maime.link.success"))


@maime_unlink.handle()
async def aime_unlink(
    bot: Bot,
    event: Event,
    matcher: Matcher,
    groups: dict = RegexDict(),
    reply: Reply = reply,
):
    """处理命令: 解绑(aime|卡号|卡片) <aime卡号>。"""
    access: str = groups.get("access", "")
    aid = await get_aid(bot, event)

    try:
        await services.aime.unlink(access, aid=aid)
    except services.aime.AimeNotFoundError:
        await matcher.finish(await reply("maime.unlink.error.not_found"))
    except services.aime.AimeNotOwnerError:
        await matcher.finish(await reply("maime.unlink.error.not_owner"))
    except Exception:
        logger.exception("Unexpected error when unlinking Aime")
        await matcher.finish(await reply("maime.unlink.error.unknown"))
    else:
        await matcher.finish(await reply("maime.unlink.success"))


@maime_lost.handle()
async def aime_lost(
    bot: Bot,
    event: Event,
    matcher: Matcher,
    groups: dict = RegexDict(),
    reply: Reply = reply,
):
    """处理命令: 拾获(aime|卡号|卡片) <aime卡号>。"""
    raw_access: str = groups.get("access", "")
    normalized = raw_access.replace(" ", "").replace("-", "")
    aid = await get_aid(bot, event)

    try:
        if len(normalized) == 20:
            aime = await services.aime.find(normalized)
        else:
            aime = await services.aime.find_by_access4(normalized)
    except services.aime.AimeNotFoundError:
        await matcher.finish(await reply("maime.lost.error.not_found"))
    except services.aime.AimeMultipleFoundError:
        await matcher.finish(await reply("maime.lost.error.multiple_found"))
    except Exception:
        logger.exception("Unexpected error when finding Aime")
        await matcher.finish(await reply("maime.lost.error.unknown"))

    if aime is None:
        await matcher.finish(await reply("maime.lost.error.not_found"))
    if aime["aid"] == aid:
        await matcher.finish(await reply("maime.lost.error.self"))

    access = aime["access"] if len(normalized) == 20 else aime["access"][:4] + "*" * 12 + aime["access"][-4:]
    hint = await services.aime.owner_hint(aid=aime["aid"])
    await matcher.finish(
        await reply("maime.lost.find", card=access, hint=hint)
    )


@maime_list.handle()
async def aime_list(bot: Bot, event: Event, matcher: Matcher, groups: dict = RegexDict(), reply: Reply = reply):
    """处理命令: 查看卡片。"""
    full = groups.get("full") is not None
    aid = await get_aid(bot, event)
    aime_list = await services.aime.list_for_user(aid=aid)

    if not aime_list:
        await matcher.finish(await reply("maime.list.empty"))

    lines = [await reply("maime.list.header")]
    for aime in aime_list:
        time_str = aime["create_at"].strftime(r"%Y-%m-%d")
        card_display = (
            aime["access"]
            if full
            else aime["access"][:4] + "*" * 12 + aime["access"][-4:]
        )
        lines.append(
            await reply("maime.list.item", access=card_display, create_at=time_str)
        )

    await matcher.finish("\n".join(lines))

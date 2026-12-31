from nonebot import on_regex
from nonebot.params import RegexGroup
from nonebot.internal.matcher import Matcher
from nonebot.adapters import Bot, Event

from nonebot_plugin_locales import get_aid

from .. import services, image_gen
from ..utils.enums import ServerScope
from ..utils.models import MaiData
from . import Reply, reply, sync
from .context import ArgsParser, query_aid
from .message import build_msg

mai_info = on_regex(r"^(id|info)(\d+)\s*(.*)$", priority=10, block=True)

mai_what_song = on_regex(r"^(.+?)是什么歌([?？]?)$", priority=10, block=True)


@mai_info.handle()
async def mai_info_handled(bot: Bot, event: Event, matcher: Matcher, groups: tuple = RegexGroup(), reply: Reply = reply):
    """处理命令: id11451 / info11451"""
    _, short_id, args_text = groups
    
    # shortid 判断
    if not short_id.isdigit():
        await matcher.finish(await reply("info.invalid_id"))
        return
    shortid = int(short_id)

    # 解析命令参数
    args = ArgsParser(args_text.strip())
    scope: ServerScope = args.get_scope() or ServerScope.ALL

    try:
        target_aid = await query_aid(bot, event, args)
    except ValueError:
        await matcher.finish(await reply("b50.target_not_found"))
        return

    notice = ""
    if scope in (ServerScope.CN, ServerScope.ALL):
        notice = await sync.refresh_cn_for_query(bot, event, matcher, reply, target_aid=target_aid)

    # 查询乐曲信息
    maidata = await services.catalog.get_maidata(
        shortid,
        aid=target_aid,
        scope=scope,
    )
    if maidata is None:
        await matcher.finish(await reply("info.maidata_not_found", short_id=shortid))
        return

    maiuser = await services.user.get_or_create(aid=target_aid)
    info_box = image_gen.draw_info_board(maidata, maiuser=maiuser)
    info_box_bytes = image_gen.get_image_bytes(info_box)
    
    title = f"{maidata.shortid}. {maidata.title}"
    payload = [
        ("text", f"{title}\n{notice}" if notice else title),
        ("image", info_box_bytes)
    ]
    
    await build_msg(matcher, event, payload, tag='finish')

@mai_what_song.handle()
async def mai_what_song_handled(bot: Bot, event: Event, matcher: Matcher, groups: tuple = RegexGroup(), reply: Reply = reply):
    """处理命令: xxx是什么歌"""
    keyword, all_tag = groups
    blur_search = bool(all_tag and all_tag.strip() in ['?', '？'])
    keyword = keyword.strip(' ')

    aid = await get_aid(bot, event)
    notice = await sync.refresh_cn_for_query(bot, event, matcher, reply, target_aid=aid)
    maiuser = await services.user.get_or_create(aid=aid)

    try:
        # 搜索歌曲
        mdt_list = await services.catalog.search_maidata(
            keyword,
            aid=maiuser.aid,
            mode="blur" if blur_search else "smart",
        )
    except services.catalog.BlurSearchTooManyResultsError:
        await matcher.finish(await reply("info.found_too_many_abort"))
        return
    except ValueError as exc:
        await matcher.finish(str(exc) or await reply("info.found_none", keyword=keyword))
        return
    
    # 过滤宴会场 (shortid >= 100000)
    # mdt_list = [mdt for mdt in mdt_list if mdt.shortid < 100000]
    if not mdt_list:
        await matcher.finish(await reply("info.found_none", keyword=keyword))
        return

    def generate_single_info_box(maidata: MaiData) -> bytes:
        """生成单首乐曲的 info box 图片字节，返回 (图片字节, 别名匹配提示)"""
        matched_alias = maidata._matched_alias
        info_box = image_gen.draw_info_board(maidata, maiuser=maiuser, light_alias=matched_alias)
        info_bytes = image_gen.get_image_bytes(info_box)
        return info_bytes

    # 输出结果
    payload = []
    
    if len(mdt_list) == 1:
        mdt = mdt_list[0]
        payload.append(("text", await reply("info.found_single", shortid=mdt.shortid, title=mdt.title)))
        img_bytes = generate_single_info_box(mdt)
        payload.append(("image", img_bytes))

    elif len(mdt_list) <= 4:
        payload.append(("text", await reply("info.found_multiple", count=len(mdt_list))))
        for mdt in mdt_list:
            img_bytes = generate_single_info_box(mdt)
            payload.append(("image", img_bytes))

    elif len(mdt_list) <= 40:
        # 结果大于 4 首，采用简要列表图承载
        # TODO 创建独立的列表图生成函数
        lines = []
        for mdt in mdt_list:
            alias_hint = mdt._matched_alias
            if alias_hint:
                lines.append(f"{mdt.shortid}.	{mdt.title} (别名: {alias_hint})")
            else:
                lines.append(f"{mdt.shortid}.	{mdt.title}")
        img = image_gen.draw_simple_board("\n".join(lines))
        
        img_bytes = image_gen.get_image_bytes(img)
        payload.append(("text", await reply("info.found_many", count=len(mdt_list))))
        payload.append(("image", img_bytes))

    else:
        await matcher.finish(await reply("info.found_too_many_abort"))
        return

    if notice:
        payload.append(("text", "\n" + notice))

    # 4. 统一发送消息
    await build_msg(matcher, event, payload, tag='finish')

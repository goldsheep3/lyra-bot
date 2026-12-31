from nonebot import on_regex
from nonebot.params import RegexDict
from nonebot.internal.matcher import Matcher
from nonebot.adapters import Bot, Event

from .. import config, services, image_gen
from ..image_gen._components import GridBoard, GridSection, MiniBoxBadge, UserHeaderBadge
from ..utils.enums import Difficulty, UICode
from ..utils.models import ChartData
from ..utils.enums import Server, ServerScope, SLevelSource
from ..utils.map import Versions
from ..utils import get_level_plus_line
from . import Reply, reply, sync
from .context import ArgsParser, query_aid, avatar_for
from .message import MessagePayload, build_msg


# --- matcher ---

b50 = on_regex(r'^(?:b50|kkb)\s*(?P<args>.*)', priority=1, block=True)

# 预留用户级来源设置，暂不注册命令。
# from nonebot_plugin_locales import get_aid
# provider_settings = on_regex(r"^(?:成绩来源|/maiprovider)(?:\s+(?P<args>.*))?$", priority=5, block=True)


# @provider_settings.handle()
# async def handle_provider(
#     bot: Bot, event: Event, matcher: Matcher, groups: dict = RegexDict(), reply: Reply = reply,
# ):
#     aid = await get_aid(bot, event)
#     choices = await services.user.list_providers(aid=aid)
#     args = (groups.get("args") or "").split()
#     if len(args) == 2:
#         server = {"JP": Server.JP, "CN": Server.CN, "日服": Server.JP, "国服": Server.CN}.get(args[0].upper())
#         if server is not None and args[1] in choices[server]:
#             await services.user.set_default_provider(aid=aid, server=server, provider=args[1])
#             await matcher.finish(await reply("provider.saved", server=server.value, source=args[1]))
#             return

#     user = await services.user.get_or_create(aid=aid)
#     lines = [await reply("provider.help")]
#     for server in Server:
#         lines.append(await reply(
#             "provider.options", server=server.value, current=user.get_default_provider(server),
#             choices=", ".join(choices[server]),
#         ))
#     await matcher.finish("\n".join(lines))


# scorelist
# 星宙将 / 檄神 / ...
sl_plate = on_regex(
    r'^(?P<plate>[\u3400-\u4dbf\u4e00-\u9fff]{1,2}?)'  # 优先将「檄神」拆成「檄」和「神」
    r'(?P<type>极|極|将|將|神|舞舞)?'  # 极/将/神/舞舞
    r'\s*(?:完成表|进度|列表)'
    r'(?P<args>.*)', priority=5, block=True
)
sl_level = on_regex(
    r'^(?P<level>\d{1,2}(?:\+|\.[0-9])?)'  #  13 / 13+ / 13.0
    r'\s*(?:完成表|进度|列表)'
    r'(?P<args>.*)', priority=5, block=True
)
sl_other = on_regex(
    r'^(?P<other>.+?)'  # 其他谱面类型
    r'\s*(?:完成表|进度|列表)'
    r'(?P<args>.*)', priority=6, block=True
)


@sl_plate.handle()
@sl_level.handle()
@sl_other.handle()
async def scorelist_handled(bot: Bot, event: Event, matcher: Matcher, groups: dict = RegexDict(), reply: Reply = reply):
    """处理命令: xxx完成表/xxx进度/xxx列表"""
    # 低内存模式，短路拦截
    if config.LOW_MEMORY_MODE:
        if config.LOW_MEMORY_TIP:
            await matcher.finish(config.LOW_MEMORY_TIP)
        if config.LOW_MEMORY_TIP is None:
            await matcher.finish(await reply("error.low_memory"))
        return

    # 参数解析
    args = ArgsParser(groups.get("args", "").strip())
    scope: ServerScope = args.get_scope() or ServerScope.CN
    if scope == ServerScope.ALL:
        await matcher.finish(await reply("b50.all_not_supported"))
        return
    server = scope.to_server()
    try:
        target_aid = await query_aid(bot, event, args)
    except ValueError:
        await matcher.finish(await reply("b50.target_not_found"))
        return

    notice = ""
    if scope == ServerScope.CN and "other" not in groups:
        notice = await sync.refresh_cn_for_query(bot, event, matcher, reply, target_aid=target_aid)

    level = groups.get("level")
    if level:
        if "." in level:
            # get_chart_by_level
            level_float = round(float(level), 1)
            chart_map = {
                level_float: await services.query.get_chart_by_level(
                    level_float, source=SLevelSource.parse(server),
                    allow_utage=False, aid=target_aid, scope=scope, provider=None
                )
            }
        else:
            # get_chart_by_level_range
            plus_line = get_level_plus_line(Versions.latest(server))
            integer = int(level.rstrip("+"))
            if level.endswith("+"):
                min_level, max_level = integer + plus_line / 10, integer + 0.9
            else:
                min_level, max_level = float(integer), integer + (plus_line - 1) / 10
            chart_map = await services.query.get_chart_by_level_range(
                min_level, max_level, source=SLevelSource.parse(server),
                aid=target_aid, scope=scope, provider=None
            )
        chart_maps = [chart_map]
    elif "other" in groups:
        await matcher.finish("命令不支持喵qwq")
        return
    else:
        # plate
        plate_ver = groups["plate"]
        _plate_type = groups["type"]  # 有意留空
        
        ver = Versions.find_id_with_plate(plate_ver, server)
        if not ver and len(plate_ver) == 2:
            # 万一是国服牌子呢（）写反了也是有可能的
            ver = Versions.find_id_with_plate(plate_ver[::-1], server)
        if not ver:
            await matcher.finish("小梨不认识这个版本喵qwq")
            return
        if len(ver) == 1:
            songs = await services.query.get_song_by_version(
                ver[0], server=server, aid=target_aid, provider=None
            )
        else:
            songs = await services.query.get_song_by_version_range(
                min(ver), max(ver), server=server, aid=target_aid, provider=None
            )
        # 紫谱、白谱分别绘图，每张图按当前服务器的定数降序分组。
        lv_field = SLevelSource.from_server(server).lv_field
        chart_maps = []
        for diff in (Difficulty.MASTER, Difficulty.REMASTER):
            grouped: dict[float, list[ChartData]] = {}
            for song in songs:
                chart = song.get_chart(diff)
                if chart is None:
                    continue
                lv = getattr(chart, lv_field)
                if lv is None or lv < 0:
                    continue
                ach = chart.get_ach(server)
                entry = ChartData(song, diff, ach.dxrating_cache if ach is not None else 0)
                grouped.setdefault(round(lv, 1), []).append(entry)
            if grouped:
                chart_maps.append(dict(sorted(grouped.items(), reverse=True)))

    ui_code = UICode.CN if server == Server.CN else UICode.JP
    maiuser = await services.user.get_or_create(aid=target_aid)
    avatar = await avatar_for(target_aid)
    for index, chart_map in enumerate(chart_maps, start=1):
        sections = []
        for constant, charts in chart_map.items():
            if not charts:
                continue
            images = (
                MiniBoxBadge.box(chart.maidata, chart.difficulty, server=server, ui_code=ui_code)
                for chart in charts
            )
            header = MiniBoxBadge.empty()
            if level:
                with UserHeaderBadge.filter(f"{constant:.1f}", label="CONST") as badge:
                    offset = ((header.width - badge.width) // 2, (header.height - badge.height) // 2)
                    header.alpha_composite(badge, offset)
            sections.append(GridSection(images, len(charts), first_img=header))

        with GridBoard.draw(
            sections,
            level_filter=level,
            dxrating=maiuser.get_dxrating_data(server)["total"],
            updated=maiuser.get_formated_time(server),
            server=server,
            username=maiuser.get_username(),
            avatar=avatar,
        ) as img:
            img_bytes = image_gen.get_image_bytes(img)
        tag = "finish" if index == len(chart_maps) else "send"
        payload: MessagePayload = [("image", img_bytes)]
        if notice and index == 1:
            payload.insert(0, ("text", notice))
        await build_msg(matcher, event, payload, tag=tag)


@b50.handle()
async def b50_handled(bot: Bot, event: Event, matcher: Matcher, groups: dict = RegexDict(), reply: Reply = reply):
    """处理命令: xxxb50/xxxkkb xxx"""
    # 低内存模式，短路拦截
    if config.LOW_MEMORY_MODE:
        if config.LOW_MEMORY_TIP:
            await matcher.finish(config.LOW_MEMORY_TIP)
        if config.LOW_MEMORY_TIP is None:
            await matcher.finish(await reply("error.low_memory"))
        return

    args = ArgsParser(groups.get("args", "").strip())
    sender_user_id = int(event.get_user_id())

    # 解析命令参数
    scope: ServerScope = args.get_scope() or ServerScope.CN
    try:
        server = scope.to_server()
    except ValueError:
        # 目前不兼容 ALL 混合模式
        await matcher.finish(await reply("b50.all_not_supported"))
        return

    try:
        target_aid = await query_aid(bot, event, args)
    except ValueError:
        await matcher.finish(await reply("b50.target_not_found"))
        return

    notice = ""
    if scope == ServerScope.CN:
        notice = await sync.refresh_cn_for_query(bot, event, matcher, reply, target_aid=target_aid, drawing_b50=True)

    sender = getattr(event, "from_", None)
    sender_username = (sender.username or sender.first_name) if sender else "maimai"
    maiuser = await services.user.get_or_create(aid=target_aid)
    b50_data = await services.query.get_b50(aid=target_aid, server=server, provider=None)

    if not (b50_data.b35 or b50_data.b15):
        # 无谱面数据
        if scope == ServerScope.CN:
            message = await reply("b50.no_cn_data", source=b50_data.provider)
            if notice:
                message += "\n" + notice
            await build_msg(matcher, event, [("text", message)], tag="finish")
        elif scope == ServerScope.JP:
            await build_msg(matcher, event, [("text", await reply("b50.no_jp_data", source=b50_data.provider))], tag='finish')
        return

    # 绘制 b50
    img = image_gen.draw_b50_data(
        b50_data,
        username=maiuser.get_username(),
        avatar=await avatar_for(target_aid),
        line_width=4,
    )
    img_bytes = image_gen.get_image_bytes(img)
    
    final_payload = [
        ("at", (sender_username, sender_user_id)),
        ("image", img_bytes)
    ]
    if notice:
        final_payload.insert(1, ("text", notice))
    await build_msg(matcher, event, final_payload, tag='finish')

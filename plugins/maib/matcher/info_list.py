from typing import Optional, Any

from nonebot import logger, on_regex
from nonebot.params import RegexDict
from nonebot.internal.matcher import Matcher
from nonebot.adapters import Event

# -- platform adapter --
from nonebot.adapters.onebot.v11 import (Event as OneBotV11Event,)

from nonebot.adapters.telegram import (Event as TGEvent,)

from .. import config, services, image_gen, network
from ..image_gen._components import GridBoard, GridSection, MiniBoxBadge
from ..utils.enums import Difficulty, UICode
from ..utils.models import ChartData
from ..utils.enums import Server, ServerScope, SLevelSource
from ..utils.map import Versions
from ..utils import get_level_plus_line
from . import Reply, reply, sync
from .context import ArgsParser
from .message import build_msg


# --- matcher ---

b50 = on_regex(r'^(?:b50|kkb)\s*(?P<args>.*)', priority=1, block=True)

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
async def scorelist_handled(event: Event, matcher: Matcher, groups: dict = RegexDict(), reply: Reply = reply):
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
    qq = args.get_user() or int(event.get_user_id())
    if "level" in groups:
        level = groups.get("level")
        assert type(level) is str
        if "." in level:
            # get_chart_by_level
            level_float = round(float(level), 1)
            chart_map = {
                level_float: await services.query.get_chart_by_level(
                    level_float, source=SLevelSource.parse(server),
                    allow_utage=False, qq=qq, scope=scope, provider=None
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
                qq=qq, scope=scope, provider=None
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
                ver[0], server=server, qq=qq, provider=None
            )
        else:
            songs = await services.query.get_song_by_version_range(
                min(ver), max(ver), server=server, qq=qq, provider=None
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
                entry = ChartData(song, diff, chart.get_ach(server).dxrating_cache)
                grouped.setdefault(round(lv, 1), []).append(entry)
            if grouped:
                chart_maps.append(dict(sorted(grouped.items(), reverse=True)))

    ui_code = UICode.CN if server == Server.CN else UICode.JP
    maiuser = await services.user.get_or_create_from_qq(qq=qq)
    avatar = await network.get_qq_avatar(qq, spec=100)
    for index, chart_map in enumerate(chart_maps, start=1):
        sections = []
        for charts in chart_map.values():
            if not charts:
                continue
            images = (
                MiniBoxBadge.box(chart.maidata, chart.difficulty, server=server, ui_code=ui_code)
                for chart in charts
            )
            sections.append(GridSection(images, len(charts), first_img=MiniBoxBadge.empty()))

        with GridBoard.draw(
            sections,
            dxrating=maiuser.get_dxrating_data(server)["total"],
            updated=maiuser.get_formated_time(server),
            server=server,
            username=maiuser.get_username(),
            avatar=avatar,
        ) as img:
            img_bytes = image_gen.get_image_bytes(img)
        tag = "finish" if index == len(chart_maps) else "send"
        await build_msg(matcher, event, [("image", img_bytes)], tag=tag)


@b50.handle()
async def b50_handled(event: Event, matcher: Matcher, groups: dict = RegexDict(), reply: Reply = reply):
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

    # 解析用户
    at_qq = None
    parsed_qq = None
    sender_qq = None
    sender_username = "maimai"

    if isinstance(event, OneBotV11Event):
        parsed_qq = args.get_user()
        sender_qq = sender_user_id
        for segment in event.get_message():
            if segment.type == "at":
                at_qq = int(segment.data["qq"])
                break

    elif isinstance(event, TGEvent):
        # parsed_qq = await get_qq_from_tg_uid(parsed_uid) if parsed_uid else None
        parsed_qq = None  # Telegram 目前不支持文本参数解析 QQ，预留接口但暂不启用
        sender_qq = await services.user.get_qq_from_telegram(tg_id=sender_user_id)

        if from_ := getattr(event, "from_", None):
            sender_username = from_.username or from_.first_name or "maimai"
            
        # 预留给 TG 适配：从 entities 中提取 text_link 或 mention 的 user_id
        # at_uid = ...
        # at_username = ...
        at_qq = None  # Telegram 暂不支持 at
        pass

    # 确定最终被查询人 (优先级：at 目标 > 文本传参 > 发送者自己)
    target_qq = at_qq or parsed_qq or sender_qq
    is_querying_self = target_qq == sender_qq
    if target_qq is None:
        logger.warning(f"未能解析出目标 QQ，无法继续执行 b50 命令。平台：{type(event)}")
        await matcher.finish(await reply("b50.qq_parsing_failed"))
        return
    
    if scope in [ServerScope.CN, ServerScope.ALL]:
            try:
                report = await sync.check_sync_cn(qq=target_qq, ignore_cache_expire=True)
                if report and report.imageabled:
                    if not is_querying_self:
                        # 查询他人：简化提示
                        sync_payload = [
                            ("at", (sender_username, sender_user_id)),
                            ("text", await reply("b50.other_updated")),
                            ("text", await reply("b50.drawing"))
                        ]
                    else:
                        # 查询自己：展示详细的同步报告
                        diff_img = report.build_image()
                        assert diff_img is not None
                        sync_payload = [
                            ("at", (sender_username, sender_user_id)),
                            ("text", f" 已同步水鱼数据，{report.build_summary()}"),
                            ("image", image_gen.get_image_bytes(diff_img)),
                            ("text", await reply("b50.drawing"))
                        ]
                else:
                    sync_payload = [
                        ("at", (sender_username, sender_user_id)),
                        ("text", await reply("b50.drawing"))
                    ]
                await build_msg(matcher, event, sync_payload, tag='send')
            except Exception as e:
                logger.warning(f"强制刷新水鱼数据失败: {e}")

    maiuser = await services.user.get_or_create_from_qq(qq=target_qq)
    b50_data = await services.query.get_b50(qq=target_qq, server=server, provider=None)

    if not (b50_data.b35 or b50_data.b15):
        # 无谱面数据
        if scope == ServerScope.CN:
            await build_msg(matcher, event, [("text", await reply("b50.no_cn_data"))], tag='finish')
        elif scope == ServerScope.JP:
            await build_msg(matcher, event, [("text", await reply("b50.no_jp_data"))], tag='finish')
        return

    # 绘制 b50
    img = image_gen.draw_b50_data(
        b50_data,
        username=maiuser.username,
        avatar=await network.get_qq_avatar(target_qq, spec=100),
        line_width=4,
    )
    img_bytes = image_gen.get_image_bytes(img)
    
    final_payload = [
        ("at", (sender_username, sender_user_id)),
        ("image", img_bytes)
    ]
    await build_msg(matcher, event, final_payload, tag='finish')

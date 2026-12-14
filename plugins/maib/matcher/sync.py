import hashlib
import time
from pathlib import Path
from typing import Optional, Any, cast
from datetime import datetime, timedelta, timezone

import aiofiles
import orjson

from nonebot import logger, on_message, on_regex
from nonebot.internal.matcher import Matcher
from nonebot.adapters import Bot, Event

# -- platform adapter --
from nonebot.adapters.onebot.v11 import (Bot as OneBotV11Bot,
                                         PrivateMessageEvent as OneBotV11PrivateMessageEvent,)

from nonebot.adapters.telegram import Bot as TGBot
from nonebot.adapters.telegram.event import PrivateMessageEvent as TGPrivateMessageEvent

from .. import config, utils, services, image_gen, network
from ..utils.models import Server
from ..utils.report import AchUpdateReport
from ..utils.sync import build_legacy_lyra_ach_list, parse_lyra_maisync_data
from . import Reply, reply, rule_is_private
from .message import build_msg
from .context import get_or_create_maiuser

sytb = on_regex(r'^sytb$', priority=5, block=True)

file_receiver = on_message(priority=25, rule=rule_is_private, block=False)

get_sync_code = on_regex(r"^获取同步码$", priority=5, block=True)


async def onebot_v11_read_file(bot: OneBotV11Bot, file_id: str) -> Optional[bytes]:
    """NapCat OneBotV11 文件解析"""
    file_info = await bot.get_file(file_id=file_id)
    file_path_str = file_info.get("file")
    
    # 策略 1: 本地路径
    if file_path_str:
        file_path = Path(file_path_str)
        if file_path.exists():
            try:
                async with aiofiles.open(file_path, "rb") as f:
                    return await f.read()
            except Exception as e:
                logger.debug(f"本地读取失败: {e}，尝试 stream 接管")
        else:
            logger.debug("本地文件路径不存在，尝试 stream 接管")

    # 策略 2: NapCat 流式接管
    if file_id:
        try:
            async with utils.OneBotV11FileAPI.download_file_stream_to_temp_file(bot, file_id) as stream_path:
                async with aiofiles.open(stream_path, "rb") as f:
                    return await f.read()
        except Exception as e:
            logger.debug(f"流式接管失败: {e}")

    return None

async def onebotv11_read_json(bot: OneBotV11Bot, file_id_or_bytes: str | bytes) -> Optional[Any]:
    """NapCat OneBotV11 JSON 文件解析"""
    
    file_bytes = await onebot_v11_read_file(bot, file_id_or_bytes) if isinstance(file_id_or_bytes, str) else file_id_or_bytes
    if file_bytes is not None:
        try:
            return orjson.loads(file_bytes)
        except Exception as e:
            logger.debug(f"JSON 解析失败: {e}")
            return None
    return None

async def tg_read_file(bot: TGBot, file_id: str) -> Optional[bytes]:
    """Telegram 文件解析为原始字节。"""
    try:
        tg_file_info = await bot.get_file(file_id=file_id)
        if tg_file_info.file_path:
            token = bot.bot_config.token
            file_url = f"https://api.telegram.org/file/bot{token}/{tg_file_info.file_path}"
            return await network.request_bytes(file_url)
    except Exception as e:
        logger.error(f"Telegram 远程文件解析失败: {e}")
    return None


async def tg_read_json(bot: TGBot, file_id: str) -> Optional[Any]:
    """Telegram JSON 文件解析"""
    file_bytes = await tg_read_file(bot, file_id)
    if file_bytes is not None:
        try:
            return orjson.loads(file_bytes)
        except Exception as e:
            logger.debug(f"Telegram JSON 解析失败: {e}")
    return None

async def _build_sy_records_hash(records: list[dict[str, Any]]) -> str:
    """为水鱼 records 生成稳定 MD5 指纹。"""
    # dict 稳定序列化排序
    _stable_json_dumps = lambda data: orjson.dumps(data, option=orjson.OPT_SORT_KEYS)

    normalized_records = sorted(records, key=lambda item: _stable_json_dumps(item))
    payload = _stable_json_dumps(normalized_records)
    return hashlib.md5(payload).hexdigest()


# --- CN 更新线路---

async def get_sy_and_upload(qq: int) -> AchUpdateReport:
    # _t_all = time.perf_counter()
    # 获取水鱼数据
    data = await network.DivingFish.dev_player_records(qq=qq)
    # logger.info(f"[PERF] dev_player_records qq={qq}: {time.perf_counter()-_t_all:.3f}s")
    records = data.get('records') if isinstance(data, dict) else None
    if not isinstance(records, list):
        return AchUpdateReport(server=Server.CN, provider="diving-fish")

    # records 稳定哈希一致时，直接短路跳过上传流程
    # _t0 = time.perf_counter()
    sy_hash = await _build_sy_records_hash(records)
    # logger.info(f"[PERF] _build_sy_records_hash n={len(records)}: {time.perf_counter()-_t0:.3f}s")
    # _t0 = time.perf_counter()
    _hit = await services.achievement.check_diving_fish(qq=qq, hash=sy_hash)
    # logger.info(f"[PERF] check_diving_fish hit={_hit}: {time.perf_counter()-_t0:.3f}s")
    if _hit:
        # logger.info(f"[PERF] get_sy_and_upload TOTAL(skip): {time.perf_counter()-_t_all:.3f}s")
        return AchUpdateReport(server=Server.CN, provider="diving-fish")

    # _t0 = time.perf_counter()
    _res = await services.achievement.update_achievements(
        achs=utils.sync.get_sy_records(records),
        server=Server.CN,
        provider="diving-fish",
        qq=qq,
        diving_fish_hash=sy_hash
    )
    # logger.info(f"[PERF] update_achievements(incl get_sy_records): {time.perf_counter()-_t0:.3f}s")
    # logger.info(f"[PERF] get_sy_and_upload TOTAL: {time.perf_counter()-_t_all:.3f}s")
    return _res



async def check_sync_cn(*, qq: int, ignore_cache_expire: bool = False) -> AchUpdateReport | None:
    if not ignore_cache_expire:
        check_at = await services.user.get_diving_fish_check_at(qq=qq)
        cache_ttl = timedelta(hours=config.DATA_PROVIDER_CACHE_EXPIRATION)
        if datetime.now(timezone.utc) - check_at < cache_ttl:
            return None

    return await get_sy_and_upload(qq)


def _import_report_payload(report: AchUpdateReport) -> list[tuple[str, Any]]:
    payload: list[tuple[str, Any]] = [("text", report.build_summary())]
    try:
        if diff_img := report.build_image():
            payload.append(("image", image_gen.get_image_bytes(diff_img)))
    except Exception:
        logger.exception("生成成绩导入报告图片失败")
    return payload


@sytb.handle()
async def sytb_handled(event: Event, matcher: Matcher, reply: Reply = reply):
    """处理命令: sytb (水鱼同步)"""
    # _t_all = time.perf_counter()
    user_id = int(event.get_user_id())
    maiuser = await get_or_create_maiuser(event, target_id=user_id)
    if maiuser.qq is None:
        await matcher.finish(await reply("link.get_more_info"))
        return

    # 更新水鱼数据并生成差异报告
    report = await get_sy_and_upload(maiuser.qq)
    # logger.info(f"[PERF] sytb get_sy_and_upload: {time.perf_counter()-_t_all:.3f}s changes={report.has_changes}")
    payload: list = [("at", (maiuser.username, user_id))]

    if report.imageabled:
        if report.has_changes:
            await matcher.send(await reply("sync.sy.synced"))
        else:
            await matcher.send(await reply("sync.sy.unexcepeted"))
        # _t0 = time.perf_counter()
        # logger.info(f"[PERF] build_diff_report: {time.perf_counter()-_t0:.3f}s")
        diff_img = report.build_image()
        assert diff_img is not None
        payload += [
            ("text", f"{report.build_summary()}"),
            ("image", image_gen.get_image_bytes(diff_img)),
        ]
    else:
        payload.append(("text", await reply("sync.sy.no_update")))

    await build_msg(matcher, event, payload, tag='finish')
    # logger.info(f"[PERF] sytb_handled TOTAL: {time.perf_counter()-_t_all:.3f}s")


@get_sync_code.handle()
async def get_sync_code_handled(event: Event, matcher: Matcher, reply: Reply = reply):
    maiuser = await get_or_create_maiuser(event)
    if maiuser.qq is None:
        await matcher.finish(await reply("link.get_more_info"))
        return

    issue = await services.websync.create_pairing_code(qq=maiuser.qq)
    expires_text = issue.expires_at.strftime("%Y-%m-%d %H:%M:%S")
    await matcher.finish(
        "在线同步配对码如下，5 分钟内仅可使用一次。\n"
        "重新获取同步码会立即使旧 token 失效。\n\n"
        f"{issue.code}\n\n"
        f"过期时间：{expires_text}"
    )


# --- JP 更新线路 ---

@file_receiver.handle()
async def file_receiver_handled(bot: Bot, event: Event, matcher: Matcher, reply: Reply = reply):
    file_name: str = ""
    file_version: Optional[str] = None
    file_data: Optional[Any] = None

    if isinstance(event, OneBotV11PrivateMessageEvent) and isinstance(bot, OneBotV11Bot):
        # OneBotV11 文件消息解析
        try:
            onebotv11_file_seg = event.get_message()["file"][0]
            onebotv11_file_id = cast(str, onebotv11_file_seg.data.get("file_id"))
            file_name = onebotv11_file_seg.data.get("file", "")
        except (KeyError, IndexError):
            return

        if file_name.endswith(".json"):
            file_data = await onebotv11_read_json(bot, file_id_or_bytes=onebotv11_file_id)
        else:
            file_bytes = await onebot_v11_read_file(bot, onebotv11_file_id)
            if file_bytes is not None:
                try:
                    file_data, file_version = parse_lyra_maisync_data(file_bytes)
                except Exception as e:
                    logger.debug(f"lyra-maisync 数据解析失败: {e}")
                    return

    elif isinstance(event, TGPrivateMessageEvent) and isinstance(bot, TGBot):
        # Telegram 文件消息解析
        tg_msg = event.telegram_model.message
        if not (tg_msg and tg_msg.document):
            return
        file_name = tg_msg.document.file_name or ""

        if file_name.endswith(".json"):
            file_data = await tg_read_json(bot, tg_msg.document.file_id)
        else:
            file_bytes = await tg_read_file(bot, tg_msg.document.file_id)
            if file_bytes is not None:
                try:
                    file_data, file_version = parse_lyra_maisync_data(file_bytes)
                except Exception as e:
                    logger.debug(f"Telegram lyra-maisync 数据解析失败: {e}")
                    return

    else:
        return  # 静默退出未被捕获的其他情况

    maiuser = await get_or_create_maiuser(event)
    user_id = maiuser.qq
    file_version = file_version or "v0.2.3"  # dxrating.net 兼容脚本的默认版本号

    if not isinstance(file_data, list) or len(file_data) == 0:
        return

    if file_version == "v0.2.3":
        # v0.2.3 / dxrating.net 兼容脚本的导入逻辑，检查 sheetId 字段
        if not any(
            isinstance(row, dict)
            and isinstance(sheet_id := row.get("sheetId"), str)
            and "__dxrt__" in sheet_id
            for row in file_data
        ):
            return

        await matcher.send("lyra-maisync v0.2.3 脚本数据导入中~请稍等片刻~")

        title_type_cache: dict[tuple[str, str], tuple[Optional[int], str]] = {}

        async def resolve_shortid(title: str, record_type: str) -> tuple[Optional[int], str]:
            key = (title, record_type)
            if key in title_type_cache:
                return title_type_cache[key]

            song_list = await services.catalog.search_maidata(
                title,
                mode="title",
            )
            if len(song_list) == 0:
                logger.warning(f"无法找到曲目: {title}")
                result = (None, title)
            elif len(song_list) == 1:
                result = (song_list[0].shortid, title)
            else:
                filtered = []
                if record_type == "dx":
                    filtered = [s for s in song_list if 100000 > s.shortid >= 10000]
                elif record_type in ("sd", "std"):
                    filtered = [s for s in song_list if s.shortid < 10000]

                if len(filtered) == 1:
                    result = (filtered[0].shortid, title)
                else:
                    logger.warning(f"无法找到曲目: {title}，type: {record_type}")
                    result = (None, f"{title}[{record_type.upper()}]")

            title_type_cache[key] = result
            return result

        legacy_result = await build_legacy_lyra_ach_list(
            file_data,
            user_id=user_id,
            resolve_shortid=resolve_shortid,
        )

        if not legacy_result.ach_list:
            report = AchUpdateReport(server=Server.JP, provider="lyrasync-oto")
        else:
            try:
                report = await services.achievement.update_achievements(
                    achs=legacy_result.ach_list,
                    server=Server.JP,
                    provider="lyrasync-oto",
                    qq=user_id
                )
            except Exception as e:
                logger.error(f"数据库写入崩溃: {e}")
                await matcher.finish("同步到数据库时出错了……请联系监护人确认情况哦qwq")
                return

        for title in legacy_result.unmatched_titles:
            # report.no_data_song.append((0, title, -1))
            report.new_warn_not_exists(title, 0, 'SD')  # TODO: 这里的难度和机台类型暂时无法从 v0.2.3 数据中获取
        for title_diff in legacy_result.invalid_diff_items:
            # report.other_error_song.append({"type": "invalid_diff", "msg": title_diff})
            report.new_warn_exception(title_diff)
        report.new_failed(len(legacy_result.parse_failed_items))
        report.set_count(len(file_data))

        await build_msg(matcher, event, _import_report_payload(report), tag='finish')
        return

    if file_version.startswith("v0.3."):
        # v0.3.0 / *.json.gz.b64 版本的导入逻辑
        await matcher.send("lyra-maisync3 脚本数据导入中~请稍等片刻~")

        try:
            report = await services.achievement.ingest_records(file_data, qq=user_id)
        except Exception as e:
            logger.error(f"成绩记录入库失败: {e}")
            await matcher.finish("同步到数据库时出错了……请联系监护人确认情况哦qwq")
            return

        await build_msg(matcher, event, _import_report_payload(report), tag='finish')
        return

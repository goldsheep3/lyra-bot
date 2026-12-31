import asyncio
import hashlib
import httpx
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Any, cast

import aiofiles
import orjson

from nonebot import get_driver, logger, on_message, on_regex
from nonebot.internal.matcher import Matcher
from nonebot.adapters import Bot, Event

from nonebot_plugin_locales import get_aid

# -- platform adapter --
from nonebot.adapters.onebot.v11 import (Bot as OneBotV11Bot,
                                         PrivateMessageEvent as OneBotV11PrivateMessageEvent,)

from nonebot.adapters.telegram import Bot as TGBot
from nonebot.adapters.telegram.event import PrivateMessageEvent as TGPrivateMessageEvent

from .. import config, utils, services, image_gen, network
from ..utils.constants import DIVING_FISH_PROVIDER, LYRASYNC_PROVIDER
from ..utils.models import MaiChartAch, Server
from ..utils.report import AchUpdateReport
from ..utils.sync import build_legacy_lyra_ach_list, parse_lyra_maisync_data
from . import Reply, reply, rule_is_private
from .message import build_msg
from ..network.diving_fish import ConsentRequired, DivingFishError
from ..services.diving_fish import (
    AccountChanged, Actor, BindingConflict, Pending, clear_pending, complete_binding,
    fetch_sy_player, pending_grant, sync_lock, verify_player,
)

sytb = on_regex(r'^sytb$', priority=5, block=True)

file_receiver = on_message(priority=25, rule=rule_is_private, block=False)

get_sync_code = on_regex(r"^获取同步码$", rule=rule_is_private, priority=5, block=True)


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
    """与历史缓存保持一致，忽略记录顺序和字典键顺序。"""
    def stable_json(data: Any) -> bytes:
        return orjson.dumps(data, option=orjson.OPT_SORT_KEYS)

    return hashlib.md5(stable_json(sorted(records, key=stable_json))).hexdigest()


async def get_sy_and_upload(aid: int, actor: Actor | None = None) -> AchUpdateReport:
    async with sync_lock(aid):
        player = await fetch_sy_player(aid, actor)
        records = player.data["records"]
        achs = utils.sync.get_sy_records(records)
        failed = len(records) - len(achs)
        if failed and not achs:
            raise ValueError("水鱼成绩全部解析失败")
        await verify_player(aid, actor, player)
        return await _upload_sy(aid, records, achs, failed)


async def _upload_sy(aid: int, records: list[dict], achs: list[MaiChartAch], failed: int) -> AchUpdateReport:
    # 部分成功时允许下次重试，不刷新成功哈希和检查时间。
    sy_hash = None
    if not failed:
        sy_hash = await _build_sy_records_hash(records)
        if await services.achievement.check_diving_fish(aid=aid, hash=sy_hash):
            return AchUpdateReport(server=Server.CN, provider=DIVING_FISH_PROVIDER)
    report = await services.achievement.update_achievements(
        achs=achs, server=Server.CN, provider=DIVING_FISH_PROVIDER, aid=aid, diving_fish_hash=sy_hash
    )
    report.new_failed(failed)
    return report


async def check_sync_cn(*, aid: int, ignore_cache_expire: bool = False) -> AchUpdateReport | None:
    if await services.user.get_default_provider(aid=aid, server=Server.CN) != DIVING_FISH_PROVIDER:
        return None
    if not ignore_cache_expire:
        check_at = await services.user.get_diving_fish_check_at(aid=aid)
        if datetime.now(timezone.utc) - check_at < timedelta(hours=config.DATA_PROVIDER_CACHE_EXPIRATION):
            return None
    return await get_sy_and_upload(aid)


async def refresh_cn_for_query(
    bot: Bot, event: Event, matcher: Matcher, reply: Reply, *, target_aid: int, drawing_b50: bool = False
) -> str:
    """查歌和完成表按缓存刷新，B50 强制检查。返回随本地结果发送的提示。"""
    try:
        report = await check_sync_cn(aid=target_aid, ignore_cache_expire=drawing_b50)
        sender = getattr(event, "from_", None)
        name = (sender.username or sender.first_name) if sender else "maimai"
        payload: list[tuple[str, Any]] = [("at", (name, int(event.get_user_id())))]
        if report and report.imageabled:
            if target_aid == await get_aid(bot, event):
                payload.append(("text", f" 已同步水鱼数据，{report.build_summary()}"))
                if image := report.build_image():
                    payload.append(("image", image_gen.get_image_bytes(image)))
            else:
                payload.append(("text", await reply("b50.other_updated")))
        if drawing_b50:
            payload.append(("text", await reply("b50.drawing")))
        if len(payload) > 1:
            await build_msg(matcher, event, payload, tag="send")
    except ConsentRequired:
        return await reply("sync.sy.need_consent")
    except DivingFishError as exc:
        if exc.status == 429:
            return await reply("sync.sy.rate_limited", seconds=exc.retry_after)
        if exc.status == 401:
            return await reply("sync.sy.auth_failed")
        return await reply("sync.sy.unavailable")
    except (AccountChanged, BindingConflict):
        return await reply("sync.sy.conflict")
    except Exception as exc:
        logger.warning(f"水鱼自动刷新失败，继续使用本地成绩 ({type(exc).__name__})")
        return await reply("sync.sy.unavailable")
    return ""


def _import_report_payload(report: AchUpdateReport) -> list[tuple[str, Any]]:
    payload: list[tuple[str, Any]] = [("text", report.build_summary())]
    try:
        if diff_img := report.build_image():
            payload.append(("image", image_gen.get_image_bytes(diff_img)))
    except Exception:
        logger.exception("生成成绩导入报告图片失败")
    return payload


_pollers: dict[Actor, asyncio.Task[None]] = {}


@get_driver().on_shutdown
async def _stop_pollers() -> None:
    tasks = list(_pollers.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def _binding_reply(matcher: Matcher, event: Event, message: str) -> None:
    payload: list[tuple[str, Any]] = []
    if not rule_is_private(event):
        sender = getattr(event, "from_", None)
        name = (sender.username or sender.first_name) if sender else "maimai"
        payload.append(("at", (name, int(event.get_user_id()))))
    payload.append(("text", message))
    await build_msg(matcher, event, payload, tag="send")


async def _poll_and_notify(matcher: Matcher, event: Event, actor: Actor, pending: Pending) -> None:
    try:
        username, name = await complete_binding(actor, pending)
    except Exception as exc:
        logger.info(f"水鱼绑定未完成 ({type(exc).__name__})")
        message = "未完成水鱼绑定。"
    else:
        message = f"水鱼绑定成功！\n用户名：{username}\n昵称：{name}\n发送 sytb 即可同步成绩。"
    try:
        await _binding_reply(matcher, event, message)
    except Exception as exc:
        logger.warning(f"无法发送水鱼绑定结果 ({type(exc).__name__})")


@sytb.handle()
async def sytb_handled(bot: Bot, event: Event, matcher: Matcher, reply: Reply = reply):
    """处理命令: sytb (水鱼同步)"""
    aid = await get_aid(bot, event)
    maiuser = await services.user.get_or_create(aid=aid)
    actor = Actor(
        "telegram" if isinstance(bot, TGBot) else "onebot v11",
        event.get_user_id(),
    )
    try:
        report = await get_sy_and_upload(aid, actor)
    except ConsentRequired:
        pending = pending_grant(actor, aid)
        if not pending:
            await matcher.finish("未完成水鱼绑定。")
            return
        if actor in _pollers:
            await matcher.finish("正在等待水鱼授权，请打开之前的链接。")
            return
        message = f"请由发起人本人打开链接授权水鱼查分器。请勿代点或转发，完成后我会通知你。\n{pending.grant.link}"
        # create_task 保留当前 NoneBot 会话上下文，后续通知回到原消息所在会话。
        task = asyncio.create_task(_poll_and_notify(matcher, event, actor, pending))
        _pollers[actor] = task

        def cleanup(done: asyncio.Task[None]) -> None:
            if _pollers.get(actor) is done:
                del _pollers[actor]
            clear_pending(actor, pending)

        task.add_done_callback(cleanup)
        try:
            await _binding_reply(matcher, event, message)
        except BaseException:
            task.cancel()
            raise
        return
    except DivingFishError as exc:
        if exc.status == 429:
            message = f"水鱼请求已限流，请在 {exc.retry_after} 秒后重试。"
        elif exc.error == "not_configured":
            message = "尚未配置水鱼 OAuth 凭据，请联系管理员。"
        elif exc.status == 401:
            message = "水鱼认证失败，请重试。若持续失败，请联系管理员检查应用凭据。"
        elif exc.status == 403 or exc.error in ("invalid_client", "invalid_scope"):
            message = "水鱼应用凭据或权限异常，请联系管理员。"
        else:
            message = f"水鱼响应异常（HTTP {exc.status}），请稍后重试。"
        await matcher.finish(message)
        return
    except AccountChanged:
        await matcher.finish("水鱼账号或成绩与历史数据不符，已暂停合并。请核对账号并联系管理员。")
        return
    except BindingConflict:
        await matcher.finish("账号绑定已变化或存在冲突，已停止同步。请核对绑定后重试。")
        return
    except httpx.RequestError:
        await matcher.finish("暂时无法连接水鱼，请稍后重试。")
        return
    except Exception as exc:
        logger.warning(f"水鱼同步失败 ({type(exc).__name__})")
        await matcher.finish("水鱼同步失败，请稍后重试。")
        return

    payload: list[tuple[str, Any]] = [("at", (maiuser.get_username(), int(event.get_user_id())))]
    if report.imageabled:
        if report.has_changes:
            await matcher.send(await reply("sync.sy.synced"))
        payload.extend(_import_report_payload(report))
    else:
        payload.append(("text", await reply("sync.sy.no_update")))
    await build_msg(matcher, event, payload, tag="finish")


@get_sync_code.handle()
async def get_sync_code_handled(bot: Bot, event: Event, matcher: Matcher, reply: Reply = reply):
    issue = await services.websync.create_pairing_code(aid=await get_aid(bot, event))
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
            onebotv11_file_id = onebotv11_file_seg.data.get("file_id")
            assert type(onebotv11_file_id) is str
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

    aid = await get_aid(bot, event)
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
            aid=aid,
            resolve_shortid=resolve_shortid,
        )

        if not legacy_result.ach_list:
            report = AchUpdateReport(server=Server.JP, provider=LYRASYNC_PROVIDER)
        else:
            try:
                report = await services.achievement.update_achievements(
                    achs=legacy_result.ach_list,
                    server=Server.JP,
                    provider=LYRASYNC_PROVIDER,
                    aid=aid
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
            report = await services.achievement.ingest_records(file_data, aid=aid)
        except Exception as e:
            logger.error(f"成绩记录入库失败: {e}")
            await matcher.finish("同步到数据库时出错了……请联系监护人确认情况哦qwq")
            return

        await build_msg(matcher, event, _import_report_payload(report), tag='finish')
        return

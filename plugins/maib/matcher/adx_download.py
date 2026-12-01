import asyncio
import re
import time
from typing import Any, Optional
from pathlib import Path

from nonebot import logger, on_regex, on_notice
from nonebot.params import RegexGroup
from nonebot.internal.matcher import Matcher
from nonebot.adapters import Bot, Event

# -- platform adapter --
from nonebot.adapters.onebot.v11 import (Bot as OneBotV11Bot,
                                         Event as OneBotV11Event,
                                         MessageEvent as OneBotV11MessageEvent,
                                         GroupMessageEvent as OneBotV11GroupMessageEvent,
                                         PrivateMessageEvent as OneBotV11PrivateMessageEvent,
                                         GroupUploadNoticeEvent as OneBotV11GroupUploadNoticeEvent)
from nonebot.adapters.onebot.v11.exception import NetworkError

from nonebot.adapters.telegram import Bot as TGBot, Event as TGEvent
from nonebot.adapters.telegram.event import MessageEvent as TGMessageEvent

from . import rule_is_group, rule_is_self
from .. import services, utils
from ..utils import file_api, MaiData
from . import Reply, reply


def rule_is_group_upload_notice(event: Event) -> bool:
    return isinstance(event, OneBotV11GroupUploadNoticeEvent)


# 下载谱面
adx_download = on_regex(r"^下载[铺谱]面\s*(?:[iI][dD])?\s*(\d*)\s*(.*)$", priority=10, block=True)
adx_download_en = on_regex(r"^download\s*(?:[iI][dD])?\s*(\d*)\s*(.*)$", priority=10, block=True)
# 群文件上传 notice，用于处理 upload_group_file 超时但实际成功的场景
group_upload_notice = on_notice(priority=1, block=False, rule=(rule_is_group and rule_is_self and rule_is_group_upload_notice))


GROUP_UPLOAD_CONFIRM_TIMEOUT: float = 120.0  # 上传 API 超时后，回查确认的最长等待时间
GROUP_UPLOAD_POLL_INTERVAL: float = 5.0  # 回查轮询间隔
_GROUP_UPLOAD_WAITERS: dict[tuple[int, str, int], list[asyncio.Future[dict[str, Any]]]] = {}
FILE_EXPIRE_SECONDS = 72 * 3600  # 72 小时
ADX_FOLDER_NAME = "maib-adx"



@group_upload_notice.handle()
async def group_upload_notice_handled(event: OneBotV11GroupUploadNoticeEvent):
    """处理群文件上传 notice，唤醒等待的 future"""
    file_name: str = event.file.name
    file_size: int = event.file.size
    qq_group: int = event.group_id

    if not file_name or file_size is None:
        logger.debug(f"群文件上传 notice 字段缺失，忽略: name={file_name} size={file_size}")
        return

    key = (qq_group, file_name, file_size)
    waiters = _GROUP_UPLOAD_WAITERS.pop(key, [])
    logger.info(f"群文件上传 notice: {file_name} ({file_size}B) group={qq_group}，唤醒等待者 {len(waiters)}")
    
    for future in waiters:
        if not future.done():
            future.set_result(event.file.dict())


async def _cleanup_expired_group_files(bot: OneBotV11Bot, qq_group: int, folder: str):
    """清理指定文件夹下超过 72 小时的文件"""    
    files_info = await file_api.OneBotV11FileAPI.get_group_files_by_folder(bot, qq_group, folder)
    if isinstance(files_info, Exception):
        logger.error(f"获取群文件失败: {files_info}")
        return

    files = files_info.get("files", [])
    # 按照 modify_time 排序，从旧到新
    files.sort(key=lambda x: x.get("modify_time", 0))
    
    now = time.time()
    for file in files:
        modify_time = file.get("modify_time", 0)
        if now - modify_time > FILE_EXPIRE_SECONDS:
            try:
                f_id = file.get("file_id")
                await bot.call_api("delete_group_file", group_id=str(qq_group), file_id=str(f_id))
                logger.info(f"已删除过期文件: {file.get('file_name')}")
            except Exception as e:
                logger.error(f"删除过期文件失败: {e}")
        else:
            # 由于已排序，遇到未过期的文件即可停止
            break


async def _get_or_create_adx_folder(bot: OneBotV11Bot, qq_group: int) -> Optional[str]:
    """获取或创建 ADX_FOLDER_NAME 文件夹"""
    try:
        root_folder = await file_api.OneBotV11FileAPI.get_group_root_files(bot, qq_group)
        for fd in root_folder.get("folders", []):
            if fd.get("folder_name") == ADX_FOLDER_NAME:
                return fd["folder_id"]

        # 未找到文件夹，尝试创建
        created = await file_api.OneBotV11FileAPI.create_group_file_folder(bot, qq_group, ADX_FOLDER_NAME)
        return created.get("groupItem", {}).get("folderInfo", {}).get("folderId")

    except Exception as e:
        logger.error(f"群文件夹获取失败: {type(e).__module__}.{type(e).__qualname__}: {e}")
        return None


async def _confirm_group_file_uploaded(
    bot: OneBotV11Bot,
    qq_group: int,
    file_name: str,
    file_size: int,
    folder: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """notice 超时后回查群文件，确认文件是否实际上传成功"""
    try:
        if folder:
            files_info = await file_api.OneBotV11FileAPI.get_group_files_by_folder(bot, qq_group, folder)
        else:
            files_info = await file_api.OneBotV11FileAPI.get_group_root_files(bot, qq_group)
    except Exception as e:
        logger.error(f"回查群文件失败: [{type(e).__module__}.{type(e).__qualname__}] {e}")
        return None

    if isinstance(files_info, Exception):
        logger.error(f"回查群文件失败: {files_info}")
        return None

    files = (files_info or {}).get("files") or []
    for file in files:
        if file.get("file_name") != file_name:
            continue
        remote_size = file.get("file_size")
        if remote_size is None or int(remote_size) == int(file_size):
            return file
        logger.warning(f"回查到同名文件但大小不符: {file_name} 本地={file_size} 远端={remote_size}")
    return None


async def onebot_v11_group_upload(
    bot: OneBotV11Bot,
    qq_group: int,
    file_name: str,
    file_path: Path,
    file_size: int,
    folder: Optional[str] = None
) -> Optional[Exception]:
    """处理 OneBotV11 群文件上传请求"""
    # 尝试查找或创建 ADX_FOLDER_NAME 文件夹    
    # 锁定等待
    lock_key = (qq_group, file_name, file_size)
    lock_future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    _GROUP_UPLOAD_WAITERS.setdefault(lock_key, []).append(lock_future)

    # 尝试上传文件
    try:
        result = await file_api.OneBotV11FileAPI.update_group_file(
            bot=bot, group_id=qq_group, file_path=file_path, file_name=file_name, folder_id=folder, use_stream=True
        )

    except NetworkError as e:
        # API 超时只说明响应没在客户端超时时间内回来，服务端可能仍在上传。
        # 实测 NapCat 不会对自己上传的文件推送 group_upload notice，因此不再干等 notice，
        # 改为短间隔轮询回查群文件（notice 若恰好到达则直接采用）。
        logger.info(f"群文件上传 API 超时，开始轮询回查群文件确认结果（间隔 {GROUP_UPLOAD_POLL_INTERVAL}s，上限 {GROUP_UPLOAD_CONFIRM_TIMEOUT}s）")
        deadline = time.monotonic() + GROUP_UPLOAD_CONFIRM_TIMEOUT
        result = None
        while True:
            if lock_future.done():
                notice_file = lock_future.result()
                logger.info(f"群文件上传 notice 已到达: {file_name}")
                result = {"file_id": notice_file.get("id") or notice_file.get("file_id"), "file": notice_file}
                break
            confirmed = await _confirm_group_file_uploaded(bot, qq_group, file_name, file_size, folder)
            if confirmed is not None:
                logger.info(f"回查确认文件已上传: {file_name} file_id={confirmed.get('file_id')}")
                result = {"file_id": confirmed.get("file_id"), "file": confirmed}
                break
            if time.monotonic() >= deadline:
                logger.error(f"回查超时（{GROUP_UPLOAD_CONFIRM_TIMEOUT}s）仍未确认上传: {file_name}")
                return e
            await asyncio.sleep(GROUP_UPLOAD_POLL_INTERVAL)

    except Exception as e:
        return e

    finally:
        # 清理锁定等待
        if waiters := _GROUP_UPLOAD_WAITERS.get(lock_key):
            try:
                waiters.remove(lock_future)
            except ValueError:
                pass
        else:
            _GROUP_UPLOAD_WAITERS.pop(lock_key, None)
    
    if result.get("file_id", None) is None:
        return Exception("未获取到 file_id")

    # 文件夹清理逻辑
    if folder:
        await _cleanup_expired_group_files(bot, qq_group, folder)
    return None


async def telegram_upload(
    bot: TGBot,
    chat_id: int,
    shortid: int,
    file_name: str,
    file_path: Path,
) -> Optional[Exception]:
    """处理 Telegram 文件上传请求"""
    if not file_path.exists():
        return IOError(f"文件不存在: {file_path}")

    file_bytes = file_path.read_bytes()
    try:
        tg_msg_obj = await bot.send_document(
            chat_id=chat_id,
            document=(file_name, file_bytes)
        )
    except Exception as e:
        return e

    # 回写缓存
    file_id = None
    if tg_msg_obj.document:
        file_id = tg_msg_obj.document.file_id
        endname = "adx" if file_name.endswith(".adx") else "zip"
        await services.archive.update_telegram_file_id(shortid, file_id, endname=endname)
    return None

@adx_download.handle()
@adx_download_en.handle()
async def adx_download_handled(
    bot: Bot, event: Event, matcher: Matcher, groups: tuple = RegexGroup(), reply: Reply = reply): 
    """处理命令: 下载谱面11568"""
    # 硬编码拦截：OneBotV11 私聊暂时不支持谱面下载
    if isinstance(event, OneBotV11PrivateMessageEvent):
        await matcher.finish("由于部分原因，暂停私聊谱面发送，请通过支持的群聊或加入 672460250 下载谱面~")
        return

    raw_short_id, archive_type = groups
    archive_type = archive_type.strip().lower()
    target_shortid: Optional[int] = int(raw_short_id) if raw_short_id.isdigit() else None

    if target_shortid is None:
        # 未显式指定 ID，尝试从回复消息中提取
        replied_text = None
        if isinstance(event, OneBotV11MessageEvent):
            if reply_msg := event.reply:
                replied_text = reply_msg.message.extract_plain_text()
        elif isinstance(event, TGMessageEvent):
            if reply_msg := event.reply_to_message:
                replied_text = reply_msg.message.extract_plain_text()

        if replied_text:
            if match := re.search(r"(\d+)", replied_text):
                target_shortid = int(match.group(1))

    if target_shortid is None:
        # 仍然未找到 ID，视为误触
        # **大家当做无事发生**
        return

    if not (0 < target_shortid < 999999):
        # ID 不合法
        await matcher.finish(await reply("ad.bad_id"))
        return

    maidata: Optional[MaiData] = await services.catalog.get_maidata(target_shortid)
    if maidata is None:
        await matcher.finish(await reply("ad.no_maidata", shortid=target_shortid))
        return

    chart_file_path = maidata.get_zip_path()
    if chart_file_path is None or not chart_file_path.exists():
        await matcher.finish(await reply("ad.no_chart_file", short_id=target_shortid))
        return

    file_ext = "zip" if "zip" in archive_type else "adx"
    file_name = f"{target_shortid}.{file_ext}"
    title = maidata.title
    size = chart_file_path.stat().st_size
    size_mb = round(chart_file_path.stat().st_size / (1024 * 1024), 2)

    # 开始着手上传
    await matcher.send(await reply("ad.prepare",
                                   shortid=target_shortid, size=f"{size_mb}MB"))

    if isinstance(event, OneBotV11MessageEvent) and isinstance(bot, OneBotV11Bot):
        # OneBotV11
        if isinstance(event, OneBotV11GroupMessageEvent):
            # 群消息
            folder = await _get_or_create_adx_folder(bot, event.group_id)
            e = await onebot_v11_group_upload(
                bot=bot,
                qq_group=event.group_id,
                file_name=file_name,
                file_path=chart_file_path,
                file_size=size,
                folder=folder,
            )
            if e is not None:
                logger.error(f"OneBotV11 群聊上传失败: [{type(e).__module__}.{type(e).__qualname__}] {e}")
                await matcher.finish(await reply("ad.error"))
                return
            if not folder:
                await matcher.finish(await reply("ad.warn.no_folder", folder_name=ADX_FOLDER_NAME, song_name=title))
            else:
                await matcher.finish(await reply("ad.success.qq_group", song_name=title))
            
        elif isinstance(event, OneBotV11PrivateMessageEvent):
            # 私聊消息
            try:
                await file_api.OneBotV11FileAPI.upload_private_file(
                    bot,
                    event.get_user_id(),
                    chart_file_path,
                    file_name=file_name,
                    use_stream=True,
                )
            except Exception as e:
                logger.error(f"OneBotV11 私聊上传失败: [{type(e).__module__}.{type(e).__qualname__}] {e}")
                await matcher.finish(await reply("ad.error"))
                return
            await matcher.finish(await reply("ad.success.qq_private", song_name=title))

    elif isinstance(event, TGMessageEvent) and isinstance(bot, TGBot):
        session_id = event.get_session_id()
        chat_id = int(session_id.split("_")[-1])

        document = maidata.get_telegram_cache(file_ext)
        if document:
            try:
                # 缓存命中，尝试直接发送文件
                await bot.send_document(
                    chat_id=chat_id,
                    document=document
                )
                logger.info(f"Telegram file_id 缓存命中，已触发秒传: {document}")
                await matcher.finish(await reply("ad.success.tg", song_name=title))
                return
            except Exception as e:
                # 极少情况下，TG 端的 file_id 可能会失效，需要重新上传
                logger.warning(f"Telegram 缓存失效: [{type(e).__module__}.{type(e).__qualname__}] {e}")
        
        # 触发 TG 普通上传逻辑
        e = await telegram_upload(
            bot=bot,
            chat_id=chat_id,
            shortid=target_shortid,
            file_name=file_name,
            file_path=chart_file_path
        )
        if e is not None:
            logger.error(f"Telegram 上传失败: [{type(e).__module__}.{type(e).__qualname__}] {e}")
            await matcher.finish(await reply("ad.error"))
            return
        await matcher.finish(await reply("ad.success.tg", song_name=title))

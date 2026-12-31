"""sync/ 数据同步、缓存与查分器适配模块"""
from __future__ import annotations

import base64
import gzip
import re
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Literal, Mapping, Optional, Sequence

import orjson

from .models import MaiChartAch, MaiData, MaiRecord, MaiRecordBox
from .enums import Server
from .constants import LYRASYNC_PROVIDER, DIVING_FISH_PROVIDER
from ..utils.map import Difficulties, Combos, Syncs


__all__ = [
    # 水鱼数据解析
    "parse_sy_player_record",
    "get_sy_records",
    # lyra-maisync 数据解析
    "ParsedMaisync",
    "parse_maisync",
    "normalize_legacy_lyra_record",
    "build_legacy_lyra_ach_list",
    "LegacyLyraImportResult",
]


_LYRA_HEADER_PATTERN = re.compile(
    r'^lyra_maisync:json\.gz\.base64:(?P<version>v[0-9a-z.\-]+);(?P<payload>.+)$'
)


@dataclass(slots=True)
class LegacyLyraRecord:
    """旧版 lyra-maimai 导入记录的标准化结果"""

    title: str
    record_type: str
    difficulty: int
    server: Server
    achievement: float
    dxscore: int
    combo: int
    sync: int
    play_at: datetime | None = None


@dataclass(slots=True)
class LegacyLyraImportResult:
    """旧版 lyra-maimai 导入的解析结果"""

    ach_list: list[MaiChartAch] = field(default_factory=list)
    unmatched_titles: list[str] = field(default_factory=list)
    invalid_diff_items: list[str] = field(default_factory=list)
    parse_failed_items: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ParsedMaisync:
    kind: Literal["legacy", "dxra", "v3"]
    version: str
    data: list[Any]


def parse_maisync(raw_bytes: bytes) -> ParsedMaisync | None:
    """按内容识别旧版脚本、dxrating v1 和 lyra-maisync 压缩数据。"""
    raw = raw_bytes.strip()
    if raw.startswith((b"[", b"{")):
        try:
            data = orjson.loads(raw)
        except orjson.JSONDecodeError:
            return None
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            return None
        head = data[0]
        sheet_id = head.get("sheetId")
        if isinstance(sheet_id, str) and "__dxrt__" in sheet_id:
            return ParsedMaisync("legacy", "v0.2.3", data)
        if "identity" in head and "sheetId" in head:
            return ParsedMaisync("dxra", "dxra_v1", data)
        return None

    try:
        match = _LYRA_HEADER_PATTERN.fullmatch(raw.decode("utf-8"))
        if not match:
            return None
        compressed = base64.b64decode(match["payload"], validate=True)
        data = orjson.loads(gzip.decompress(compressed))
    except (ValueError, OSError, EOFError, zlib.error):
        return None
    if not isinstance(data, list) or not data or not match["version"].startswith("v0.3."):
        return None
    return ParsedMaisync("v3", match["version"], data)


def normalize_legacy_lyra_record(record: Mapping[str, Any]) -> LegacyLyraRecord:
    """将旧版导入记录标准化为固定结构。"""
    return LegacyLyraRecord(
        title=str(record.get('title', '')).strip() or 'Unknown',
        record_type=str(record.get('type', 'sd')).lower(),
        difficulty=Difficulties.find_id(str(record.get('diff', ''))) or -1,
        server=Server.parse(record.get('server', 'JP')),
        achievement=float(record.get('achievement', 0)),
        dxscore=int(record.get('dxscore', 0)),
        combo=Combos.find_id(str(record.get('combo', '')).lower()) or 0,
        sync=Syncs.find_id(str(record.get('sync', '')).lower()) or 0,
        play_at=_parse_play_time(record.get('play_time')),
    )


def _normalize_cabinet(value: Any) -> str:
    cabinet = str(value or 'sd').strip().upper()
    if cabinet == 'DX':
        return 'DX'
    if cabinet == 'SD':
        return 'SD'
    raise ValueError(f'非法 cabinet: {value!r}')


def _normalize_record_type(value: Any) -> str:
    record_type = str(value or 'history').strip().lower()
    if record_type in ('history', 'best'):
        return record_type
    raise ValueError(f'非法记录类型: {value!r}')


def _parse_play_time(value: Any) -> datetime | None:
    if value is None or value == '':
        return None
    timestamp = int(value)
    if timestamp == 0:
        return None
    if timestamp < 0:
        raise ValueError(f'非法游玩时间: {value!r}')
    return datetime.fromtimestamp(timestamp, tz=timezone.utc)


def normalize_record(
    record: Mapping[str, Any], *, aid: int, submitted_at: datetime | None = None,
) -> MaiRecord:
    title = str(record.get('title', '')).strip()
    if not title:
        raise ValueError('空标题记录')

    difficulty = Difficulties.find_id(str(record.get('diff', ''))) or -1
    if difficulty < 0:
        raise KeyError(f"{title}[{record.get('diff', '?')}]")

    submitted_at = submitted_at or datetime.now(timezone.utc)
    play_at = _parse_play_time(record.get('play_time')) or submitted_at

    cabinet = _normalize_cabinet(record.get('cabinet', 'sd')).upper()
    assert cabinet in ('SD', 'DX')
    record_type = _normalize_record_type(record.get('type', 'history'))
    assert record_type in ('history', 'best')
    achievement = int(round(float(record.get('achievement', 0.0)) * 10000))
    server = Server.parse(record.get('server', 'JP'))

    return MaiRecord(
        id=None,
        title=title,
        cabinet=cabinet,
        shortid=None,
        difficulty=difficulty,
        server=server,
        provider=LYRASYNC_PROVIDER,
        aid=aid,
        category=record_type,
        achievement=achievement,
        dxscore=int(record.get('dxscore', 0)),
        combo=Combos.find_id(record.get('combo', '')) or 0,
        sync=Syncs.find_id(record.get('sync', '')) or 0,
        play_at=play_at,
        update_at=submitted_at,
    )


def _format_parse_failed_title(record: Mapping[str, Any]) -> str:
    return str(record.get('title', '')).strip() or '(无标题)'


def _format_invalid_diff_title(record: Mapping[str, Any]) -> str:
    title = str(record.get('title', '')).strip() or 'Unknown'
    return f"{title}[{record.get('diff', '?')}]"


# For: `/webapi/__init__.py`, `~/matcher/sync.py`

def build_records(
    file_data: Sequence[object], *, aid: int, submitted_at: datetime | None = None,
) -> MaiRecordBox:
    records = MaiRecordBox()
    submitted_at = submitted_at or datetime.now(timezone.utc)
    for raw_record in file_data:
        if not isinstance(raw_record, Mapping):
            records.parse_failed(f"[unexpected type] {type(raw_record).__name__}")
            continue
        title = str(raw_record.get('title', '')).strip() or 'Unknown'
        try:
            record = normalize_record(raw_record, aid=aid, submitted_at=submitted_at)
            records.add(record)
        except KeyError:
            diff = str(raw_record.get('diff', '?'))
            records.invalid(title, diff)
        except Exception:
            records.parse_failed(title)
    return records


# For: `~/matcher/sync.py`
async def build_legacy_lyra_ach_list(
    file_data: Sequence[object],
    *,
    aid: int,
    resolve_shortid: Callable[[str, str], Awaitable[tuple[Optional[int], str]]],
) -> LegacyLyraImportResult:
    """将旧版导入 JSON 转换成可入库的成绩对象列表。"""
    result = LegacyLyraImportResult()
    title_type_cache: dict[tuple[str, str], tuple[Optional[int], str]] = {}

    for record in file_data:
        if not isinstance(record, Mapping):
            result.parse_failed_items.append(f"[unexpected type] {type(record).__name__}")
            continue
        try:
            parsed = normalize_legacy_lyra_record(record)
            if parsed.server != Server.JP:
                raise ValueError("Legacy LyraSync only supports JP")
            cache_key = (parsed.title, parsed.record_type)

            if cache_key not in title_type_cache:
                title_type_cache[cache_key] = await resolve_shortid(
                    parsed.title,
                    parsed.record_type,
                )

            shortid, display_title = title_type_cache[cache_key]
            if shortid is None:
                result.unmatched_titles.append(display_title)
                continue

            if parsed.difficulty < 0:
                result.invalid_diff_items.append(_format_invalid_diff_title(record))
                continue

            result.ach_list.append(
                MaiChartAch(
                    shortid=shortid,
                    difficulty=parsed.difficulty,
                    server=parsed.server,
                    provider=LYRASYNC_PROVIDER,
                    aid=aid,
                    achievement=round(parsed.achievement * 10_000),
                    dxscore=parsed.dxscore,
                    combo=parsed.combo,
                    sync=parsed.sync,
                    play_at=parsed.play_at,
                )
            )

        except Exception:
            result.parse_failed_items.append(_format_parse_failed_title(record))
            continue
    
    return result


def _parse_single_sy_record(record: dict, server: Server = Server.CN) -> Optional[MaiChartAch]:
    """将单条原始 record 字典解析为 MaiChartAch 对象，若无效则返回 None"""
    shortid = record.get("song_id")
    level_idx = record.get("level_index")
    if type(shortid) is not int or not 0 < shortid < 2**31:
        return None
    if type(level_idx) is not int or not 0 <= level_idx <= 4:
        return None
    if "achievements" not in record or isinstance(record["achievements"], bool):
        return None
    try:
        achievement = round(float(record["achievements"]) * 10_000)
        dxscore = int(record.get("dxScore", 0))
        play_at = _parse_play_time(record.get("play_time"))
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    # 宴谱 achievement 可超过 101%，统一放宽上限（普通谱仍受 101% 实际值约束）
    if not 0 <= achievement <= 2_020_000 or not 0 <= dxscore < 2**31:
        return None
    if not all(isinstance(record.get(key, ""), str) for key in ("fc", "fs")):
        return None

    return MaiChartAch(
        shortid=shortid,
        difficulty=level_idx + 2,
        server=server,
        provider=DIVING_FISH_PROVIDER,
        aid=None,
        achievement=achievement,
        dxscore=dxscore,
        combo=Combos.find_id(record.get("fc", "").lower()) or 0,
        sync=Syncs.find_id(record.get("fs", "").lower()) or 0,
        update_at=datetime.now(timezone.utc),
        play_at=play_at,
    )

def parse_sy_player_record(maidata: MaiData, records: list, server: Server = Server.CN) -> MaiData:
    """解析水鱼玩家记录并更新到 MaiData 对象中"""
    for record in records:
        if record.get("song_id") != maidata.shortid:
            continue
            
        ach = _parse_single_sy_record(record, server=server)
        if ach and (chart := maidata.get_chart(ach.difficulty)):
            chart.set_ach(ach)
    
    return maidata        

# For: `~/matcher/sync.py`
def get_sy_records(records: Sequence[object]) -> list[MaiChartAch]:
    """跳过单条格式错误或不支持的谱面，由调用方统计失败数。"""
    return [
        ach for record in records 
        if isinstance(record, dict) and (ach := _parse_single_sy_record(record)) is not None
    ]

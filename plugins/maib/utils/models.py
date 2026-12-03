"""utils/models.py 核心数据模型模块"""
from __future__ import annotations

import io
from datetime import datetime
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Literal, TypedDict
from contextlib import contextmanager, ExitStack
from collections.abc import Generator
from PIL import Image

from nonebot import logger
from nonebot_plugin_localstore import get_plugin_data_dir

from .calculator import get_dxrating, get_dxscore_max, get_dxscore_star_count, get_level_plus_line
from .constants import DEFAULT_DATETIME, DEFAULT_PROVIDER
from .map import Versions
from .enums import Server, ServerScope, SLevelSource, B50SpecialTag
from .type import Achievement

from .. import config


__all__ = [
    "MaiAlias",
    "MaiChartAch",
    "MaiChart",
    "MaiData",
    "DXRatingData",
    "AllStr",
    "MaiB50Data",
    "MaiUser",
]


@dataclass
class MaiAlias:
    """maimai 歌曲别名信息"""
    shortid: int
    alias: str
    create_at: datetime
    create_qq: int


@dataclass
class MaiChartAch:
    """maimai 谱面成就信息"""
    shortid: int
    difficulty: int
    server: Server
    achievement: float  # TODO
    dxscore: int = 0
    dxscore_max: int = 0
    combo: int = 0
    sync: int = 0
    update_at: datetime = DEFAULT_DATETIME
    user_id: int = -1
    # 成绩数据来源；为空时由 services 层按服务器兜底
    provider: str = ""

    @property
    def dxscore_star_count(self) -> int:
        """根据 DXScore 和 DXScoreMax 计算星数"""
        return get_dxscore_star_count(self.dxscore, self.dxscore_max)

    @property
    def star(self) -> int:
        return self.dxscore_star_count

    @property
    def dxscore_tuple(self) -> tuple[int, int, int]:
        """
        返回 DXScore 相关的数值
        
        :return: `dxscore`, `dxscore_max`, `dxscore_star_count`
        """
        return self.dxscore, self.dxscore_max, self.dxscore_star_count

    def _check_compatibility(self, other: MaiChartAch):
        """检查两个 MaiChartAch 对象是否兼容"""
        if not isinstance(other, MaiChartAch):
            raise TypeError("只能接受 MaiChartAch")
        if self.shortid != other.shortid or self.difficulty != other.difficulty:
            raise ValueError("只能操作相同谱面的成绩数据")
        if self.server != other.server:
            raise ValueError("只能操作相同服务器的成绩数据")

    def update(self, other: MaiChartAch):
        """合并更新成就数据到当前对象"""
        if not other > self:
            # 无任何提升，合并和不合并等效
            return
        
        self.achievement = max(self.achievement, other.achievement)
        self.dxscore = max(self.dxscore, other.dxscore)
        self.combo = max(self.combo, other.combo)
        self.sync = max(self.sync, other.sync)
        self.update_at = datetime.now()

    def __add__(self, other: MaiChartAch) -> MaiChartAch:
        """合并两个 MaiChartAch 对象，返回新的对象"""
        self._check_compatibility(other)
        return MaiChartAch(
            shortid=self.shortid,
            difficulty=self.difficulty,
            server=self.server,
            achievement=max(self.achievement, other.achievement),
            dxscore=max(self.dxscore, other.dxscore),
            dxscore_max=max(self.dxscore_max, other.dxscore_max),
            combo=max(self.combo, other.combo),
            sync=max(self.sync, other.sync),
            update_at=datetime.now(),
            user_id=self.user_id,
            provider=self.provider or other.provider,
        )

    def __gt__(self, other: MaiChartAch) -> bool:
        """比较成就数据是否有任何提升"""
        self._check_compatibility(other)
        
        return (self.achievement > other.achievement
            or self.dxscore > other.dxscore
            or self.combo > other.combo
            or self.sync > other.sync)


@dataclass
class MaiChart:
    """maimai 谱面信息"""
    shortid: int
    difficulty: int
    lv_jp: float
    _id: Optional[int] = None
    lv_cn: Optional[float] = None
    lv_fit: Optional[float] = None
    designer: str = ""
    inote: str = ""
    notes: dict[str, int] = field(
        default_factory=lambda: {"tap": 0, "hold": 0, "slide": 0, "touch": 0, "break": 0}
    )
    _achs: dict[Server, Optional[MaiChartAch]] = field(
        default_factory=lambda: {server: None for server in Server}
    )

    @property
    def des(self) -> str:
        return self.designer

    @des.setter
    def des(self, value: str):
        self.designer = value

    @property
    def note_count(self) -> int:
        return sum(self.notes.values())

    @property
    def dxscore_max(self) -> int:
        return get_dxscore_max(self.note_count)

    def get_lv_str(self, source: SLevelSource = SLevelSource.JP, plus: int = 6) -> str:
        """获取谱面定数字符串表示，支持 JP/CN 服务器切换"""
        level = getattr(self, source.lv_field, None)
        if level is None:
            return "N/A"
        return f"{int(level)}+" if (level - int(level)) * 10 >= plus else f"{level}"

    def get_ach(self, server: Server = Server.JP) -> MaiChartAch:
        """返回该谱面在指定服务器的成绩数据"""
        ach = self._achs.get(server, None)
        if ach is None:
            # 如果不存在成就数据，返回一个标记为未游玩的 MaiChartAch 对象
            ach = MaiChartAch(
                shortid=self.shortid,
                difficulty=self.difficulty,
                server=server,
                achievement=-100
            )
        return ach

    def set_ach(self, ach: MaiChartAch):
        """设置该谱面在指定服务器的成绩数据"""
        ach.dxscore_max = self.dxscore_max
        self._achs[ach.server] = ach

    def update_ach(self, ach: MaiChartAch):
        """更新该谱面在指定服务器的成绩数据"""
        current = self._achs.get(ach.server)
        if current is None:
            self.set_ach(ach)
            return
        current.update(ach)

    def get_dxrating(self, server: Server = Server.JP, ap_bonus: int = 0,
                     *, achievement: Optional[Achievement] = None, combo: Optional[int] = None) -> int:
        """根据成就率和定数计算 DX Rating"""
        if achievement is None:
            ach_obj = self.get_ach(server)
            achievement = round(ach_obj.achievement * 10000)
            combo = ach_obj.combo
        else:
            combo = combo if combo is not None else 0
        level: float = getattr(self, SLevelSource.from_server(server).lv_field, -1)
        if level < 0:
            level = self.lv_jp  # fallback
        return get_dxrating(achievement=achievement, level=level, ap_bonus=ap_bonus, combo=combo)

    def set_notes(self, tap: int, hold: int, slide: int, touch: int, break_note: int):
        """根据参数设置谱面 Note 数量"""
        self.notes["tap"] = tap
        self.notes["hold"] = hold
        self.notes["slide"] = slide
        self.notes["touch"] = touch
        self.notes["break"] = break_note

    def lv_is_plus(self, source: SLevelSource | Server = SLevelSource.JP, version: Optional[int] = None,
                   plus: Optional[int] = None) -> bool:
        """判断谱面定数是否为加号定数"""
        if isinstance(source, Server):
            source = SLevelSource.from_server(source)
        if plus is None:
            if version is None:
                server = source.to_server() or Server.CN
                version = Versions.latest(server=server)
            plus = get_level_plus_line(version)
        level = getattr(self, source.lv_field, None)
        if level is None:
            return False
        return (level - int(level)) * 10 >= plus


@dataclass
class MaiData:
    """maimai 歌曲元数据"""
    shortid: int        # MaiData 乐曲唯一 ShortID
    title: str          # 乐曲名
    bpm: int            # 乐曲 BPM（速度）
    artist: str         # 乐曲艺术家
    genre: int          # 乐曲流派 ID
    cabinet: Literal['SD', 'DX']  # 乐曲谱面类型
    version_jp: int             # 乐曲在 JP 服务器的版本 ID
    version_cn: Optional[int]   # 乐曲在 CN 服务器的版本 ID
    converter: str              # 乐曲数据提供者
    img_path: Path              # 乐曲封面图片路径（相对）
    zip_path: Optional[Path] = None  # 乐曲数据压缩包路径（相对）

    is_utage: bool = False      # 是否为 UTAGE 曲目
    utage_tag: str = " "        # UTAGE 曲目标签
    buddy: bool = False         # 乐曲是否为 UTAGE/Buddy 曲目
    jp_is_plate_required: bool = True  # JP 服务器对应版本获取牌子时是否需要该乐曲
    cn_is_plate_required: bool = True  # CN 服务器对应版本获取牌子时是否需要该乐曲
    _charts: dict[int, Optional[MaiChart]] = field(
        default_factory=lambda: {i: None for i in range(1, 8)}
    )
    aliases: list[MaiAlias] = field(default_factory=list)

    # Telegram 文件 ID 缓存
    _tg_adx_id_cache: Optional[str] = None
    _tg_zip_id_cache: Optional[str] = None

    # 特殊字段
    _matched_alias: Optional[str] = None  # 搜索时触发的别名缓存
    _cached_image: Optional[Image.Image] = None

    @property
    def is_cabinet_dx(self) -> bool:
        return self.cabinet == "DX"

    @property
    def wholebpm(self) -> int:
        return self.bpm

    def is_plate_required(self, server: Server) -> bool:
        """返回指定服务器是否要求牌子。"""
        if server == Server.JP:
            return self.jp_is_plate_required
        if server == Server.CN:
            return self.cn_is_plate_required
        raise KeyError(f"Invalid server: {server}")

    def get_telegram_cache(self, file_type: Literal["adx", "zip"]) -> Optional[str]:
        """获取 Telegram 文件 ID 缓存"""
        if file_type == "adx":
            return self._tg_adx_id_cache
        elif file_type == "zip":
            return self._tg_zip_id_cache
        else:
            raise ValueError(f"Invalid file type: {file_type}")

    @staticmethod
    def _resolve_data_path(path: Path) -> Path:
        if path.is_absolute():
            return path
        elif config.CHART_DATA_DIR:
            return Path(config.CHART_DATA_DIR) / path
        else:
            return get_plugin_data_dir() / path

    def get_zip_path(self) -> Optional[Path]:
        """获取乐曲数据压缩包路径"""
        if not self.zip_path:
            return None
        return self._resolve_data_path(self.zip_path)

    @contextmanager
    def image(self) -> Generator[Optional[Image.Image], None, None]:
        """
        上下文管理器：打开图片，使用后自动关闭底层资源。
        """
        path_str = str(self._resolve_data_path(self.img_path))
        lower = path_str.lower()
        zip_pos = lower.find(".zip")

        # 1. 处理 zip 内图片
        if zip_pos >= 0:
            zip_end = zip_pos + len(".zip")
            zip_path = Path(path_str[:zip_end])
            inner_path = path_str[zip_end:].lstrip("/\\") or "bg.png"
            if not zip_path.exists():
                yield None
                return

            stack = ExitStack()
            try:
                zf = stack.enter_context(zipfile.ZipFile(zip_path))
                raw_data = zf.read(inner_path)
                buf = stack.enter_context(io.BytesIO(raw_data))

                img = Image.open(buf)
                stack.callback(img.close)

            except Exception as exc:
                stack.close()
                logger.error(f"Failed to open image in zip: {exc}")
                yield None
                return

        # 2. 处理普通文件图片
        else:
            p = Path(path_str)
            if not (p.exists() and p.is_file()):
                yield None
                return

            stack = ExitStack()
            try:
                img = Image.open(p)
                stack.callback(img.close)
            except Exception as exc:
                stack.close()
                logger.error(f"Failed to open image file: {exc}")
                yield None
                return

        with stack:
            yield img

    @property
    def charts(self) -> dict[int, MaiChart]:
        return {c.difficulty: c for c in self._charts.values() if c}

    def get_chart(self, diff: int) -> Optional[MaiChart]:
        """根据难度获取谱面对象"""
        if not 1 <= diff <= 7:
            raise ValueError("Difficulty must be between 1 and 7")
        return self._charts[diff]

    def set_chart(self, chart: MaiChart):
        """设置谱面对象"""
        if not 1 <= chart.difficulty <= 7:
            raise ValueError("Difficulty must be between 1 and 7")
        if chart.difficulty == 7:
            self.is_utage = True
            self.buddy = False
        elif chart.difficulty == 1 or 4 <= chart.difficulty <= 6:
            self.is_utage = False
            self.buddy = False
        self._charts[chart.difficulty] = chart

    def is_b15(self, version: int) -> bool:
        """判断该 MaiData 曲目是否属于对应版本 best15 部分（而不是 best35 部分）"""
        ver = self.version_jp
        limit = 0
        if version < 0:
            return False
        if version > 2000:
            ver = self.version_cn
            if ver is None:
              return False  # cn 服务器无该歌曲，肯定不属于
        elif version >= 25:
            limit = 1
        return ver >= version - limit

    def get_chart_dxrating(self, diff: int, server: Server, ap_bonus: int = 0) -> int:
        """获取指定难度谱面的 DXRating"""
        chart = self.get_chart(diff)
        if chart is None:
            return 0
        return chart.get_dxrating(server=server, ap_bonus=ap_bonus)

    def add_aliases(self, aliases: list[MaiAlias]):
        """添加别名列表（含去重逻辑）"""
        existing = {a.alias for a in self.aliases}
        for a in aliases:
            if a.shortid == self.shortid and a.alias not in existing:
                self.aliases.append(a)
                existing.add(a.alias)


@dataclass
class _StatMetrics:
    total: int = 0
    max: int = 0
    min: int = 0


class DXRatingData:
    total: int = 0
    b35: _StatMetrics = field(default_factory=_StatMetrics)
    b15: _StatMetrics = field(default_factory=_StatMetrics)

    def __init__(self, total: int = 0,
                 b35_total: int = 0, b35_max: int = 0, b35_min: int = 0,
                 b15_total: int = 0, b15_max: int = 0, b15_min: int = 0):
        self.total = total
        self.b35 = _StatMetrics(total=b35_total, max=b35_max, min=b35_min)
        self.b15 = _StatMetrics(total=b15_total, max=b15_max, min=b15_min)


class AllStr(TypedDict):
    JP: str
    CN: str


def _default_all_provider() -> AllStr:
    return {"JP": "lyrasync-oto", "CN": "diving-fish"}


def _default_all_update_at() -> AllStr:
    return {"JP": "Not Updated", "CN": "Not Updated"}


@dataclass(slots=True)
class MaiB50Data:
    dxrating: int
    current_version: int
    scope: ServerScope
    b35: list[tuple[MaiData, int]] = field(default_factory=list)
    b15: list[tuple[MaiData, int]] = field(default_factory=list)
    special_tag: Optional[str] = None
    all_provider: AllStr = field(default_factory=
                                 _default_all_provider)
    all_update_at: AllStr = field(default_factory=_default_all_update_at)

    @property
    def provider(self) -> str:
        if self.scope is ServerScope.ALL:
            raise ValueError("ALL scope has no single provider")
        return self.all_provider[self.scope.value]

    @property
    def update_at(self) -> str:
        if self.scope is ServerScope.ALL:
            raise ValueError("ALL scope has no single update time")
        return self.all_update_at[self.scope.value]


@dataclass
class MaiUser:
    user_id: int
    user_telegram_id: Optional[int] = None
    username: str = ''
    default_server: Server = Server.CN
    plate: tuple[int | None, int | None] = (None, None)

    jp_current_version: int = 0
    jp_update_time: datetime = DEFAULT_DATETIME
    jp_dxra_data: DXRatingData = field(default_factory=DXRatingData)
    cn_current_version: int = 0
    cn_update_time: datetime = DEFAULT_DATETIME
    cn_dxra_data: DXRatingData = field(default_factory=DXRatingData)

    @property
    def has_plate(self) -> bool:
        """若 plate 中的两个元素都是整数，则证明有牌子"""
        return all(isinstance(p, int) for p in self.plate)

    def get_username(self) -> str:
        """获取用户名，若未设置则返回 'maimai'"""
        return self.username or "maimai"

    def get_dxrating_data(self, server: Optional[Server] = None) -> DXRatingData:
        """获取指定服务器的 DXRating 数据"""
        if server is None:
            server = self.default_server
        if server == Server.JP:
            data = self.jp_dxra_data
        elif server == Server.CN:
            data = self.cn_dxra_data
        else:
            raise KeyError(f"Invalid server: {server}")
        return data

    def get_update_time(self, server: Optional[Server] = None) -> datetime:
        """获取指定服务器的更新日期"""
        if server is None:
            server = self.default_server
        if server == Server.JP:
            dt = self.jp_update_time
        elif server == Server.CN:
            dt = self.cn_update_time
        else: raise KeyError(f"Invalid server: {server}")
        return dt

    def get_formated_time(self, server: Optional[Server] = None) -> str:
        """获取指定服务器的更新日期（格式化字符串）"""
        dt = self.get_update_time(server=server)
        default_datetime = DEFAULT_DATETIME
        if dt.tzinfo is None:
            default_datetime = default_datetime.replace(tzinfo=None)
        elif default_datetime.tzinfo is None:
            default_datetime = default_datetime.replace(tzinfo=dt.tzinfo)
        if dt <= default_datetime: return "Not Updated"
        return f"{dt:%Y.%m.%d %H:%M:%S}"
        
    def get_current_version(self, server: Server) -> int:
        """获取指定服务器的当前版本号"""
        if server == Server.JP:
            ver = self.jp_current_version
        elif server == Server.CN:
            ver = self.cn_current_version
        else:
            raise KeyError(f"Invalid server: {server}")
        return ver


def _default_providers_factory() -> dict[Server, str]:
    return {server: DEFAULT_PROVIDER[server] for server in Server}

class LMaiDXRatingEntry(TypedDict):
    total: int
    max: int
    min: int

class LMaiDXRatingData(TypedDict):
    total: int
    b35: LMaiDXRatingEntry
    b15: LMaiDXRatingEntry

@dataclass
class LMaiB50AllData:
    dxrating: LMaiDXRatingData
    providers: dict[Server, str] = field(default_factory=_default_providers_factory)
    special_tag: B50SpecialTag = B50SpecialTag.STANDARD
    b35: list[tuple[MaiData, int]] = field(default_factory=list)
    b15: list[tuple[MaiData, int]] = field(default_factory=list)

@dataclass
class LMaiB50Data:
    dxrating: LMaiDXRatingData
    current_version: int
    server: Server
    provider: str
    update_at: datetime
    special_tag: B50SpecialTag = B50SpecialTag.STANDARD
    b35: list[tuple[MaiData, int]] = field(default_factory=list)
    b15: list[tuple[MaiData, int]] = field(default_factory=list)

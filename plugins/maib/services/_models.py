"""services/_models.py 数据库模型定义"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional, Union

from nonebot_plugin_datastore import get_plugin_data
from sqlalchemy import (
    CHAR, Boolean, DateTime, Float, ForeignKey, ForeignKeyConstraint, Index,
    Integer, String, UniqueConstraint, PrimaryKeyConstraint
)
from sqlalchemy.orm import Mapped as M, mapped_column as col, relationship, validates

from .. import utils
from ..utils.constants import DEFAULT_DATETIME, DEFAULT_PROVIDER, UNKNOWN_PROVIDER
from ..utils.enums import Server
from ..utils.models import LMaiDXRatingData, LMaiDXRatingEntry


# TODO: 用 B50、单曲查询和批量同步的真实数据对比 selectin 与 raise_on_sql。
# 记录 SQL 次数、加载行数和耗时，验证显式预加载覆盖所有转换路径后再决定默认策略。
D_T = Union[datetime, int, float, None]
Cabinet = Literal["SD", "DX"]
RecordType = Literal["history", "best"]

__all__ = [
    "MaiAlias",     # 乐曲别名信息模型
    "MaiChartAch",  # 谱面游玩成绩信息模型
    "MaiChart",     # 谱面信息模型
    "MaiData",      # 乐曲信息模型
    "MaiUser",      # 用户信息模型
    "MaiSync",      # maisync 模型
    "MaiLxns",      # 落雪授权信息模型
    "MaiRecord",    # 谱面游玩成绩历史记录模型
    "Maime",        # Aime 绑定模型
    "MaiIDMap",     # ShortID 重映射模型
]

Model = get_plugin_data().Model


def _as_datetime(value: D_T, *, default: datetime | None = None) -> datetime:
    """转换为 datetime 对象"""
    if value is None:
        return default or datetime.now()
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)):
        if value <= 0:
            return DEFAULT_DATETIME
        return datetime.fromtimestamp(value)
    raise TypeError(f"Unsupported datetime value: {value!r}")


# ------ 数据库模型 ------

class MaiAlias(Model):
    """MaiData 曲目别名数据"""

    __tablename__ = "maib_maialiases"
    __table_args__ = (
        # 主键: 自增 ID
        # 唯一约束: 乐曲id + 别名字符串
        UniqueConstraint("shortid", "name"),
        # 外键: 乐曲id
        # 索引: 乐曲id, 别名字符串
    )

    id:             M[int] = col(primary_key=True, autoincrement=True,
                                 comment="MaiAlias 自增ID")
    shortid:        M[int] = col(ForeignKey("maib_maidatas.shortid", ondelete="RESTRICT"), index=True,
                                 comment="MaiData 乐曲ID")
    name:           M[str] = col(index=True,
                                 comment="乐曲别名")
    create_by: M[int|None] = col(Integer, nullable=True,
                                 comment="别名创建者")
    create_at: M[datetime] = col(DateTime(timezone=True), default=datetime.now,
                                 comment="创建时间")
    provider: M[str] = col(String(16), nullable=False, comment="别名来源")

    maidata: M["MaiData"] = relationship(back_populates="aliases", lazy="selectin")

    @validates("create_at")
    def _validate(self, _key: str, value: D_T) -> datetime: return _as_datetime(value)

    def to_utils(self) -> utils.MaiAlias:
        return utils.MaiAlias(
            id=self.id,
            shortid=self.shortid,
            name=self.name,
            create_at=self.create_at,
            provider=self.provider,
            create_by=self.create_by,
        )


class MaiChartAch(Model):
    """MaiChartAch 成绩数据"""

    __tablename__ = "maib_maichartachs"
    __table_args__ = (
        # 主键: 自增 ID
        # 唯一约束: 谱面(乐曲id+难度) + 成绩源(用户+服务器+提供源)
        UniqueConstraint("shortid", "difficulty", "aid", "server", "provider"),
        # 外键: 谱面(乐曲id+难度)
        ForeignKeyConstraint(
            ("shortid", "difficulty"), ("maib_maicharts.shortid", "maib_maicharts.difficulty"),
            name="fk_maib_maichartachs_shortid_difficulty_maib_maicharts", ondelete="CASCADE",
        ),
        # 索引: 谱面(乐曲id+难度)
        Index("ix_maib_maichartachs_shortid_difficulty", "shortid", "difficulty"),
    )

    id:               M[int] = col(primary_key=True, autoincrement=True,
                                   comment="MaiChartAch 自增ID")
    shortid:          M[int] = col(comment="MaiData 乐曲ID")
    difficulty:       M[int] = col(comment="MaiChart 难度 (BASIC=2)")
    server:        M[Server] = col(String(4),
                                   comment="所属服务器 (JP/CN)")
    provider:         M[str] = col(String(16), default=UNKNOWN_PROVIDER,
                                   comment="所属提供源 (水鱼/落雪/同步脚本/...)")
    aid: M[int] = col(Integer, nullable=False, comment="用户 AID")
    achievement:      M[int] = col(Integer, default=0,
                                   comment="达成率 (MAX=1,010,000)")
    dxscore:          M[int] = col(Integer, default=0,
                                   comment="DX分数")
    combo:            M[int] = col(Integer, default=0,
                                   comment="连击指示 (FC=1, AP=3)")
    sync:             M[int] = col(Integer, default=0,
                                   comment="同步指示 (SYNC=1, FS=2, FDX=4)")
    update_at:   M[datetime] = col(DateTime(timezone=True), default=datetime.now,
                                   comment="成绩更新时间")
    dxrating_cache:   M[int] = col(default=0,
                                   comment="DXRA 单曲分数缓存")  # Cache

    chart: M["MaiChart"] = relationship(back_populates="achs", lazy="selectin")

    @validates("update_at")
    def _validate(self, _key: str, value: D_T) -> datetime: return _as_datetime(value)

    def to_utils(self, dxscore_max: int | None = None) -> utils.MaiChartAch:
        if dxscore_max is None:
            dxscore_max = self.chart.dxscore_max if self.chart is not None else 0
        return utils.MaiChartAch(
            id=self.id,
            shortid=self.shortid,
            difficulty=self.difficulty,
            server=Server.parse(self.server),
            provider=self.provider,
            aid=self.aid,
            achievement=self.achievement,
            dxscore=self.dxscore,
            dxscore_max=dxscore_max,
            combo=self.combo,
            sync=self.sync,
            update_at=self.update_at,
            dxrating_cache=self.dxrating_cache,
        )

    def update(self, ach: utils.MaiChartAch) -> None:
        if (self.aid, self.server, self.provider) != (ach.aid, ach.server, ach.provider):
            raise ValueError("Achievement owner or source mismatch")
        self.achievement = max(self.achievement, ach.achievement)
        self.dxscore = max(self.dxscore, ach.dxscore)
        self.combo = max(self.combo, ach.combo)
        self.sync = max(self.sync, ach.sync)
        self.update_at = ach.update_at


class MaiChart(Model):
    """MaiChart 谱面数据"""

    __tablename__ = "maib_maicharts"
    __table_args__ = (
        # 主键: 乐曲id + 难度
        PrimaryKeyConstraint("shortid", "difficulty"),
        # 唯一约束: 乐曲id + 难度
        # 外键: 乐曲id
        # 索引: 乐曲难度, 谱面难度, 各谱面定数
    )
    shortid:           M[int] = col(ForeignKey("maib_maidatas.shortid", ondelete="CASCADE"),
                                    comment="MaiData 乐曲ID")
    difficulty:        M[int] = col(Integer, index=True,
                                    comment="谱面难度 (BASIC=2)")
    lv_jp:           M[float] = col(Float, index=True,
                                    comment="谱面定数 (日服/JP)")
    lv_cn:      M[float|None] = col(Float, index=True, nullable=True,
                                    comment="谱面定数 (国服/CN)")
    lv_fit:     M[float|None] = col(Float, index=True, nullable=True,
                                    comment="谱面定数 (水鱼拟合/FIT)")
    designer:          M[str] = col(String, default="",
                                    comment="谱师")
    inote:             M[str] = col(String, default="",
                                    comment="Simai 谱面数据")
    note_count_tap:   M[int] = col(Integer, default=0,
                                   comment="Simai 谱面音符数量 (TAP)")
    note_count_hold:  M[int] = col(Integer, default=0,
                                   comment="Simai 谱面音符数量 (HOLD)")
    note_count_slide: M[int] = col(Integer, default=0,
                                   comment="Simai 谱面音符数量 (SLIDE)")
    note_count_touch: M[int] = col(Integer, default=0,
                                   comment="Simai 谱面音符数量 (TOUCH)")
    note_count_break: M[int] = col(Integer, default=0,
                                   comment="Simai 谱面音符数量 (BREAK)")

    # FK 关系
    maidata: M["MaiData"] = relationship(
        back_populates="charts",
        lazy="selectin"
    )
    achs: M[list["MaiChartAch"]] = relationship(
        back_populates="chart",
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    @property
    def notes(self) -> dict[str, int]:
        return {
            "tap": self.note_count_tap,
            "hold": self.note_count_hold,
            "slide": self.note_count_slide,
            "touch": self.note_count_touch,
            "break": self.note_count_break,
        }

    @notes.setter
    def notes(self, value: Mapping[str, int] | None) -> None:
        notes = value or {}
        self.note_count_tap = int(notes.get("tap", 0))
        self.note_count_hold = int(notes.get("hold", 0))
        self.note_count_slide = int(notes.get("slide", 0))
        self.note_count_touch = int(notes.get("touch", 0))
        self.note_count_break = int(notes.get("break", 0))

    @property
    def note_count(self) -> int:
        return sum(self.notes.values())

    @property
    def dxscore_max(self) -> int:
        return utils.get_dxscore_max(self.note_count)

    def to_utils(self, *, aid: Optional[int] = None) -> utils.MaiChart:
        maichart = utils.MaiChart(
            shortid=self.shortid,
            difficulty=self.difficulty,
            lv_jp=self.lv_jp,
            lv_cn=self.lv_cn,
            lv_fit=self.lv_fit,
            designer=self.designer,
            inote=self.inote,
            notes=self.notes,
        )
        if aid is not None:
            for ach in self.achs:
                if ach.aid == aid:
                    maichart.set_ach(ach.to_utils(dxscore_max=self.dxscore_max))
        return maichart


class MaiData(Model):
    """MaiData 曲目数据"""

    __tablename__ = "maib_maidatas"
    __table_args__ = (
        # 主键: 乐曲ID
        # 唯一约束: 乐曲ID
        # 外键: 无
        # 索引: 乐曲ID, 乐曲名, 宴谱布尔值
    )

    shortid:         M[int] = col(Integer, primary_key=True,
                                  comment="MaiData 乐曲ID")
    title:           M[str] = col(String, index=True,
                                  comment="乐曲名")
    bpm:             M[int] = col(Integer,
                                  comment="BPM")
    artist:          M[str] = col(String, default="",
                                  comment="艺术家")
    genre:           M[int] = col(Integer,
                                  comment="流派 ID")
    cabinet:    M[Cabinet]  = col(String(2),
                                  comment="谱面类型 (SD/DX)")
    version_jp:      M[int] = col(Integer,
                                  comment="版本ID (日服/JP)")
    version_cn: M[int|None] = col(Integer, nullable=True,
                                  comment="版本ID (国服/CN)")
    provider:        M[str] = col(String(64), default="unknown",
                                  comment="Simai数据来源")
    audio_path:      M[str] = col(String, default="",
                                  comment="音频文件路径 (空值表示尚未识别)")
    cover_path:      M[str] = col(String,
                                  comment="封面图片路径 (支持压缩包路径/包内文件路径)")
    pv_path:    M[str|None] = col(String, nullable=True,
                                  comment="背景视频路径 (zip_path 有效时为内部路径)")
    zip_path:   M[str|None] = col(String, nullable=True,
                                  comment="数据压缩包路径")
    is_utage:       M[bool] = col(default=False, index=True,
                                  comment="宴谱布尔值")
    utage_tag:       M[str] = col(String(2), default=" ",
                                  comment="宴谱类型单字标签")
    buddy:          M[bool] = col(default=False,
                                  comment="双机宴谱布尔值")
    _raw_simai:       M[str|None] = col(String, nullable=True,
                                        comment="原始 Simai 数据")
    _tg_adx_id_cache: M[str|None] = col(default=None, nullable=True,
                                        comment="*.adx 文件缓存哈希 (Telegram)")
    _tg_zip_id_cache: M[str|None] = col(default=None, nullable=True,
                                        comment="*.zip 文件缓存哈希 (Telegram)")

    charts: M[list["MaiChart"]] = relationship(
        back_populates="maidata",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    aliases: M[list["MaiAlias"]] = relationship(back_populates="maidata", lazy="selectin")

    def get_charts(self) -> list["MaiChart"]:
        self.charts.sort(key=lambda c: c.difficulty)
        return self.charts

    def to_utils(self, *, aid: Optional[int] = None) -> utils.MaiData:
        zip_path = Path(self.zip_path) if self.zip_path else None
        cover_path = Path(self.cover_path) if self.cover_path else Path("bg.png")

        maidata = utils.MaiData(
            shortid=self.shortid,
            title=self.title,
            bpm=self.bpm,
            artist=self.artist or "",
            genre=self.genre,
            cabinet=self.cabinet,
            version_jp=self.version_jp,
            version_cn=self.version_cn,
            provider=self.provider or "",
            cover_path=cover_path,
            audio_path=Path(self.audio_path) if self.audio_path else None,
            pv_path=Path(self.pv_path) if self.pv_path else None,
            zip_path=zip_path,
            _tg_adx_id_cache=self._tg_adx_id_cache,
            _tg_zip_id_cache=self._tg_zip_id_cache,
            is_utage=self.is_utage,
            utage_tag=self.utage_tag if self.is_utage and isinstance(self.utage_tag, str) else "",
            buddy=bool(self.buddy and self.is_utage),
            aliases=[alias.to_utils() for alias in self.aliases],
        )
        for chart in self.charts:
            maidata.set_chart(chart.to_utils(aid=aid))
        return maidata


class MaiUser(Model):
    """maimai 用户数据"""

    __tablename__ = "maib_maiusers"

    aid: M[int] = col(Integer, primary_key=True, autoincrement=False, comment="用户 AID")
    username:             M[str] = col(String, default="",
                                       comment="昵称/用户名")
    default_server:    M[Server] = col(String(4), default=Server.CN,
                                       comment="默认服务器 (JP/CN)")
    jp_default_provider:  M[str] = col(String(16), server_default=DEFAULT_PROVIDER[Server.JP],
                                       comment="日服默认 Provider")
    cn_default_provider:  M[str] = col(String(16), server_default=DEFAULT_PROVIDER[Server.CN],
                                       comment="国服默认 Provider")
    plate_version:   M[int|None] = col(default=None, nullable=True,
                                       comment="清谱牌子版本 (version_jp)")
    plate_code:      M[int|None] = col(default=None, nullable=True,
                                       comment="清谱牌子类型 (1=极,2=将,3=神,4=舞舞)")
    plate_path:      M[str|None] = col(String, default=None, nullable=True,
                                       comment="非清谱牌子路径 (存在时优先处理)")
    diving_fish_ref: M[str|None] = col(CHAR(64), unique=True, nullable=True, deferred=True,
                                       comment="水鱼 Ref 摘要")
    diving_fish_sub: M[str|None] = col(String, nullable=True, deferred=True,
                                       comment="水鱼用户 ID")
    diving_check_at: M[datetime] = col(DateTime(timezone=True), default=lambda: DEFAULT_DATETIME,
                                       comment="水鱼上次检查时间")
    _diving_fish_records_hash: M[str|None] = col(String(32), default=None, nullable=True,
                                                 comment="水鱼成绩数据 MD5缓存")

    # JP 服务器当前版本及 DXRating 数据统计
    jp_current_version: M[int] = col(default=0,
                                     comment="日服/JP 缓存当前版本")
    jp_update_at:  M[datetime] = col(DateTime(timezone=True), default=lambda: DEFAULT_DATETIME,
                                     comment="日服/JP 缓存更新时间")
    jp_dxra_total:      M[int] = col(default=0, comment="日服/JP DXRA分数缓存 (b50总计)")
    jp_dxra_b35_total:  M[int] = col(default=0, comment="日服/JP DXRA分数缓存 (b35总计)")
    jp_dxra_b35_max:    M[int] = col(default=0, comment="日服/JP DXRA分数缓存 (b35最高)")
    jp_dxra_b35_min:    M[int] = col(default=0, comment="日服/JP DXRA分数缓存 (b35最低)")
    jp_dxra_b15_total:  M[int] = col(default=0, comment="日服/JP DXRA分数缓存 (b15总计)")
    jp_dxra_b15_max:    M[int] = col(default=0, comment="日服/JP DXRA分数缓存 (b15最高)")
    jp_dxra_b15_min:    M[int] = col(default=0, comment="日服/JP DXRA分数缓存 (b15最低)")
    # CN 服务器当前版本及 DXRating 数据统计
    cn_current_version: M[int] = col(default=0,
                                     comment="国服/CN 缓存当前版本")
    cn_update_at:  M[datetime] = col(DateTime(timezone=True), default=lambda: DEFAULT_DATETIME,
                                     comment="国服/CN 缓存更新时间")
    cn_dxra_total:      M[int] = col(default=0, comment="国服/CN DXRA分数缓存 (b50总计)")
    cn_dxra_b35_total:  M[int] = col(default=0, comment="国服/CN DXRA分数缓存 (b35总计)")
    cn_dxra_b35_max:    M[int] = col(default=0, comment="国服/CN DXRA分数缓存 (b35最高)")
    cn_dxra_b35_min:    M[int] = col(default=0, comment="国服/CN DXRA分数缓存 (b35最低)")
    cn_dxra_b15_total:  M[int] = col(default=0, comment="国服/CN DXRA分数缓存 (b15总计)")
    cn_dxra_b15_max:    M[int] = col(default=0, comment="国服/CN DXRA分数缓存 (b15最高)")
    cn_dxra_b15_min:    M[int] = col(default=0, comment="国服/CN DXRA分数缓存 (b15最低)")

    @validates("jp_update_at", "cn_update_at", "diving_check_at")
    def _validate(self, _key: str, value: D_T) -> datetime: return _as_datetime(value, default=DEFAULT_DATETIME)

    # 牌子佩戴情况，使用 plate_version 和 plate_code 组合进行往返
    @property
    def plate(self) -> tuple[int | None, int | None]:
        return self.plate_version, self.plate_code

    @plate.setter
    def plate(self, value: tuple[int | None, int | None]) -> None:
        self.plate_version, self.plate_code = value

    # JP 服务器的 DXRating 统计，使用统计对象进行往返
    @property
    def jp_dxra_data(self) -> LMaiDXRatingData:
        return LMaiDXRatingData(
            total=self.jp_dxra_total,
            b35=LMaiDXRatingEntry(total=self.jp_dxra_b35_total, max=self.jp_dxra_b35_max, min=self.jp_dxra_b35_min),
            b15=LMaiDXRatingEntry(total=self.jp_dxra_b15_total, max=self.jp_dxra_b15_max, min=self.jp_dxra_b15_min),
        )

    @jp_dxra_data.setter
    def jp_dxra_data(self, value: LMaiDXRatingData) -> None:
        self.jp_dxra_total = value["total"]
        self.jp_dxra_b35_total = value["b35"]["total"]
        self.jp_dxra_b35_max = value["b35"]["max"]
        self.jp_dxra_b35_min = value["b35"]["min"]
        self.jp_dxra_b15_total = value["b15"]["total"]
        self.jp_dxra_b15_max = value["b15"]["max"]
        self.jp_dxra_b15_min = value["b15"]["min"]

    # CN 服务器的 DXRating 统计，使用统计对象进行往返
    @property
    def cn_dxra_data(self) -> LMaiDXRatingData:
        return LMaiDXRatingData(
            total=self.cn_dxra_total,
            b35=LMaiDXRatingEntry(total=self.cn_dxra_b35_total, max=self.cn_dxra_b35_max, min=self.cn_dxra_b35_min),
            b15=LMaiDXRatingEntry(total=self.cn_dxra_b15_total, max=self.cn_dxra_b15_max, min=self.cn_dxra_b15_min),
        )

    @cn_dxra_data.setter
    def cn_dxra_data(self, value: LMaiDXRatingData) -> None:
        self.cn_dxra_total = value["total"]
        self.cn_dxra_b35_total = value["b35"]["total"]
        self.cn_dxra_b35_max = value["b35"]["max"]
        self.cn_dxra_b35_min = value["b35"]["min"]
        self.cn_dxra_b15_total = value["b15"]["total"]
        self.cn_dxra_b15_max = value["b15"]["max"]
        self.cn_dxra_b15_min = value["b15"]["min"]

    def to_utils(self) -> utils.MaiUser:
        return utils.MaiUser(
            aid=self.aid,
            username=self.username,
            default_server=Server.parse(self.default_server),
            jp_default_provider=self.jp_default_provider,
            cn_default_provider=self.cn_default_provider,
            plate_version=self.plate_version,
            plate_code=self.plate_code,
            diving_check_at=self.diving_check_at,
            jp_current_version=self.jp_current_version,
            jp_update_at=self.jp_update_at,
            jp_dxra_data=self.jp_dxra_data,
            cn_current_version=self.cn_current_version,
            cn_update_at=self.cn_update_at,
            cn_dxra_data=self.cn_dxra_data,
        )

class MaiRecord(Model):
    """maimai 成绩记录数据"""

    __tablename__ = "maib_mairecords"
    __table_args__ = (
        # 主键: 自增 ID
        # 唯一约束: 记录哈希
        # 外键: 无
        # 索引: 用户 AID、记录哈希、乐曲ID
    )

    id:              M[int] = col(primary_key=True, autoincrement=True,
                                  comment="MaiRecord 自增ID")
    aid:             M[int] = col(Integer, index=True,
                                  comment="用户 AID")
    hash:            M[str] = col(String(64), index=True, unique=True,
                                  comment="记录哈希值")
    category: M[RecordType] = col(String(16), default="history",
                                  comment="分类 (历史记录/最佳记录)")
    title:           M[str] = col(String(256), default="",
                                  comment="乐曲名")
    cabinet:     M[Cabinet] = col(String(2), default="SD",
                                  comment="谱面机台类型 (SD/DX)")
    shortid:    M[int|None] = col(Integer, index=True, nullable=True,
                                  comment="MaiData 乐曲ID")
    difficulty:      M[int] = col(Integer,
                                  comment="谱面难度")
    server:       M[Server] = col(String(4),
                                  comment="所属服务器 (JP/CN)")
    provider:        M[str] = col(String(16), default=UNKNOWN_PROVIDER,
                                  comment="所属提供源 (水鱼/落雪/同步脚本/...)")
    achievement:     M[int] = col(Integer, default=0,
                                  comment="达成率 (MAX=1,010,000)")
    dxscore:         M[int] = col(Integer, default=0,
                                  comment="DX分数")
    combo:           M[int] = col(Integer, default=0,
                                  comment="连击状态")
    sync:            M[int] = col(Integer, default=0,
                                  comment="同步状态")
    play_at:    M[datetime] = col(DateTime(timezone=True), default=datetime.now,
                                  comment="游玩时间/最佳成绩更新时间")
    update_at:  M[datetime] = col(DateTime(timezone=True), default=datetime.now,
                                  comment="更新时间")

    @validates("play_at", "update_at")
    def _validate(self, _key: str, value: D_T) -> datetime: return _as_datetime(value)


class MaiSync(Model):
    """maisync 模型"""

    __tablename__ = "maib_maisync"
    __table_args__ = (
        # 主键: MaiSync 自增ID
        # 唯一约束: 用户 AID
        # 外键: 无
        # 索引: 用户 AID, 配对校验token，配对持久化token
    )

    id:                        M[int] = col(Integer, primary_key=True, autoincrement=True,
                                            comment="MaiSync 自增ID")
    aid:                       M[int] = col(Integer, index=True, unique=True,
                                            comment="用户 AID")
    pairing_code:              M[str] = col(String(64), index=True, unique=True,
                                            comment="配对校验token")
    pairing_created_at:   M[datetime] = col(DateTime(timezone=True), default=datetime.now,
                                            comment="配对校验token 创建时间")
    pairing_expires_at:   M[datetime] = col(DateTime(timezone=True),
                                            comment="配对校验token 过期时间")
    pairing_used_at: M[datetime|None] = col(DateTime(timezone=True), default=None, nullable=True,
                                            comment="配对校验token 上次使用时间")
    token:                     M[str] = col(String(64), index=True, unique=True,
                                            comment="配对持久化token")
    token_created_at:     M[datetime] = col(DateTime(timezone=True), default=datetime.now,
                                            comment="配对持久化token 创建时间")
    device_id:                 M[str] = col(String(64), default="",
                                            comment="配对持久化token 设备ID")
    device_name:               M[str] = col(String(128), default="",
                                            comment="配对持久化token 设备名称")
    token_used_at:        M[datetime] = col(DateTime(timezone=True), default=datetime.now,
                                            comment="配对持久化token 上次使用时间")
    token_revoked:            M[bool] = col(Boolean, default=False,
                                            comment="配对持久化token 吊销状态 (无效=True)")

    # 属性赋值验证
    @validates("pairing_created_at", "pairing_expires_at", "pairing_used_at",
               "token_created_at", "token_used_at")
    def _validate(self, _key: str, value: D_T) -> Optional[datetime]:
        if value is None:
            return None
        return _as_datetime(value)


class MaiLxns(Model):
    """落雪授权信息模型"""

    __tablename__ = "maib_mailxns"
    __table_args__ = (
        # 主键: 用户 AID
        # 唯一约束: 用户 AID
        # 外键: 无
        # 索引: 用户 AID
    )

    aid:             M[int] = col(Integer, primary_key=True, autoincrement=False,
                                  comment="用户 AID")
    token:           M[str] = col(String(512), nullable=False,
                                  comment="落雪刷新 token (哈希后)")
    expires_at: M[datetime] = col(DateTime(timezone=True), nullable=False,
                                  comment="过期时间 (通常为上次调用后30天)")
    scope:           M[str] = col(String(255), nullable=False, default="",
                                  comment="授权范围 (见落雪文档)")
    is_active:      M[bool] = col(Boolean, nullable=False, default=True,
                                  comment="授权有效性 (有效=True)")
    create_at:  M[datetime] = col(DateTime(timezone=True), nullable=False, default=datetime.now,
                                  comment="创建时间")
    update_at:  M[datetime] = col(DateTime(timezone=True), nullable=False, default=datetime.now,
                                  comment="更新时间")

    @validates("expires_at", "create_at", "update_at")
    def _validate(self, _key: str, value: D_T) -> datetime: return _as_datetime(value, default=DEFAULT_DATETIME)


class Maime(Model):
    """maimai aime 绑定数据"""

    __tablename__ = "maib_maimes"
    __table_args__ = (
        # 主键: 完整卡号
        # 唯一约束: 完整卡号
        # 外键: 无
        # 索引: 完整卡号, 用户 AID, 识别卡号
    )

    access:         M[str] = col(String(20), primary_key=True,
                                 comment="完整卡号")
    aid:       M[int|None] = col(Integer, index=True,
                                 comment="用户 AID")
    access4:        M[str] = col(String(4), index=True,
                                 comment="识别卡号 (完整卡号后四位)")
    create_at: M[datetime] = col(DateTime(timezone=True), default=datetime.now,
                                 comment="初次绑定时间")


class MaiIDMap(Model):
    """ID 映射检查表，用于临时记录 shortid 的重映射。"""

    __tablename__ = "maib_idchecks"

    original_id:    M[int] = col(primary_key=True,
                                 comment="原始乐曲ID")
    mapped_id: M[int|None] = col(default=None, nullable=True,
                                 comment="映射后乐曲ID (None=未映射)")

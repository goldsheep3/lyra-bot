"""utils/report.py 成绩变更报告生成模块"""
from dataclasses import dataclass, field
from typing import Optional, NamedTuple, Literal

from PIL import Image

from ..utils.map import Difficulties, Combos, Syncs
from .enums import Server
from .models import MaiChartAch
from .calculator import get_dxscore_star_count



__all__ = [
    "AchUpdateReport",
]


class CTitleKey(NamedTuple):
    title: str
    difficulty: int
    cabinet: Literal['SD', 'DX', '宴']


class AchUpdate(NamedTuple):
    shortid: int
    title: str
    difficulty: int
    server: Server
    new: MaiChartAch
    old: MaiChartAch | None


def diff_message_lite(shortid: int, title: str, difficulty: int, reason: str) -> str:
    difficulty_text = Difficulties.text_cn_short(difficulty) or str(difficulty)
    return f"{shortid}. {title}    {difficulty_text} \n    {reason}"

@dataclass
class AchUpdateReport:
    server: Server
    provider: str
    maib: str = "maimaiDX"

    passed_count: int = 0  # 无变更数据数量
    insert_songs: list[AchUpdate] = field(default_factory=list)  # 新增乐曲成绩
    update_songs: list[AchUpdate] = field(default_factory=list)  # 正常更新乐曲成绩
    not_exists_charts: list[CTitleKey] = field(default_factory=list)  # 曲库不存在乐曲
    exception_titles: list[str] = field(default_factory=list)  # 其他异常曲目（解析后入库前的意外）
    failed_count: int = 0  # 解析失败曲目（无法进行解析）

    @property
    def insert_count(self) -> int: return len(self.insert_songs)
    @property
    def update_count(self) -> int: return len(self.update_songs)
    @property
    def not_exists_count(self) -> int: return len(self.not_exists_charts)
    @property
    def exception_count(self) -> int: return len(self.exception_titles)

    """
    count = parsed_count + failed_count
    parsed_count = passed_count + changed_count + warning_count
    changed_count = insert_count + update_count
    warning_count = not_exists_count + exception_count
    ...
    unexpected_count = warning_count + failed_count
    """
    @property
    def warning_count(self) -> int: return self.not_exists_count + self.exception_count
    @property
    def changed_count(self) -> int: return self.insert_count + self.update_count
    @property
    def unexpected_count(self) -> int: return self.warning_count + self.failed_count
    @property
    def parsed_count(self) -> int: return self.passed_count + self.changed_count + self.warning_count
    @property
    def count(self) -> int: return self.parsed_count + self.failed_count

    @property
    def has_changes(self) -> bool: return self.changed_count > 0
    @property
    def has_unexpected(self) -> bool: return self.unexpected_count > 0
    @property
    def imageabled(self) -> bool: return self.has_changes or self.has_unexpected

    def new_passed(self, count: int = 1) -> None:
        self.passed_count += count
    def new_insert(self, shortid: int, title: str, difficulty: int, server: Server,
                   new: MaiChartAch) -> None:
        self.insert_songs.append(AchUpdate(shortid=shortid, title=title, difficulty=difficulty, server=server, new=new, old=None))
    def new_update(self, shortid: int, title: str, difficulty: int, server: Server,
                      new: MaiChartAch, old: MaiChartAch) -> None:
        self.update_songs.append(AchUpdate(shortid=shortid, title=title, difficulty=difficulty, server=server, new=new, old=old))
    def new_warn_not_exists(self, title: str, difficulty: int, cabinet: Literal['SD', 'DX', '宴']) -> None:
        self.not_exists_charts.append(CTitleKey(title=title, difficulty=difficulty, cabinet=cabinet))
    def new_warn_exception(self, title: str) -> None:
        self.exception_titles.append(title)
    def new_failed(self, count: int = 1) -> None:
        self.failed_count += count

    def set_parsed_count(self, count: int) -> None:
        """设置已解析曲目数"""
        passed_count = count - self.warning_count - self.changed_count
        if passed_count < 0:
            raise ValueError(f"已解析曲目数 {count} 小于已知变更数 {self.changed_count + self.warning_count}")
        self.passed_count = passed_count

    def set_count(self, count: int) -> None:
        """设置总解析曲目数"""
        passed_count = count - self.changed_count - self.warning_count - self.failed_count
        if passed_count < 0:
            raise ValueError(f"总曲目数 {count} 小于已知变更数 {self.changed_count + self.warning_count + self.failed_count}")
        self.passed_count = passed_count

    def build_summary(self) -> str:
        """生成摘要文本"""
        parts = [
            "发现成绩更新！" if self.has_changes else "没有成绩更新喵~",
            f"解析: {self.parsed_count}/{self.count}",
        ]
        if self.has_changes:
            parts.append(f"更新{self.update_count} | 新增{self.insert_count}")
        if self.not_exists_count > 0:
            parts.append(f"有 {self.not_exists_count} 曲目在数据库中还不存在QAQ")
        if self.exception_count > 0:
            parts.append(f"有 {self.exception_count} 曲目解析异常……")
        if self.failed_count > 0:
            parts.append(f"出现了完全没预料到的意外！有 {self.failed_count} 曲目似乎数据有问题（")
        return "\n".join(parts)

    def build_image(self) -> Optional[Image.Image]:
        """生成报告图"""
        if not self.imageabled:
            # 没有任何变更，直接返回 None
            return None
        
        from ..image_gen.utils import FontCode, ColorLine as Cstr
        from ..image_gen.style import get_difficulty_style as diff_style
        from ..image_gen import draw_color_board

        updates: dict[int, list[AchUpdate]] = dict()
        for u in self.insert_songs + self.update_songs:
            updates.setdefault(u.shortid, []).append(u)
        keys = sorted(updates.keys())

        payload: list[str] = [
            "maib 成绩变更报告",
            "",  # \n
            "// 新增与更新"
        ]
        # 正常详情
        for shortid in keys:
            values = updates[shortid]
            if not values:
                continue
            
            # 首行：乐曲id+标题
            _id = f"{shortid}."
            _title = f"{_id:<8} {updates[shortid][0].title}"
            payload.append(_title)

            # 变更详情
            for u in values:
                lines: list[str] = []
                old = u.old
                new = u.new
                # *NEW*
                lines.append(("*NEW*" if u.old is None else "").ljust(6))
                # MASTER
                d = Difficulties.get(u.difficulty)
                lines.append((d.jp if d else f"diff:{u.difficulty}").ljust(10))
                # 0.0000%(  )(   )->
                if old:
                    b_a = old.achievement_s()
                    b_c = Combos.text_short(old.combo, default=str(old.combo))
                    b_s = Syncs.text_short(old.sync, default=str(old.sync))
                else:
                    b_a, b_c, b_s = "0.0000%", "", ""
                lines.append(f"{b_a:>8}({b_c:^3})({b_s:^4})->")
                # 100.9444%(fc+)(sync)
                a_a = new.achievement_s()
                a_c = Combos.text_short(new.combo, default=str(new.combo))
                a_s = Syncs.text_short(new.sync, default=str(new.sync))
                lines.append(f"{a_a:>8}({a_c:^3})({a_s:^4})")
                # DXSCORE
                lines.append("   DXSCORE ")
                # 0(◆0)->1551(◆3)
                b_d = old.dxscore if old else 0
                b_ds = get_dxscore_star_count(b_d, old.dxscore_max) if old else 0
                a_d = new.dxscore
                a_ds = get_dxscore_star_count(a_d, new.dxscore_max)
                lines.append(f"{b_d:>4}(◆{b_ds:1})->{a_d:>4}(◆{a_ds:1})")

                payload.append(Cstr(
                    "".join(lines),
                    color=diff_style(u.difficulty, is_cn_all=True).frame,
                    font=FontCode.JBMono_Regular
                ))

        # 异常详情
        if self.has_unexpected:
            payload.append("")
            payload.append("// 更新异常")
            if self.not_exists_count > 0:
                not_utage = [c for c in self.not_exists_charts if c.cabinet != "宴"]
                for c in not_utage:
                    d = Difficulties.get(c.difficulty)
                    dt = (d.jp if d else f"diff:{c.difficulty}").ljust(10)
                    dc = diff_style(c.difficulty, is_cn_all=True).frame
                    payload.append(Cstr(
                        f"{dt}[{c.cabinet}] {c.title}  // 曲库暂无该乐曲数据",
                        color=dc
                    ))
                if utage_count := (self.not_exists_count - len(not_utage)):
                    udc = diff_style(7, is_cn_all=True).frame
                    payload.append(Cstr(
                        f"……还有 {utage_count} 个宴谱未收录",
                        color=udc
                    ))
            if self.exception_count > 0:
                dt = ' '*10
                for title in self.exception_titles:
                    payload.append(f"{dt}{title}  // 不确定的解析异常")
            if self.failed_count > 0:
                payload.append(f"……还有 {self.failed_count} 个曲目解析直接失败")

        return draw_color_board(payload)
    

"""
image_gen.components.b50_board
B50 看板构建器
"""
from typing import Literal, Optional, Union, Sequence

from PIL import Image

from ...utils.map import Versions
from ...utils.models import LMaiB50Data, LMaiDXRatingData, ChartData
from ...utils.constants import DEFAULT_DATETIME
from ...utils.enums import UICode, Server
from ..utils import MS
from .b50_box import B50BoxBadge
from .grid_board import GridBoard, GridSection


def draw_b50_board(
    b35_entries: Sequence[ChartData], b15_entries: Sequence[ChartData],
    *,
    dxrating_data: LMaiDXRatingData, current_version: int, updated: str,
    server: Server, cut_version: Optional[int] = None,
    username: str = 'maimai', avatar: Optional[Union[bytes, Image.Image]] = None,
    line_width: Literal[4, 5] = 5, ms: MS = MS(), ui_code: UICode = UICode.JP
) -> Image.Image:
    """绘制 mai_b50 看板"""
    if cut_version is None:
        cut_version = Versions.b50_cut_version(current_version)

    def section(entries: Sequence[ChartData], is_b15: bool) -> GridSection:
        header = None
        if line_width == 4 and entries:
            ra = dxrating_data["b15"]["total"] if is_b15 else dxrating_data["b35"]["total"]
            ver = current_version if is_b15 else cut_version - 1
            header = B50BoxBadge.header_box(ra, ver, is_b15=is_b15, ms=ms)

        images = (
            B50BoxBadge.b50_box(
                maidata=maidata, difficulty=difficulty, server=server,
                current_version=current_version, index=index,
                is_b15=is_b15, dxrating=dxrating, ms=ms, ui_code=ui_code,
            )
            for index, (maidata, difficulty, dxrating) in enumerate(entries, start=1)
        )
        return GridSection(images, len(entries), first_img=header)

    return GridBoard.draw(
        [section(b35_entries, is_b15=False), section(b15_entries, is_b15=True)],
        dxrating=dxrating_data["total"], updated=updated, server=server,
        username=username, avatar=avatar, line_width=line_width,
        box_size=B50BoxBadge.size(), ms=ms,
    )


def draw_b50_data(
    data: LMaiB50Data,
    *,
    username: str = "maimai",
    avatar: Optional[Union[bytes, Image.Image]] = None,
    line_width: Literal[4, 5] = 5,
    ms: MS = MS(),
    ui_code: UICode | None = None,
) -> Image.Image:
    """逐字段解包单服 B50 DTO，并调用现有看板绘制入口。"""

    server = data.server
    if ui_code is None:
        ui_code = UICode.CN if server is Server.CN else UICode.JP

    if data.update_at <= DEFAULT_DATETIME:
        update_at = "Not Updated"
    else:
        update_at = f"{data.update_at:%Y.%m.%d %H:%M:%S}"

    return draw_b50_board(
        data.b35,
        data.b15,
        dxrating_data=data.dxrating,
        current_version=data.current_version,
        updated=update_at,
        server=server,
        username=username,
        avatar=avatar,
        line_width=line_width,
        ms=ms,
        ui_code=ui_code,
    )

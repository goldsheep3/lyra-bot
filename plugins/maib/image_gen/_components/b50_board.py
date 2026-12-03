"""
image_gen.components.b50_board
B50 看板构建器
"""
from typing import Literal, Optional, Union

from PIL import Image

from ...utils import MaiB50Data, DXRatingData
from ...utils.map import Versions
from ...utils.models import MaiData, LMaiB50Data
from ...utils.enums import UICode, Server, ServerScope
from .. import color as Color
from ..utils import MS, ImageManager
from . import CopyrightBadge, B50BoxBadge, UserHeaderBadge
from ..tools import image_grid_board


def draw_b50_board(
    b35_entries: list[tuple[MaiData, int]], b15_entries: list[tuple[MaiData, int]],
    *,
    dxrating_data: DXRatingData, current_version: int, updated: str,
    server: Server, cut_version: Optional[int] = None,
    username: str = 'maimai', avatar: Optional[Union[bytes, Image.Image]] = None,
    line_width: Literal[4, 5] = 5, ms: MS = MS(), ui_code: UICode = UICode.JP
) -> Image.Image:
    """绘制 mai_b50 看板"""
    margin = 10
    box_w, _ = B50BoxBadge.size()
    inner_width = line_width * box_w + (line_width - 1) * 5
    width = inner_width + margin * 2
    board_title = UserHeaderBadge.board(
        dxrating=dxrating_data.total, username=username, avatar=avatar,
        display_content=f"Update: [{server.value}] {updated}", dan=None, ms=MS(ms*0.6)
    )
    
    if cut_version is None:
        cut_version = Versions.b50_cut_version(current_version)
    def generator(entries: list[tuple[MaiData, int]], is_b15: bool):
        if line_width == 4:
            ra = dxrating_data.b15.total if is_b15 else dxrating_data.b35.total
            ver = current_version if is_b15 else (cut_version - 1)
            yield B50BoxBadge.header_box(ra, ver, is_b15=is_b15, ms=ms)
        for index, (maidata, difficulty) in enumerate(entries, start=1):
            yield B50BoxBadge.b50_box(
                maidata=maidata, difficulty=difficulty, server=server,
                current_version=current_version, index=index,
                is_b15=is_b15, ms=ms, ui_code=ui_code
            )
        
    box_size = B50BoxBadge.size()
    b35_count = len(b35_entries)
    b15_count = len(b15_entries)
        
    board_b35 = image_grid_board(
        image_iter=generator(b35_entries, is_b15=False),
        cols=line_width,
        gap_px=ms.x(5),
        total_count=b35_count,
        box_size_px=ms.xy(*box_size),
    )
    board_b15 = image_grid_board(
        image_iter=generator(b15_entries, is_b15=True),
        cols=line_width,
        gap_px=ms.x(5),
        total_count=b15_count,
        box_size_px=ms.xy(*box_size),
    )
    board_last = CopyrightBadge.copyright_mpx(width, ms=ms)
    boards = [board for board in (board_title, board_b35, board_b15) if board is not None]
    all_height_msed = ms.x(margin) * 2 + sum(b.height for b in boards) + ms.x(margin) * (len(boards) - 1) + board_last.height
    result_img = Image.new("RGBA", (ms.x(width), all_height_msed), Color.THEME_CYAN)
    if bg_img := ImageManager.background(size=result_img.size):
        result_img.paste(bg_img, (0, 0))
    curr_y = ms.x(margin)
    for board in boards:
        result_img.paste(board, (ms.x(margin), curr_y), board)
        curr_y += board.height + ms.x(margin)
        board.close()
    result_img.paste(board_last, (0, all_height_msed - board_last.height), board_last)
    board_last.close()
    
    final_img = result_img.convert("RGB")
    result_img.close()
    return final_img

def draw_b50_data_lmai(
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
    dxrating_data = DXRatingData(
        total=data.dxrating["total"],
        b35_total=data.dxrating["b35"]["total"],
        b15_total=data.dxrating["b15"]["total"],
    )
    if ui_code is None:
        ui_code = UICode.CN if server is Server.CN else UICode.JP

    return draw_b50_board(
        data.b35,
        data.b15,
        dxrating_data=dxrating_data,
        current_version=data.current_version,
        updated=f"{data.update_at:%Y.%m.%d %H:%M:%S}",
        server=server,
        username=username,
        avatar=avatar,
        line_width=line_width,
        ms=ms,
        ui_code=ui_code,
    )

def draw_b50_data(
    data: MaiB50Data,
    *,
    username: str = "maimai",
    avatar: Optional[Union[bytes, Image.Image]] = None,
    line_width: Literal[4, 5] = 5,
    ms: MS = MS(),
    ui_code: UICode | None = None,
) -> Image.Image:
    """逐字段解包单服 B50 DTO，并调用现有看板绘制入口。"""
    if data.scope is ServerScope.ALL:
        raise ValueError("draw_b50_data currently requires a non-ALL B50Data")

    server = data.scope.to_server()
    b35_total = sum(
        maidata.get_chart_dxrating(difficulty, server)
        for maidata, difficulty in data.b35
    )
    b15_total = sum(
        maidata.get_chart_dxrating(difficulty, server)
        for maidata, difficulty in data.b15
    )
    dxrating_data = DXRatingData(
        total=data.dxrating,
        b35_total=b35_total,
        b15_total=b15_total,
    )
    if ui_code is None:
        ui_code = UICode.CN if server is Server.CN else UICode.JP

    return draw_b50_board(
        data.b35,
        data.b15,
        dxrating_data=dxrating_data,
        current_version=data.current_version,
        updated=data.update_at,
        server=server,
        username=username,
        avatar=avatar,
        line_width=line_width,
        ms=ms,
        ui_code=ui_code,
    )

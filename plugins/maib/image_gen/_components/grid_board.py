"""
image_gen.components.grid_board
GridList 看板构建器
"""
from typing import Iterable, Sequence
from dataclasses import dataclass

from PIL import Image

from ...utils.models import MaiData
from ...utils.enums import UICode, Server
from .. import color as Color
from ..utils import MS, ImageManager
from . import CopyrightBadge, MiniBoxBadge, UserHeaderBadge
from ..tools import image_grid_board


@dataclass
class GridSection:
    """单个网格分区。count 仅统计谱面，首卡单独占位。"""

    images: Iterable[Image.Image]
    count: int
    first_img: Image.Image | None = None


class GridBoard:
    """拼接用户信息、各网格分区和版权栏。"""

    margin = 10
    gap = 5

    @classmethod
    def draw(
        cls,
        sections: Sequence[GridSection],
        *,
        dxrating: int,
        updated: str,
        server: Server,
        username: str = "maimai",
        level_filter: str | None = None,
        avatar: bytes | Image.Image | None = None,
        line_width: int = 6,
        box_size: tuple[float, float] = MiniBoxBadge.size(),
        ms: MS = MS(),
    ) -> Image.Image:
        if line_width <= 0:
            raise ValueError("line_width 必须为正整数。")

        width = line_width * box_size[0] + (line_width - 1) * cls.gap + 2 * cls.margin
        margin_px = ms.x(cls.margin)
        boards = [UserHeaderBadge.board(
            dxrating=dxrating, username=username, avatar=avatar, level_filter=level_filter,
            display_content=f"Update: [{server.value}] {updated}", dan=None, ms=MS(ms * 0.6),
        )]
        for section in sections:
            grid = image_grid_board(
                image_iter=section.images,
                cols=line_width,
                gap_px=ms.x(cls.gap),
                total_count=section.count,
                box_size_px=ms.xy(*box_size),
                first_img=section.first_img,
            )
            if grid is not None:
                boards.append(grid)

        footer = CopyrightBadge.copyright_mpx(width, ms=ms)
        height = sum(board.height for board in boards) + (len(boards) + 1) * margin_px + footer.height
        with Image.new("RGBA", (ms.x(width), height), Color.THEME_CYAN) as canvas:
            if background := ImageManager.background(size=canvas.size):
                canvas.paste(background, (0, 0))
            y = margin_px
            for board in boards:
                canvas.paste(board, (margin_px, y), board)
                y += board.height + margin_px
                board.close()
            canvas.paste(footer, (0, y), footer)
            footer.close()
            return canvas.convert("RGB")


def draw_grid_board(
    entries: list[tuple[MaiData, int]],
    *,
    dxrating: int, updated: str, server: Server,
    username: str = 'maimai', avatar: bytes | Image.Image | None = None,
    line_width: int = 6, ms: MS = MS(), ui_code: UICode = UICode.JP
) -> Image.Image:
    """绘制 grid 看板"""
    images = (
        MiniBoxBadge.box(maidata=maidata, difficulty=difficulty, server=server, ms=ms, ui_code=ui_code)
        for maidata, difficulty in entries
    )
    return GridBoard.draw(
        [GridSection(images, len(entries))],
        dxrating=dxrating, updated=updated, server=server,
        username=username, avatar=avatar, line_width=line_width, ms=ms,
    )

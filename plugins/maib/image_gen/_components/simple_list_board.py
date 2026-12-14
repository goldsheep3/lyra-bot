"""
image_gen.components.simple_list
SimpleList 看板构建器
"""
from typing import Optional
from PIL import Image, ImageFont
from ..utils import MS, FontCode, FontManager
from .base import TextDrawStyle, Drawer


class SimpleListBoard:
    """文本列表看板"""
    
    @classmethod
    def simple_list(cls, text: str, font: Optional[ImageFont.FreeTypeFont] = None, ms: MS | int = MS()) -> Image.Image:
        if isinstance(ms, int):
            ms = MS(ms)
        # font 必须是 px 尺寸（用 ms.x(mpx) 生成）；否则底图按 mpx 放大后文字会小 multiple 倍
        font = font or FontManager.font(FontCode.NotoSansSC_Regular, size=ms.x(16))
        lines = text.splitlines() or [""]
        # 度量按 px 计算，再 rev 回 mpx 交给 ms 换算画布，避免画布被二次缩放
        width = ms.rev(round(max(font.getlength(line) for line in lines)))
        height = ms.rev(round(len(lines) * font.size * 1.5))
        img = Image.new("RGB", ms.xy(width+1, height+1), color="#FFF")
        drawer = Drawer(img, ms=ms)
        drawer.text(0.5, 0.5, text=text, tds=TextDrawStyle(fill="#000", anchor="la", font=font))
        return img

    @classmethod
    def color_list(cls, lines: list[str], font: Optional[ImageFont.FreeTypeFont] = None, ms: MS | int = MS()) -> Image.Image:
        if isinstance(ms, int):
            ms = MS(ms)
        size = 16
        # font 必须是 px 尺寸（用 ms.x(mpx) 生成）；否则底图按 mpx 放大后文字会小 multiple 倍
        font = font or FontManager.font(FontCode.NotoSansSC_Regular, size=ms.x(size))
        # 度量按 px 计算，再 rev 回 mpx 交给 ms 换算画布，避免画布被二次缩放
        width = ms.rev(round(max(font.getlength(line) for line in lines)))
        height = len(lines) * size * 1.5
        img = Image.new("RGB", ms.xy(width+1, height+1), color="#FFF")
        drawer = Drawer(img, ms=ms)
        for i, line in enumerate(lines):
            y = 0.5 + i * size * 1.5 / height
            tfont = font
            fill = getattr(line, "color", "#000") if hasattr(line, "color") else "#000"
            if fcode := getattr(line, "font", None):
                tfont = FontManager.font(fcode, size=ms.x(size))
            drawer.text(0.5, y, text=line, tds=TextDrawStyle(fill=fill, anchor="la", font=tfont))
        return img


draw_simple_board = SimpleListBoard.simple_list
draw_color_board = SimpleListBoard.color_list

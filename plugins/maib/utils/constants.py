from datetime import datetime, timezone
from pathlib import Path

from .enums import Server


__all__ = [
    "DEFAULT_DATETIME",
    "ASSETS_PATH",
    "DEFAULT_PROVIDER",
    "LYRASYNC_PROVIDER",
    "DIVING_FISH_PROVIDER",
    "UNKNOWN_PROVIDER",
]


# 尚未更新时使用的历史默认时间（UTC）
DEFAULT_DATETIME = datetime(1970, 11, 1, 0, 0, 0, tzinfo=timezone.utc)

# 插件本体路径
PLUGIN_BASE_PATH = Path(__file__).parent.parent
# 插件资源路径
ASSETS_PATH = PLUGIN_BASE_PATH / "assets"


LYRASYNC_PROVIDER = "lyrasync-oto"
DIVING_FISH_PROVIDER = "diving-fish"

# 新用户的初始查询偏好，导入时始终按协议指定来源。
DEFAULT_PROVIDER: dict[Server, str] = {
    Server.JP: LYRASYNC_PROVIDER,
    Server.CN: DIVING_FISH_PROVIDER,
}

# 成绩和历史记录的未知来源
UNKNOWN_PROVIDER = "unknown"

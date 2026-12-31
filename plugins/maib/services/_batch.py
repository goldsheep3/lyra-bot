"""按谱面组合键分批，限制单条 SQL 的参数数量。"""

from collections.abc import Iterable, Iterator
from itertools import batched

from ..utils.models import ChartID


def _chunked(items: Iterable[ChartID], size: int = 200) -> Iterator[tuple[ChartID, ...]]:
    return batched(items, size)

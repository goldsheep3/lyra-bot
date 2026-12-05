import os, sys

os.environ["MAIB_IMAGE_GEN_DEBUG"] = "1"
current_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.abspath(os.path.join(current_dir, '..', '..', '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# ===============================


if __name__ == "__main__":
    import nonebot

    nonebot.init(_env_file=None)

    # 绝对导入
    from plugins.maib.debug import public_data as pd

    from plugins.maib.image_gen.builder import draw_b50_data
    from plugins.maib.utils.constants import DEFAULT_PROVIDER
    from plugins.maib.utils.enums import Server
    from plugins.maib.utils.map import Versions
    from plugins.maib.utils.models import ChartData, LMaiB50Data, LMaiDXRatingData, LMaiDXRatingEntry

    def rating_stats(entries: list[ChartData]) -> LMaiDXRatingEntry:
        ratings = [entry.dxrating for entry in entries]
        return LMaiDXRatingEntry(
            total=sum(ratings),
            max=max(ratings, default=0),
            min=min(ratings, default=0),
        )

    maiuser = pd.maiuser()
    current_version = maiuser.jp_current_version
    cut_version = Versions.b50_cut_version(current_version)
    b35 = pd.entries(35, cut_version - 1, current_version=current_version)
    b15 = pd.entries(15, current_version, current_version=current_version)
    b35_stats = rating_stats(b35)
    b15_stats = rating_stats(b15)
    data = LMaiB50Data(
        dxrating=LMaiDXRatingData(
            total=b35_stats["total"] + b15_stats["total"],
            b35=b35_stats,
            b15=b15_stats,
        ),
        current_version=current_version,
        server=Server.JP,
        provider=DEFAULT_PROVIDER[Server.JP],
        update_at=maiuser.get_update_time(Server.JP),
        b35=b35,
        b15=b15,
    )

    with draw_b50_data(data, username=maiuser.username, line_width=4) as result_img:
        result_img.show()

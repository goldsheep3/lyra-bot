import os, sys

os.environ["MAIB_IMAGE_GEN_DEBUG"] = "1"
current_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.abspath(os.path.join(current_dir, '..', '..', '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# ===============================

import random
from pathlib import Path
from datetime import datetime
    
    
def maidata(version: int = 18):
    from plugins.maib.utils import MaiData, MaiChart, MaiChartAch, MaiAlias
    from plugins.maib.utils.enums import Server
    
    datetime_now = datetime.now()
    
    aliases = ["小梨", "小梨酱", "小梨酱酱", "小梨酱酱酱", "小梨酱酱酱酱", "Lyra", "LyraBot", "DEBUG"]*2
    aliases.sort(key=lambda _: random.random())
    maidata = MaiData(shortid=11451, title="LyraTest", bpm=70, artist="GoldSheeeeeep3",
                      genre=1, cabinet="DX", version_jp=version, version_cn=None, converter="Debug",
                      img_path=Path(project_root) / "temp" / "debug_cover.png", zip_path=None,
                      aliases=[MaiAlias(shortid=11451, alias=a, create_at=datetime_now, create_qq=-1) for a in aliases])
    for i in range(2, 7):
        chart = MaiChart(shortid=11451, difficulty=i, lv_jp=1 + i * 3)
        chart.set_ach(MaiChartAch(shortid=11451, difficulty=i, server=Server.JP, provider='', user_id=-1, achievement=97.6 + i * 0.5,
                                  combo=random.randint(0, 4), sync=random.randint(0, 5)))
        maidata.set_chart(chart)

    return maidata


def maiuser():
    from plugins.maib.utils.models import MaiUser, LMaiDXRatingData
    from plugins.maib.utils.enums import Server

    def rating_data() -> LMaiDXRatingData:
        return {
            "total": 15480,
            "b35": {"total": 10844, "max": 319, "min": 306},
            "b15": {"total": 4636, "max": 317, "min": 306},
        }

    return MaiUser(
        user_id=2940119626,
        username="GDSheep3",
        default_server=Server.JP,
        jp_current_version=26,
        jp_dxra_data=rating_data(),
        cn_current_version=2026,
        cn_dxra_data=rating_data(),
    )


def entries(number: int = 35, version: int = 18, *, current_version: int):
    from plugins.maib.utils import get_ap_bonus_value
    from plugins.maib.utils.enums import Server
    from plugins.maib.utils.models import ChartData

    ap_bonus = get_ap_bonus_value(current_version)
    charts: list[ChartData] = []
    for _ in range(number):
        song = maidata(version)
        difficulty = random.randint(2, 6)
        rating = song.get_chart_dxrating(difficulty, Server.JP, ap_bonus=ap_bonus)
        charts.append(ChartData(maidata=song, difficulty=difficulty, dxrating=rating))
    return sorted(charts, key=lambda chart: chart.dxrating, reverse=True)

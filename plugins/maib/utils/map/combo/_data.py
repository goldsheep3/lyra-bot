from dataclasses import dataclass, field


@dataclass(frozen=True)
class ComboInfo:
    id: int
    full: str
    short: str
    cn: str
    aliases: tuple[str, ...] = field(default_factory=tuple)
    
    def keys(self) -> tuple[str, ...]:
        return (
            self.full,
            self.short,
            self.cn,
            *self.aliases,
        )
        

_ci = ComboInfo

raw_combos: dict[int, ComboInfo] = {
    0: _ci(0, full="FULL COMBO",   short="FC",  cn="全连击"),
    1: _ci(1, full="FULL COMBO",   short="FC",  cn="全连击"),
    2: _ci(2, full="FULL COMBO+",  short="FC+", cn="全连击+"),
    3: _ci(3, full="ALL PERFECT",  short="AP",  cn="完美无缺"),
    4: _ci(4, full="ALL PERFECT+", short="AP+", cn="完美无缺+"),
}
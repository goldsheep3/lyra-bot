"""utils/enums.py 共通枚举与范围类型"""
from __future__ import annotations

from enum import IntEnum, StrEnum


__all__ = [
    "Server",
    "ServerScope",
    "SLevelSource",
    "UICode",
    
    "Difficulty",
    
    "B50SpecialTag",
]


class Server(StrEnum):
    JP = "JP"
    CN = "CN"

    @classmethod
    def parse(cls, value: str | Server) -> Server:
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().upper())

    @property
    def version_field(self) -> str:
        field_map = {
            Server.JP: "version_jp",
            Server.CN: "version_cn",
        }
        return field_map[self]


class ServerScope(StrEnum):
    JP = "JP"
    CN = "CN"
    ALL = "ALL"

    def in_server(self) -> bool:
        return self is not ServerScope.ALL

    def to_server(self) -> Server:
        if not self.in_server():
            raise ValueError("ALL cannot convert to Server")
        return Server(self.value)

    @classmethod
    def parse(cls, value: str | ServerScope | Server) -> ServerScope:
        if isinstance(value, cls):
            return value
        if isinstance(value, Server):
            return cls(value.value)
        return cls(str(value).strip().upper())

    @classmethod
    def from_server(cls, server: Server) -> ServerScope:
        return cls(server.value)


class SLevelSource(StrEnum):
    JP = "JP"
    CN = "CN"
    FIT = "FIT"

    @property
    def lv_field(self) -> str:
        field_map = {
            SLevelSource.JP: "lv_jp",
            SLevelSource.CN: "lv_cn",
            SLevelSource.FIT: "lv_fit",
        }
        return field_map[self]

    def in_server(self) -> bool:
        return self is not SLevelSource.FIT

    def to_server(self) -> Server | None:
        return Server(self.value) if self.in_server() else None

    @classmethod
    def parse(cls, value: str | SLevelSource | Server) -> SLevelSource:
        if isinstance(value, cls):
            return value
        if isinstance(value, Server):
            return cls(value.value)
        return cls(str(value).strip().upper())

    @classmethod
    def from_server(cls, server: Server) -> SLevelSource:
        return cls(server.value)


class UICode(IntEnum):
    JP = 0
    INTL = 1
    USA = 2
    CN = 3
    CN_ALL = 4
    
    @property
    def is_cn_all(self) -> bool:
        """是否为新汉化"""
        return self == UICode.CN_ALL
        
    @property
    def is_cn(self) -> bool:
        """是否为国服汉化"""
        return self >= UICode.CN
    
    @property
    def is_jp(self) -> bool:
        """是否为日服"""
        return self == UICode.JP
    
    @property
    def is_intl(self) -> bool:
        """是否为国际服"""
        return UICode.INTL <= self <= UICode.USA
    
    @property
    def is_usa(self) -> bool:
        """是否为国际服-美服"""
        return self == UICode.USA

    @staticmethod
    def parse(value: str | int | UICode) -> UICode:        
        if isinstance(value, UICode):
            return value
        if isinstance(value, str):
            return UICode[value.strip().upper()]
        return UICode(int(value))


class Difficulty(IntEnum):
    NONE = 0
    EASY = 1
    BASIC = 2
    ADVANCED = 3
    EXPERT = 4
    MASTER = 5
    REMASTER = 6
    UTAGE = 7

class B50SpecialTag(StrEnum):
    STANDARD = ""  # b50: 一些真实但无趣的官方分数计算方式
    # FIT = "fit"  # 拟合b50: 使用 level_fit 计算的 b50
    # AP50 = "ap50"  # AP50: 选取对应版本范围内 AP/AP+ 进行计算的 b50
    # ...敬请期待

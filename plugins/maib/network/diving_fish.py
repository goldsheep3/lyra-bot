import httpx
import orjson
from pathlib import Path
from typing import Optional, TypedDict, Literal
import asyncio
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from time import monotonic, time
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

from nonebot import logger


from .tool import _get_http_client, _request, request_json
from .. import config


AUTH_URL = "https://auth.diving-fish.com/"
BASE_URL = "https://www.diving-fish.com/api/maimaidxprober"


class DivingFishError(Exception):
    def __init__(self, status: int, error: str = "", retry_after: int = 0):
        super().__init__(status)
        self.status = status
        self.error = error
        self.retry_after = retry_after


class ConsentRequired(DivingFishError):
    """用户未授权"""
    pass


Key = tuple[str, str]
_ACCESS_CACHE: dict[Key, tuple[str, float]] = {}
_retry_at: dict[Key, float] = {}
_locks: WeakValueDictionary[Key, asyncio.Lock] = WeakValueDictionary()


def credentials() -> tuple[str, str]:
    client = (config.DIVING_FISH_CLIENT_ID or "").strip()
    secret = (config.DIVING_FISH_CLIENT_SECRET or "").strip()
    if not client or not secret:
        raise DivingFishError(0, "not_configured")
    return client, secret


def _retry_seconds(value: str) -> int:
    try:
        return max(1, int(value))
    except ValueError:
        try:
            return max(1, int(parsedate_to_datetime(value).timestamp() - time()) + 1)
        except (ValueError, TypeError, OverflowError, OSError):
            return 60


def invalidate(ref: str, token: str | None = None) -> None:
    key = (credentials()[0], ref)
    if token is None or _ACCESS_CACHE.get(key, (None,))[0] == token:
        _ACCESS_CACHE.pop(key, None)


async def _fetch(ref: str, path: str, *, token: str | None = None, **fields: str) -> dict:
    client, secret = credentials()
    key = (client, ref)
    remaining = _retry_at.get(key, 0) - monotonic()
    if remaining > 0:
        raise DivingFishError(429, retry_after=int(remaining) + 1)
    _retry_at.pop(key, None)
    http = _get_http_client()
    if token is None:
        if "device_code" not in fields:
            fields["scope"] = "prober.records.read"
        response = await http.post(
            AUTH_URL + path,
            timeout=10,
            follow_redirects=False,
            data=dict(client_id=client, client_secret=secret, **fields),
        )
    else:
        response = await http.get(
            (AUTH_URL if path == "oauth/userinfo" else BASE_URL) + path,
            timeout=15,
            follow_redirects=False,
            headers={"Authorization": "Bearer " + token},
        )
    status = response.status_code
    try:
        data = orjson.loads(response.content)
    except orjson.JSONDecodeError:
        data = None
    if status != 200:
        error = data.get("error") if isinstance(data, dict) else None
        if path == "oauth/token" and status == 400 and error == "consent_required":
            raise ConsentRequired(status, error)
        delay = 0
        if status == 401:
            invalidate(ref, token)
        if status == 429:
            delay = _retry_seconds(response.headers.get("Retry-After", ""))
            _retry_at[key] = monotonic() + delay
        raise DivingFishError(status, error if isinstance(error, str) else "", delay)
    if not isinstance(data, dict) or "error" in data:
        raise DivingFishError(status, "invalid_response")
    return data


def _expire_token(key: Key, expires: float) -> None:
    if _ACCESS_CACHE.get(key, ("", 0))[1] == expires:
        _ACCESS_CACHE.pop(key, None)


async def access_token(ref: str, *, fresh: bool = False) -> str:
    key = (credentials()[0], ref)
    async with _locks.setdefault(key, asyncio.Lock()):
        token, expiry = _ACCESS_CACHE.get(key, ("", 0))
        now = monotonic()
        if not fresh and now < expiry:
            return token
        _ACCESS_CACHE.pop(key, None)
        data = await _fetch(
            ref,
            "oauth/token",
            subject="ref:" + ref,
            grant_type="urn:diving-fish:params:oauth:grant-type:on-behalf-of",
        )
        token, ttl = data.get("access_token"), data.get("expires_in")
        if not isinstance(token, str) or not token or type(ttl) is not int or ttl <= 0:
            raise DivingFishError(200, "invalid_token_response")
        if ttl > 30:
            expires = now + ttl - 30
            _ACCESS_CACHE[key] = token, expires
            asyncio.get_running_loop().call_later(ttl - 30, _expire_token, key, expires)
        return token


@dataclass(frozen=True, repr=False)
class DeviceGrant:
    link: str
    code: str
    interval: int
    expires: float


async def binding_link(ref: str, aid: int) -> DeviceGrant:
    data = await _fetch(
        ref,
        "oauth/device_authorization",
        subject_ref=ref,
        binding_label="AID ****" + (str(aid)[-2:] if aid >= 1000 else ""),
    )
    link = data.get("verification_uri_complete")
    ttl = data.get("expires_in", 600)
    code, interval = data.get("device_code"), data.get("interval", 5)
    if (not isinstance(link, str) or type(ttl) is not int or ttl <= 0
            or not isinstance(code, str) or not code or type(interval) is not int or interval <= 0):
        raise DivingFishError(200, "invalid_device_response")
    url = urlsplit(link)
    if (
        url.scheme != "https"
        or url.netloc != url.hostname
        or not (url.netloc == "diving-fish.com" or url.netloc.endswith(".diving-fish.com"))
        or "\\" in link
        or any(c.isspace() for c in link)
    ):
        raise DivingFishError(200, "invalid_device_url")
    return DeviceGrant(link, code, interval, monotonic() + ttl)


def _sub(data: dict) -> str:
    value = data.get("sub")
    if type(value) not in (str, int) or not str(value).strip():
        raise DivingFishError(200, "invalid_subject")
    return str(value)


async def poll(ref: str, grant: DeviceGrant) -> tuple[str, str]:
    """Return the verified subject and a short-lived token for userinfo only."""
    interval = grant.interval
    async with asyncio.timeout(grant.expires - monotonic()):
        while True:
            await asyncio.sleep(interval)
            if monotonic() >= grant.expires:
                raise TimeoutError
            try:
                data = await _fetch(
                    ref, "oauth/token",
                    grant_type="urn:ietf:params:oauth:grant-type:device_code",
                    device_code=grant.code,
                )
            except DivingFishError as exc:
                if exc.status == 429:
                    interval = max(interval, exc.retry_after)
                elif exc.error == "slow_down":
                    interval += 5
                elif exc.error != "authorization_pending":
                    raise
                continue
            token = data.get("access_token")
            if not isinstance(token, str) or not token:
                raise DivingFishError(200, "invalid_token_response")
            return _sub(data), token


async def userinfo(ref: str, token: str) -> tuple[str, str, str]:
    data = await _fetch(ref, "oauth/userinfo", token=token)

    def display(key: str) -> str:
        value = data.get(key)
        return " ".join(value.split())[:128] if isinstance(value, str) and value.strip() else "未提供"

    return _sub(data), display("preferred_username"), display("name")


async def player_records(ref: str, token: str) -> dict:
    data = await _fetch(ref, "/player/records", token=token)
    records = data.get("records")
    if (
        not isinstance(records, list)
        or data.get("has_more")
        or data.get("next_page")
        or data.get("total_records", len(records)) != len(records)
    ):
        raise DivingFishError(200, "incomplete_records")
    return data


class MusicChartDataUnit(TypedDict):
    notes: list[int]
    charter: str

class MusicBasicInfo(TypedDict):
    title: str
    artist: str
    genre: str
    bpm: int
    release_date: str
    from_: str
    is_new: bool

class MusicDataUnit(TypedDict):
    id: int
    title: str
    type: Literal['SD', 'DX']
    ds: list[float]
    level: list[str]
    cids: list[str]
    charts: list[MusicChartDataUnit]
    basic_info: MusicBasicInfo

class MusicData(TypedDict):
    data: list[MusicDataUnit]
    updated: bool
    

class ChartStatsUnit(TypedDict):
    cnt: int
    diff: str
    fit_diff: float
    avg: float
    avg_dx: float
    std_dev: float
    dist: list[int]
    fc_dist: list[int]

class DiffDataUnit(TypedDict):
    achievements: float
    dist: list[float]
    fc_dist: list[float]

class ChartStats(TypedDict):
    charts: dict[str, list[ChartStatsUnit]]
    diff_data: dict[str, DiffDataUnit]

class DivingFish:
    @staticmethod
    async def music_data(plugin_data_dir: Path, max_retries: int = 3) -> MusicData:
        """`~/music_data`"""
        if max_retries <= 0:
            return MusicData(data=[], updated=False)
        
        data_cache_path = plugin_data_dir / "music_data.json"
        etag_cache_path = plugin_data_dir / "music_data.etag"
        
        etag = etag_cache_path.read_text(encoding="utf-8").strip() if etag_cache_path.exists() else None
        headers = {"If-None-Match": etag} if etag else {}
        try:
            response = await _request(
                url=BASE_URL + "/music_data",
                project_name="diving-fish*/music_data",
                headers=headers,
                retries=max_retries,
            )
            if response is None:
                raise httpx.RequestError("No response received")
        except httpx.RequestError as e:
            logger.error(f"Network error, returning cached data if available. Error: {e}")
            if data_cache_path.exists():
                try:
                    data: list[MusicDataUnit] = orjson.loads(data_cache_path.read_bytes())
                    return MusicData(data=data, updated=False)
                except Exception as e:
                    logger.error(f"Failed to load cached data: {e}")
            return MusicData(data=[], updated=False)
        
        # etag 命中，直接读取本地缓存
        if etag and response.status_code == 304:
            if data_cache_path.exists():
                try:
                    data: list[MusicDataUnit] = orjson.loads(data_cache_path.read_bytes())
                    return MusicData(data=data, updated=False)
                except Exception as e:
                    logger.warning("Local cache corrupted, clearing ETag and retrying.")
                    logger.debug(f"Error: {e}")
                    # 清除缓存，重新下载
                    etag_cache_path.unlink(missing_ok=True)
                    return await DivingFish.music_data(plugin_data_dir, max_retries=max_retries-1)

        # 获得了新数据
        if response.status_code == 200:
            data: list[MusicDataUnit] = []
            try:
                data = orjson.loads(response.content)
                new_etag = response.headers.get("etag", "")
                # 保存新数据和 ETag
                plugin_data_dir.mkdir(parents=True, exist_ok=True)
                data_cache_path.write_bytes(orjson.dumps(data))
                if new_etag:
                    etag_cache_path.write_text(new_etag, encoding="utf-8")
            except Exception as e:
                logger.error(f"Failed to parse or save new data: {e}")
            return MusicData(data=data, updated=True)
        
        # 其他状态码，尝试读取本地缓存
        if data_cache_path.exists():
            try:
                data = orjson.loads(data_cache_path.read_bytes())
                return MusicData(data=data, updated=False)
            except Exception as e:
                logger.error(f"Failed to load cached data: {e}")
        return MusicData(data=[], updated=False)

    @staticmethod
    async def chart_stats() -> Optional[ChartStats]:
        """`~/chart_stats`"""
        result = await request_json(
            BASE_URL + "/chart_stats",
            project_name="diving-fish*/chart_stats"
        )
        return result

    @staticmethod
    async def query_player(qq: int | str, b50: bool = True):
        """`~/query/player`"""
        return await request_json(
            BASE_URL + "/query/player",
            method="POST",
            json={"qq": str(qq), "b50": b50},
            project_name="diving-fish*/query/player"
        )

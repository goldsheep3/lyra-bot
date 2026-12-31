"""Resolve OAuth subjects for the current locales account, without network I/O in transactions."""

import asyncio
from dataclasses import dataclass
from hashlib import sha256
from weakref import WeakValueDictionary

from nonebot_plugin_datastore import create_session
from nonebot_plugin_locales import query_aid
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from ..network import diving_fish as api
from ._models import MaiUser


class BindingConflict(Exception):
    pass


class AccountChanged(Exception):
    pass


@dataclass(frozen=True, repr=False)
class Actor:
    platform: str
    user_id: str


@dataclass(frozen=True, repr=False)
class Pending:
    aid: int
    old: str | None
    ref: str
    sub: str | None
    grant: api.DeviceGrant


@dataclass(frozen=True, repr=False)
class Player:
    data: dict
    old: str | None
    ref: str
    sub: str | None


_pending: dict[Actor, Pending] = {}
_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


def sync_lock(aid: int) -> asyncio.Lock:
    return _locks.setdefault(aid, asyncio.Lock())


def subject_ref(aid: int) -> str:
    client, _ = api.credentials()
    return sha256(f"{client}:aid:{aid}".encode()).hexdigest()


async def fetch_sy_player(aid: int, actor: Actor | None = None) -> Player:
    async with create_session() as session:
        row = (
            await session.execute(
                select(MaiUser.diving_fish_ref, MaiUser.diving_fish_sub).where(MaiUser.aid == aid)
            )
        ).one_or_none()
    old, sub = row or (None, None)
    if actor and (pending := _pending.get(actor)):
        if pending.aid != aid or pending.old != old or pending.sub != sub:
            raise BindingConflict
        raise api.ConsentRequired(400, "consent_required")
    if any(p.aid == aid for p in _pending.values()):
        if actor:
            raise BindingConflict
        raise api.ConsentRequired(400, "consent_required")

    if old and (not actor or old != subject_ref(aid)):
        try:
            token = await api.access_token(old)
        except api.ConsentRequired:
            if not actor:
                raise
        else:
            return Player(await api.player_records(old, token), old, old, sub)

    if not actor:
        raise api.ConsentRequired(400, "consent_required")
    ref = subject_ref(aid)
    try:
        token = await api.access_token(ref, fresh=old != ref)
    except api.ConsentRequired:
        grant = await api.binding_link(ref, aid)
        if await query_aid(actor.platform, actor.user_id) != aid or actor in _pending:
            raise BindingConflict
        _pending[actor] = Pending(aid, old, ref, sub, grant)
        raise
    return Player(await api.player_records(ref, token), old, ref, sub)


def pending_grant(actor: Actor, aid: int) -> Pending | None:
    item = _pending.get(actor)
    return item if item and item.aid == aid else None


def clear_pending(actor: Actor, pending: Pending) -> None:
    if _pending.get(actor) is pending:
        del _pending[actor]


async def _save(
    aid: int, actor: Actor | None, old: str | None, ref: str, previous_sub: str | None, sub: str | None
) -> None:
    try:
        async with create_session() as session, session.begin():
            if actor and await query_aid(actor.platform, actor.user_id, session=session) != aid:
                raise BindingConflict
            if old != ref or previous_sub != sub:
                stmt = (
                    update(MaiUser)
                    .where(
                        MaiUser.aid == aid,
                        MaiUser.diving_fish_ref == old,
                        MaiUser.diving_fish_sub == previous_sub,
                    )
                    .values(diving_fish_ref=ref, diving_fish_sub=sub)
                )
                if await session.scalar(stmt.returning(MaiUser.aid)) is not None:
                    # 等待用户行写锁期间，平台绑定可能已经改变。
                    if actor and await query_aid(actor.platform, actor.user_id, session=session) != aid:
                        raise BindingConflict
                    return
            current = (
                await session.execute(
                    select(MaiUser.diving_fish_ref, MaiUser.diving_fish_sub).where(MaiUser.aid == aid)
                )
            ).one_or_none()
            if current != (ref, sub):
                raise BindingConflict
    except IntegrityError:
        raise BindingConflict from None


async def verify_player(aid: int, actor: Actor | None, player: Player) -> None:
    await _save(aid, actor, player.old, player.ref, player.sub, player.sub)
    if player.old and player.old != player.ref:
        api.invalidate(player.old)


def _display(value: object) -> str:
    return " ".join(value.split())[:128] if isinstance(value, str) and value.strip() else "未提供"


async def complete_binding(actor: Actor, pending: Pending) -> tuple[str, str]:
    """Poll outside transactions and recheck ownership before committing both fields."""
    try:
        sub, token = await api.poll(pending.ref, pending.grant)
        if pending.sub not in (None, sub):
            raise AccountChanged
        try:
            data = await api.player_records(pending.ref, token)
        except api.DivingFishError:
            username = name = "未提供"
        else:
            username, name = _display(data.get("username")), _display(data.get("nickname"))
        async with sync_lock(pending.aid):
            if _pending.get(actor) is not pending or pending.ref != subject_ref(pending.aid):
                raise BindingConflict
            await _save(pending.aid, actor, pending.old, pending.ref, pending.sub, sub)
            api.invalidate(pending.ref)
            if pending.old and pending.old != pending.ref:
                api.invalidate(pending.old)
        return username, name
    finally:
        clear_pending(actor, pending)

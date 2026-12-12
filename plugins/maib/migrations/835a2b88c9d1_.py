"""Align maib tables with the new record, catalog and chart models.

Revision ID: 835a2b88c9d1
Revises: 148198073f8e
"""

from alembic import op
import sqlalchemy as sa


revision = "835a2b88c9d1"
down_revision = "148198073f8e"
branch_labels = None
depends_on = None

_SONGS = "maib_maidatas"
_ALIASES = "maib_maialiases"
_CHARTS = "maib_maicharts"
_ACHIEVEMENTS = "maib_maichartachs"
_CHART_KEY = ["shortid", "difficulty"]
_CHART_SONG_FK = "fk_maib_maicharts_shortid_maib_maidatas"
_ALIAS_SONG_FK = "fk_maib_maialiases_shortid_maib_maidatas"
_LEGACY_HASH = "_diving_fish_records_hash_cache"
_CHECK_TIME_DEFAULT = "1970-11-01 00:00:00+00:00"


_COLUMN_COMMENTS = {
    "maib_maialiases": {
        "id": "MaiAlias 自增ID",
        "shortid": "MaiData 乐曲ID",
        "name": "乐曲别名",
        "create_by": "别名创建者",
        "create_at": "创建时间",
        "create_qq": "别名创建者 (QQ)",
    },
    "maib_maichartachs": {
        "id": "MaiChartAch 自增ID",
        "shortid": "MaiData 乐曲ID",
        "difficulty": "MaiChart 难度 (BASIC=2)",
        "server": "所属服务器 (JP/CN)",
        "provider": "所属提供源 (水鱼/落雪/同步脚本/...)",
        "qq": "用户 QQ",
        "achievement": "达成率 (MAX=1,010,000)",
        "dxscore": "DX分数",
        "combo": "连击指示 (FC=1, AP=3)",
        "sync": "同步指示 (SYNC=1, FS=2, FDX=4)",
        "update_at": "成绩更新时间",
        "dxrating_cache": "DXRA 单曲分数缓存",
    },
    "maib_maicharts": {
        "shortid": "MaiData 乐曲ID",
        "difficulty": "谱面难度 (BASIC=2)",
        "lv_jp": "谱面定数 (日服/JP)",
        "lv_cn": "谱面定数 (国服/CN)",
        "lv_fit": "谱面定数 (水鱼拟合/FIT)",
        "designer": "谱师",
        "inote": "Simai 谱面数据",
        "note_count_tap": "Simai 谱面音符数量 (TAP)",
        "note_count_hold": "Simai 谱面音符数量 (HOLD)",
        "note_count_slide": "Simai 谱面音符数量 (SLIDE)",
        "note_count_touch": "Simai 谱面音符数量 (TOUCH)",
        "note_count_break": "Simai 谱面音符数量 (BREAK)",
    },
    "maib_maidatas": {
        "shortid": "MaiData 乐曲ID",
        "title": "乐曲名",
        "bpm": "BPM",
        "artist": "艺术家",
        "genre": "流派 ID",
        "cabinet": "谱面类型 (SD/DX)",
        "version_jp": "版本ID (日服/JP)",
        "version_cn": "版本ID (国服/CN)",
        "provider": "Simai数据来源",
        "audio_path": "音频文件路径 (空值表示尚未识别)",
        "cover_path": "封面图片路径 (支持压缩包路径/包内文件路径)",
        "pv_path": "背景视频路径 (zip_path 有效时为内部路径)",
        "zip_path": "数据压缩包路径",
        "is_utage": "宴谱布尔值",
        "utage_tag": "宴谱类型单字标签",
        "buddy": "双机宴谱布尔值",
        "_raw_simai": "原始 Simai 数据",
        "_tg_adx_id_cache": "*.adx 文件缓存哈希 (Telegram)",
        "_tg_zip_id_cache": "*.zip 文件缓存哈希 (Telegram)",
    },
    "maib_maiusers": {
        "qq": "用户QQ",
        "tg": "用户TelegramID",
        "username": "昵称/用户名",
        "default_server": "默认服务器 (JP/CN)",
        "plate_version": "清谱牌子版本 (version_jp)",
        "plate_code": "清谱牌子类型 (1=极,2=将,3=神,4=舞舞)",
        "diving_fish_sub": "水鱼识别ID",
        "_diving_fish_records_hash": "水鱼成绩数据 MD5缓存",
        "jp_current_version": "日服/JP 缓存当前版本",
        "jp_update_at": "日服/JP 缓存更新时间",
        "jp_dxra_total": "日服/JP DXRA分数缓存 (b50总计)",
        "jp_dxra_b35_total": "日服/JP DXRA分数缓存 (b35总计)",
        "jp_dxra_b35_max": "日服/JP DXRA分数缓存 (b35最高)",
        "jp_dxra_b35_min": "日服/JP DXRA分数缓存 (b35最低)",
        "jp_dxra_b15_total": "日服/JP DXRA分数缓存 (b15总计)",
        "jp_dxra_b15_max": "日服/JP DXRA分数缓存 (b15最高)",
        "jp_dxra_b15_min": "日服/JP DXRA分数缓存 (b15最低)",
        "cn_current_version": "国服/CN 缓存当前版本",
        "cn_update_at": "国服/CN 缓存更新时间",
        "diving_check_at": "水鱼上次检查时间",
        "cn_dxra_total": "国服/CN DXRA分数缓存 (b50总计)",
        "cn_dxra_b35_total": "国服/CN DXRA分数缓存 (b35总计)",
        "cn_dxra_b35_max": "国服/CN DXRA分数缓存 (b35最高)",
        "cn_dxra_b35_min": "国服/CN DXRA分数缓存 (b35最低)",
        "cn_dxra_b15_total": "国服/CN DXRA分数缓存 (b15总计)",
        "cn_dxra_b15_max": "国服/CN DXRA分数缓存 (b15最高)",
        "cn_dxra_b15_min": "国服/CN DXRA分数缓存 (b15最低)",
    },
    "maib_mairecords": {
        "id": "MaiRecord 自增ID",
        "qq": "用户QQ",
        "hash": "记录哈希值",
        "category": "分类 (历史记录/最佳记录)",
        "title": "乐曲名",
        "cabinet": "谱面机台类型 (SD/DX)",
        "shortid": "MaiData 乐曲ID",
        "difficulty": "谱面难度",
        "server": "所属服务器 (JP/CN)",
        "provider": "所属提供源 (水鱼/落雪/同步脚本/...)",
        "achievement": "达成率 (MAX=1,010,000)",
        "dxscore": "DX分数",
        "combo": "连击状态",
        "sync": "同步状态",
        "play_at": "游玩时间/最佳成绩更新时间",
        "update_at": "更新时间",
    },
    "maib_maisync": {
        "id": "MaiSync 自增ID",
        "qq": "用户QQ",
        "pairing_code": "配对校验token",
        "pairing_created_at": "配对校验token 创建时间",
        "pairing_expires_at": "配对校验token 过期时间",
        "pairing_used_at": "配对校验token 上次使用时间",
        "token": "配对持久化token",
        "token_created_at": "配对持久化token 创建时间",
        "device_id": "配对持久化token 设备ID",
        "device_name": "配对持久化token 设备名称",
        "token_used_at": "配对持久化token 上次使用时间",
        "token_revoked": "配对持久化token 吊销状态 (无效=True)",
    },
    "maib_mailxns": {
        "qq": "用户QQ",
        "token": "落雪刷新 token (哈希后)",
        "expires_at": "过期时间 (通常为上次调用后30天)",
        "scope": "授权范围 (见落雪文档)",
        "is_active": "授权有效性 (有效=True)",
        "create_at": "创建时间",
        "update_at": "更新时间",
    },
    "maib_maimes": {
        "access": "完整卡号",
        "qq": "用户QQ",
        "access4": "识别卡号 (完整卡号后四位)",
        "create_at": "初次绑定时间",
    },
    "maib_idchecks": {
        "original_id": "原始乐曲ID",
        "mapped_id": "映射后乐曲ID (None=未映射)",
    },
}


def _check_string_lengths(connection: sa.Connection) -> None:
    for table_name, name, limit in (
        (_SONGS, "provider", 64),
        (_SONGS, "utage_tag", 2),
        ("maib_maiusers", _LEGACY_HASH, 32),
    ):
        column = sa.column(name)
        table = sa.table(table_name, column)
        value = connection.scalar(sa.select(column).select_from(table).where(sa.func.length(column) > limit).limit(1))
        if value is not None:
            raise RuntimeError(f"{table_name}.{name} contains a value longer than {limit} characters.")


def _align_achievement_keys(connection: sa.Connection) -> None:
    metadata = sa.MetaData()
    charts = sa.Table(_CHARTS, metadata, autoload_with=connection)
    achievements = sa.Table(_ACHIEVEMENTS, metadata, autoload_with=connection)
    match = charts.c.id == achievements.c.chart_id
    chart = sa.select(charts.c.id).where(match).correlate(achievements)
    orphan = connection.scalar(sa.select(achievements.c.id).where(~chart.exists()).limit(1))
    if orphan is not None:
        raise RuntimeError(f"Achievement {orphan} references a missing chart.")

    # The old FK is authoritative when the duplicated chart coordinates disagree.
    shortid = chart.with_only_columns(charts.c.shortid).scalar_subquery()
    difficulty = chart.with_only_columns(charts.c.difficulty).scalar_subquery()
    connection.execute(
        achievements.update()
        .where(sa.or_(achievements.c.shortid != shortid, achievements.c.difficulty != difficulty))
        .values(shortid=shortid, difficulty=difficulty)
    )


def _upgrade_catalog(connection: sa.Connection) -> None:
    sqlite = connection.dialect.name == "sqlite"
    with op.batch_alter_table(_ACHIEVEMENTS) as batch:
        batch.drop_constraint(op.f("fk_maib_maichartachs_chart_id_maib_maicharts"), type_="foreignkey")
        batch.drop_constraint(op.f("fk_maib_maichartachs_shortid_maib_maidatas"), type_="foreignkey")
        batch.drop_constraint(op.f("uq_maib_maichartachs_qq"), type_="unique")
        batch.drop_column("chart_id")
        batch.create_unique_constraint(op.f("uq_maib_maichartachs_shortid"), [*_CHART_KEY, "qq", "server", "provider"])

    with op.batch_alter_table(_CHARTS) as batch:
        if sqlite:
            batch.drop_constraint(op.f(_CHART_SONG_FK), type_="foreignkey")
        batch.drop_constraint(op.f("pk_maib_maicharts"), type_="primary")
        batch.drop_constraint(op.f("uq_maib_maicharts_shortid"), type_="unique")
        batch.drop_column("id")
        batch.create_primary_key(op.f("pk_maib_maicharts"), _CHART_KEY)

    # SQLite rebuilds the parent table. Detach its incoming FKs so the old
    # table can be dropped with foreign key checks still enabled.
    if sqlite:
        with op.batch_alter_table(_ALIASES) as batch:
            batch.drop_constraint(op.f(_ALIAS_SONG_FK), type_="foreignkey")

    with op.batch_alter_table(_SONGS) as batch:
        batch.alter_column("img_path", new_column_name="cover_path", existing_type=sa.String())
        batch.alter_column("provider", type_=sa.String(64), existing_type=sa.String())
        batch.alter_column("utage_tag", type_=sa.String(2), existing_type=sa.String())
        batch.add_column(sa.Column("audio_path", sa.String(), nullable=False, server_default=""))
        batch.add_column(sa.Column("pv_path", sa.String(), nullable=True))
        batch.add_column(sa.Column("_raw_simai", sa.String(), nullable=True))
        batch.drop_column("jp_is_plate_required")
        batch.drop_column("cn_is_plate_required")

    with op.batch_alter_table(_SONGS) as batch:
        batch.alter_column("audio_path", existing_type=sa.String(), server_default=None)

    if sqlite:
        with op.batch_alter_table(_ALIASES) as batch:
            batch.create_foreign_key(op.f(_ALIAS_SONG_FK), _SONGS, ["shortid"], ["shortid"], ondelete="RESTRICT")
        with op.batch_alter_table(_CHARTS) as batch:
            batch.create_foreign_key(op.f(_CHART_SONG_FK), _SONGS, ["shortid"], ["shortid"], ondelete="CASCADE")

    with op.batch_alter_table(_ACHIEVEMENTS) as batch:
        batch.create_foreign_key(
            op.f("fk_maib_maichartachs_shortid_difficulty_maib_maicharts"),
            _CHARTS, _CHART_KEY, _CHART_KEY, ondelete="CASCADE",
        )
        batch.create_index(op.f("ix_maib_maichartachs_shortid_difficulty"), _CHART_KEY)


def _upgrade_records_and_accounts() -> None:
    with op.batch_alter_table("maib_mairecords") as batch:
        batch.drop_index(op.f("ix_maib_mairecords_user_id"))
        batch.drop_index(op.f("ix_maib_mairecords_record_hash"))
        batch.alter_column("user_id", new_column_name="qq", existing_type=sa.BigInteger())
        batch.alter_column("record_hash", new_column_name="hash", existing_type=sa.String(64))
        batch.alter_column("type", new_column_name="category", existing_type=sa.String(16))
    op.create_index(op.f("ix_maib_mairecords_qq"), "maib_mairecords", ["qq"])
    op.create_index(op.f("ix_maib_mairecords_hash"), "maib_mairecords", ["hash"], unique=True)

    with op.batch_alter_table("maib_maimes") as batch:
        batch.drop_index(op.f("ix_maib_maimes_user_id"))
        batch.alter_column("user_id", new_column_name="qq", existing_type=sa.BigInteger())
    op.create_index(op.f("ix_maib_maimes_qq"), "maib_maimes", ["qq"])

    with op.batch_alter_table("maib_maiusers") as batch:
        batch.alter_column(_LEGACY_HASH, new_column_name="_diving_fish_records_hash", existing_type=sa.String(), type_=sa.String(32))
        batch.add_column(sa.Column("diving_check_at", sa.DateTime(timezone=True), nullable=False, server_default=_CHECK_TIME_DEFAULT))
    with op.batch_alter_table("maib_maiusers") as batch:
        batch.alter_column("diving_check_at", existing_type=sa.DateTime(timezone=True), server_default=None)

    op.alter_column("maib_maisync", "token_last_used_at", new_column_name="token_used_at", existing_type=sa.DateTime(timezone=True))
    for old, new in (
        ("refresh_token", "token"),
        ("refresh_expires_at", "expires_at"),
        ("refresh_scope", "scope"),
        ("refresh_is_active", "is_active"),
        ("refresh_created_at", "create_at"),
        ("refresh_updated_at", "update_at"),
    ):
        op.alter_column("maib_mailxns", old, new_column_name=new)
    op.drop_index(op.f("ix_maib_idchecks_mapped_id"), table_name="maib_idchecks")


def upgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text("LOCK TABLE maib_maidatas, maib_maicharts, maib_maichartachs IN ACCESS EXCLUSIVE MODE"))
    _check_string_lengths(connection)
    _align_achievement_keys(connection)
    _upgrade_catalog(connection)
    _upgrade_records_and_accounts()
    if connection.dialect.supports_comments:
        for table, columns in _COLUMN_COMMENTS.items():
            for column, comment in columns.items():
                op.alter_column(table, column, comment=comment)


def downgrade() -> None:
    raise NotImplementedError("Restore the pre-migration backup to recover numeric chart IDs and plate flags.")

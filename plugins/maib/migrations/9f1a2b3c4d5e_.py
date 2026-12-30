"""Add plate_path to maib_maiusers."""

import sqlalchemy as sa
from alembic import op

revision = "9f1a2b3c4d5e"
down_revision = "ab3d951ec602"
branch_labels = None
depends_on = None

TABLE = "maib_maiusers"


def upgrade():
    op.add_column(
        TABLE,
        sa.Column("plate_path", sa.String(), nullable=True, comment="非清谱牌子路径 (存在时优先处理)"),
    )


def downgrade():
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("plate_path")

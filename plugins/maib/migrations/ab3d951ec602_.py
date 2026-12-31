"""Add the Diving Fish OAuth subject after the AID migration."""

import sqlalchemy as sa
from alembic import op

revision = "ab3d951ec602"
down_revision = "c82fc67d44ae"
branch_labels = None
depends_on = None

TABLE = "maib_maiusers"


def upgrade():
    op.add_column(TABLE, sa.Column("diving_fish_sub", sa.String(), nullable=True, comment="水鱼用户 ID"))


def downgrade():
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("diving_fish_sub")

"""Store per-server default score providers."""

import sqlalchemy as sa
from alembic import op

revision = "68be52ad71c9"
down_revision = "9f1a2b3c4d5e"
branch_labels = None
depends_on = None

TABLE = "maib_maiusers"


def upgrade():
    for server, provider in (("jp", "lyrasync-oto"), ("cn", "diving-fish")):
        op.add_column(TABLE, sa.Column(
            f"{server}_default_provider", sa.String(16), nullable=False, server_default=provider,
        ))


def downgrade():
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("cn_default_provider")
        batch.drop_column("jp_default_provider")

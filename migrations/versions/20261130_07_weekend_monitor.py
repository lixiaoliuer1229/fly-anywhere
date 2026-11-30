"""Recurring Nanchang weekend monitor."""
import sqlalchemy as sa
from alembic import op

revision = "20261130_07"
down_revision = "20260915_06"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("routes", sa.Column("monitor_schedule", sa.String(40), nullable=True))


def downgrade():
    op.drop_column("routes", "monitor_schedule")

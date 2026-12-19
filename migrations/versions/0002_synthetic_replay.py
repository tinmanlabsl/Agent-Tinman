"""Add optional synthetic replay storage. Existing aggregate nodes remain read only."""

from alembic import op
from sqlalchemy import JSON, Column, ForeignKey
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0002"
down_revision = "0001"


def upgrade():
    op.create_table(
        "replay_evidence",
        Column("attempt_id", UUID(as_uuid=False), ForeignKey("nodes.id"), primary_key=True),
        Column("trace", JSON().with_variant(JSONB, "postgresql"), nullable=False),
        if_not_exists=True,
    )


def downgrade():
    op.drop_table("replay_evidence")

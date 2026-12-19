"""Reconcile temporal edge fields with databases initialized by the original migration."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    db = op.get_bind()
    if db.dialect.name != "postgresql":
        return
    # Some installations already have these columns from metadata.create_all().
    op.execute("ALTER TABLE edges ADD COLUMN IF NOT EXISTS valid_from TIMESTAMPTZ")
    op.execute("ALTER TABLE edges ADD COLUMN IF NOT EXISTS valid_to TIMESTAMPTZ")
    op.execute("UPDATE edges SET valid_from = created_at WHERE valid_from IS NULL")
    op.execute("ALTER TABLE edges ALTER COLUMN valid_from SET DEFAULT CURRENT_TIMESTAMP")
    op.execute("ALTER TABLE edges ALTER COLUMN valid_from SET NOT NULL")
    op.execute("""
        DO $migration$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = 'edges'::regclass AND conname = 'valid_edge_temporal_range'
            ) THEN
                ALTER TABLE edges ADD CONSTRAINT valid_edge_temporal_range
                CHECK (valid_to IS NULL OR valid_from <= valid_to);
            END IF;
        END
        $migration$
    """)
    op.create_index(
        "idx_edges_valid_range", "edges", ["valid_from", "valid_to"], if_not_exists=True
    )


def downgrade() -> None:
    # Old clients ignore these additive fields. Never drop pre-existing validity history.
    pass

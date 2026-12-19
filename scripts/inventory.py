"""Read-only inventory. Pass the database URL in TINMAN_DATABASE_URL."""
import os
from collections import Counter

from sqlalchemy import create_engine, select

from tinman.db.models import NodeModel

with create_engine(os.environ["TINMAN_DATABASE_URL"]).connect() as conn:
    rows = conn.scalars(select(NodeModel.data).where(NodeModel.node_type == "run"))
    print(Counter("attempt" if "result_id" in row else "legacy_or_unknown" for row in rows))

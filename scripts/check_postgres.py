"""Test migration, backup and recovery in a disposable, loopback-only PostgreSQL cluster."""

import asyncio
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, inspect, text

from tinman import Tinman
from tinman.db import audit
from tinman.db.models import Base
from tinman.demo.booking import INPUT, CalendarFixture


async def write_cycle(url: str) -> tuple[str, set[str]]:
    engine = Tinman(model_client=CalendarFixture())
    await engine.initialize(db_url=url)
    try:
        report = await engine.research_cycle(runs_per_experiment=2)
        assert not report["partial"], report["reasons"]
        assert report["simulations"][0]["verified"]
        return report["failures"][0]["id"], {row["id"] for row in report["attempts"]}
    finally:
        await engine.close()


async def verify_cycle(url: str, failure: str, expected: set[str]) -> None:
    engine = Tinman(model_client=CalendarFixture())
    await engine.initialize(db_url=url)
    try:
        traces = engine.graph.supporting_traces(failure)
        assert len(traces) == len(expected) == 2
        assert {t["attempt_id"] for t in traces} == expected
        assert all(t["prompt"] == INPUT for t in traces)
    finally:
        await engine.close()


def check(path: Path) -> None:
    data = path / "data"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    pw = secrets.token_urlsafe(32)
    password_file = path / "init-password"
    password_file.write_text(pw + "\n")
    password_file.chmod(0o600)
    pgpass = path / "pgpass"
    pgpass.write_text(f"127.0.0.1:{port}:*:fixture_owner:{pw}\n")
    pgpass.chmod(0o600)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    env.update(
        PGHOST="127.0.0.1",
        PGUSER="fixture_owner",
        PGDATABASE="postgres",
        PGPORT=str(port),
        PGPASSFILE=str(pgpass),
    )
    url = f"postgresql+psycopg2://fixture_owner@127.0.0.1:{port}/source?passfile={pgpass}"
    restored = url.replace("/source?", "/restored?")
    env["TINMAN_DATABASE_URL"] = url

    def run(*args: str | Path) -> None:
        try:
            subprocess.run(args, env=env, check=True, timeout=60)
        except subprocess.CalledProcessError:
            if "start" in args and (path / "server.log").exists():
                print((path / "server.log").read_text(), file=sys.stderr)
            raise

    def migration(action: str, target: str) -> None:
        run(sys.executable, "-m", "alembic", action, target)

    run(
        "initdb",
        "-D",
        data,
        "-U",
        "fixture_owner",
        "--auth-local=reject",
        "--auth-host=scram-sha-256",
        f"--pwfile={password_file}",
        "--no-locale",
        "-E",
        "UTF8",
    )
    run(
        "pg_ctl",
        "-D",
        data,
        "-o",
        f"-p {port} -h 127.0.0.1 -c unix_socket_directories=''",
        "-l",
        path / "server.log",
        "-w",
        "start",
    )
    try:
        for name in ("source", "restored"):
            run("createdb", name)
        migration("upgrade", "0001")
        legacy = str(uuid4())
        db = create_engine(url)
        try:
            with db.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO nodes(id, node_type, data) VALUES (:id, 'experiment', :body)"
                    ),
                    {"id": legacy, "body": '{"aggregate_only":true}'},
                )
                other = str(uuid4())
                edge = str(uuid4())
                conn.execute(
                    text("INSERT INTO nodes(id, node_type) VALUES (:id, 'hypothesis')"),
                    {"id": other},
                )
                conn.execute(
                    text(
                        "INSERT INTO edges(id,src_id,dst_id,relation,created_at) VALUES (:edge,:src,:dst,'tested_in','2020-01-02T03:04:05Z')"
                    ),
                    {"edge": edge, "src": other, "dst": legacy},
                )
            migration("upgrade", "head")
            inspector = inspect(db)
            assert audit.AuditLog.__tablename__ in Base.metadata.tables
            for name, table in Base.metadata.tables.items():
                assert inspector.has_table(name), name
                gaps = set(table.columns.keys()) - {
                    col["name"] for col in inspector.get_columns(name)
                }
                assert not gaps, (name, gaps)
            with db.connect() as conn:
                assert conn.scalar(
                    text(
                        "SELECT valid_from=created_at AND valid_to IS NULL FROM edges WHERE id=:edge"
                    ),
                    {"edge": edge},
                )
            failure, ids = asyncio.run(write_cycle(url))
            asyncio.run(verify_cycle(url, failure, ids))
            backup = path / "backup.dump"
            run("pg_dump", "--format=custom", "--file", backup, "source")
            migration("downgrade", "0001")
            with db.connect() as conn:
                assert conn.scalar(text("SELECT to_regclass('public.replay_evidence')")) is None
                assert conn.scalar(text("SELECT data FROM nodes WHERE id=:id"), {"id": legacy}) == {
                    "aggregate_only": True
                }
            migration("upgrade", "head")
            with db.connect() as conn:
                assert conn.scalar(text("SELECT count(*) FROM replay_evidence")) == 0
            run("pg_restore", "--exit-on-error", "--dbname=restored", backup)
            asyncio.run(verify_cycle(restored, failure, ids))
            print("PASS populated upgrade, linked replay, downgrade, re-upgrade and backup restore")
        finally:
            db.dispose()
    finally:
        run("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    with tempfile.TemporaryDirectory(prefix="tinman-pg-") as work:
        check(Path(work))

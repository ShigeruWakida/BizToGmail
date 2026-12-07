#!/usr/bin/env python
"""Neon (PostgreSQL) -> SQLite 移行。アプリ自身の metadata でスキーマを作り、全テーブルをコピーする。

使い方:
    python scripts/migrate_to_sqlite.py --source "postgresql://USER:PASS@HOST/DB" --target state.db [--force]

- 移行先が空でなければ --force なしでは中断する。--force は移行先の該当テーブルを空にして入れ直す (再実行しても同じ結果に収束する)。
- account_execution_locks は実行中の一時状態なのでコピーしない (移行先では空)。
- 件数が移行元と移行先で 1 つでも違えば終了コード 1。
"""
from __future__ import annotations

import argparse
import os
import ssl
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import Table, create_engine, event, func, inspect, select  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from biztogmail_app.db import metadata  # noqa: E402

SKIP_TABLES = {"account_execution_locks"}
BATCH = 1000


def make_source_engine(url: str) -> Engine:
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+pg8000://", 1)
    if "pg8000" in url:
        url = url.split("?sslmode=")[0]
        return create_engine(
            url, future=True, poolclass=NullPool, connect_args={"ssl_context": ssl.create_default_context()}
        )
    return create_engine(url, future=True, poolclass=NullPool)


def make_target_engine(path: str) -> Engine:
    engine = create_engine(f"sqlite:///{Path(path).resolve().as_posix()}", future=True)

    @event.listens_for(engine, "connect")
    def _pragmas(conn, _record):
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()

    return engine


def _count(engine: Engine, table: Table) -> int:
    with engine.connect() as con:
        return con.execute(select(func.count()).select_from(table)).scalar_one()


def _source_columns(src: Engine, table: Table) -> list | None:
    insp = inspect(src)
    if table.name not in insp.get_table_names():
        return None
    present = {c["name"] for c in insp.get_columns(table.name)}
    return [c for c in table.columns if c.name in present]


def _copy_table(src: Engine, dst: Engine, table: Table, columns: list) -> None:
    """主キーのキーセットページングで BATCH 件ずつコピーする (メモリと接続時間を抑える)。"""
    pk = list(table.primary_key.columns)[0]
    last = None
    while True:
        query = select(*columns).order_by(pk).limit(BATCH)
        if last is not None:
            query = query.where(pk > last)
        with src.connect() as con:
            rows = [dict(r._mapping) for r in con.execute(query)]
        if not rows:
            return
        with dst.begin() as con:
            con.execute(table.insert(), rows)
        last = rows[-1][pk.name]


def migrate(source_url: str, target_path: str, force: bool = False, out=print) -> bool:
    src = make_source_engine(source_url)
    dst = make_target_engine(target_path)
    try:
        return _migrate(src, dst, target_path, force, out)
    finally:
        src.dispose()
        dst.dispose()


def _migrate(src: Engine, dst: Engine, target_path: str, force: bool, out) -> bool:
    metadata.create_all(dst)

    tables = list(metadata.sorted_tables)
    existing = {t.name: _count(dst, t) for t in tables if t.name not in SKIP_TABLES}
    if any(existing.values()) and not force:
        out(f"ERROR: target {target_path} is not empty {existing}. Use --force to overwrite.")
        return False

    ok = True
    out(f"{'table':28} {'source':>9} {'target':>9}")
    for table in tables:
        if table.name in SKIP_TABLES:
            with dst.begin() as con:
                con.execute(table.delete())
            out(f"{table.name:28} {'(skipped)':>9} {_count(dst, table):>9}")
            continue
        columns = _source_columns(src, table)
        with dst.begin() as con:
            con.execute(table.delete())
        if columns is None:
            n_src = 0
        else:
            _copy_table(src, dst, table, columns)
            n_src = _count(src, table)
        n_dst = _count(dst, table)
        mark = "" if n_src == n_dst else "  MISMATCH"
        note = "  (table absent in source)" if columns is None else ""
        out(f"{table.name:28} {n_src:>9} {n_dst:>9}{mark}{note}")
        ok = ok and n_src == n_dst
    out("OK: all counts match" if ok else "FAILED: row counts differ")
    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", default=os.environ.get("DATABASE_URL"), help="source DB URL (default: $DATABASE_URL)")
    parser.add_argument("--target", default=str(ROOT / "state.db"), help="target SQLite file (default: ./state.db)")
    parser.add_argument("--force", action="store_true", help="overwrite a non-empty target")
    args = parser.parse_args(argv)
    if not args.source:
        parser.error("--source or DATABASE_URL is required")
    return 0 if migrate(args.source, args.target, args.force) else 1


if __name__ == "__main__":
    sys.exit(main())

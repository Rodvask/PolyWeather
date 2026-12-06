#!/usr/bin/env python
"""Apply pending Postgres migrations and exit.

Migrations are also applied automatically when a ``PostgresStore`` is opened;
this command exists for bootstrap scripts and CI, where an explicit step is
easier to reason about.
"""

from __future__ import annotations

import argparse

from polyweather.storage import default_dsn
from polyweather.storage.postgres import apply_migrations, connect

DEFAULT_DSN = default_dsn()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    args = parser.parse_args()

    conn = connect(args.dsn)
    try:
        apply_migrations(conn)
        applied = conn.execute("SELECT count(*) FROM schema_migrations").fetchone()
        print(f"migrations ok ({applied[0] if applied else 0} applied)")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

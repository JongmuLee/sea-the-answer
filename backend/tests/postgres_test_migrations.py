"""Shared migrations for disposable PostgreSQL application test schemas."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2] / "migrations"
MARITIME_MIGRATIONS = {
    "20261013010000_maritime_data.sql",
    "20261013020000_capacity_candidates.sql",
}
APP_MIGRATIONS = tuple(path for path in sorted(ROOT.glob("*.sql")) if path.name not in MARITIME_MIGRATIONS)


def migrate_app(execute, *, since=None, down=False):
    """Use the shipped schema, with maritime DDL left to its own fixtures."""
    migrations = APP_MIGRATIONS
    if since is not None:
        start = migrations.index(ROOT / since)
        migrations = migrations[start:]
    for path in reversed(migrations) if down else migrations:
        up_sql, down_sql = path.read_text(encoding="utf-8").split("-- migrate:up", 1)[1].split("-- migrate:down", 1)
        execute(down_sql if down else up_sql)

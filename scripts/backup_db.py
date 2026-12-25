"""WAL-safe SQLite online hot backup, integrity verification, and restore CLI."""

import argparse
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.engine import make_url

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import get_settings


def resolve_sqlite_path(db_arg: Path | None = None, database_url: str | None = None) -> Path:
    """Resolve the file-backed SQLite path from --db or settings.database_url."""
    if db_arg is not None:
        return db_arg.expanduser().resolve()

    url_str = database_url or get_settings().database_url
    url = make_url(url_str)
    if not url.drivername.startswith("sqlite"):
        raise ValueError(f"backup_db.py only supports SQLite, got: {url.drivername}")
    if not url.database or url.database == ":memory:":
        raise ValueError("Cannot back up an in-memory SQLite database")
    return Path(url.database).expanduser().resolve()


def verify_sqlite_integrity(db_path: Path) -> bool:
    """Run PRAGMA integrity_check on a SQLite file and return True when 'ok'."""
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite file not found: {db_path}")

    with sqlite3.connect(db_path, timeout=10.0) as conn:
        result = conn.execute("PRAGMA integrity_check;").fetchone()
        return bool(result and str(result[0]).lower() == "ok")


def hot_backup_sqlite(
    source_db: Path,
    output_dir: Path,
    *,
    keep_count: int = 14,
    timestamp: str | None = None,
) -> Path:
    """Create a consistent WAL-safe online backup using sqlite3.Connection.backup()."""
    if not source_db.exists():
        raise FileNotFoundError(f"Source database does not exist: {source_db}")

    output_dir.mkdir(parents=True, exist_ok=True)
    ts = timestamp or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    backup_path = output_dir / f"{source_db.stem}_{ts}.db"

    with sqlite3.connect(source_db, timeout=30.0) as src_conn:
        with sqlite3.connect(backup_path, timeout=30.0) as dst_conn:
            src_conn.backup(dst_conn)

    if not verify_sqlite_integrity(backup_path):
        backup_path.unlink(missing_ok=True)
        raise RuntimeError(f"Integrity check failed for backup: {backup_path}")

    if keep_count > 0:
        backups = sorted(
            output_dir.glob(f"{source_db.stem}_*.db"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in backups[keep_count:]:
            stale.unlink(missing_ok=True)

    return backup_path


def restore_sqlite_backup(backup_path: Path, target_db: Path) -> None:
    """Verify backup integrity and restore it cleanly into target_db."""
    if not verify_sqlite_integrity(backup_path):
        raise RuntimeError(f"Backup failed integrity_check: {backup_path}")

    target_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(backup_path, timeout=30.0) as src_conn:
        with sqlite3.connect(target_db, timeout=30.0) as dst_conn:
            src_conn.backup(dst_conn)

    if not verify_sqlite_integrity(target_db):
        raise RuntimeError(f"Restored database failed integrity_check: {target_db}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for backup, verification, or restore."""
    parser = argparse.ArgumentParser(
        description="WAL-safe SQLite online hot backup and verification tool."
    )
    parser.add_argument("--db", type=Path, default=None, help="Path to SQLite database file")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("backups"),
        help="Backup output directory (default: backups)",
    )
    parser.add_argument(
        "--keep-count",
        type=int,
        default=14,
        help="Number of recent backup files to retain (default: 14, 0=keep all)",
    )
    parser.add_argument(
        "--verify",
        type=Path,
        default=None,
        help="Verify PRAGMA integrity_check on an existing backup file",
    )
    parser.add_argument(
        "--restore",
        type=Path,
        default=None,
        help="Restore the given verified backup file into the target SQLite database",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Execute backup, verify, or restore command."""
    args = parse_args(argv)
    try:
        if args.verify is not None:
            ok = verify_sqlite_integrity(args.verify.expanduser().resolve())
            if not ok:
                print(f"Integrity check FAILED: {args.verify}", file=sys.stderr)
                return 1
            print(f"Integrity check OK: {args.verify}")
            return 0

        target_db = resolve_sqlite_path(args.db)
        if args.restore is not None:
            restore_sqlite_backup(args.restore.expanduser().resolve(), target_db)
            print(f"Restore succeeded: {args.restore} -> {target_db}")
            return 0

        backup_file = hot_backup_sqlite(
            target_db,
            args.output_dir.expanduser().resolve(),
            keep_count=args.keep_count,
        )
        print(f"Backup succeeded (verified): {backup_file}")
        return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

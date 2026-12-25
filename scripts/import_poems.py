"""CLI script to validate and batch-import poems from JSON into SQLite."""

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.logger import setup_logging
from app.database.connection import SessionLocal
from app.database.init_db import init_db
from app.services.poem_service import PoemService


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments for poem import."""
    parser = argparse.ArgumentParser(
        description="Import curated Tang poetry JSON data into SQLite."
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=Path("data/poems.json"),
        help="Path to poems JSON file (default: data/poems.json)",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="Update explanatory fields for existing sequence_no records.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run batch poem import and print a structured summary."""
    setup_logging()
    args = parse_args(argv)
    file_path: Path = args.file

    if not file_path.exists():
        print(f"Error: file not found: {file_path}", file=sys.stderr)
        return 1

    try:
        raw_data = json.loads(file_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"Error: invalid JSON in {file_path}: {exc}", file=sys.stderr)
        return 1

    if not isinstance(raw_data, list):
        print("Error: poems JSON root must be a list of poem objects.", file=sys.stderr)
        return 1

    init_db()
    service = PoemService()
    with SessionLocal() as db:
        try:
            result = service.import_poems(
                db,
                raw_data,
                update_existing=bool(args.update),
            )
        except Exception as exc:
            print(f"Import failed: {exc}", file=sys.stderr)
            return 1

    print(
        f"Import succeeded: total={result.total}, "
        f"inserted={result.inserted}, updated={result.updated}, skipped={result.skipped}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

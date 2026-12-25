"""CLI utility for smoke-testing Feishu outbound message sending."""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import get_settings
from app.core.logger import setup_logging
from app.integrations.feishu.client import FeishuClient


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse arguments for Feishu send verification."""
    parser = argparse.ArgumentParser(description="Verify Feishu bot configuration and send test message.")
    parser.add_argument(
        "--open-id",
        required=True,
        help="Target Feishu user open_id",
    )
    parser.add_argument(
        "--text",
        default="你好，我是 Poetry Agent 唐诗学习助手！请发送“今日学习”开始今天的学习。",
        help="Text message content to send",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Send a test message via FeishuClient and print sanitized result."""
    setup_logging()
    args = parse_args(argv)
    settings = get_settings()
    client = FeishuClient(settings=settings)

    if not client.is_configured():
        print("Error: FEISHU_APP_ID or FEISHU_APP_SECRET is not set in .env", file=sys.stderr)
        return 1

    results = client.send_text(args.open_id, args.text)
    if results and all(r.success for r in results):
        print(f"Send succeeded: chunks={len(results)} last_message_id={results[-1].message_id}")
        return 0

    err = results[-1].error_message if results else "Unknown error"
    print(f"Send failed: {err}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

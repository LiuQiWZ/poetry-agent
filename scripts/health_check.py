"""Operational health check and production security audit script."""

import argparse
import stat
import sys
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import get_settings


def check_http_health(url: str, *, timeout: float = 5.0) -> tuple[bool, str]:
    """Query the FastAPI health endpoint and verify service + DB status."""
    try:
        resp = httpx.get(url, timeout=timeout)
    except Exception as exc:
        return False, f"HTTP request failed: {exc}"

    if resp.status_code != 200:
        return False, f"Unexpected HTTP status {resp.status_code}"

    try:
        payload = resp.json()
    except ValueError as exc:
        return False, f"Invalid JSON response: {exc}"

    db_ok = payload.get("database", {}).get("status") == "ok"
    if payload.get("status") != "ok" or not db_ok:
        return False, f"Unhealthy payload: {payload}"

    return True, f"Service and DB healthy ({payload.get('timezone')})"


def check_env_permissions(env_path: Path) -> tuple[bool, str]:
    """Verify .env exists and has restrictive permissions (0600 or stricter)."""
    if not env_path.exists():
        return False, f"Env file not found: {env_path}"

    mode = stat.S_IMODE(env_path.stat().st_mode)
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        return (
            False,
            f"Insecure permissions on {env_path}: {oct(mode)} (expected 0o600; run: chmod 600 {env_path})",
        )
    return True, f"Env permissions OK ({oct(mode)})"


def run_security_audit(env_path: Path) -> list[str]:
    """Return list of production security/configuration issues found."""
    issues: list[str] = []
    perm_ok, perm_msg = check_env_permissions(env_path)
    if not perm_ok:
        issues.append(perm_msg)

    settings = get_settings()
    if not settings.admin_api_token.strip():
        issues.append("ADMIN_API_TOKEN is empty (admin endpoints will reject requests)")
    if not settings.deepseek_api_key.strip():
        issues.append("DEEPSEEK_API_KEY is empty")
    if not settings.feishu_app_id.strip() or not settings.feishu_app_secret.strip():
        issues.append("FEISHU_APP_ID or FEISHU_APP_SECRET is empty")
    if settings.app_env.lower() in ("prod", "production") and settings.app_debug:
        issues.append("APP_DEBUG must be false in production")
    return issues


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for health and security checks."""
    parser = argparse.ArgumentParser(
        description="Check Poetry Agent HTTP health and production security posture."
    )
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000/api/v1/health",
        help="Health check URL",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(".env"),
        help="Path to .env file for permission verification",
    )
    parser.add_argument(
        "--check-env-perms",
        action="store_true",
        help="Verify .env permissions are 0600 or stricter",
    )
    parser.add_argument(
        "--security-audit-only",
        action="store_true",
        help="Run offline security & config audit without calling HTTP health endpoint",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run requested health and security checks and return 0 on success."""
    args = parse_args(argv)

    if args.security_audit_only:
        issues = run_security_audit(args.env_file)
        if issues:
            for issue in issues:
                print(f"SECURITY ISSUE: {issue}", file=sys.stderr)
            return 1
        print("Security audit OK")
        return 0

    ok, msg = check_http_health(args.url)
    if not ok:
        print(f"HEALTH FAIL: {msg}", file=sys.stderr)
        return 1
    print(f"HEALTH OK: {msg}")

    if args.check_env_perms:
        perm_ok, perm_msg = check_env_permissions(args.env_file)
        if not perm_ok:
            print(f"PERM FAIL: {perm_msg}", file=sys.stderr)
            return 1
        print(perm_msg)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

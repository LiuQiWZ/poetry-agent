"""Stage 7 tests: SQLite WAL online backup/restore, health/security scripts, and systemd specs."""

import sqlite3
from pathlib import Path

import pytest

from app.core.config import Settings
from scripts import backup_db, health_check


def test_sqlite_wal_hot_backup_verify_restore_and_prune(tmp_path: Path) -> None:
    """backup_db should perform WAL-safe online backup, verify integrity, prune, and restore."""
    src_db = tmp_path / "source.db"
    backup_dir = tmp_path / "backups"
    restore_target = tmp_path / "restored.db"

    # Create WAL-mode SQLite DB and keep an open transaction/data to simulate live traffic
    conn = sqlite3.connect(src_db)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("CREATE TABLE poem (id INTEGER PRIMARY KEY, title TEXT NOT NULL);")
    conn.execute("INSERT INTO poem (title) VALUES ('静夜思'), ('春晓');")
    conn.commit()

    # Take 3 backups with keep_count=2 -> oldest pruned cleanly
    b1 = backup_db.hot_backup_sqlite(src_db, backup_dir, keep_count=2, timestamp="20261226_010000")
    b2 = backup_db.hot_backup_sqlite(src_db, backup_dir, keep_count=2, timestamp="20261226_020000")
    b3 = backup_db.hot_backup_sqlite(src_db, backup_dir, keep_count=2, timestamp="20261226_030000")
    conn.close()

    assert not b1.exists()
    assert b2.exists()
    assert b3.exists()
    assert backup_db.verify_sqlite_integrity(b3) is True

    # Restore latest backup into a new file and verify rows match
    backup_db.restore_sqlite_backup(b3, restore_target)
    with sqlite3.connect(restore_target) as rconn:
        rows = rconn.execute("SELECT title FROM poem ORDER BY id ASC").fetchall()
    assert rows == [("静夜思",), ("春晓",)]


def test_backup_cli_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """backup_db CLI should support backup, --verify, and --restore flags."""
    src_db = tmp_path / "cli_src.db"
    backup_dir = tmp_path / "cli_backups"
    restored_db = tmp_path / "cli_restored.db"

    with sqlite3.connect(src_db) as conn:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT);")
        conn.execute("INSERT INTO items (name) VALUES ('登鹳雀楼');")
        conn.commit()

    assert backup_db.main(["--db", str(src_db), "--output-dir", str(backup_dir)]) == 0
    out = capsys.readouterr().out.strip()
    assert "Backup succeeded" in out

    backups = list(backup_dir.glob("cli_src_*.db"))
    assert len(backups) == 1

    assert backup_db.main(["--verify", str(backups[0])]) == 0
    assert backup_db.main(["--db", str(restored_db), "--restore", str(backups[0])]) == 0

    with sqlite3.connect(restored_db) as conn:
        assert conn.execute("SELECT name FROM items").fetchone() == ("登鹳雀楼",)


def test_env_permissions_and_security_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """health_check should reject overly permissive .env files and report missing prod secrets."""
    env_file = tmp_path / ".env"
    env_file.write_text("APP_ENV=prod\n", encoding="utf-8")

    env_file.chmod(0o644)
    ok_bad, msg_bad = health_check.check_env_permissions(env_file)
    assert ok_bad is False
    assert "chmod 600" in msg_bad

    env_file.chmod(0o600)
    ok_good, _ = health_check.check_env_permissions(env_file)
    assert ok_good is True

    monkeypatch.setattr(
        health_check,
        "get_settings",
        lambda: Settings(
            _env_file=None,
            app_env="production",
            app_debug=True,
            admin_api_token="",
            deepseek_api_key="",
            feishu_app_id="",
            feishu_app_secret="",
        ),
    )
    issues = health_check.run_security_audit(env_file)
    assert len(issues) == 4


def test_health_check_script_http(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """health_check.py should return 0 on healthy JSON and 1 on unhealthy responses."""

    class _OkResp:
        status_code = 200

        @staticmethod
        def json() -> dict:
            return {
                "status": "ok",
                "timezone": "Asia/Singapore",
                "database": {"status": "ok"},
            }

    monkeypatch.setattr(health_check.httpx, "get", lambda *_, **__: _OkResp())
    assert health_check.main(["--url", "http://127.0.0.1:8000/api/v1/health"]) == 0
    assert "HEALTH OK" in capsys.readouterr().out

    class _BadResp:
        status_code = 503

        @staticmethod
        def json() -> dict:
            return {"status": "error"}

    monkeypatch.setattr(health_check.httpx, "get", lambda *_, **__: _BadResp())
    assert health_check.main(["--url", "http://127.0.0.1:8000/api/v1/health"]) == 1


def test_deploy_systemd_and_logrotate_configs() -> None:
    """Deployment templates must enforce single-worker, localhost bind, restart, and backup."""
    service_text = Path("deploy/systemd/poetry-agent.service").read_text(encoding="utf-8")
    assert "--workers 1" in service_text
    assert "--host 127.0.0.1" in service_text
    assert "Restart=always" in service_text
    assert "WantedBy=multi-user.target" in service_text

    backup_service = Path("deploy/systemd/poetry-agent-backup.service").read_text(encoding="utf-8")
    assert "scripts/backup_db.py" in backup_service

    backup_timer = Path("deploy/systemd/poetry-agent-backup.timer").read_text(encoding="utf-8")
    assert "OnCalendar=" in backup_timer

    logrotate_cfg = Path("deploy/logrotate/poetry-agent").read_text(encoding="utf-8")
    assert "copytruncate" in logrotate_cfg
    assert "rotate 14" in logrotate_cfg


def test_docker_deployment_files() -> None:
    """Docker deployment files must preserve single-worker, loopback port, volumes, and seed."""
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.11-slim" in dockerfile
    assert "TZ=Asia/Singapore" in dockerfile
    assert "seed/poems.json" in dockerfile
    assert "HEALTHCHECK" in dockerfile

    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    assert "127.0.0.1:8000:8000" in compose
    assert "./data:/app/data" in compose
    assert "./logs:/app/logs" in compose
    assert "./backups:/app/backups" in compose
    assert "env_file:" in compose

    entrypoint = Path("deploy/docker/entrypoint.sh").read_text(encoding="utf-8")
    assert "app.database.init_db" in entrypoint
    assert "scripts/import_poems.py" in entrypoint
    assert "--workers 1" in entrypoint

    dockerignore = Path(".dockerignore").read_text(encoding="utf-8")
    assert ".env" in dockerignore
    assert "data/*.db" in dockerignore
    assert ".venv/" in dockerignore

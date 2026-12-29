"""Backup and verified restore drill for the platform database."""
from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from .db import make_engine, make_sessionmaker
from .services import count_rows, verify_audit_chain, utcnow


class BackupError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def backups_dir(settings) -> Path:
    path = Path(settings.data_dir) / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def create_backup(db: Session, settings, label: str = "manual") -> dict:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup_id = f"{stamp}-{secrets.token_hex(3)}"
    target_dir = backups_dir(settings) / backup_id
    target_dir.mkdir(parents=True, exist_ok=False)
    scheme = settings.database_url.split(":", 1)[0]
    if scheme.startswith("sqlite"):
        dest_path = target_dir / "db.sqlite"
        raw = db.get_bind().raw_connection()
        try:
            driver_conn = getattr(raw, "driver_connection", raw)
            dest = sqlite3.connect(str(dest_path))
            try:
                driver_conn.backup(dest)
            finally:
                dest.close()
        finally:
            raw.close()
    elif scheme.startswith("postgresql"):
        pg_dump = shutil.which("pg_dump")
        if not pg_dump:
            shutil.rmtree(target_dir, ignore_errors=True)
            raise BackupError("PG_DUMP_UNAVAILABLE", "pg_dump is not installed in this environment; PostgreSQL backup cannot run.")
        dest_path = target_dir / "db.dump"
        proc = subprocess.run([pg_dump, "--format=custom", "--file", str(dest_path), settings.database_url], capture_output=True, text=True)
        if proc.returncode != 0:
            shutil.rmtree(target_dir, ignore_errors=True)
            raise BackupError("PG_DUMP_FAILED", proc.stderr[-500:] or "pg_dump failed")
    else:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise BackupError("UNSUPPORTED_DATABASE", f"Unsupported database scheme: {scheme}")

    counts = count_rows(db)
    chain = verify_audit_chain(db)
    manifest = {
        "backupId": backup_id,
        "label": label,
        "createdAt": utcnow().isoformat(),
        "databaseScheme": scheme,
        "engine": "sqlite-native-backup" if scheme.startswith("sqlite") else "pg_dump-custom",
        "file": dest_path.name,
        "sha256": _sha256_file(dest_path),
        "sizeBytes": dest_path.stat().st_size,
        "tableCounts": counts,
        "auditChain": chain,
        "restoreVerified": False,
    }
    (target_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def list_backups(settings) -> list[dict]:
    out = []
    for manifest_path in sorted(backups_dir(settings).glob("*/manifest.json"), reverse=True):
        try:
            out.append(json.loads(manifest_path.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
    return out


def _backup_dir(settings, backup_id: str) -> Path:
    safe = "".join(ch for ch in backup_id if ch.isalnum() or ch in "-_")
    if safe != backup_id or not safe:
        raise BackupError("INVALID_BACKUP_ID", "Invalid backup id.")
    path = backups_dir(settings) / safe
    if not (path / "manifest.json").exists():
        raise BackupError("BACKUP_NOT_FOUND", "Backup not found.")
    return path


def verify_restore(settings, backup_id: str) -> dict:
    source_dir = _backup_dir(settings, backup_id)
    manifest = json.loads((source_dir / "manifest.json").read_text(encoding="utf-8"))
    if not manifest.get("databaseScheme", "").startswith("sqlite"):
        return {
            "backupId": backup_id, "verified": False, "code": "PG_RESTORE_NOT_AUTOMATED",
            "message": "Automated restore drill is implemented and verified for SQLite only; PostgreSQL restore needs an isolated Postgres/PostGIS instance (GAP_REPORT).",
        }
    source_file = source_dir / manifest["file"]
    if not source_file.exists():
        return {"backupId": backup_id, "verified": False, "code": "BACKUP_FILE_MISSING"}
    sha_ok = _sha256_file(source_file) == manifest.get("sha256")
    with tempfile.TemporaryDirectory(prefix="aghigh-restore-") as tmp:
        restored = Path(tmp) / "restored.sqlite"
        shutil.copy2(source_file, restored)
        engine = make_engine(f"sqlite:///{restored.as_posix()}")
        SessionLocal = make_sessionmaker(engine)
        session = SessionLocal()
        try:
            restored_counts = count_rows(session)
            audit = verify_audit_chain(session)
            integrity = session.execute(__import__("sqlalchemy").text("PRAGMA integrity_check")).scalar()
        finally:
            session.close()
            engine.dispose()
    expected_counts = manifest.get("tableCounts") or {}
    mismatches = {
        table: {"expected": expected, "restored": restored_counts.get(table)}
        for table, expected in expected_counts.items()
        if restored_counts.get(table) != expected
    }
    verified = bool(sha_ok and integrity == "ok" and not mismatches and audit.get("valid"))
    evidence = {
        "backupId": backup_id,
        "verified": verified,
        "checkedAt": utcnow().isoformat(),
        "sha256Matches": sha_ok,
        "sqliteIntegrity": integrity,
        "tablesChecked": len(expected_counts),
        "countsMatch": not mismatches,
        "mismatches": mismatches,
        "restoredCounts": restored_counts,
        "auditChain": audit,
        "restoreEngine": "sqlite-copy-to-temp-dir",
        "note": "Restore drill reads the backup into a temporary database; live data is untouched.",
    }
    (source_dir / "restore-evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest["restoreVerified"] = verified
    manifest["lastRestoreAt"] = evidence["checkedAt"]
    (source_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return evidence

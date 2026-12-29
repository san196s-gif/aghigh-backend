"""Admin CLI: create the first admin, create backups, run restore drills, purge expired try-on assets.

Usage:
  python -m app.cli create-admin --email admin@example.com --password 'strong-password'
  python -m app.cli backup --label pre-release
  python -m app.cli verify-restore --id <backup-id>
  python -m app.cli purge-vto
"""
from __future__ import annotations

import argparse
import json
import sys

from .backup import BackupError, create_backup, verify_restore
from .config import Settings
from .db import Base, make_engine, make_sessionmaker
from .models import User
from .rbac import is_known_role
from .security import hash_password
from .services import add_audit


def _session(settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    return make_sessionmaker(engine)()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="aghighgold-backend")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_admin = sub.add_parser("create-admin")
    p_admin.add_argument("--email", required=True)
    p_admin.add_argument("--password", required=True)
    p_admin.add_argument("--role", default="platform_admin")
    p_admin.add_argument("--name", default=None)
    p_backup = sub.add_parser("backup")
    p_backup.add_argument("--label", default="cli")
    p_verify = sub.add_parser("verify-restore")
    p_verify.add_argument("--id", required=True)
    sub.add_parser("purge-vto")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    db = _session(settings)
    try:
        if args.cmd == "create-admin":
            if not is_known_role(args.role):
                print(json.dumps({"ok": False, "code": "UNKNOWN_ROLE"}))
                return 2
            if len(args.password) < 8:
                print(json.dumps({"ok": False, "code": "PASSWORD_TOO_SHORT"}))
                return 2
            if db.query(User).filter(User.email == args.email).first():
                print(json.dumps({"ok": False, "code": "EMAIL_EXISTS"}))
                return 2
            user = User(email=args.email, password_hash=hash_password(args.password), full_name=args.name, role_key=args.role, status="active", auth_provider="standalone")
            db.add(user)
            db.flush()
            add_audit(db, actor=user, action="cli.admin_created", resource="user", resource_id=user.id, details={"role": args.role})
            db.commit()
            print(json.dumps({"ok": True, "id": user.id, "email": user.email, "role": user.role_key}))
            return 0
        if args.cmd == "backup":
            manifest = create_backup(db, settings, label=args.label)
            print(json.dumps({"ok": True, "backup": manifest}, ensure_ascii=False))
            return 0
        if args.cmd == "verify-restore":
            evidence = verify_restore(settings, args.id)
            print(json.dumps({"ok": bool(evidence.get("verified")), "evidence": evidence}, ensure_ascii=False))
            return 0 if evidence.get("verified") else 1
        if args.cmd == "purge-vto":
            from .routers.vto import purge_expired

            removed = purge_expired(db, settings)
            print(json.dumps({"ok": True, "removed": removed}))
            return 0
    except BackupError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "message": exc.message}))
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

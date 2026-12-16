"""CLI tool to bootstrap multi-user RBAC store (admin + member sub-accounts) in ACL-restricted secrets directory.

Usage (on the server):
    python -m pulse.workers.site_users bootstrap --member DemoMember
    python -m pulse.workers.site_users list
"""
from __future__ import annotations

import argparse
import json
import sys

from pulse.api import site_auth as SA


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pulse 3 Multi-User RBAC Management CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_boot = sub.add_parser("bootstrap", help="Migrate legacy admin hash to site_users.json and optionally create a member account")
    p_boot.add_argument("--member", type=str, default=None, help="Optional member username to create if absent")
    p_boot.add_argument("--display-name", type=str, default=None, help="Optional display name for member")

    sub.add_parser("list", help="List configured accounts (without password hashes)")

    args = parser.parse_args(argv)
    if args.cmd == "list":
        print(json.dumps({"ok": True, "users": SA.list_users_public()}, ensure_ascii=False, indent=2))
        return 0

    users = SA.bootstrap_users_store()
    out: dict = {"ok": True, "admin_migrated": "admin" in users}
    if args.member:
        existing = SA.find_user(users, args.member)
        if existing is not None:
            out["member"] = SA.public_user_view(existing)
            out["member_created"] = False
        else:
            view, generated = SA.create_site_user(
                username=args.member,
                display_name=args.display_name or args.member,
                role="member",
                generate_password=True,
            )
            out["member"] = view
            out["member_created"] = True
            out["generated_password_once"] = generated
    out["total_users"] = len(SA.list_users_public())
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Host-local account administration for CodeImpact operations.

Runs only on the machine that holds the operational database, so it is the recovery
path when no administrator can sign in. Passwords are read interactively (or from
stdin with --password-stdin) and are never accepted as command-line arguments,
where they would leak into shell history and process listings.

    python -m codeimpact.admin list-users
    python -m codeimpact.admin create-user alice --role operational
    python -m codeimpact.admin set-password admin
    python -m codeimpact.admin set-active alice --inactive
    python -m codeimpact.admin revoke-sessions alice
"""

from __future__ import annotations

import argparse
import getpass
import sys

from .api import STATE
from .auth import AuthService
from .operations import ROLES, OperationalStore


def _password(arguments) -> str:
    if arguments.password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("New password (12+ characters): ")
    if first != getpass.getpass("Repeat password: "):
        raise ValueError("Passwords do not match.")
    return first


def main(argv: list[str] | None = None, *, store: OperationalStore | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m codeimpact.admin", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list-users")
    create = commands.add_parser("create-user")
    create.add_argument("username")
    create.add_argument("--role", choices=ROLES, default="read_only")
    create.add_argument("--password-stdin", action="store_true")
    reset = commands.add_parser("set-password")
    reset.add_argument("username")
    reset.add_argument("--password-stdin", action="store_true")
    active = commands.add_parser("set-active")
    active.add_argument("username")
    state = active.add_mutually_exclusive_group(required=True)
    state.add_argument("--active", dest="active", action="store_true")
    state.add_argument("--inactive", dest="active", action="store_false")
    revoke = commands.add_parser("revoke-sessions")
    revoke.add_argument("username")
    arguments = parser.parse_args(argv)

    store = store or OperationalStore(STATE / "operations.sqlite3")
    auth = AuthService(store)
    try:
        if arguments.command == "list-users":
            for user in store.list_users():
                print(f"{user['username']:<24} {user['role']:<14} {'active' if user['active'] else 'INACTIVE':<9} "
                      f"sessions={user['active_sessions']} last_login={user['last_login_at'] or '-'}")
            return 0
        if arguments.command == "create-user":
            password = _password(arguments)
            user = (auth.bootstrap(arguments.username, password)
                    if store.user_count() == 0 else auth.create_user(arguments.username, password, arguments.role))
            action, detail = "admin_cli.create_user", {"role": user["role"]}
            print(f"Created {user['username']} ({user['role']}).")
        else:
            found = store.find_user(arguments.username)
            if found is None:
                raise ValueError("User not found.")
            if arguments.command == "set-password":
                auth.set_password(arguments.username, _password(arguments))
                action, detail = "admin_cli.set_password", {}
                print(f"Password changed for {found['username']}; existing sessions were signed out.")
            elif arguments.command == "set-active":
                store.set_user_active(found["id"], arguments.active)
                action, detail = "admin_cli.set_active", {"active": arguments.active}
                print(f"{found['username']} is now {'active' if arguments.active else 'inactive'}.")
            else:
                revoked = store.revoke_user_sessions(found["id"])
                action, detail = "admin_cli.revoke_sessions", {"revoked": revoked}
                print(f"Revoked {revoked} session(s) for {found['username']}.")
            user = found
        store.record_audit(None, action, "user", user["id"], "success", detail=detail, remote_addr="local-cli")
        return 0
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

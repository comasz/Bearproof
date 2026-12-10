"""Create or reset the login, or clear a sign-in pause (the ``create-login`` and ``unlock-login``
tasks). These run on the machine that hosts Bearproof; there is no way to do this over the web.

Creating a login shows the authenticator secret and the recovery codes once, on the terminal.
Nothing is written to a file or a log, and the password is typed without being echoed.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from bearproof.auth.passwords import PasswordError
from bearproof.auth.service import Enrolment, LoginService
from bearproof.db import DatabaseError, connect, migrate
from bearproof.db.auth import AuthStore
from bearproof.settings import SettingsError, load_secrets, load_settings

Prompt = Callable[[str], str]
Output = Callable[[str], None]


def enrolment_text(enrolment: Enrolment) -> str:
    lines = [
        "Your login is ready.",
        "",
        "1. Add it to your authenticator app (choose 'enter a setup key' or scan a QR code made",
        "   from this address). It is shown once:",
        f"     Setup key: {enrolment.totp_secret}",
        f"     Address:   {enrolment.provisioning_uri}",
        "",
        "2. Keep these recovery codes somewhere safe, away from this computer. Each works once if",
        "   you lose your phone. They cannot be shown again:",
    ]
    lines += [f"     {code}" for code in enrolment.recovery_codes]
    lines += ["", "Then start the dashboard with: task dashboard"]
    return "\n".join(lines)


def create_login(
    argv: Sequence[str] | None = None,
    prompt: Prompt = getpass.getpass,
    out: Output = print,
    now: datetime | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="create-login", description="Create the dashboard login.")
    parser.add_argument(
        "--replace",
        action="store_true",
        help="replace an existing login (its password, app code and recovery codes stop working)",
    )
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        conn = connect(load_secrets().database_url)
        migrate(conn)
    except (SettingsError, DatabaseError) as exc:
        print(f"Could not create the login. {exc}", file=sys.stderr)
        return 1
    try:
        store = AuthStore(conn)
        if store.account() is not None and not args.replace:
            print(
                "A login already exists. To replace it (this signs you out everywhere and "
                "retires the old recovery codes), run this again with --replace.",
                file=sys.stderr,
            )
            return 1
        password = prompt("New password: ")
        if prompt("Type it again: ") != password:
            print("The two passwords did not match. Nothing was changed.", file=sys.stderr)
            return 1
        try:
            enrolment = LoginService(store, settings.web).create_account(
                password, now or datetime.now(UTC)
            )
        except PasswordError as exc:
            print(f"{exc} Nothing was changed.", file=sys.stderr)
            return 1
        out(enrolment_text(enrolment))
        return 0
    finally:
        conn.close()


def unlock_login(argv: Sequence[str] | None = None, out: Output = print) -> int:
    argparse.ArgumentParser(
        prog="unlock-login", description="End a sign-in pause caused by wrong passwords."
    ).parse_args(argv)
    try:
        conn = connect(load_secrets().database_url)
        migrate(conn)
    except (SettingsError, DatabaseError) as exc:
        print(f"Could not unlock sign-in. {exc}", file=sys.stderr)
        return 1
    try:
        AuthStore(conn).clear_failures()
    finally:
        conn.close()
    out("Sign-in is no longer paused.")
    return 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "create":
        raise SystemExit(create_login(sys.argv[2:]))
    if command == "unlock":
        raise SystemExit(unlock_login(sys.argv[2:]))
    print("Usage: python -m bearproof.auth.cli create [--replace] | unlock", file=sys.stderr)
    raise SystemExit(2)

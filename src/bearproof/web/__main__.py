"""Start the dashboard (the ``dashboard`` task): ``python -m bearproof.web``."""

from __future__ import annotations

import ipaddress
import sys
from collections.abc import Sequence

from bearproof.db import DatabaseError
from bearproof.settings import Settings, SettingsError, load_secrets, load_settings


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def startup_problem(settings: Settings) -> str | None:
    """A reason not to start, in plain words, or None when it is safe to go."""
    web = settings.web
    if not web.secure_cookies and not is_loopback(web.host):
        return (
            f"The dashboard would listen on {web.host} with secure cookies switched off, so "
            "your sign-in could travel unprotected. Keep web.host on 127.0.0.1 and put an "
            "HTTPS proxy in front, or set web.secure_cookies back to true."
        )
    return None


def main(argv: Sequence[str] | None = None) -> int:
    del argv
    try:
        settings = load_settings()
        database_url = load_secrets().database_url
        problem = startup_problem(settings)
        if problem:
            print(f"Could not start the dashboard. {problem}", file=sys.stderr)
            return 1
        import uvicorn

        from bearproof.web.app import create_app

        app = create_app(settings, database_url)
    except (SettingsError, DatabaseError) as exc:
        print(f"Could not start the dashboard. {exc}", file=sys.stderr)
        return 1
    uvicorn.run(
        app,
        host=settings.web.host,
        port=settings.web.port,
        server_header=False,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

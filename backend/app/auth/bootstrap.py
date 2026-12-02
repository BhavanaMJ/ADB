"""Local CLI for bootstrapping the first ADB administrator account safely."""

import sys

from app.auth.exceptions import AuthError
from app.auth.service import AuthService
from app.core.config import get_settings
from app.database.session import get_session_factory


def run_bootstrap() -> int:
    """Create the initial ADMIN user from explicit environment configuration."""
    settings = get_settings()
    if not settings.auth_bootstrap_enabled:
        print(
            "Bootstrap refused: set ADB_AUTH_BOOTSTRAP_ENABLED=true along with "
            "ADB_AUTH_BOOTSTRAP_ADMIN_USERNAME, ADB_AUTH_BOOTSTRAP_ADMIN_EMAIL, and "
            "ADB_AUTH_BOOTSTRAP_ADMIN_PASSWORD.",
            file=sys.stderr,
        )
        return 1

    settings.validate_runtime_configuration()
    sf = get_session_factory()
    with sf() as db:
        svc = AuthService(db, settings)
        try:
            user = svc.bootstrap_first_admin(
                username=settings.auth_bootstrap_admin_username,
                email=settings.auth_bootstrap_admin_email,
                password=settings.auth_bootstrap_admin_password,
            )
        except (AuthError, ValueError) as exc:
            print(f"Bootstrap failed: {exc}", file=sys.stderr)
            return 1

    print(f"Created initial administrator account: username={user.username} id={user.id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_bootstrap())


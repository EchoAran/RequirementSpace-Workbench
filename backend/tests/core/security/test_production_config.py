import importlib
import os

import pytest


def test_production_cookie_enforcement():
    # Save original env variables
    orig_env = os.environ.get("ENV")
    orig_secure = os.environ.get("AUTH_COOKIE_SECURE")
    orig_base = os.environ.get("PUBLIC_BASE_URL")
    orig_web = os.environ.get("PUBLIC_WEB_URL")

    try:
        # 1. Setup invalid production config (Cookie not secure)
        os.environ["ENV"] = "production"
        os.environ["AUTH_COOKIE_SECURE"] = "false"

        # Import config module
        from backend.core import config

        with pytest.raises(ValueError) as excinfo:
            importlib.reload(config)

        assert "AUTH_COOKIE_SECURE must be true in production" in str(excinfo.value)

        # 2. Setup valid production config (Cookie secure, public origins https)
        os.environ["ENV"] = "production"
        os.environ["AUTH_COOKIE_SECURE"] = "true"
        os.environ["PUBLIC_BASE_URL"] = "https://workbench.example.test"
        os.environ["PUBLIC_WEB_URL"] = "https://app.example.test"

        # This reload should succeed
        importlib.reload(config)
        assert config.AUTH_COOKIE_SECURE is True
        assert config.PUBLIC_BASE_URL == "https://workbench.example.test"

    finally:
        # Restore original env variables
        for name, value in (
            ("ENV", orig_env),
            ("AUTH_COOKIE_SECURE", orig_secure),
            ("PUBLIC_BASE_URL", orig_base),
            ("PUBLIC_WEB_URL", orig_web),
        ):
            if value is not None:
                os.environ[name] = value
            else:
                os.environ.pop(name, None)

        # Reload to restore original config module state
        from backend.core import config
        importlib.reload(config)

"""Dedicated local PostgreSQL settings. No connection is opened on import."""

import os
import secrets
from importlib import import_module
from urllib.parse import unquote, urlsplit

from django.apps import AppConfig


class RiskEvidenceConfig(AppConfig):
    """Load the isolated Risk approval models for PostgreSQL tests."""

    name = "apps.risk_center"
    label = "risk_center"

    def import_models(self):
        self.models = self.apps.all_models[self.label]
        import_module("apps.risk_center.infrastructure.evidence_operator_spec_approval_models")


DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
INSTALLED_APPS = [
    "tests.researchscopesourcev1app.EvidenceScopeSourceV1TestConfig",
    "tests.settings_evidence_operator_spec_pg.RiskEvidenceConfig",
]
SECRET_KEY = secrets.token_urlsafe(32)
USE_TZ = True


def database_config():
    if os.environ.get("EVID02_PG_WINDOW_ACK") != "DATA18_APPROVED":
        raise RuntimeError("EVID-02 PostgreSQL window has not been approved")
    url = urlsplit(os.environ.get("EVID02_PG_TEST_DATABASE_URL", ""))
    name = unquote(url.path.removeprefix("/"))
    if (
        url.scheme not in {"postgres", "postgresql"}
        or url.hostname not in {"127.0.0.1", "::1"}
        or not url.port
        or url.port < 1024
        or url.port == 5432
        or not url.username
        or not name.startswith("evid02_pg_test_")
        or any(word in name.lower() for word in ("prod", "primary", "live"))
        or url.query
        or url.fragment
    ):
        raise RuntimeError("A dedicated loopback evid02_pg_test_ database is required")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": name,
        "USER": unquote(url.username),
        "PASSWORD": unquote(url.password or ""),
        "HOST": url.hostname,
        "PORT": str(url.port),
        "CONN_MAX_AGE": 0,
        "OPTIONS": {"options": "-c lock_timeout=15000 -c statement_timeout=30000"},
    }


DATABASES = {"default": database_config()}

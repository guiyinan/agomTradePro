"""Restricted Q3 source locks, without database access or fabricated source material."""

from unittest.mock import MagicMock

import pytest

from apps.data_center.infrastructure import financial_availability_source_reader as sources
from apps.data_center.infrastructure import research_financial_calendar as locks
from apps.data_center.infrastructure.egress_models import EgressRequestAuditModel
from apps.data_center.infrastructure.financial_availability_governance_models import (
    FinancialAvailabilityGovernanceRecordModel,
    FinancialAvailabilityOwnerEventModel,
)
from apps.data_center.infrastructure.financial_numeric_catalog_models import (
    FinancialMetricSourceCatalogEntryModel,
    FinancialNumericSourceDocumentCaptureModel,
)
from apps.data_center.infrastructure.models import ProviderConfigModel, PublisherCatalogModel
from core.exceptions import DataValidationError

_CURRENT = (
    FinancialAvailabilityGovernanceRecordModel,
    FinancialAvailabilityOwnerEventModel,
    FinancialNumericSourceDocumentCaptureModel,
    ProviderConfigModel,
    EgressRequestAuditModel,
    PublisherCatalogModel,
    FinancialMetricSourceCatalogEntryModel,
)
_PIN = ("b" * 64, "q3", "q3")


def _backend(monkeypatch):
    db = MagicMock(vendor="postgresql", in_atomic_block=True)
    monkeypatch.setattr(locks, "connections", {"default": db})
    monkeypatch.setattr(sources, "connections", {"default": db})
    return db.cursor.return_value.__enter__.return_value


def test_restricted_source_rows_use_exact_backend_locks_only(monkeypatch):
    cursor = _backend(monkeypatch)
    for model in _CURRENT:
        rows = model._default_manager.using("default")
        data = locks.research_source_rows(rows, self_only=True)
        assert data.query.select_for_update and data.query.select_for_update_of == ("self",)
        cursor.reset_mock()
        with locks.research_calendar(*_PIN[:2]):
            cursor.fetchone.side_effect = [_PIN, (True,)]
            assert locks.research_source_rows(rows) is rows
            first, proof = cursor.execute.call_args_list
            table = model._meta.db_table
            assert "research_financial.lock_source(" in first.args[0] and first.args[1] == [table]
            assert "pg_catalog.pg_locks" in proof.args[0]
            assert "ExclusiveLock" in proof.args[1] and table in proof.args[1]
        assert locks.research_source_rows(rows).query.select_for_update


def test_source_lock_refuses_alias_identity_or_lock_drift(monkeypatch):
    cursor = _backend(monkeypatch)
    rows = ProviderConfigModel.objects.using("default")
    with locks.research_calendar(*_PIN[:2]):
        with pytest.raises(DataValidationError):
            locks.research_source_rows(rows.using("other"))
        cursor.execute.assert_not_called()
        for evidence in [
            [None],
            [("d" * 64, "q3", "q3")],
            [(_PIN[0], "other", "q3")],
            [(_PIN[0], "q3", "other")],
            [_PIN, None],
            [_PIN, (False,)],
            [_PIN, (1,)],
        ]:
            cursor.fetchone.side_effect = evidence
            with pytest.raises(DataValidationError):
                locks.research_source_rows(rows)


def test_statutory_share_still_checks_both_oids_and_order(monkeypatch):
    cursor = _backend(monkeypatch)
    reader = sources.DjangoFinancialAvailabilitySourceReader(
        repository=MagicMock(database_alias="default"), body_store=MagicMock(), using="default"
    )
    with locks.research_calendar(*_PIN[:2]):
        cursor.fetchone.side_effect = [(5, 5), _PIN, (True,), (5, 5), (6, 6), _PIN, (True,), (6, 6)]
        reader._lock_source_tables()
        calls = cursor.execute.call_args_list
        assert [call.args[1][0] for call in calls if "lock_source(" in call.args[0]] == [
            "dc_statutory_source_revision",
            "dc_statutory_source_capture",
        ]
        assert (
            sum(
                "pg_catalog.pg_locks" in call.args[0] and "ShareLock" in call.args[1]
                for call in calls
            )
            == 2
        )
        assert not any("LOCK TABLE" in call.args[0] for call in calls)
        cursor.fetchone.side_effect = [(5, 5), _PIN, (True,), (7, 7)]
        with pytest.raises(DataValidationError, match="identity changed"):
            reader._lock_source_tables()
    cursor.reset_mock()
    cursor.fetchone.side_effect = [(5, 5), (5, 5), (6, 6), (6, 6)]
    reader._lock_source_tables()
    assert sum("IN SHARE MODE" in call.args[0] for call in cursor.execute.call_args_list) == 2

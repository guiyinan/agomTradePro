"""Keep the installed calendar trigger definitions in sync with the history reader."""

from __future__ import annotations

from importlib import import_module

import pytest

from apps.data_center.infrastructure import calendar_catalog_history_guard as guard


@pytest.mark.parametrize(
    ("table", "trigger", "function", "expected_body"),
    [
        (
            "data_center_dataset_contract",
            guard._CONTRACT_TRIGGER,
            guard._CONTRACT_FUNCTION,
            guard._CONTRACT_SOURCE,
        ),
        (
            "data_center_dataset_publication_policy",
            guard._POLICY_TRIGGER,
            guard._POLICY_FUNCTION,
            guard._POLICY_SOURCE,
        ),
    ],
)
def test_calendar_guard_matches_installed_trigger_and_published_scope(
    table: str, trigger: str, function: str, expected_body: str
) -> None:
    """Check both trigger bindings and the narrow scope of the trusted SQL bodies."""

    migration = import_module(f"apps.data_center.migrations.{guard._MIGRATION_NAME}")
    sql = guard._normalize_sql(migration.FORWARD_SQL)
    assert (
        f"CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE ON public.{table} "
        f"FOR EACH ROW EXECUTE FUNCTION public.{function}();"
    ) in sql
    body = guard._normalize_sql(expected_body)
    assert (
        f"CREATE OR REPLACE FUNCTION public.{function}() "
        f"RETURNS trigger LANGUAGE plpgsql AS $function$ {body} $function$;"
    ) in sql
    assert "OLD.dataset_key = 'data_center.exchange_calendar_snapshot'" in body
    assert "p.publication_key LIKE 'exchange-calendar:%'" in body
    assert "p.state IN ('published', 'superseded')" in body
    assert "to_jsonb(NEW) - 'active' - 'updated_at'" in body
    assert "NEW.updated_at <= OLD.updated_at" in body

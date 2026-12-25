"""The outer transaction rejects clock regression and rolls back its writes."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.db import connection

from apps.research.application.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecUnavailable,
)
from core.integration import evidence_definition_workflow as workflow
from tests.unit.research import test_evidence_operator_spec_lifecycle as research


@pytest.mark.django_db(transaction=True)
def test_outer_clock_regression_after_callback_rolls_back(monkeypatch):
    base = research.NOW
    clock = SimpleNamespace(value=base)
    monkeypatch.setattr(workflow.timezone, "now", lambda: clock.value)
    monkeypatch.setattr(workflow, "_selector", lambda: "same")

    def with_current(command, operation):
        value = operation(object())
        clock.value = base + timedelta(seconds=10)
        return value

    authority = SimpleNamespace(facade=SimpleNamespace(with_current=with_current), command=object())
    monkeypatch.setattr(workflow.reads, "_request_authority", lambda **kwargs: authority)

    def operation(current):
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO evid_outer_clock (value) VALUES (1)")
        return "result"

    def verify(result, *args):
        checked = clock.value
        clock.value = base + timedelta(seconds=5)
        return checked, base + timedelta(seconds=20)

    with connection.cursor() as cursor:
        cursor.execute("CREATE TEMP TABLE evid_outer_clock (value integer NOT NULL)")
    with pytest.raises(EvidenceOperatorSpecUnavailable):
        workflow._owner(object(), "default", operation, before_commit=verify)
    with connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM evid_outer_clock")
        assert cursor.fetchone()[0] == 0
        cursor.execute("DROP TABLE evid_outer_clock")

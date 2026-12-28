"""A reservation, a transaction and the independently retained final witness must agree."""

from dataclasses import replace
from datetime import timedelta, timezone
from unittest.mock import Mock

import pytest

from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    NavPointer,
    nav_execution_lease_hash,
)
from apps.data_center.application.personal_research_nav_ledger import replay_nav_ledger
from apps.data_center.infrastructure import personal_research_nav_writer as writer
from apps.data_center.infrastructure.personal_research_nav_reconciliation import (
    NavReservation,
    NavResolution,
    NavWitness,
    _compare_witness,
    reconcile_research_nav,
)
from apps.data_center.infrastructure.personal_research_nav_writer import NavMandate
from tests.unit.data_center.test_personal_research_nav_ledger import BINDING, BOOK, FIRST
from tests.unit.data_center.test_personal_research_nav_originals import material

MANDATE = NavMandate(BOOK, BINDING, (), FIRST, "reader")
OP = FIRST.request.operation_id
DIGEST = replay_nav_ledger(BOOK, (FIRST,)).rows[-1].digest
RESERVATION = NavReservation("retained", MANDATE, 321, DIGEST)
WITNESS = NavWitness(
    "independent",
    "retained",
    OP,
    321,
    nav_execution_lease_hash(FIRST.lease),
    DIGEST,
    DIGEST,
    NavResolution.COMMITTED,
)


@pytest.mark.parametrize(
    "delta",
    [
        {},
        {"nav": 1.234568},
        {"nav": True},
        {"available_at": "2026-12-25T15:00:00+08:00"},
        {"fetched_at": None},
        {"fetched_at": "2026-12-25T15:00:05+08:60"},
        {"published_at": "2026-12-25T15:00:07+08:00"},
        {"freshness_status": "stale"},
        {"blocked_reason": "unverified"},
        {"dataset_key": "other"},
    ],
)
def test_independent_read_matches_original_on_last_fund(monkeypatch, delta):
    release, original, manifest = material()
    published = original.times.published_at
    change = replace(
        FIRST,
        scope=original.scope,
        group=manifest,
        at=published,
        request=replace(FIRST.request, target=release),
    )
    state = replay_nav_ledger(BOOK, (FIRST,))
    state = replace(
        state, publications=(release,), head=replace(state.head, current=NavPointer(release, OP))
    )
    archive = Mock()
    archive.open_group.return_value = replace(original, availability=original.availability[::-1])
    monkeypatch.setattr(writer, "verify_nav_storage", Mock())
    monkeypatch.setattr(writer, "verify_nav_release", Mock(return_value=published))
    reads = []

    def read(code, *, publication_key):
        assert publication_key == BOOK.publication_key
        i = len(reads)
        reads.append(code)
        source = original.bindings[i].primary
        row = {
            "fund_code": code,
            "nav_date": source.nav_date.isoformat(),
            "source": source.source,
            "nav": float(source.nav_decimal),
            "available_at": original.availability[i]
            .available_at.astimezone(timezone(timedelta(hours=8)))
            .isoformat(),
            "fetched_at": source.fetched_at.isoformat(),
        }
        result = {
            "publication_key": publication_key,
            "dataset_key": "fund.nav",
            "publication_id": release.publication_id,
            "publication_hash": release.publication_hash,
            "published_at": published.isoformat(),
            "freshness_status": "fresh",
            "blocked_reason": "",
            "must_not_use_for_decision": False,
            "rows": [row],
        }
        if i == 9:
            for key, value in delta.items():
                (row if key in row else result)[key] = value
        return result

    monkeypatch.setattr(writer, "query_published_fund_nav_series", read)
    args = replace(MANDATE, pending=change), state, published, archive
    if delta:
        with pytest.raises((NavExecutionError, ValueError)):
            writer._verify_readback(*args)
    else:
        writer._verify_readback(*args)
    assert reads == [member.fund_code for member in original.scope.members]
    archive.open_group.assert_called_once_with(release.publication_id)


@pytest.mark.parametrize(
    "status,witness,expected",
    [
        ("committed", None, NavResolution.PENDING),
        ("aborted", None, NavResolution.PENDING),
        (None, WITNESS, NavResolution.PENDING),
        ("in progress", WITNESS, NavResolution.PENDING),
        ("committed", WITNESS, NavResolution.COMMITTED),
        ("aborted", WITNESS, NavResolution.CONFLICT),
        (
            "aborted",
            replace(WITNESS, outcome=NavResolution.ROLLED_BACK, head_digest=""),
            NavResolution.ROLLED_BACK,
        ),
        (
            "committed",
            replace(WITNESS, outcome=NavResolution.ROLLED_BACK, head_digest=""),
            NavResolution.CONFLICT,
        ),
    ],
)
def test_requires_affirmative_transaction_and_independent_witness(status, witness, expected):
    assert _compare_witness(RESERVATION, status, witness, "") is expected


@pytest.mark.parametrize(
    "change",
    [
        {"witness_id": ""},
        {"reservation_id": "different"},
        {"operation_id": FIRST.request.target.publication_id},
        {"lease_hash": "f" * 64},
        {"backend_pid": 322},
        {"digest": "a" * 64},
        {"head_digest": ""},
        {"outcome": "committed"},
    ],
)
def test_different_witness_identity_is_not_confirmation(change):
    assert (
        _compare_witness(RESERVATION, "committed", replace(WITNESS, **change), "")
        is NavResolution.CONFLICT
    )


def test_missing_reservation_never_opens_writer_or_reader():
    class Missing:
        def reopen(self, operation_id):
            assert operation_id == OP
            return None

    result = reconcile_research_nav(operation_id=OP, source=Missing())
    assert result.outcome is NavResolution.PENDING and result.operation_id == OP

"""A managed day constrains, but cannot itself authorize, a market close."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest

from apps.data_center.application.personal_research_nav_execution import NavExecutionError
from apps.data_center.publication_read_composition import active_research_publication
from apps.data_center.research_market_composition import ResearchMarketDay
from tests.unit.data_center.test_personal_research_nav_ledger import EMPTY, FIRST
from tests.unit.data_center.test_personal_research_nav_reconciliation import MANDATE
from tests.unit.data_center.test_personal_research_quote import plan
from tests.unit.test_review_personal_quote import _CLOSE, _CUTOFF


def test_one_quote_plan_cannot_substitute_for_another_ledger_or_operation():
    quote, _ = plan()
    day = ResearchMarketDay(
        quote.book,
        quote.binding.target,
        quote.scope.session,
        _CUTOFF,
        quote.operation_id,
        str(uuid4()),
        str(uuid4()),
    )
    day.check(quote)
    for other in (
        replace(day, quote_operation_id=str(uuid4())),
        replace(day, target=replace(day.target, database_oid=day.target.database_oid + 1)),
        replace(day, book=replace(day.book, ledger_id="different")),
    ):
        with pytest.raises(NavExecutionError):
            other.check(quote)
    with pytest.raises(NavExecutionError):
        replace(day, table_operation_id=day.quote_operation_id)
    with pytest.raises(NavExecutionError):
        replace(day, cutoff=_CLOSE - timedelta(microseconds=1))
    assert (
        active_research_publication(
            "equity.price.bar", "research-" + day.table_operation_id, day.cutoff
        )
        is None
    )


def test_nav_requires_the_approved_activation_and_cutoff():
    day = ResearchMarketDay(
        MANDATE.book,
        MANDATE.binding.target,
        FIRST.scope.nav_date,
        FIRST.at,
        str(uuid4()),
        str(uuid4()),
        FIRST.request.operation_id,
    )
    day.check(MANDATE)
    with pytest.raises(NavExecutionError):
        day.check(
            replace(MANDATE, pending=replace(FIRST, at=day.cutoff + timedelta(microseconds=1)))
        )
    with pytest.raises(NavExecutionError):
        replace(day, nav_operation_id=EMPTY.request.operation_id).check(
            replace(MANDATE, pending=EMPTY)
        )


def test_unbound_request_cannot_enter_the_publication_or_writer_path():
    from scripts.read_personal_market import read_personal_market
    from tests.unit.test_review_personal_l1 import SCOPE

    quote, _ = plan()
    day = ResearchMarketDay(
        quote.book,
        quote.binding.target,
        quote.scope.session,
        _CUTOFF,
        quote.operation_id,
        str(uuid4()),
        str(uuid4()),
    )
    with pytest.raises(ValueError, match="l1_market_scope"):
        read_personal_market(
            day=day,
            scope=SCOPE,
            archive=None,
            quote_archive=None,
            nav_source=None,
            calendars={},
            standard=None,
        )

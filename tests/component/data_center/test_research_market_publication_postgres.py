"""PostgreSQL negative boundaries on the actual isolated Q/T fixture (no publisher)."""

from uuid import uuid4

import pytest
from django.utils import timezone

from apps.data_center.application.personal_research_nav_execution import NavExecutionError
from apps.data_center.infrastructure.publication_models import CanonicalPublicationPointerModel
from apps.data_center.infrastructure.research_market_publication import (
    open_published_research_market,
    stage_research_market,
)
from apps.data_center.infrastructure.research_market_source import ResearchMarketSource
from tests.component.data_center.test_research_close_tables_postgres import (
    isolated_nav as isolated_nav,
)
from tests.component.data_center.test_research_close_tables_postgres import quote_db as quote_db
from tests.component.data_center.test_research_close_tables_postgres import (
    reader_settings as reader_settings,
)
from tests.component.data_center.test_research_close_tables_postgres import tables_db as tables_db

pytest_plugins = ["tests.component.account.test_account_authority_generation_postgres"]


def test_confirmed_does_not_grant_publication_or_a_current_read(tables_db):
    t = tables_db
    t.run()
    before = t.counts()
    args = {"operation_id": t.id, "archive": t, "quote_archive": t.archived_quotes}
    with pytest.raises(NavExecutionError, match="dedicated role"):
        stage_research_market(
            **args, run_id=str(uuid4()), task_attempt_id="blocked", created_by="test"
        )
    with pytest.raises(CanonicalPublicationPointerModel.DoesNotExist):
        with open_published_research_market(**args, as_of=timezone.now()):
            pytest.fail("confirmed originals without a pointer were exposed")
    assert t.counts() == before and t.confirmed == [t.id]


def test_new_table_archive_head_invalidates_prior_selection(tables_db):
    t = tables_db
    t.run()
    source = ResearchMarketSource(t.id, t, t.archived_quotes)
    assert len(source.market.rows) == 24
    original = t.sealed
    try:
        t.sealed = (*original[:3], original[3][:-1])
        with pytest.raises(NavExecutionError, match="custody changed"):
            source.check_archives()
    finally:
        t.sealed = original

"""PostgreSQL approval and outcome checks. Only the test custodians retain records in memory."""

from dataclasses import replace
from uuid import uuid4

import pytest
from django.db import connections

from apps.data_center.application.personal_research_nav_execution import NavExecutionError
from apps.data_center.infrastructure.personal_research_nav_reconciliation import (
    NavResolution,
    reconcile_research_nav,
)
from apps.data_center.infrastructure.research_market_read import read_confirmed_research_market
from apps.data_center.infrastructure.research_transaction_receipts import (
    ConfirmedQuotes,
    ConfirmedTables,
    RetainedNavSource,
    read_research_transaction,
)
from tests.component.data_center.test_personal_research_nav_writer_postgres import (
    SyntheticController,
)
from tests.component.data_center.test_personal_research_nav_writer_postgres import (
    isolated_nav as isolated_nav,
)
from tests.component.data_center.test_personal_research_nav_writer_postgres import (
    reader_settings as reader_settings,
)
from tests.component.data_center.test_personal_research_quote_postgres import Controller as Quotes
from tests.component.data_center.test_personal_research_quote_postgres import quote_db as quote_db
from tests.component.data_center.test_research_close_tables_postgres import Controller as Tables
from tests.component.data_center.test_research_close_tables_postgres import tables_db as tables_db

pytest_plugins = ["tests.component.account.test_account_authority_generation_postgres"]


@pytest.fixture
def retained(monkeypatch):
    # Capture the native read_at, preserving the original test authority and its result.
    receipts = {}

    def capture(cls, sql):
        confirm = cls.confirm

        def record(self, m, s, at):
            result = confirm(self, m, s, at)
            if result is True:
                with self.independent_reader(), connections["default"].cursor() as cur:
                    cur.execute(sql, [m.operation_id])
                    (approval,) = cur.fetchall()
                with self.independent_reader():
                    seen = read_research_transaction(m)
                assert m.operation_id not in receipts
                receipts[m.operation_id] = approval, at, seen
            return result

        monkeypatch.setattr(cls, "confirm", record)

    capture(
        Quotes,
        """SELECT operation_id::text, writer::text,backend_pid,xid,payload,digest,
                       manifest,approved_at FROM ONLY research_quote.approval WHERE operation_id=%s::uuid""",
    )
    capture(
        Tables,
        """SELECT operation_id::text,writer::text,backend_pid,xid,payload,digest,
                       manifest,issuer::text,approved_at FROM ONLY research_tables.approval WHERE operation_id=%s::uuid""",
    )
    return receipts


def test_quotes_keep_their_commit_head_when_tables_advance(retained, tables_db):
    t = tables_db
    t.run()
    qc = t.archived_quotes
    quotes = ConfirmedQuotes(qc.reopen, retained.__getitem__, qc.independent_reader)
    tables = ConfirmedTables(t.reopen, retained.__getitem__, t.independent_reader)
    args = {"operation_id": t.id, "archive": tables, "quote_archive": quotes}
    market = read_confirmed_research_market(**args)
    assert len(market.rows) == 24
    qid = market.quote_operation_id
    approval, stamp, seen = retained[qid]
    assert (
        seen.head.operation_id == qid and retained[t.id][2].head.previous_hash == seen.head.digest
    )
    retained[qid] = (approval, stamp, replace(seen, head=retained[t.id][2].head))
    with pytest.raises(NavExecutionError):
        read_confirmed_research_market(**args)


@pytest.mark.parametrize("isolated_nav", ["daily_l1"], indirect=True)
def test_witness_uses_observed_xid_approval_and_whole_native_nav_readback(
    isolated_nav, reader_settings
):
    ctrl = SyntheticController(isolated_nav, reader_settings)
    posted = ctrl.run(ctrl.stage("daily-l1"))
    reservation = ctrl.reserved
    op = reservation.mandate.pending.request.operation_id
    with ctrl.independent_reader(), connections["default"].cursor() as cur:
        cur.execute(
            """SELECT operation_id::text,backend_pid,payload,digest FROM ONLY research_nav.approval
                       WHERE operation_id=%s::uuid""",
            [op],
        )
        (approval,) = cur.fetchall()
    with ctrl.independent_reader():
        seen = read_research_transaction(reservation)
    original = posted.readback
    assert original is not None and len(original.rows) == 10
    proof = (str(uuid4()), reservation.reservation_id, approval, seen, original)
    receipts = {op: proof}
    source = RetainedNavSource(
        {op: reservation}.get,
        receipts.get,
        ctrl.independent_reader,
        ctrl.open_group,
        ctrl.verify_external_write,
    )
    before = (ctrl.history, ctrl.unknown, set(ctrl.seen))
    result = reconcile_research_nav(operation_id=op, source=source)
    assert result.outcome is NavResolution.COMMITTED and result.readback == original
    receipts[op] = (*proof[:-1], replace(original, rows=original.rows[:-1]))
    conflict = reconcile_research_nav(operation_id=op, source=source)
    assert conflict.outcome is NavResolution.CONFLICT and conflict.readback is None
    del receipts[op]
    missing = reconcile_research_nav(operation_id=op, source=source)
    assert missing.outcome is NavResolution.PENDING and missing.readback is None
    assert before == (ctrl.history, ctrl.unknown, ctrl.seen)

"""Dedicated EVID-06 cluster only. Real source models, empty, no issued evidence."""

import pytest
from django.db import DatabaseError, connections, transaction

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
from apps.data_center.infrastructure.research_financial_calendar import (
    lock_research_source,
    research_calendar,
    research_source_rows,
)
from apps.data_center.infrastructure.statutory_source_models import (
    StatutorySourceDocumentCaptureModel,
    StatutorySourceDocumentRevisionModel,
)
from tests.component.data_center.test_personal_research_nav_writer_postgres import (
    isolated_nav as isolated_nav,
)
from tests.component.data_center.test_research_financial_calendar_postgres import (
    _state,
)
from tests.component.data_center.test_research_financial_calendar_postgres import (
    calendar_roles as calendar_roles,
)

pytest_plugins = ["tests.component.account.test_account_authority_generation_postgres"]
_STATUTORY = (StatutorySourceDocumentRevisionModel, StatutorySourceDocumentCaptureModel)
_CURRENT = (
    FinancialAvailabilityGovernanceRecordModel,
    FinancialAvailabilityOwnerEventModel,
    ProviderConfigModel,
    FinancialNumericSourceDocumentCaptureModel,
    EgressRequestAuditModel,
    PublisherCatalogModel,
    FinancialMetricSourceCatalogEntryModel,
)


def test_q3_source_lock_scope_per_real_login(calendar_roles):
    admin, dbs, book = calendar_roles
    writer, publisher, reader, issuer = dbs
    models = _STATUTORY + _CURRENT
    tables = ",".join("public." + m._meta.db_table for m in models)
    holders = ",".join(admin.ops.quote_name(db.settings_dict["USER"]) for db in dbs[:3])
    with admin.schema_editor() as editor:
        for model in models:
            editor.create_model(model)
    try:
        with admin.cursor() as c:
            c.execute(f"GRANT SELECT ON {tables} TO {holders}")
            c.execute(
                f"GRANT EXECUTE ON FUNCTION research_financial.lock_source(text) TO {holders}"
            )
        for db in (writer, publisher, reader):
            connections["default"] = db
            with (
                transaction.atomic(),
                db.cursor() as c,
                research_calendar(book.digest, db.settings_dict["USER"]),
            ):
                c.execute(
                    """SELECT count(*)=9 AND bool_and(
                    has_table_privilege(rel,'SELECT')
                    AND NOT has_table_privilege(rel,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
                    AND NOT has_any_column_privilege(rel,'INSERT,UPDATE'))
                    FROM unnest(%s::text[]) AS t(rel)""",
                    [tables.split(",")],
                )
                assert c.fetchone() == (True,)
                for model in _STATUTORY:
                    assert lock_research_source(c, "default", model._meta.db_table, statutory=True)
                if db is not reader:
                    for model in _CURRENT:
                        assert (
                            list(research_source_rows(model._default_manager.using("default")))
                            == []
                        )
                with (
                    pytest.raises(DatabaseError) as busy,
                    transaction.atomic(using=admin.alias),
                    admin.cursor() as other,
                ):
                    other.execute(
                        "LOCK TABLE public.dc_statutory_source_capture IN ROW EXCLUSIVE MODE NOWAIT"
                    )
                assert _state(busy) == "55P03"
            with transaction.atomic(using=admin.alias), admin.cursor() as other:
                other.execute(f"LOCK TABLE {tables} IN ROW EXCLUSIVE MODE NOWAIT")
        for db, table in ((issuer, _STATUTORY[0]), (reader, _CURRENT[0]), (publisher, None)):
            connections["default"] = db
            with pytest.raises(DatabaseError) as denied, transaction.atomic(), db.cursor() as c:
                c.execute(
                    "SELECT research_financial.lock_source(%s)",
                    [table._meta.db_table if table else "auth_user"],
                )
            assert _state(denied) == "42501"
    finally:
        with admin.schema_editor() as editor:
            for model in reversed(models):
                editor.delete_model(model)

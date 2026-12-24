"""The internal display consumer must use the public port, not default stock history."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from unittest.mock import Mock
from uuid import uuid4

from django.db import transaction
from django.test import TestCase

from apps.data_center.application.public import get_valuation_fact_repository_port
from apps.data_center.domain.entities import RawAudit
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.domain.raw_landing import RawPayload, raw_payload_record_digest
from apps.data_center.domain.valuation_history import ValuationCapture, ValuationSelection
from apps.data_center.infrastructure.models import (
    RawAuditModel,
    RawPayloadModel,
    ValuationFactModel,
)
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from apps.data_center.infrastructure.publication_fact_evidence import (
    publication_fact_reference_for_dataset,
)
from apps.data_center.infrastructure.raw_landing_repositories import RawLandingRepository
from apps.equity.application.use_cases_valuation_repair import GetValuationPercentileHistoryUseCase
from apps.equity.application.verified_valuation_display import DisplayBinding, DisplayQuery
from apps.equity.domain.entities_valuation_repair import ValuationRepairConfig
from apps.equity.domain.services_valuation_repair import InsufficientHistoryError
from core.exceptions import InvalidInputError

ASSET = "600001.SH"
VERSION = "v1-00f91206c20f98adb4f393b49d1dee842d10956429dfbd3382768345ba0aa73f"
RECEIVED = datetime(2025, 9, 25, 16, 30, tzinfo=UTC)


def _hash(value):
    return sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _capture(days, received, revision, pb):
    # Reverse chronological order is deliberately not required.
    rows = [
        {
            "TRADE_DATE": f"{t} 00:00:00",
            "SECUCODE": ASSET,
            "SECURITY_CODE": ASSET[:6],
            "PE_TTM": 10.21,
            "PE_LAR": 11.52,
            "PB_MRQ": pb if t == max(days) else 6.45510514,
            "TOTAL_MARKET_CAP": 1000,
            "CLOSE_PRICE": 10,
            "TOTAL_SHARES": 100,
        }
        for t in days
    ]
    body = json.dumps({"success": True, "code": 0, "result": {"data": rows}})
    digest = sha256(body.encode()).hexdigest()
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
    params = {
        "reportName": "RPT_VALUEANALYSIS_DET",
        "filter": '(SECURITY_CODE="600001")',
        "columns": "ALL",
    }
    request = {"endpoint": url, **params}
    receipt = {
        "url": url,
        "params": params,
        "status": 200,
        "sha256": digest,
        "length": len(body.encode()),
        "response_completed_at": received.isoformat(),
    }
    run = str(uuid4())
    ingest = str(uuid4())
    common = {
        "provider_name": "eastmoney",
        "schema_fingerprint": _hash(sorted(rows[0])),
        "request_params": request,
        "parser_version": "eastmoney-history-evid01.v1",
        "payload_size_bytes": len(body.encode()),
        "run_id": run,
        "fetched_at": received,
    }
    raw = RawLandingRepository().save(
        RawPayload(
            payload_id=str(uuid4()),
            dataset_key="valuation",
            payload_hash=digest,
            payload={"body_utf8": body, "receipt": receipt},
            **common,
        )
    )
    audit = RawAuditRepository().log(
        RawAudit(
            capability="valuation",
            status="ok",
            row_count=len(rows),
            request_params_hash=_hash(request),
            response_payload_hash=digest,
            ingested_run_id=ingest,
            extra={"valuation_session_payload_id": raw.payload_id},
            **common,
        )
    )
    refs = []
    for i, t in enumerate(days):
        row = rows[i]
        values = {
            k: str(row[k])
            for k in (
                "PE_TTM",
                "PE_LAR",
                "PB_MRQ",
                "TOTAL_MARKET_CAP",
                "TOTAL_SHARES",
                "CLOSE_PRICE",
            )
        }
        m = ValuationFactModel.objects.create(
            asset_code=ASSET,
            val_date=t,
            source="eastmoney",
            revision_number=revision,
            observed_at=cn_market_session_close_utc(t),
            available_at=received,
            fetched_at=received,
            ingested_run_id=ingest,
            raw_payload_hash=digest,
            source_record_id=f"eastmoney:RPT_VALUEANALYSIS_DET:{ASSET}:{t:%Y%m%d}:{digest[:16]}",
            pe_ttm=Decimal("10.2100"),
            pe_static=Decimal("11.5200"),
            pb=Decimal(str(row["PB_MRQ"])).quantize(Decimal(".0001")),
            market_cap=Decimal("1000.00"),
            extra={
                "source_values": values,
                "source_row_index": i,
                "valuation_session_payload_id": raw.payload_id,
            },
        )
        refs.append(publication_fact_reference_for_dataset(m, dataset_key="equity.valuation.fact"))
    return ValuationCapture(digest, raw_payload_record_digest(raw), audit.exact_reference()), tuple(
        refs
    )


class VerifiedHistoryTest(TestCase):
    def setUp(self):
        days = [date(2025, 2, 3) + timedelta(days=i) for i in range(170)]
        self.days = [t for t in days if t.weekday() < 5][:120]
        self.capture, self.refs = _capture(self.days, RECEIVED, 1, 6.45505539)
        self.selection = ValuationSelection(
            ASSET,
            "eastmoney",
            RECEIVED,
            date(2025, 9, 26) - timedelta(days=504),
            tuple(reversed(self.refs)),
            (self.capture,),
        )
        self.query = DisplayQuery(ASSET, "eastmoney", RECEIVED, VERSION, 7)
        self.binding = DisplayBinding(
            self.query,
            self.selection,
            ValuationRepairConfig(default_lookback_days=252),
            datetime.now(UTC) + timedelta(hours=1),
        )
        self.port = get_valuation_fact_repository_port()

    def test_latest_visible_revision_and_old_query_are_independent(self):
        later = RECEIVED + timedelta(days=2)
        capture, refs = _capture(self.days[-1:], later, 2, 6.45511009)
        old = self.port.read_verified_valuation_history(self.selection)
        self.assertEqual(
            (len(old), old[-1].pb, old[-1].reference.revision_number), (120, 6.45505539, 1)
        )
        new = replace(
            self.selection,
            cutoff=later,
            captures=(capture, self.capture),
            references=refs + self.refs[:-1],
        )
        result = self.port.read_verified_valuation_history(new)
        self.assertEqual((result[-1].pb, result[-1].reference.revision_number), (6.45511009, 2))
        for invalid in [
            replace(self.selection, cutoff=later),
            replace(new, cutoff=RECEIVED),
            replace(new, captures=(self.capture,)),
        ]:
            with self.assertRaises(InvalidInputError):
                self.port.read_verified_valuation_history(invalid)

    def test_no_implicit_permission_or_fallback(self):
        repo = Mock()
        case = GetValuationPercentileHistoryUseCase(repo)
        with self.assertRaises(InvalidInputError):
            case.execute_display(self.query)
        reordered = replace(self.binding, selection=replace(self.selection, references=self.refs))
        case = GetValuationPercentileHistoryUseCase(
            repo, display_resolver=Mock(side_effect=[self.binding, reordered])
        )
        result = case.execute_display(self.query)
        self.assertEqual(len(result.data), 120)
        self.assertAlmostEqual(result.data[-1]["pb_percentile"], 0.5 / 120)
        self.assertTrue(result.data[-1]["must_not_use_for_decision"])
        case = GetValuationPercentileHistoryUseCase(repo, display_resolver=lambda: self.binding)
        for invalid in [
            replace(self.query, source="other"),
            replace(self.query, contract_version="v2"),
            replace(self.query, config_version=8),
            replace(self.query, cutoff=RECEIVED - timedelta(seconds=1)),
        ]:
            with self.assertRaises(InvalidInputError):
                case.execute_display(invalid)
        repo.get_valuation_history.assert_not_called()

    def test_withdrawal_wrong_version_config_and_expiry(self):
        for invalid in [
            None,
            replace(self.binding, config=replace(self.binding.config, pe_weight=0.9)),
            replace(self.binding, query=replace(self.query, contract_version="v2")),
            replace(self.binding, expires_at=datetime.now(UTC) - timedelta(hours=1)),
        ]:
            case = GetValuationPercentileHistoryUseCase(
                Mock(), display_resolver=Mock(return_value=invalid)
            )
            with self.assertRaises(InvalidInputError):
                case.execute_display(invalid.query if invalid else self.query)
        case = GetValuationPercentileHistoryUseCase(
            Mock(), display_resolver=Mock(side_effect=[self.binding, None])
        )
        with self.assertRaises(InvalidInputError):
            case.execute_display(self.query)

    def test_incomplete_window_and_cutoff_before_actual_receipt(self):
        for selection in [
            replace(self.selection, cutoff=RECEIVED - timedelta(microseconds=1)),
            replace(self.selection, cutoff=RECEIVED.replace(tzinfo=None)),
            replace(self.selection, source="other"),
            replace(self.selection, references=self.refs[:-1]),
            replace(self.selection, references=self.refs + (self.refs[0],)),
            replace(self.selection, captures=()),
        ]:
            with self.assertRaises(InvalidInputError):
                self.port.read_verified_valuation_history(selection)
        # A coherent selection of 119 valid days is insufficient for the chart.
        ValuationFactModel.objects.filter(asset_code=ASSET, val_date=self.days[0]).delete()
        binding = replace(self.binding, selection=replace(self.selection, references=self.refs[1:]))
        with self.assertRaises(InsufficientHistoryError):
            GetValuationPercentileHistoryUseCase(
                Mock(), display_resolver=lambda: binding
            ).execute_display(self.query)

    def test_rebinding_a_tampered_fact_cannot_replace_the_body_or_receipt(self):
        q = ValuationFactModel.objects.filter(asset_code=ASSET, val_date=self.days[-1])
        extra = q.get().extra
        for changed in [
            {
                "extra": {
                    **extra,
                    "source_values": {**extra["source_values"], "PB_MRQ": "6.45510514"},
                }
            },
            {"available_at": cn_market_session_close_utc(self.days[-1])},
            {"pb": 1},
            {"quality_status": "rejected"},
        ]:
            with self.subTest(changed=changed), transaction.atomic():
                q.update(**changed)
                new = publication_fact_reference_for_dataset(
                    q.get(), dataset_key="equity.valuation.fact"
                )
                with self.assertRaises(InvalidInputError):
                    self.port.read_verified_valuation_history(
                        replace(self.selection, references=self.refs[:-1] + (new,))
                    )
                transaction.set_rollback(True)

    def test_missing_clocks_or_forged_evidence(self):

        q = ValuationFactModel.objects.filter(asset_code=ASSET, val_date=self.days[-1])
        for rows, change in [
            (q, {"available_at": None}),
            (q, {"quality_status": "invalid"}),
            (q, {"extra": {}}),
            (q, {"source": "other"}),
            (q, {"pb": 1}),
            (q, {"available_at": cn_market_session_close_utc(self.days[-1])}),
            (
                RawAuditModel.objects.filter(pk=self.capture.audit.raw_audit_id),
                {"status": "failed"},
            ),
            (RawPayloadModel.objects.filter(payload_hash=self.capture.body_hash), {"payload": {}}),
        ]:
            with self.subTest(change=change), transaction.atomic():
                self.assertEqual(rows.update(**change), 1)
                with self.assertRaises(InvalidInputError):
                    self.port.read_verified_valuation_history(self.selection)
                transaction.set_rollback(True)

    def test_substituted_body_rejected_even_with_new_landing_digest(self):
        q = RawPayloadModel.objects.filter(payload_hash=self.capture.body_hash)
        payload = q.get().payload
        payload["body_utf8"] = payload["body_utf8"].replace("6.45505539", "6.45510514")
        q.update(payload=payload)
        changed = replace(
            self.capture, landing_digest=raw_payload_record_digest(q.get().to_domain())
        )
        with self.assertRaisesRegex(InvalidInputError, "valuation_history_body"):
            self.port.read_verified_valuation_history(replace(self.selection, captures=(changed,)))

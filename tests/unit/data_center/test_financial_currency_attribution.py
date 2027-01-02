# ruff: noqa: C408
"""Positive and counterexample tests for the L1 Balance CNY attribution rule."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from apps.data_center.application.financial_numeric_qualification import (
    FinancialNumericVerificationContext,
    FinancialNumericVerificationPurpose,
)
from apps.data_center.domain.financial_currency_attribution import (
    BalanceCurrencyAttributionEvidence,
    BalanceCurrencyAttributionPolicy,
    BalanceCurrencyAttributionRule,
    BalanceCurrencyHeaderScale,
    BalanceInterimPolicyEvidence,
)
from apps.data_center.infrastructure.financial_numeric_qualification.balance_raw_boundary import (
    BalanceCandidateRequest,
    parse_balance_candidate_body,
)
from apps.data_center.infrastructure.financial_numeric_qualification.balance_verifier import (
    AKSHARE_BALANCE_FINANCIAL_DATA_ENDPOINT,
    BalanceNumericOriginalBodyReader,
    FinancialNumericQualificationAwareBalanceVerifier,
)
from tests.unit.data_center.test_financial_numeric_balance_qualified_verifier import (
    _ASSET,
    _PERIOD,
    _RESPONSE_AT,
    _audit,
    _AuditRepository,
    _body,
    _BodyRepository,
    _Catalog,
    _contract,
    _entry,
    _fact,
    _parser_contract,
    _ProviderResolver,
    _qualification,
    _reference,
)

_STATUTORY_SHA = "a" * 64
_INTERIM_SHA = "b" * 64
_OTHER_BODY_SHA = "c" * 64
_EFFECTIVE_FROM = datetime(2026, 10, 1, tzinfo=UTC)
_EFFECTIVE_UNTIL = datetime(2027, 2, 1, tzinfo=UTC)
_RAW_ASSETS = Decimal("123456789012345.1234567")


def _rule(**changes: Any) -> BalanceCurrencyAttributionRule:
    base: dict[str, Any] = dict(
        rule_id="l1-balance-cny-test",
        rule_version="1",
        provider="akshare",
        balance_contract_id="akshare.stock_zcfz_em.raw.v1",
        endpoint=AKSHARE_BALANCE_FINANCIAL_DATA_ENDPOINT,
        source_fields=("TOTAL_ASSETS", "TOTAL_LIABILITIES", "TOTAL_EQUITY"),
        report_period=_PERIOD,
        consolidation_scope="consolidated",
        pool_member_codes=(_ASSET, "000001.SZ"),
        attributed_currency="CNY",
        rmb_header_scales=(
            BalanceCurrencyHeaderScale("人民币元", 1),
            BalanceCurrencyHeaderScale("人民币千元", 1000),
        ),
        scale_only_header_scales=(BalanceCurrencyHeaderScale("元", 1),),
        policy_required_markers=("本位币", "人民币"),
        allowed_policy_period_ends=(date(2026, 6, 30),),
        effective_from=_EFFECTIVE_FROM,
        effective_until=_EFFECTIVE_UNTIL,
    )
    base.update(changes)
    return BalanceCurrencyAttributionRule(**base)


def _policy_for(
    rule: BalanceCurrencyAttributionRule | None = None,
    evidence: tuple[BalanceCurrencyAttributionEvidence, ...] | None = None,
    *,
    approved: frozenset[str] | None = None,
) -> BalanceCurrencyAttributionPolicy:
    r = rule or _rule()
    return BalanceCurrencyAttributionPolicy(
        rule=r,
        evidence=evidence or (_evidence(rule=r),),
        approved_rule_identities=approved if approved is not None else frozenset({r.content_hash}),
    )


def _qualification_with_sha(field: str = "TOTAL_ASSETS") -> Any:
    return replace(
        _qualification(_contract(field)),
        source_applicability=_STATUTORY_SHA,
    )


def _evidence(
    *,
    rule: BalanceCurrencyAttributionRule | None = None,
    qualification: Any | None = None,
    **changes: Any,
) -> BalanceCurrencyAttributionEvidence:
    r = rule or _rule()
    q = qualification or _qualification_with_sha()
    body = _body()
    parser = parse_balance_candidate_body(
        body,
        request=BalanceCandidateRequest(_ASSET, _ASSET[:6], _PERIOD),
        contract=_parser_contract(),
    )
    native_row_id = f"balance-row-projection.v1:{parser.row_projection_sha256}"
    policy = changes.pop("interim_policy", None)
    if "basis_kind" not in changes and policy is None:
        base_kind = "statutory_q3_rmb_header"
    else:
        base_kind = "interim_rmb_policy_scale_header"
    base: dict[str, Any] = dict(
        rule_identity=r.identity,
        qualification_identity=q.identity,
        qualification_sha256=q.content_hash,
        asset_code=_ASSET,
        source_field="TOTAL_ASSETS",
        report_period=_PERIOD,
        consolidation_scope="consolidated",
        basis_kind=base_kind,
        balance_body_sha256=parser.body_sha256,
        native_row_id=native_row_id,
        source_currency=None,
        balance_value=_RAW_ASSETS,
        statutory_document_id="1225642194",
        statutory_document_sha256=_STATUTORY_SHA,
        statutory_source_url="https://disc.static.szse.cn/disc/test/q3.pdf",
        report_header_unit="人民币元",
        report_scale_to_yuan=1,
        report_page=6,
        report_printed="123456789012345.1234567",
        report_decimal=_RAW_ASSETS,
        yuan_amount=_RAW_ASSETS,
        interim_policy=policy,
        crosscheck_evidence_sha256=None,
    )
    if base_kind == "interim_rmb_policy_scale_header":
        base["report_header_unit"] = "元"
        if policy is None and "interim_policy" not in changes:
            base["interim_policy"] = BalanceInterimPolicyEvidence(
                document_id="interim-2026",
                body_sha256=_INTERIM_SHA,
                report_period_end=date(2026, 6, 30),
                functional_currency="CNY",
                policy_page=88,
                policy_excerpt="记账本位币本公司以人民币为记账本位币",
            )
    base.update(changes)
    return BalanceCurrencyAttributionEvidence(**base)


def _query(**changes: Any) -> Any:
    from apps.data_center.domain.financial_currency_attribution import (
        BalanceCurrencyAttributionQuery,
    )

    rule = _rule()
    q = _qualification_with_sha()
    e = _evidence(rule=rule, qualification=q)
    base: dict[str, Any] = dict(
        provider="akshare",
        contract_id="akshare.stock_zcfz_em.raw.v1",
        endpoint=AKSHARE_BALANCE_FINANCIAL_DATA_ENDPOINT,
        asset_code=_ASSET,
        report_period=_PERIOD,
        metric_code="synthetic.asset.metric",
        source_field="TOTAL_ASSETS",
        body_sha256=e.balance_body_sha256,
        native_row_id=e.native_row_id,
        source_currency=None,
        raw_value=_RAW_ASSETS,
        source_response_completed_at=_RESPONSE_AT,
        known_at=_RESPONSE_AT + timedelta(days=10),
        qualification=q,
        catalog_entry_id=UUID("10000000-0000-4000-8000-000000000017"),
        owner_apply_event_id=UUID("30000000-0000-4000-8000-000000000017"),
        owner_actor_id=701,
        recorded_at=_RESPONSE_AT - timedelta(hours=1),
        approved_at=_RESPONSE_AT - timedelta(minutes=30),
        revoked_at=None,
    )
    base.update(changes)
    return BalanceCurrencyAttributionQuery(**base)


def test_explicit_rmb_header_attribution_receipt_preserves_source_currency_none() -> None:
    policy = _policy_for()
    query = _query()
    receipt = policy.evaluate(query)
    assert receipt is not None
    assert receipt.attributed_currency == "CNY"
    assert receipt.source_currency is None
    assert receipt.matches_query(query) is True
    assert receipt.rule_id == "l1-balance-cny-test"
    assert receipt.rule_version == "1"
    assert receipt.content_hash
    assert policy.to_dict()["schema"] == "financial-balance-currency-policy-bundle.v1"
    restored = BalanceCurrencyAttributionPolicy.from_payload(
        policy.to_dict(), approved_rule_identities=policy.approved_rule_identities
    )
    assert restored == policy
    assert (
        BalanceCurrencyAttributionEvidence.from_payload(policy.evidence[0].to_dict())
        == policy.evidence[0]
    )
    assert (
        BalanceCurrencyAttributionRule.from_payload(rule_dict := policy.rule.to_dict())
        == policy.rule
    )
    assert rule_dict["schema"] in policy.rule.identity


def test_thousands_rmb_header_scales_to_exact_yuan() -> None:
    printed = _RAW_ASSETS / Decimal(1000)
    e = _evidence(
        report_header_unit="人民币千元",
        report_scale_to_yuan=1000,
        report_decimal=printed,
        yuan_amount=_RAW_ASSETS,
        report_printed=format(printed, "f"),
    )
    policy = _policy_for(evidence=(e,))
    assert policy.evaluate(_query()) is not None


def test_scale_only_header_uses_interim_policy_and_ignores_main_crosscheck_label() -> None:
    policy = _policy_for(evidence=(_evidence(basis_kind="interim_rmb_policy_scale_header"),))
    receipt = policy.evaluate(_query())
    assert receipt is not None
    assert receipt.attribution_basis == "interim_rmb_policy_scale_header"
    assert receipt.crosscheck_evidence_sha256 is None

    e2 = replace(policy.evidence[0], crosscheck_evidence_sha256="d" * 64)
    receipt2 = _policy_for(evidence=(e2,)).evaluate(_query())
    assert receipt2 is not None and receipt2.attributed_currency == "CNY"
    assert receipt2.content_hash != receipt.content_hash


@pytest.mark.parametrize(
    "override",
    [
        {"source_currency": "CNY"},
        {"source_currency": "USD"},
        {"asset_code": "600000.SH"},
        {"report_period": date(2026, 6, 30)},
        {"contract_id": "akshare.other_contract.v1"},
        {"endpoint": "https://datacenter-web.eastmoney.com/other"},
        {"source_field": "OPERATING_REVENUE"},
        {"raw_value": _RAW_ASSETS + Decimal("0.01")},
        {"revoked_at": _RESPONSE_AT + timedelta(days=2)},
        {"approved_at": _RESPONSE_AT + timedelta(days=20)},
        {"recorded_at": _RESPONSE_AT + timedelta(days=20)},
        {"body_sha256": _OTHER_BODY_SHA},
    ],
)
def test_query_mismatches_block(override: dict[str, Any]) -> None:
    assert _policy_for().evaluate(_query(**override)) is None


def test_unapproved_rule_cannot_self_approve_or_forge_payload() -> None:
    policy = _policy_for(approved=frozenset({"0" * 64}))
    assert policy.evaluate(_query()) is None
    payload = policy.to_dict()
    payload["approved_rule_identities"] = [policy.rule.content_hash]
    with pytest.raises(ValueError):
        BalanceCurrencyAttributionPolicy.from_payload(
            payload, approved_rule_identities=frozenset({"0" * 64})
        )


@pytest.mark.parametrize(
    "evidence_changes",
    [
        {"statutory_document_sha256": "e" * 64},
        {"report_header_unit": "千元", "report_scale_to_yuan": 1},
        {"basis_kind": "interim_rmb_policy_scale_header", "report_header_unit": "人民币元"},
        {
            "basis_kind": "interim_rmb_policy_scale_header",
            "interim_policy": BalanceInterimPolicyEvidence(
                document_id="interim-usd",
                body_sha256=_INTERIM_SHA,
                report_period_end=date(2026, 6, 30),
                functional_currency="USD",
                policy_page=10,
                policy_excerpt="本位币为人民币以外币种说明",
            ),
        },
        {
            "basis_kind": "interim_rmb_policy_scale_header",
            "interim_policy": BalanceInterimPolicyEvidence(
                document_id="interim-other",
                body_sha256=_INTERIM_SHA,
                report_period_end=date(2026, 6, 30),
                functional_currency="CNY",
                policy_page=10,
                policy_excerpt="记账本位币以港币计量",
            ),
        },
        {
            "basis_kind": "interim_rmb_policy_scale_header",
            "interim_policy": BalanceInterimPolicyEvidence(
                document_id="interim-old",
                body_sha256=_INTERIM_SHA,
                report_period_end=date(2025, 6, 30),
                functional_currency="CNY",
                policy_page=10,
                policy_excerpt="记账本位币以人民币计量",
            ),
        },
        {"consolidation_scope": "parent_only"},
        {"balance_value": Decimal("100")},
    ],
)
def test_evidence_mismatches_block(evidence_changes: dict[str, Any]) -> None:
    e = _evidence(**evidence_changes)
    assert _policy_for(evidence=(e,)).evaluate(_query()) is None


def test_evidence_constructor_rejects_inconsistent_math_and_source_currency() -> None:
    with pytest.raises(ValueError):
        _evidence(yuan_amount=_RAW_ASSETS + Decimal("1"))
    with pytest.raises(ValueError):
        _evidence(source_currency="CNY")
    with pytest.raises(ValueError):
        _evidence(report_printed="1,23,456")


def test_evidence_rule_outside_window_or_clock_or_pool_blocks() -> None:
    rule = _rule()
    assert (
        _policy_for().evaluate(_query(known_at=rule.effective_until + timedelta(seconds=1))) is None
    )
    assert (
        _policy_for().evaluate(
            _query(source_response_completed_at=rule.effective_from - timedelta(days=2))
        )
        is None
    )
    other_q = _qualification_with_sha("TOTAL_LIABILITIES")
    e = _evidence(qualification=other_q)
    assert _policy_for(evidence=(e,)).evaluate(_query()) is None


def test_bundle_rejects_duplicate_or_mismatched_rule_evidence() -> None:
    policy = _policy_for()
    with pytest.raises(ValueError):
        replace(policy, evidence=(policy.evidence[0], policy.evidence[0]))
    with pytest.raises(ValueError):
        replace(policy, approved_rule_identities=frozenset())


def test_balance_verifier_integrates_governed_currency_policy_and_receipt() -> None:
    fact, _ = _fact()
    qualification = _qualification_with_sha()
    entry = _entry(qualification)
    e = _evidence(qualification=qualification, native_row_id=_row_native(fact))
    policy = _policy_for(evidence=(e,))
    verifier = FinancialNumericQualificationAwareBalanceVerifier(
        _Catalog(entry),
        _balance_reader(_body()),
        _parser_contract(),
        currency_policy=policy,
    )
    context = FinancialNumericVerificationContext(
        known_at=_KNOWN_AT_FOR_TEST, purpose=FinancialNumericVerificationPurpose.CURRENT_READ
    )
    assert verifier.verify(fact, context) is True
    receipt = verifier.verify_currency_attribution(fact, context)
    assert receipt is not None
    assert receipt.attributed_currency == "CNY" and receipt.source_currency is None
    assert receipt.catalog_entry_id == entry.entry_id
    assert receipt.owner_actor_id == 701
    assert fact.unit == fact.numeric_evidence.contract.canonical_unit

    # Policy present but evidence body/qualification mismatched blocks both paths.
    bad_policy = _policy_for(evidence=(replace(e, qualification_sha256="f" * 64),))
    bad_verifier = FinancialNumericQualificationAwareBalanceVerifier(
        _Catalog(entry),
        _balance_reader(_body()),
        _parser_contract(),
        currency_policy=bad_policy,
    )
    assert bad_verifier.verify(fact, context) is False
    assert bad_verifier.verify_currency_attribution(fact, context) is None

    # Raw response carrying an explicit currency label is a different shape: blocked.
    labelled_body = (
        b'{"success":true,"code":0,"result":{"count":1,"pages":1,"data":['
        b'{"SECURITY_CODE":"000858","REPORT_DATE":"2026-09-30 00:00:00",'
        b'"NOTICE_DATE":"2026-10-25 00:00:00","CURRENCY":"CNY",'
        b'"TOTAL_ASSETS":123456789012345.1234567,'
        b'"TOTAL_LIABILITIES":234567890123.45009,"TOTAL_EQUITY":987654321.875}]}}'
    )
    labelled_fact, _ = _fact(body=labelled_body)
    labelled_verifier = FinancialNumericQualificationAwareBalanceVerifier(
        _Catalog(_entry(qualification)),
        _balance_reader(labelled_body),
        _parser_contract(),
        currency_policy=policy,
    )
    assert labelled_verifier.verify(labelled_fact, context) is False


def _row_native(fact: Any) -> str:
    assert fact.decision_evidence is not None
    return fact.decision_evidence.native_row_id


_KNOWN_AT_FOR_TEST = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


def _balance_reader(body: bytes) -> BalanceNumericOriginalBodyReader:
    body_for_ref = _body()
    ref = _reference(body_for_ref)
    return BalanceNumericOriginalBodyReader(
        artifact_repository=_BodyRepository(body),
        audit_repository=_AuditRepository([_audit(ref)]),
        provider_identity_resolver=_ProviderResolver(),
    )


def test_no_policy_keeps_legacy_verify_and_never_fabricates_receipt() -> None:
    fact, ref = _fact()
    entry = _entry(_qualification_with_sha())
    verifier = FinancialNumericQualificationAwareBalanceVerifier(
        _Catalog(entry),
        _balance_reader(_body()),
        _parser_contract(),
    )
    context = FinancialNumericVerificationContext(
        known_at=_KNOWN_AT_FOR_TEST, purpose=FinancialNumericVerificationPurpose.POINT_IN_TIME_READ
    )
    assert verifier.verify(fact, context) is True
    assert verifier.verify_currency_attribution(fact, context) is None


def test_evidence_ids_are_deterministic_across_serialization() -> None:
    e = _evidence()
    assert e.content_hash == e.from_payload(e.to_dict()).content_hash

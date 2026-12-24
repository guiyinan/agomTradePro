"""Internal, request-local V3 composition for the reviewed valuation display only."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256

from django.utils import timezone

from apps.account.application.owner_tenant_authority_v3_contracts import (
    CurrentOwnerTenantAuthorityV3,
)
from apps.data_center.application.public import get_valuation_fact_repository_port
from apps.data_center.domain.entities import RawAuditReference
from apps.data_center.domain.market_time import CN_MARKET_TIMEZONE
from apps.data_center.domain.valuation_history import ValuationCapture, ValuationSelection
from apps.equity.application.repository_provider import (
    get_equity_valuation_repair_config_repository,
)
from apps.equity.application.use_cases_valuation_repair import (
    GetValuationPercentileHistoryResponse,
    build_valuation_display_response,
)
from apps.equity.application.verified_valuation_display import (
    _VERSION,
    DisplayBinding,
    DisplayQuery,
)
from apps.research.application.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecUnavailable,
)
from apps.research.domain.evidence_operator_spec_lifecycle import ActivatedEvidenceOperatorSpec
from apps.research.evidence_composition import read_evidence_scope_source_head
from apps.research.evidence_operator_spec_lifecycle_composition import active_definition
from apps.risk_center.evidence_operator_spec_approval_composition import (
    build_evidence_operator_spec_approval_repository,
)
from core.exceptions import InvalidInputError
from core.integration import evidence_definition_workflow as workflow
from core.integration import evidence_read_runtime as reads

_KEY = "research.evidence.valuation_display"
_KEYS = (workflow._CONTRACTS, _KEY)


def _require(condition: bool) -> None:
    if not condition:
        raise InvalidInputError("valuation_display_unbound")


def _capture(value: object) -> ValuationCapture:
    if not isinstance(value, dict) or set(value) != {"body_hash", "landing_digest", "audit"}:
        raise InvalidInputError("valuation_display_unbound")
    audit = value["audit"]
    if not isinstance(audit, dict) or not all(
        isinstance(value[k], str) for k in ("body_hash", "landing_digest")
    ):
        raise InvalidInputError("valuation_display_unbound")
    return ValuationCapture(value["body_hash"], value["landing_digest"], RawAuditReference(**audit))


@dataclass(frozen=True)
class _Pins:
    operator_id: str
    activation_hash: str
    grant_hash: str
    query: DisplayQuery
    config_hash: str
    reference_digest: str
    captures: tuple[ValuationCapture, ...]
    expires_at: datetime


def _pins(raw: object) -> _Pins:
    """Only Config Center may supply these selectors, never the request or target rows."""
    names = {
        "operator_id",
        "activation_hash",
        "grant_hash",
        "asset_code",
        "source",
        "cutoff",
        "contract_version",
        "config_hash",
        "reference_digest",
        "expires_at",
    }
    if not isinstance(raw, dict) or set(raw) != names | {"config_version", "captures"}:
        raise InvalidInputError("valuation_display_unbound")
    _require(all(type(raw[k]) is str and bool(raw[k]) for k in names))
    _require(
        raw["contract_version"] == _VERSION
        and type(raw["config_version"]) is int
        and raw["config_version"] > 0
        and isinstance(raw["captures"], list)
        and bool(raw["captures"])
    )
    try:
        cutoff = datetime.fromisoformat(raw["cutoff"])
        expires = datetime.fromisoformat(raw["expires_at"])
        captures = tuple(_capture(item) for item in raw["captures"])
        _require(
            cutoff.utcoffset() is not None
            and expires.utcoffset() is not None
            and cutoff <= timezone.now() < expires
        )
    except (TypeError, ValueError, OverflowError) as error:
        raise InvalidInputError("valuation_display_unbound") from error
    return _Pins(
        raw["operator_id"],
        raw["activation_hash"],
        raw["grant_hash"],
        DisplayQuery(
            raw["asset_code"], raw["source"], cutoff, raw["contract_version"], raw["config_version"]
        ),
        raw["config_hash"],
        raw["reference_digest"],
        captures,
        expires,
    )


def _check_grant(
    current: CurrentOwnerTenantAuthorityV3, active: ActivatedEvidenceOperatorSpec, pins: _Pins
) -> datetime:
    receipt = active.approval
    record = build_evidence_operator_spec_approval_repository(using="default").get_exact_by_hash(
        approval_id=receipt.approval_id,
        approval_version=receipt.approval_version,
        expected_content_hash=receipt.owner_record_hash,
        as_of=timezone.now(),
    )
    if record is None or not record.is_valid_at(timezone.now()):
        raise InvalidInputError("valuation_display_unbound")
    submission = workflow._checked(
        current, record.subject.subject_id, record.subject.subject_version, "default"
    )
    _require(
        record.subject == submission.subject
        and submission.spec == active.operator_spec
        and record.approved_by.user_id == current.authentication.user_id
        and record.approved_by.actor_id == receipt.approved_by
        and record.valid_until == receipt.valid_until
        and record.issued_at == receipt.issued_at
    )
    scope = reads.operator_read_binding(current, active)
    head = read_evidence_scope_source_head(
        source_id=scope.source_id, as_of=timezone.now(), using="default"
    )
    if (
        head is None
        or head.content_hash != pins.grant_hash
        or not scope.matches(head, timezone.now())
    ):
        raise InvalidInputError("valuation_display_unbound")
    return min(current.valid_until, scope.valid_until, head.valid_until, pins.expires_at)


def _resolve(user: object, query: DisplayQuery) -> tuple[DisplayBinding, str, str]:
    evidence = workflow._catalog_snapshot(_KEYS)
    if evidence is None:
        raise InvalidInputError("valuation_display_unbound")
    snapshot = evidence.snapshot
    pins = _pins(snapshot.resolved_values.get(_KEY))
    _require(pins.query == query and type(query.config_version) is int)
    active = active_definition(operator_id=pins.operator_id, as_of=timezone.now(), using="default")
    spec = active.operator_spec
    _require(active.content_hash == pins.activation_hash and spec.operator_version == _VERSION)
    workflow._display_lifetime(spec, snapshot.resolved_values.get(workflow._CONTRACTS))
    _require(
        reads.read_owner_scoped_operator_spec(
            authenticated_user=user,
            operator_id=spec.operator_id,
            operator_version=spec.operator_version,
            expected_content_hash=spec.content_hash,
            as_of=timezone.now(),
        )
        == spec
    )

    def locked(current: CurrentOwnerTenantAuthorityV3) -> DisplayBinding:
        deadline = _check_grant(current, active, pins)
        model = get_equity_valuation_repair_config_repository().get_active_model()
        if model is None or model.effective_from is None or model.effective_from > timezone.now():
            raise InvalidInputError("valuation_display_unbound")
        config = model.to_domain_config()
        _require(
            model.version == pins.query.config_version
            and sha256(workflow._canonical(asdict(config))).hexdigest() == pins.config_hash
        )
        cutoff = pins.query.cutoff
        scope = ValuationSelection(
            pins.query.asset_code,
            pins.query.source,
            cutoff,
            cutoff.astimezone(CN_MARKET_TIMEZONE).date() - timedelta(days=504),
            (),
            pins.captures,
        )
        selection = get_valuation_fact_repository_port().resolve_valuation_selection(
            scope, pins.reference_digest
        )
        _require(
            active_definition(operator_id=pins.operator_id, as_of=timezone.now(), using="default")
            == active
        )
        _require(_check_grant(current, active, pins) == deadline)
        return DisplayBinding(pins.query, selection, config, deadline)

    binding = workflow._owner(user, "default", locked)
    final = workflow._catalog_snapshot(_KEYS)
    _require(final is not None and final.snapshot == snapshot and final.profile == evidence.profile)
    return binding, snapshot.snapshot_id, snapshot.snapshot_hash


def read_valuation_display(
    *, authenticated_user: object, query: DisplayQuery
) -> GetValuationPercentileHistoryResponse:
    """Recheck the current independent grant and snapshot on both sides of computation."""
    first: tuple[DisplayBinding, str, str] | None = None

    def resolve() -> DisplayBinding | None:
        nonlocal first
        try:
            observed = _resolve(authenticated_user, query)
        except EvidenceOperatorSpecUnavailable:
            return None
        if first is None:
            first = observed
        elif observed[1:] != first[1:]:
            return None
        # A renewed short-lived account observation may never extend the initial lease.
        return replace(observed[0], expires_at=min(first[0].expires_at, observed[0].expires_at))

    return build_valuation_display_response(query, resolve)

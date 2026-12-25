"""Internal, request-local V3 composition for the reviewed valuation display only."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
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
from apps.equity.domain.services_valuation_repair import (
    InsufficientHistoryError,
    InvalidValuationDataError,
)
from apps.research.application.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecUnavailable,
)
from apps.research.domain.evidence_contracts import DecisionPermission, EvidenceOperatorSpec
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


@dataclass(frozen=True)
class OperatorDisplay:
    """Reviewed result with an absolute deadline for the last response check."""

    expires_at: datetime
    payload: dict[str, object]


def _instant(value: object) -> datetime:
    if not isinstance(value, str):
        raise InvalidInputError("valuation_display_unbound")
    instant = datetime.fromisoformat(value)
    _require(timezone.is_aware(instant))
    return instant


def _percent(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not 0 <= value <= 1:
        raise InvalidInputError("valuation_display_unbound")
    return float(value) * 100


def _point(row: dict[str, object], query: DisplayQuery, deadline: datetime) -> dict[str, object]:
    _require(
        row["display_only"] is True
        and row["must_not_execute"] is True
        and row["must_not_use_for_decision"] is True
        and row["source"] == query.source
        and row["contract_version"] == query.contract_version
        and type(row["config_version"]) is int
        and row["config_version"] == query.config_version
        and _instant(row["as_of"]) == query.cutoff
        and _instant(row["expires_at"]) == deadline
        and _instant(row["observed_at"]) <= query.cutoff
        and _instant(row["available_at"]) <= query.cutoff
    )
    pe = row["pe_percentile"]
    return {
        "trade_date": row["trade_date"],
        "pe_percentile": None if pe is None else _percent(pe),
        "pb_percentile": _percent(row["pb_percentile"]),
        "composite_percentile": _percent(row["composite_percentile"]),
        "composite_method": row["composite_method"],
        "pe_basis": row["pe_basis"],
        "observed_at": row["observed_at"],
        "available_at": row["available_at"],
        "revision_number": row["revision_number"],
        "raw_payload_hash": row["raw_payload_hash"],
    }


def read_operator_valuation_display(
    *, authenticated_user: object, spec: EvidenceOperatorSpec
) -> OperatorDisplay | None:
    """Bind the exact authorized definition to the server's sole configured historical selection."""
    try:
        catalog = workflow._catalog_snapshot(_KEYS)
        if catalog is None:
            return None
        pins = _pins(catalog.snapshot.resolved_values.get(_KEY))
        query = pins.query
        _require(
            pins.operator_id == spec.operator_id
            and spec.operator_version == query.contract_version == _VERSION
            and spec.output_artifact_type == "valuation_percentile_history"
            and spec.maximum_permission is DecisionPermission.DISPLAY_ONLY
            and spec.activated_at <= timezone.now() < spec.valid_until
        )
        result = read_valuation_display(authenticated_user=authenticated_user, query=query)
        _require(
            result.success is True
            and result.stock_code == query.asset_code
            and 120 <= len(result.data) <= 252
        )
        deadline = _instant(result.data[0]["expires_at"])
        _require(deadline <= min(pins.expires_at, spec.valid_until))
        previous = date.min
        points = []
        for row in result.data:
            day = date.fromisoformat(str(row["trade_date"]))
            _require(previous < day <= query.cutoff.astimezone(CN_MARKET_TIMEZONE).date())
            points.append(_point(row, query, deadline))
            previous = day
        current = workflow._catalog_snapshot(_KEYS)
        _require(
            current is not None
            and current.snapshot == catalog.snapshot
            and timezone.now() < deadline
        )
        return OperatorDisplay(
            deadline,
            {
                "asset_code": query.asset_code,
                "source": query.source,
                "as_of": query.cutoff.isoformat(),
                "data_through": previous.isoformat(),
                "expires_at": deadline.isoformat(),
                "contract_version": query.contract_version,
                "config_version": query.config_version,
                "unit": "percent",
                "display_only": True,
                "must_not_execute": True,
                "must_not_use_for_decision": True,
                "points": points,
            },
        )
    except (
        InvalidInputError,
        InsufficientHistoryError,
        InvalidValuationDataError,
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
    ):
        return None

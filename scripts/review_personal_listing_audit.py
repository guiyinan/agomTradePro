"""Reconcile issuer audits and bind one controller-only dispatch. No CLI or grant."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import MappingProxyType
from typing import Literal, Protocol
from urllib.parse import urlsplit
from uuid import UUID

from apps.data_center.application.egress_service import (
    BoundProviderDispatch,
    DispatchAuthority,
    DispatchGrant,
    execute_provider_response_request,
)
from apps.data_center.application.personal_research_nav_group import parse_nav_evidence_timestamp
from apps.data_center.domain.egress_routing import EgressRequestContext
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
)
from apps.data_center.listing_egress_readback_composition import (
    ListingAuditReader,
    ListingAuditTarget,
)
from scripts.review_personal_listing_transport import (
    Capture,
    Record,
    _canonical,
    _need,
    _request,
    _text,
    check_listing_page,
    verify_transport,
)


@dataclass(frozen=True, slots=True, repr=False)
class ListingScope:
    """Independently verified single-round restrictions, never an approval."""

    round_id: str
    session: date
    cutoff: datetime
    approval_sha256: str
    binding_sha256: str
    sources: Mapping[str, tuple[int, str]]
    region: str
    target: ListingAuditTarget
    request_order: tuple[str, ...]
    prior_rounds: int
    ordinal: int

    def __post_init__(self) -> None:
        """Detach all sources and the full ordered request plan from mutable inputs."""
        frozen = dict(self.sources)
        for code, pair in frozen.items():
            _need(
                type(code) is str
                and type(pair) is tuple
                and len(pair) == 2
                and type(pair[0]) is int
                and type(pair[1]) is str,
                "mutable listing source",
            )
        _need(
            type(self.request_order) is tuple
            and len(self.request_order) == 28
            and all(type(key) is str for key in self.request_order),
            "listing order",
        )
        object.__setattr__(self, "sources", MappingProxyType(frozen))


@dataclass(frozen=True, slots=True, repr=False)
class ListingDebit:
    """Projection of an existing charged intent. Unresolved and failed rows stay in scope."""

    round_id: str
    request_sha256: str
    physical_id: UUID
    audit_ref: str | None
    state: Literal["pending", "failed", "verified"]


def _digest(value: object) -> str:
    result = _text(value)
    _need(re.fullmatch("[a-f0-9]{64}", result) is not None, "listing digest")
    return result


def _row_ref(value: object) -> str:
    result = _text(value)
    _need(re.fullmatch("[1-9][0-9]{0,18}", result) is not None, "audit row")
    return result


def _prefix(scope: ListingScope, rows: tuple[ListingDebit, ...], ref: str) -> ListingDebit:
    """Check every charged identity, including the already persisted current intent."""
    _need(
        type(scope.prior_rounds) is int
        and 0 <= scope.prior_rounds <= 5
        and type(scope.ordinal) is int
        and 1 <= scope.ordinal <= 28
        and type(rows) is tuple
        and len(rows) == scope.prior_rounds * 28 + scope.ordinal <= 168,
        "listing budget or missing intent",
    )
    for i, item in enumerate(rows):
        _need(
            type(item) is ListingDebit
            and type(item.physical_id) is UUID
            and item.physical_id.int > 0
            and bool(_text(item.round_id))
            and bool(_digest(item.request_sha256)),
            "listing debit identity",
        )
        if i == len(rows) - 1:
            _need(item.state == "pending" and item.audit_ref is None, "not pending")
        else:
            _need(item.state == "verified" and _row_ref(item.audit_ref) != ref, "unsettled history")
    rounds = tuple(dict.fromkeys(item.round_id for item in rows))
    _need(
        len(rounds) == scope.prior_rounds + 1
        and rounds[-1] == scope.round_id
        and all(item.round_id == rounds[i // 28] for i, item in enumerate(rows))
        and len({x.physical_id for x in rows})
        == len({x.request_sha256 for x in rows})
        == len({x.audit_ref for x in rows})
        == len(rows),
        "reused or misbound listing attempt",
    )
    return rows[-1]


def _plan(scope: ListingScope, reader: ListingAuditReader) -> dict[str, tuple[str, int]]:
    _need(
        type(scope) is ListingScope
        and type(reader) is ListingAuditReader
        and type(scope.target) is ListingAuditTarget
        and bool(_text(scope.round_id))
        and bool(_text(scope.region))
        and type(scope.session) is date
        and date(2026, 12, 25) <= scope.session < date(2027, 1, 15)
        and type(scope.cutoff) is datetime
        and scope.cutoff.utcoffset() == timedelta(0)
        and cn_market_date_from_observation(scope.cutoff) == scope.session
        and bool(_digest(scope.approval_sha256))
        and bool(_digest(scope.binding_sha256)),
        "listing scope",
    )
    sources = dict(scope.sources)
    _need(len(sources) == 14 and len({s[:6] for s in sources}) == 14, "listing pool")
    expected: dict[str, tuple[str, int]] = {}
    for asset, (provider, dataset) in sources.items():
        _need(
            re.fullmatch(r"[0-9]{6}\.(SH|SZ)", asset) is not None
            and type(provider) is int
            and provider > 0
            and bool(_text(dataset)),
            "listing source",
        )
        for k in (1, 2):
            expected[_request(asset[:6], asset[-2:].lower(), k, scope.session)[0]] = (asset, k)
    _need(set(scope.request_order) == expected.keys(), "approval plan differs")
    first_pass: set[str] = set()
    for request in scope.request_order:
        member, number = expected[request]
        if number == 1:
            first_pass.add(member)
        else:
            _need(member in first_pass, "second listing before first")
    return expected


def verify_listing_checkpoint(
    *,
    scope: ListingScope,
    capture: Capture,
    reader: ListingAuditReader,
    reopen_debits: Callable[[], tuple[ListingDebit, ...]],
    reopen_intent: Callable[[UUID], Record | None],
    reopen_dispatch: Callable[[UUID], tuple[Record, ProviderResponseCapture] | None],
) -> None:
    """Reconcile one pending slot with independent persisted originals. Never grants a send.

    The controller must hold its exclusive lock, authenticate scope and history,
    and supply independent readers. A failure or absent result leaves the slot
    charged and stops progress. Do not reconstruct trusted inputs from capture.
    """
    expected = _plan(scope, reader)
    sources = dict(scope.sources)
    a, b, body = capture
    snapshot = _canonical((a, b))
    ref = _row_ref(b.get("audit_ref"))
    rows = reopen_debits()
    debit = _prefix(scope, rows, ref)
    _need(
        tuple(row.request_sha256 for row in rows[-scope.ordinal :])
        == scope.request_order[: scope.ordinal],
        "listing prefix out of order",
    )
    asset, k = expected[debit.request_sha256]
    uid = debit.physical_id
    original = reopen_intent(uid)
    _need(
        original is not None
        and original is not a
        and _canonical(original) == _canonical(a)
        and type(a.get("ordinal")) is int
        and a["ordinal"] == scope.ordinal
        and a.get("id") == debit.request_sha256
        and a.get("physical_id") == str(uid)
        and a.get("approval_sha256") == scope.approval_sha256
        and a.get("binding_sha256") == scope.binding_sha256,
        "unapproved listing intent",
    )
    dispatch = reopen_dispatch(uid)
    if dispatch is None:
        raise ValueError("missing listing dispatch")
    record, response = dispatch
    provider, dataset = sources[asset]
    _need(
        record is not b
        and record.get("physical_id") == str(uid) == b.get("physical_id")
        and record.get("audit_ref") == ref
        and record.get("at") == b.get("at")
        and record.get("approval_sha256") == scope.approval_sha256
        and record.get("binding_sha256") == scope.binding_sha256
        and record.get("method") == a.get("method")
        and "payload" in record
        and _canonical(record["payload"]) == _canonical(a["payload"])
        and type(record.get("provider_id")) is int
        and record["provider_id"] == provider
        and record.get("dataset_key") == dataset
        and record.get("deployment_region") == scope.region
        and record.get("rule_id", False) is None
        and record.get("egress_id", False) is None
        and record.get("outcome") == "success"
        and record.get("error_code") == ""
        and all(
            k not in b or _canonical(b[k]) == _canonical(record[k])
            for k in (
                "rule_id",
                "egress_id",
                "outcome",
                "error_code",
                "approval_sha256",
                "binding_sha256",
                "provider_id",
                "dataset_key",
                "deployment_region",
                "method",
                "payload",
            )
        ),
        "listing dispatch identity",
    )
    verify_transport(capture, scope.round_id, scope.session, scope.cutoff, {ref: record})
    check_listing_page(capture, asset[:6], asset[-2:].lower(), k, scope.session)
    completed = parse_nav_evidence_timestamp(_text(record["completed_at"]))
    sealed = parse_nav_evidence_timestamp(_text(record["at"]))
    _need(
        type(body) is bytes
        and type(response) is ProviderResponseCapture
        and response.transport is ProviderResponseTransport.EGRESS
        and response.status_code == 200
        and response.body == body
        and response.body_sha256 == record["sha256"]
        and response.body_size_bytes == len(body)
        and response.response_completed_at == completed
        and response.payload_matches_body(),
        "listing response evidence",
    )
    reader.verify(
        target=scope.target,
        request_id=uid,
        row_id=int(ref),
        provider_id=provider,
        dataset_key=dataset,
        target_host=_text(urlsplit(_text(a["url"])).hostname),
        region=scope.region,
        completed_at=completed,
        sealed_at=sealed,
    )
    after = reopen_debits()
    _need(
        _prefix(scope, after, ref) == debit and after == rows and snapshot == _canonical((a, b)),
        "listing inventory changed",
    )


class ListingDispatchStore(Protocol):
    """Trusted existing controller under exclusive lock. No implementation or grant here."""

    def reopen_debits(self) -> tuple[ListingDebit, ...]:
        """Read the complete authenticated charge history without omitting unresolved items."""
        ...

    def reopen_intent(self, uid: UUID) -> Record | None:
        """Reopen the signed source intent for the pending slot."""
        ...

    def claim_once(self, uid: UUID, commitment: str) -> str:
        """CAS the exact authorized, already debited, never-started slot and return its persisted commitment."""
        ...

    def reopen_claim(self, uid: UUID) -> str | None:
        """Reopen the same immutable active claim through sealing and independent verification."""
        ...

    def retain_failure(self, uid: UUID, started_at: datetime | None) -> None:
        """Append a failure without refund, replay, or overwriting prior evidence."""
        ...

    def seal(self, uid: UUID, fields: Record, response: ProviderResponseCapture) -> tuple[str, str]:
        """Persist native originals and return the unique audit row reference and actual seal time."""
        ...

    def reopen_dispatch(self, uid: UUID) -> tuple[Record, ProviderResponseCapture] | None:
        """Read the sealed dispatch and original response from independent durable storage."""
        ...


def dispatch_listing_intent(
    *,
    scope: ListingScope,
    reader: ListingAuditReader,
    store: ListingDispatchStore,
    grant: DispatchGrant,
    authority: DispatchAuthority,
) -> Capture:
    """Reconcile exactly one charged intent. No issuance, settlement or automatic next step."""
    expected = _plan(scope, reader)
    _need(
        type(grant) is DispatchGrant
        and callable(getattr(authority, "read_current", None))
        and grant.approval_sha256 == scope.approval_sha256
        and grant.binding_sha256 == scope.binding_sha256
        and reader.instance_id == scope.target.instance_id
        and callable(getattr(reader.cursor, "execute", None))
        and callable(getattr(reader.cursor, "fetchall", None))
        and all(
            callable(getattr(store, name, None))
            for name in (
                "reopen_intent",
                "reopen_debits",
                "claim_once",
                "reopen_claim",
                "retain_failure",
                "seal",
                "reopen_dispatch",
            )
        ),
        "missing listing authority",
    )
    rows = store.reopen_debits()
    debit = _prefix(scope, rows, "")
    _need(
        tuple(row.request_sha256 for row in rows[-scope.ordinal :])
        == scope.request_order[: scope.ordinal],
        "listing order changed",
    )
    uid = debit.physical_id
    asset, _ = expected[debit.request_sha256]
    provider, dataset = scope.sources[asset]
    original = store.reopen_intent(uid)
    if original is None:
        raise ValueError("missing charged intent")
    snapshot = _canonical(original)
    a: dict[str, object] = json.loads(snapshot)
    method = _text(a.get("method"))
    url = _text(a.get("url"))
    payload = a["payload"]
    _need(
        a.get("id")
        == debit.request_sha256
        == hashlib.sha256(_canonical([method, url, payload])).hexdigest()
        and a.get("round_id") == scope.round_id
        and type(a.get("ordinal")) is int
        and a["ordinal"] == scope.ordinal
        and a.get("physical_id") == str(uid)
        and a.get("approval_sha256") == scope.approval_sha256
        and a.get("binding_sha256") == scope.binding_sha256
        and a.get("actor_sha256") == grant.actor_sha256
        and type(a.get("authority_revision")) is int
        and a["authority_revision"] == grant.revision,
        "unbound listing intent",
    )
    intent_time = parse_nav_evidence_timestamp(_text(a.get("at")))
    _need(cn_market_date_from_observation(intent_time) == scope.session, "listing intent day")
    context = EgressRequestContext(provider, dataset, url, scope.region)
    body = (
        None
        if payload is None
        else json.dumps(payload, sort_keys=True, allow_nan=False).encode("utf8")
    )
    commitment = hashlib.sha256(
        _canonical(
            [
                "listing-wire.v2",
                grant.purpose,
                grant.valid_from.isoformat(),
                grant.valid_until.isoformat(),
                a,
                scope.request_order,
                scope.prior_rounds,
                scope.cutoff.isoformat(),
                provider,
                dataset,
                scope.region,
                None if body is None else hashlib.sha256(body).hexdigest(),
            ]
        )
    ).hexdigest()

    def verify_pending() -> None:
        _need(
            store.reopen_debits() == rows and _canonical(store.reopen_intent(uid)) == snapshot,
            "listing debit changed",
        )
        _need(_digest(store.reopen_claim(uid)) == commitment, "unconfirmed durable claim")

    dispatch = BoundProviderDispatch(
        uid,
        context,
        method,
        body,
        max(intent_time, cn_market_session_close_utc(scope.session)),
        scope.cutoff,
        verify_pending,
        grant,
        authority,
        commitment,
    )
    dispatch.revalidate()
    _need(_digest(store.claim_once(uid, commitment)) == commitment, "charge not confirmed")
    verified = False
    try:
        response = execute_provider_response_request(
            context, method=method, max_attempts=1, dispatch=dispatch
        )
        if dispatch.started_at is None or dispatch.audit_ref is None:
            raise ValueError("missing controlled start")
        fields: dict[str, object] = {
            "physical_id": str(uid),
            "request_id": debit.request_sha256,
            "round_id": scope.round_id,
            "started_at": dispatch.started_at.isoformat(),
            "completed_at": response.response_completed_at.isoformat(),
            "attempts": 1,
            "redirects": 0,
            "status": response.status_code,
            "url": url,
            "length": response.body_size_bytes,
            "sha256": response.body_sha256,
            "approval_sha256": scope.approval_sha256,
            "binding_sha256": scope.binding_sha256,
            "provider_id": provider,
            "dataset_key": dataset,
            "deployment_region": scope.region,
            "rule_id": None,
            "egress_id": None,
            "method": method,
            "payload": payload,
            "outcome": "success",
            "error_code": "",
            "wire_commitment": commitment,
            "audit_ref": dispatch.audit_ref,
        }
        ref, sealed = store.seal(uid, json.loads(_canonical(fields)), response)
        _need(_row_ref(ref) == dispatch.audit_ref, "wrong committed audit row")
        verify_pending()
        capture: Capture = (
            a,
            dict(fields, audit_ref=_row_ref(ref), at=_text(sealed)),
            response.body,
        )

        def reopen(key: UUID) -> tuple[Record, ProviderResponseCapture] | None:
            pair = store.reopen_dispatch(key)
            if (
                pair is None
                or pair[0].get("wire_commitment") != commitment
                or pair[1] is response
                or pair[1] != response
            ):
                raise ValueError("dispatch differs from physical response")
            return pair

        verify_listing_checkpoint(
            scope=scope,
            capture=capture,
            reader=reader,
            reopen_debits=store.reopen_debits,
            reopen_intent=store.reopen_intent,
            reopen_dispatch=reopen,
        )
        _need(_canonical(a) == snapshot, "changed checkpoint")
        verify_pending()
        dispatch.revalidate(after=parse_nav_evidence_timestamp(_text(sealed)))
        verified = True
        return capture
    finally:
        if not verified:
            store.retain_failure(uid, dispatch.started_at)

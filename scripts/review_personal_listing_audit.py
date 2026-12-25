"""Check a retained issuer dispatch before another intent. No network or grant."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import MappingProxyType
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from apps.data_center.application.personal_research_nav_group import parse_nav_evidence_timestamp
from apps.data_center.domain.market_time import cn_market_date_from_observation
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
    _need(
        type(scope) is ListingScope
        and type(reader) is ListingAuditReader
        and type(scope.target) is ListingAuditTarget
        and bool(_text(scope.round_id))
        and bool(_text(scope.region))
        and type(scope.session) is date
        and date(2026, 12, 25) <= scope.session < date(2027, 1, 8)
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

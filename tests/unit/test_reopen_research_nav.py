"""Synthetic retained originals only. No provider, signing, database or approval."""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest

from apps.data_center.application.personal_research_nav_execution import (
    NavPublicationMember,
    nav_publication_members_hash,
)
from apps.data_center.application.personal_research_nav_group import (
    ApprovedNavMember,
    FrozenNavGroupScope,
    NavExecutionBinding,
    NavGroupError,
    NavGroupTimes,
    PhysicalNavRequest,
    nav_group_scope_hash,
    validate_personal_research_nav_group,
)
from apps.data_center.application.personal_research_nav_originals import (
    NavIngestionAudit,
    verify_nav_originals,
)
from apps.data_center.domain.entities import RawAuditReference
from apps.data_center.domain.provider_document_response import ProviderDocumentResponseCapture
from apps.data_center.domain.provider_response import ProviderResponseTransport
from scripts.decode_research_nav_primary import AuthenticatedNavEndpoint, nav_request_v1_bytes
from scripts.reopen_research_nav import (
    NavDisclosure,
    NavExecutionRecord,
    NavObservation,
    NavWindow,
    ReopenedNavArchive,
)
from tests.unit.data_center.test_personal_research_nav_execution import publication
from tests.unit.test_review_personal_etf_close import _calendar


def _json(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _request(key, raw, body, start, audit):
    end = start + timedelta(seconds=1)
    return PhysicalNavRequest(
        key,
        _hash(raw),
        _hash(body),
        start,
        end,
        audit,
        _hash(audit.encode()),
        raw,
        body,
        start.isoformat(),
        end.isoformat(),
        200,
        1,
        0,
    )


def _pair(scope, member, index, start, campaign):
    code = member.fund_code
    day = scope.nav_date
    actual = scope.previous_for(code) if index == 1 else day
    marker = datetime.combine(actual, datetime.min.time(), tzinfo=UTC) - timedelta(hours=8)
    raw = f'{{"x":{int(marker.timestamp()) * 1000},"y":1.234560}}'.encode()
    body = b'var fS_code="' + code[:6].encode() + b'";var Data_netWorthTrend=[' + raw + b"];"
    identity = _hash(code.encode())
    target = nav_request_v1_bytes(code, day, identity)
    url = json.loads(target)["url"]
    req = _request(str(UUID(int=index, version=4)), target, body, start, str(index))
    endpoint = AuthenticatedNavEndpoint(
        scope.approval_id,
        scope.scope_hash,
        7,
        "akshare",
        "akshare",
        url,
        url,
        url,
        req.request_id,
        req.request_hash,
        req.audit_ref,
        req.audit_hash,
    )
    intent = {
        "id": req.request_id,
        "key": code,
        "code": code,
        "scope": campaign,
        "identity": identity,
        "slot": {"day": day.isoformat(), "key": code},
        "request": req.request_hash,
        "begin": req.requested_at_literal,
        "attempts": 1,
    }
    first = body.index(raw)
    selected = {
        "first": first,
        "last": first + len(raw),
        "date": actual.isoformat(),
        "decimal": "1.234560",
        "row": _hash(raw),
    }
    trace = _hash(b"test-reply" + body)
    receipt = {
        "request": req.request_hash,
        "started": req.requested_at_literal,
        "at": req.completed_at_literal,
        "status": 200,
        "attempts": 1,
        "redirects": 0,
        "sha": req.body_hash,
        "endpoint": url,
        "request_id": req.request_id,
        "provider": 7,
        "route": "direct",
        "issued": _hash(_json(intent)),
        "trace": trace,
    }
    answer = _hash(_json(receipt))
    registration = _hash(
        _json(
            {
                "observation": answer,
                "issuer_row": identity,
                "body": req.body_hash,
                "selected": selected,
            }
        )
    )
    confirmed = {
        "registered": registration,
        "answer": answer,
        "chosen": selected,
        "original": receipt["issued"],
        "direct": _hash(b"test-direct" + body),
        "reply": trace,
    }
    parent = _hash(b"test-envelope" + _json(confirmed))
    descriptor = _json(
        {
            "request": req.request_hash,
            "role": "independent-public-observation",
            "day": day.isoformat(),
            "scope": campaign,
            "parent": parent,
            "registration": registration,
            "venue": "test-window",
            "url": url,
            "method": "GET",
            "anonymous": True,
            "code": code,
        }
    )
    uid = UUID(int=100 + index, version=4)
    peer = _request(
        str(uid), descriptor, b"\xef\xbb\xbf" + body, start + timedelta(seconds=2), f"peer-{index}"
    )
    capture = ProviderDocumentResponseCapture(
        uid,
        1,
        None,
        _hash(url.encode()),
        "fund.eastmoney.com",
        peer.body_bytes,
        peer.body_hash,
        len(peer.body_bytes),
        peer.completed_at,
        200,
        "application/javascript",
        ProviderResponseTransport.DIRECT,
    )
    observation = NavObservation(
        endpoint=endpoint,
        identity_sha256=identity,
        primary_pin=parent,
        confirmed=confirmed,
        intent=intent,
        receipt=receipt,
        arrived_ns=int(req.completed_at.timestamp()) * 10**9 + 300,
        lower_us=-3000,
        upper_us=5000,
        witness=capture,
        audit_created_at=peer.completed_at,
        audit_hash=peer.audit_hash,
        primary_host="test-local",
        witness_host="test-remote",
    )
    return req, peer, observation, registration


class _Inputs:
    """Separate fixture inputs. Dates describe the scenario only."""

    def __init__(
        self,
        *,
        day=date(2027, 1, 4),
        previous=date(2026, 12, 31),
        start=datetime(2027, 1, 4, 10, 15, tzinfo=UTC),
        cutoff=datetime(2027, 1, 4, 11, tzinfo=UTC),
        codes=None,
    ):
        self.day = day
        self.previous = previous
        if codes is None:
            codes = [f"15900{i}.SZ" for i in range(1, 5)] + [f"51{i:04}.SH" for i in range(5, 11)]
        members = tuple(ApprovedNavMember(code, "akshare") for code in codes)
        prior = (self.previous, self.previous)
        args = ("approval-1", self.day, members, start.isoformat(), cutoff.isoformat())
        scope = FrozenNavGroupScope(*args[:3], nav_group_scope_hash(*args, prior), *args[3:], prior)
        self.rows, self.heads, self.audits = {}, {}, {}
        self.reads = []
        ledger = []
        campaign = _hash(b"test-window")
        for i, member in enumerate(members, 1):
            req, peer, row, registration = _pair(
                scope, member, i, start + timedelta(seconds=i * 5), campaign
            )
            ledger.extend([req, peer])
            self.rows[member.fund_code] = row
            self.heads[member.fund_code] = NavDisclosure(
                member.fund_code, registration, cutoff, None
            )
            reference = RawAuditReference(
                req.audit_ref,
                "1",
                req.audit_hash,
                req.request_id,
                str(UUID(int=200 + i, version=4)),
            )
            self.audits[req.request_id] = NavIngestionAudit(
                reference, _hash(b"test-payload" + req.body_bytes)
            )
        self.window = NavWindow(
            scope, tuple(ledger), start + timedelta(minutes=2), cutoff, campaign, "test-window"
        )
        self.execution = None

    def bind_ingestion(self, pins):
        """Substitute only the isolated PG loader's actual RawAudit references before ingestion."""
        requests = []
        for req in self.window.requests:
            if req.request_id in pins:
                ref = pins[req.request_id].reference
                req = replace(req, audit_ref=ref.raw_audit_id, audit_hash=ref.content_hash)
            requests.append(req)
        assert set(pins) == set(self.audits)
        for code, pair in self.rows.items():
            ref = pins[pair.endpoint.request_id].reference
            endpoint = replace(
                pair.endpoint, audit_ref=ref.raw_audit_id, audit_hash=ref.content_hash
            )
            self.rows[code] = replace(pair, endpoint=endpoint)
        self.window = replace(self.window, requests=tuple(requests))
        self.audits = pins.copy()

    def read_current(self, query):
        self.reads.append((query.exchange, query.as_of))
        return _calendar(
            exchange=query.exchange, day=self.day, previous_open=self.previous, cutoff=query.as_of
        )

    def open(self, *, preparing=False):
        return ReopenedNavArchive(
            preparing=preparing,
            reopen_window=lambda: self.window,
            reopen_pair=self.rows.get,
            reopen_latest=self.heads.get,
            calendar_reader=self,
            reopen_audit=self.audits.get,
            reopen_execution=lambda: self.execution,
        )


def test_reopen_both_originals_before_ingestion_and_release():
    records = _Inputs()
    records.bind_ingestion(
        {
            k: replace(
                audit,
                reference=replace(
                    audit.reference,
                    raw_audit_id=str(int(audit.reference.raw_audit_id) + 1000),
                    content_hash=_hash(b"test-new-audit" + k.encode()),
                ),
            )
            for k, audit in records.audits.items()
        }
    )
    verifier = records.open()
    replay = verifier.ingestion()
    batch = verifier.batch
    assert len(replay.facts) == 10
    assert replay.facts[0].nav_date == records.previous
    assert replay.facts[-1].nav_date == records.day
    assert replay.facts[0].source_record_id == records.heads["159001.SZ"].registration
    assert replay.facts[0].available_at is None
    assert replay.facts[0].extra["l1_available_by"] == batch.requests[1].completed_at_literal
    bindings = []
    for i, (primary, fact) in enumerate(zip(batch.primaries, replay.facts, strict=True), 1):
        ref = replay.reopen_audit(fact)
        bindings.append(
            NavExecutionBinding(
                primary,
                ref.run_id,
                ref.ingested_run_id,
                ref.raw_audit_id,
                ref.content_hash,
                str(i),
                fact.raw_payload_hash,
                _hash(f"test-fact-{i}".encode()),
                primary.nav_decimal,
            )
        )
    times = NavGroupTimes(
        batch.verified_at,
        batch.verified_at + timedelta(seconds=1),
        batch.verified_at + timedelta(seconds=2),
        batch.cutoff,
    )
    records.execution = NavExecutionRecord(tuple(bindings), times, None)
    group = validate_personal_research_nav_group(
        batch.scope, batch.requests, tuple(bindings), batch.availability, times, verifier
    )
    assert (group.member_count, group.primary_request_count, group.supplement_request_count) == (
        10,
        10,
        10,
    )
    assert records.reads[-2:] == [("SSE", batch.cutoff), ("SZSE", batch.cutoff)]
    assert verifier.open_group("not-issued") is None
    members = tuple(
        NavPublicationMember(
            b.primary.fund_code,
            b.primary.nav_date,
            b.primary.source,
            b.fact_id,
            b.fact_content_hash,
            b.raw_audit_id,
            b.raw_audit_hash,
            b.run_id,
            b.ingested_run_id,
            b.raw_payload_hash,
        )
        for b in bindings
    )
    release = replace(
        publication(batch.scope, group.manifest_hash, 51),
        members=members,
        members_hash=nav_publication_members_hash(members),
        l1_previous_open=batch.scope.l1_previous_open,
    )
    records.execution = replace(records.execution, publication=release)
    reader = records.open()
    original = reader.open_group(release.publication_id)
    assert verify_nav_originals(release, original, group, times.published_at) is original
    del records.rows["159001.SZ"]
    with pytest.raises(NavGroupError):
        verify_nav_originals(release, original, group, times.published_at)
    with pytest.raises(NavGroupError):
        replay.reopen_audit(replay.facts[0])


@pytest.mark.parametrize(
    "change",
    ["newer", "same_host", "overlap", "parent", "known_release", "extra_attempt", "unbound_audit"],
)
def test_reopen_fails_closed_on_conflict(change):
    data = _Inputs()
    first = "159001.SZ"
    obs = data.rows[first]
    if change == "newer":
        data.heads[first] = replace(data.heads[first], registration=_hash(b"newer"))
    elif change == "same_host":
        data.rows[first] = replace(obs, witness_host=obs.primary_host)
    elif change == "overlap":
        data.rows[first] = replace(obs, lower_us=-1000000)
    elif change == "parent":
        data.rows[first] = replace(obs, primary_pin=_hash(b"other"))
    elif change == "known_release":
        data.heads[first] = replace(
            data.heads[first], available_at=data.window.requests[0].requested_at
        )
    elif change == "extra_attempt":
        data.window = replace(
            data.window, requests=(*data.window.requests, data.window.requests[0])
        )
    else:
        data.rows[first] = replace(obs, audit_hash=_hash(b"other"))
    with pytest.raises(NavGroupError):
        data.open().ingestion()


def test_same_value_but_new_raw_version_stops_the_group():
    data = _Inputs()
    code = "159001.SZ"
    item = data.rows[code]
    witness = item.witness
    different = witness.body.replace(b'"y":1.234560', b'"y": 1.234560')
    digest = _hash(different)
    changed = replace(witness, body=different, body_size_bytes=len(different), body_sha256=digest)
    data.rows[code] = replace(item, witness=changed)
    requests = list(data.window.requests)
    requests[1] = replace(requests[1], body_bytes=different, body_hash=digest)
    data.window = replace(data.window, requests=tuple(requests))
    with pytest.raises(NavGroupError, match="exact row"):
        data.open()


def test_staging_uses_verified_calendar_and_requires_a_fresh_cutoff_review(monkeypatch):
    records = _Inputs()
    checked, cutoff = records.window.verified_at, records.window.cutoff

    class Clock(datetime):
        at = checked

        @classmethod
        def now(cls, tz=None):
            return cls.at.astimezone(tz)

    monkeypatch.setattr("scripts.reopen_research_nav.datetime", Clock)
    with pytest.raises(NavGroupError):
        records.open(preparing=True)
    heads = records.heads.copy()
    records.heads.update({k: replace(v, as_of=checked) for k, v in heads.items()})
    staged = records.open(preparing=True)
    assert {(e, t) for e, t in records.reads} == {("SSE", checked), ("SZSE", checked)}
    assert staged.batch.cutoff == cutoff
    with pytest.raises(NavGroupError):
        staged.reopen_nav_calendar(staged.batch.scope, "SSE", cutoff)
    Clock.at = cutoff
    with pytest.raises(NavGroupError):
        records.open(preparing=True)
    with pytest.raises(NavGroupError):
        staged.ingestion()
    with pytest.raises(NavGroupError):
        records.open()
    records.heads.update(heads)
    records.reads.clear()
    assert records.open().batch == staged.batch
    assert set(records.reads) == {("SSE", cutoff), ("SZSE", cutoff)}

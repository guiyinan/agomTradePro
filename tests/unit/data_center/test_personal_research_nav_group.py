"""Synthetic, in-memory evidence tests for the isolated NAV group contract."""

import hashlib
import json
import unittest
from dataclasses import replace
from datetime import date, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from apps.data_center.application.personal_research_nav_group import (
    ApprovedNavMember,
    DecodedAvailabilityRow,
    DecodedPrimaryNavRow,
    FrozenNavGroupScope,
    NavAvailabilityBinding,
    NavExecutionBinding,
    NavGroupError,
    NavGroupTimes,
    PhysicalNavRequest,
    PrimaryNavEvidence,
    nav_group_scope_hash,
    parse_nav_evidence_decimal,
    parse_nav_evidence_timestamp,
    validate_personal_research_nav_group,
)
from apps.data_center.domain.market_time import cn_market_session_close_utc

DAY = date(2026, 12, 25)
CLOSE = cn_market_session_close_utc(DAY)


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def encoded(value: dict[str, str]) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


class SyntheticTrust:
    """Only tests may use this pinned, synthetic source decoder and trust root."""

    def __init__(self, scope, requests, bindings, times):
        self.scope = scope
        self.execution_scope = scope
        self.time_scope = scope
        self.request_scope = scope
        self.decode_scope = scope
        self.request_ids = tuple(r.request_id for r in requests)
        self.bindings = bindings
        self.times = times

    def verify_scope(self, scope):
        return scope == self.scope

    def verify_requests(self, scope, requests):
        return (
            scope == self.request_scope
            and tuple(r.request_id for r in requests) == self.request_ids
        )

    def verify_execution(self, scope, binding=None):
        if binding is None:
            return scope in self.bindings
        return scope == self.execution_scope and binding in self.bindings

    def verify_times(self, scope, times=None):
        if times is None:
            return scope == self.times
        return scope == self.time_scope and times == self.times

    def decode_primary(self, scope, request=None):
        if request is None:
            request = scope
        elif scope != self.decode_scope:
            raise NavGroupError("synthetic source scope differs")
        row = json.loads(request.body_bytes)
        return (
            DecodedPrimaryNavRow(
                row["fund_code"],
                date.fromisoformat(row["nav_date"]),
                row["source"],
                row["nav_decimal"],
                row.get("source_record_id"),
                0,
                len(request.body_bytes),
            ),
        )

    def decode_supplement(self, scope, request=None):
        if request is None:
            request = scope
        elif scope != self.decode_scope:
            raise NavGroupError("synthetic source scope differs")
        rows = []
        offset = 0
        for line in request.body_bytes.splitlines(keepends=True):
            raw = line.rstrip(b"\n")
            item = json.loads(raw)
            rows.append(
                DecodedAvailabilityRow(
                    item["primary_body_hash"],
                    item["primary_row_hash"],
                    item["source_record_id"],
                    item["fund_code"],
                    date.fromisoformat(item["nav_date"]),
                    item["source"],
                    item["nav_decimal"],
                    item["evidence_id"],
                    item["available_at"],
                    item["timestamp_kind"],
                    offset,
                    offset + len(raw),
                    item.get("available_by"),
                )
            )
            offset += len(line)
        return tuple(rows)


def fixture(day=DAY, *, previous_open=None):
    close = cn_market_session_close_utc(day)
    members = tuple(
        ApprovedNavMember(f"F{i:02}" if previous_open is None else f"{i:06}.SH", "vendor")
        for i in range(10)
    )
    dates = (previous_open, previous_open) if previous_open is not None else None
    first, last = close.isoformat(), (close + timedelta(minutes=1)).isoformat()
    scope = FrozenNavGroupScope(
        "approval-1",
        day,
        members,
        nav_group_scope_hash("approval-1", day, members, first, last, dates),
        first,
        last,
        dates,
    )
    requests, bindings, supplement_rows = [], [], []
    for i, member in enumerate(members):
        code = member.fund_code
        nav_day = previous_open if previous_open is not None and i == 0 else day
        row = {
            "fund_code": code,
            "nav_date": nav_day.isoformat(),
            "source": "vendor",
            "nav_decimal": "1.234567",
        }
        body = encoded(row)
        request_bytes = encoded({"fund_code": code, "day": day.isoformat()})
        started, completed = close + timedelta(seconds=2), close + timedelta(seconds=3)
        request = PhysicalNavRequest(
            f"request-{i}",
            digest(request_bytes),
            digest(body),
            started,
            completed,
            str(i + 1),
            f"{i + 1:064x}",
            request_bytes,
            body,
            started.isoformat(),
            completed.isoformat(),
            200,
            1,
            0,
        )
        primary = PrimaryNavEvidence(
            request.request_id,
            request.request_hash,
            request.body_hash,
            digest(body),
            code,
            nav_day,
            "vendor",
            Decimal(row["nav_decimal"]),
            f"record-{i}",
            request.completed_at,
        )
        binding = NavExecutionBinding(
            primary,
            str(UUID(int=i + 1)),
            str(UUID(int=100 + i)),
            request.audit_ref,
            request.audit_hash,
            str(i + 1),
            "a" * 64,
            f"{i + 20:064x}",
            Decimal(row["nav_decimal"]),
        )
        requests.append(request)
        bindings.append(binding)
        supplement_rows.append(
            {
                "primary_body_hash": primary.body_hash,
                "primary_row_hash": primary.row_hash,
                "source_record_id": primary.source_record_id,
                "fund_code": code,
                "nav_date": nav_day.isoformat(),
                "source": "vendor",
                "nav_decimal": row["nav_decimal"],
                "evidence_id": f"evidence-{i}",
                "available_at": (close + timedelta(seconds=1)).isoformat(),
                "timestamp_kind": "public_release",
            }
        )
    if dates:
        supplement_rows[0].update(
            available_at=None,
            timestamp_kind="public_observation",
            available_by=(close + timedelta(seconds=5)).isoformat(),
        )
    lines = [encoded(row) for row in supplement_rows]
    supplement_body = b"\n".join(lines) + b"\n"
    supplement_request = b"synthetic-supplement-request"
    started, completed = close + timedelta(seconds=4), close + timedelta(seconds=5)
    supplement = PhysicalNavRequest(
        "supplement-1",
        digest(supplement_request),
        digest(supplement_body),
        started,
        completed,
        "supplement-audit-20",  # Separate from real primary audit row IDs in ORM tests.
        "b" * 64,
        supplement_request,
        supplement_body,
        started.isoformat(),
        completed.isoformat(),
        200,
        1,
        0,
    )
    requests.append(supplement)
    availability = tuple(
        NavAvailabilityBinding(
            binding.primary.request_id,
            supplement.request_id,
            supplement.request_hash,
            supplement.body_hash,
            supplement.completed_at,
            f"evidence-{i}",
            digest(lines[i]),
            None if dates and i == 0 else close + timedelta(seconds=1),
            supplement.audit_ref,
            supplement.audit_hash,
            completed if dates and i == 0 else None,
        )
        for i, binding in enumerate(bindings)
    )
    times = NavGroupTimes(*(close + timedelta(seconds=i) for i in (6, 7, 8, 9)))
    requests, bindings = tuple(requests), tuple(bindings)
    trust = SyntheticTrust(scope, requests, bindings, times)
    return scope, requests, bindings, availability, times, trust


def repack_supplements(requests, availability, groups):
    """Repack only synthetic rows into independently identified test responses."""

    original = requests[-1]
    lines = original.body_bytes.splitlines()
    new_requests, new_links = list(requests[:-1]), list(availability)
    for number, indices in enumerate(groups):
        body = b"\n".join(lines[i] for i in indices) + b"\n"
        query = f"synthetic-query-{number}".encode()
        request = replace(
            original,
            request_id=f"supplement-{number}",
            request_bytes=query,
            request_hash=digest(query),
            body_bytes=body,
            body_hash=digest(body),
            audit_ref=str(30 + number),
            audit_hash=f"{number + 30:064x}",
        )
        new_requests.append(request)
        for i in indices:
            new_links[i] = replace(
                new_links[i],
                supplement_request_id=request.request_id,
                supplement_request_hash=request.request_hash,
                supplement_body_hash=request.body_hash,
                supplement_audit_ref=request.audit_ref,
                supplement_audit_hash=request.audit_hash,
            )
    return tuple(new_requests), tuple(new_links)


def rewrite_first_release(requests, availability, value, *, kind="public_release"):
    """Change one synthetic original row and update only its actual byte hashes."""

    lines = requests[-1].body_bytes.splitlines()
    row = json.loads(lines[0])
    row["available_at"], row["timestamp_kind"] = value, kind
    lines[0] = encoded(row)
    body = b"\n".join(lines) + b"\n"
    request = replace(requests[-1], body_bytes=body, body_hash=digest(body))
    links = tuple(replace(a, supplement_body_hash=request.body_hash) for a in availability)
    links = (replace(links[0], availability_evidence_hash=digest(lines[0])),) + links[1:]
    return requests[:-1] + (request,), links


class GroupContractTests(unittest.TestCase):
    def test_cross_approval_execution_and_time_cannot_be_spliced(self):
        scope, requests, bindings, availability, times, trust = fixture()
        other_id = "other-approval"
        other = replace(
            scope,
            approval_id=other_id,
            scope_hash=nav_group_scope_hash(
                other_id,
                scope.nav_date,
                scope.members,
                scope.window_start_literal,
                scope.window_end_literal,
            ),
        )
        trust.scope = other
        trust.request_scope = other
        trust.decode_scope = other
        with self.subTest("execution"), self.assertRaises(NavGroupError):
            validate_personal_research_nav_group(
                other, requests, bindings, availability, times, trust
            )
        trust.execution_scope = other
        with self.subTest("times"), self.assertRaises(NavGroupError):
            validate_personal_research_nav_group(
                other, requests, bindings, availability, times, trust
            )

    def test_same_supplement_cannot_reuse_a_row_span_or_hash(self):
        scope, requests, bindings, availability, times, trust = fixture()
        decode = trust.decode_supplement

        def repeated(scope, request=None):
            rows = decode(scope, request)
            return (
                rows[0],
                replace(rows[1], row_start=rows[0].row_start, row_end=rows[0].row_end),
                *rows[2:],
            )

        trust.decode_supplement = repeated
        links = (
            availability[0],
            replace(
                availability[1],
                availability_evidence_hash=availability[0].availability_evidence_hash,
            ),
            *availability[2:],
        )
        with self.assertRaises(NavGroupError):
            validate_personal_research_nav_group(scope, requests, bindings, links, times, trust)

    def test_shared_supplement_and_distinct_run_ids(self):
        scope, requests, bindings, availability, times, trust = fixture()
        result = validate_personal_research_nav_group(
            scope, requests, bindings, availability, times, trust
        )
        self.assertEqual(
            (
                result.member_count,
                result.physical_request_count,
                result.primary_request_count,
                result.supplement_request_count,
            ),
            (10, 11, 10, 1),
        )
        self.assertEqual(len(result.manifest_hash), 64)
        self.assertNotEqual(bindings[0].run_id, bindings[0].ingested_run_id)

    def test_one_two_and_ten_physical_batches_bind_the_same_ten_rows(self):
        scope, requests, bindings, availability, times, trust = fixture()
        for groups in (
            (tuple(range(10)),),
            (tuple(range(4)), tuple(range(4, 10))),
            tuple((i,) for i in range(10)),
        ):
            req, links = repack_supplements(requests, availability, groups)
            trust.request_ids = tuple(r.request_id for r in req)
            result = validate_personal_research_nav_group(scope, req, bindings, links, times, trust)
            self.assertEqual(result.member_count, 10)
            self.assertEqual(result.supplement_request_count, len(groups))
            self.assertEqual(result.physical_request_count, 10 + len(groups))

    def test_missing_duplicate_substituted_and_untrusted_evidence(self):
        scope, requests, bindings, availability, times, trust = fixture()
        cases = (
            (requests, bindings[:-1], availability),
            (requests, bindings[:-1] + (bindings[0],), availability),
            (requests, bindings, availability[:-1]),
            (requests, bindings, availability[:-1] + (availability[0],)),
            (requests[:-1], bindings, availability),
            (
                requests,
                bindings,
                availability[:-1]
                + (replace(availability[-1], availability_evidence_hash="0" * 64),),
            ),
            (
                requests,
                bindings,
                availability[:-1] + (replace(availability[-1], primary_request_id="request-0"),),
            ),
            (
                requests,
                bindings[:-1] + (replace(bindings[-1], fact_content_hash="0" * 64),),
                availability,
            ),
            (
                requests[:-1] + (replace(requests[-1], body_bytes=b"tampered"),),
                bindings,
                availability,
            ),
        )
        for req, bound, avail in cases:
            with self.subTest(req=len(req), bound=len(bound), avail=len(avail)):
                with self.assertRaises(NavGroupError):
                    validate_personal_research_nav_group(scope, req, bound, avail, times, trust)

    def test_clock_boundaries_and_timezone(self):
        scope, requests, bindings, availability, times, trust = fixture()
        local = timezone(timedelta(hours=8))
        for offset in (-1, 0, 1):
            changed = replace(
                availability[0],
                available_at=(CLOSE + timedelta(microseconds=offset)).astimezone(local),
            )
            with self.subTest(offset=offset), self.assertRaises(NavGroupError):
                validate_personal_research_nav_group(
                    scope, requests, bindings, (changed,) + availability[1:], times, trust
                )
        for field in ("verified_at", "issued_at", "published_at", "cutoff"):
            bad = replace(times, **{field: CLOSE - timedelta(microseconds=1)})
            trust.times = bad
            with self.subTest(field=field), self.assertRaises(NavGroupError):
                validate_personal_research_nav_group(
                    scope, requests, bindings, availability, bad, trust
                )

    def test_same_run_allowed_and_duplicate_physical_attempt_rejected(self):
        scope, requests, bindings, availability, times, trust = fixture()
        same = replace(bindings[0], ingested_run_id=bindings[0].run_id)
        trust.bindings = (same,) + bindings[1:]
        validate_personal_research_nav_group(
            scope, requests, trust.bindings, availability, times, trust
        )
        trust.request_ids = tuple(r.request_id for r in requests + (requests[0],))
        with self.assertRaises(NavGroupError):
            validate_personal_research_nav_group(
                scope, requests + (requests[0],), trust.bindings, availability, times, trust
            )

    def test_failed_repeated_and_unbound_attempts_prevent_qualification(self):
        scope, requests, bindings, availability, times, trust = fixture()
        original = requests[0]
        failed = replace(
            original,
            request_id="failed-retry",
            audit_ref="30",
            audit_hash="c" * 64,
            body_hash=None,
            body_bytes=None,
            status_code=None,
        )
        repeated = replace(
            original, request_id="renamed-retry", audit_ref="31", audit_hash="d" * 64
        )
        extra_bytes = b"unbound-physical-request"
        unbound = replace(
            original,
            request_id="unbound",
            audit_ref="32",
            audit_hash="e" * 64,
            request_bytes=extra_bytes,
            request_hash=digest(extra_bytes),
        )
        for attempt in (failed, repeated, unbound):
            expanded = requests + (attempt,)
            trust.request_ids = tuple(r.request_id for r in expanded)
            with self.subTest(attempt=attempt.request_id), self.assertRaises(NavGroupError):
                validate_personal_research_nav_group(
                    scope, expanded, bindings, availability, times, trust
                )

    def test_exact_nav_storage_range_without_rounding(self):
        for literal in ("0.000001", "1.234567", "1.234567000", "999999999999.999999"):
            self.assertEqual(parse_nav_evidence_decimal(literal), Decimal(literal))
        for literal in ("0", "1.2345678", "1000000000000", "1e-6", "NaN", "01.2", "1.0000001"):
            with self.subTest(literal=literal), self.assertRaises(NavGroupError):
                parse_nav_evidence_decimal(literal)

    def test_raw_timezone_literals_and_request_start_are_strict(self):
        scope, requests, bindings, availability, times, trust = fixture()
        for literal in (
            "2026-12-25T15:00:00+07:60",
            "2026-12-25T15:00:00-00:00",
            "2026-12-25T15:00:00",
            "2026-12-25T15:00:00+24:00",
        ):
            with self.subTest(literal=literal), self.assertRaises(NavGroupError):
                parse_nav_evidence_timestamp(literal)
        self.assertEqual(parse_nav_evidence_timestamp("2026-12-25T15:00:00+08:00"), CLOSE)
        self.assertEqual(parse_nav_evidence_timestamp("2026-12-25T07:00:00Z"), CLOSE)
        self.assertEqual(parse_nav_evidence_timestamp("2026-12-25T21:00:00+14:00"), CLOSE)
        self.assertEqual(parse_nav_evidence_timestamp("2026-12-24T17:00:00-14:00"), CLOSE)
        with self.assertRaises(NavGroupError):
            parse_nav_evidence_timestamp("2026-12-25T21:00:00+14:01")
        supplement = requests[-1]
        for started, literal in (
            (CLOSE - timedelta(microseconds=1), None),
            (supplement.requested_at, "2026-12-25T14:00:04+07:60"),
        ):
            bad = replace(
                supplement,
                requested_at=started,
                requested_at_literal=literal or started.isoformat(),
            )
            with self.assertRaises(NavGroupError):
                validate_personal_research_nav_group(
                    scope, requests[:-1] + (bad,), bindings, availability, times, trust
                )

    def test_original_release_literal_and_close_boundaries(self):
        scope, requests, bindings, availability, times, trust = fixture()
        for offset in (-1, 0, 1):
            release = CLOSE + timedelta(microseconds=offset)
            req, links = rewrite_first_release(requests, availability, release.isoformat())
            links = (replace(links[0], available_at=release),) + links[1:]
            if offset < 0:
                with self.assertRaises(NavGroupError):
                    validate_personal_research_nav_group(scope, req, bindings, links, times, trust)
            else:
                self.assertEqual(
                    validate_personal_research_nav_group(
                        scope, req, bindings, links, times, trust
                    ).member_count,
                    10,
                )
        for literal in ("2026-12-25T15:00:00+07:60", "2026-12-25T15:00:00-00:00"):
            req, links = rewrite_first_release(requests, availability, literal)
            with self.assertRaises(NavGroupError):
                validate_personal_research_nav_group(scope, req, bindings, links, times, trust)
        req, links = rewrite_first_release(
            requests, availability, CLOSE.isoformat(), kind="fetch_clock"
        )
        links = (replace(links[0], available_at=CLOSE),) + links[1:]
        with self.assertRaises(NavGroupError):
            validate_personal_research_nav_group(scope, req, bindings, links, times, trust)

    def test_approved_window_is_half_open_for_start_and_completion(self):
        scope, requests, bindings, availability, times, trust = fixture()
        end = parse_nav_evidence_timestamp(scope.window_end_literal)
        later = NavGroupTimes(*(end + timedelta(seconds=i) for i in (1, 2, 3, 4)))
        trust.times = later
        original = requests[-1]
        start = parse_nav_evidence_timestamp(scope.window_start_literal)
        for completed, valid in ((end - timedelta(microseconds=1), True), (end, False)):
            changed = replace(
                original,
                requested_at=start,
                requested_at_literal=start.isoformat(),
                completed_at=completed,
                completed_at_literal=completed.isoformat(),
            )
            links = tuple(replace(a, supplement_fetched_at=completed) for a in availability)
            if valid:
                validate_personal_research_nav_group(
                    scope, requests[:-1] + (changed,), bindings, links, later, trust
                )
            else:
                with self.assertRaises(NavGroupError):
                    validate_personal_research_nav_group(
                        scope, requests[:-1] + (changed,), bindings, links, later, trust
                    )

    def test_fact_value_and_transport_are_not_inferred(self):
        scope, requests, bindings, availability, times, trust = fixture()
        wrong = replace(bindings[0], fact_nav_decimal=Decimal("1.234568"))
        trust.bindings = (wrong,) + bindings[1:]
        with self.assertRaises(NavGroupError):
            validate_personal_research_nav_group(
                scope, requests, trust.bindings, availability, times, trust
            )
        trust.bindings = bindings
        for changes in ({"physical_attempts": 2}, {"redirects": 1}, {"status_code": 503}):
            bad = replace(requests[0], **changes)
            with self.assertRaises(NavGroupError):
                validate_personal_research_nav_group(
                    scope, (bad,) + requests[1:], bindings, availability, times, trust
                )


if __name__ == "__main__":
    unittest.main()

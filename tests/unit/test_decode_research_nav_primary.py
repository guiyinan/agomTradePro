"""Offline fixtures for the source decoder, without simulating a trusted verifier."""

from __future__ import annotations

import hashlib
import unittest
from dataclasses import replace
from datetime import date

from apps.data_center.application.personal_research_nav_group import (
    ApprovedNavMember,
    FrozenNavGroupScope,
    NavGroupError,
    PhysicalNavRequest,
    nav_group_scope_hash,
    parse_nav_evidence_timestamp,
)
from scripts.decode_research_nav_primary import (
    AuthenticatedNavEndpoint,
    decode_primary_nav,
    inspect_primary_nav,
    nav_request_v1_bytes,
)

DAY = date(2026, 12, 18)
MEMBER = ApprovedNavMember("000000.SH", "akshare")
URL = "https://fund.eastmoney.com/pingzhongdata/000000.js"
IDENTITY = "a" * 64
START = "2026-12-18T18:15:00+08:00"
END = "2026-12-18T18:15:01+08:00"
UPPER = "2026-12-18T19:00:00+08:00"
REQUEST = (
    b'{"fund_code":"000000.SH","identity_sha256":"'
    + b"a" * 64
    + b'","method":"GET","schema":"nav-request.v1","target_date":"2026-12-18",'
    b'"url":"https://fund.eastmoney.com/pingzhongdata/000000.js"}'
)
ROW = '{"x":1797523200000, "y":1.234560, "note":"净值 } , [ ]"}'
PAST = '{"x":1797436800000,"y":1.1}'


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def payload(rows: str = ROW, prefix: str = "") -> bytes:
    return (prefix + 'var fS_code="000000"; var Data_netWorthTrend = [  ' + rows + "  ];").encode()


class TestPrimary(unittest.TestCase):
    def setUp(self) -> None:
        self.scope = FrozenNavGroupScope(
            "test-only",
            DAY,
            (MEMBER,),
            nav_group_scope_hash("test-only", DAY, (MEMBER,), START, UPPER),
            START,
            UPPER,
        )
        self.intent = {"request": digest(REQUEST), "begin": START}
        self.receipt: dict[str, object] = {
            "request": digest(REQUEST),
            "started": START,
            "at": END,
            "attempts": 1,
            "redirects": 0,
            "status": 200,
            "sha": digest(payload()),
        }
        self.req = PhysicalNavRequest(
            "fixture",
            digest(REQUEST),
            digest(payload()),
            parse_nav_evidence_timestamp(START),
            parse_nav_evidence_timestamp(END),
            "test-audit",
            "e" * 64,
            REQUEST,
            payload(),
            START,
            END,
            200,
            1,
            0,
        )

        self.binding = AuthenticatedNavEndpoint(
            approval_id="test-only",
            scope_hash=self.scope.scope_hash,
            provider_id=1,
            source_type="akshare",
            provider_key="akshare",
            approved_url=URL,
            requested_url=URL,
            final_url=URL,
            request_id="fixture",
            request_hash=digest(REQUEST),
            audit_ref="test-audit",
            audit_hash="e" * 64,
        )

    def test_exact_request_bytes(self) -> None:
        self.assertEqual(nav_request_v1_bytes(MEMBER.fund_code, DAY, IDENTITY), REQUEST)
        for code in ("000000", "000000.SH ", "000000.HK", "００００００.SH"):
            with self.assertRaises(NavGroupError):
                nav_request_v1_bytes(code, DAY, IDENTITY)

    def test_row_span_in_original_bytes(self) -> None:
        for prefix in ("", "\ufeff", "/*中文前缀*/\r\n", "\ufeff//前缀💡\r\n", "/*" + ROW + "*/"):
            body = payload(PAST + ", \t" + ROW, prefix)
            req = replace(self.req, body_bytes=body, body_hash=digest(body))
            (row,) = decode_primary_nav(
                self.scope,
                req,
                member=MEMBER,
                endpoint=self.binding,
                identity_sha256=IDENTITY,
                intent=self.intent,
                receipt={**self.receipt, "sha": digest(body)},
            )
            self.assertEqual(row.row_start, body.rindex(ROW.encode()))
            self.assertEqual(body[row.row_start : row.row_end], ROW.encode())
            self.assertEqual(row.nav_decimal, "1.234560")
            self.assertEqual(row.nav_date, DAY)
            self.assertEqual(row.source, "akshare")
            self.assertIsNone(row.source_record_id)

    def test_original_without_physical_audit_stays_unidentified(self) -> None:
        row = inspect_primary_nav(
            day=DAY,
            fund_code=MEMBER.fund_code,
            identity_sha256=IDENTITY,
            intent=self.intent,
            receipt=self.receipt,
            body=payload(),
        )
        self.assertFalse(hasattr(row, "source_record_id"))

    def test_ambiguous_missing_and_invalid_rows(self) -> None:
        for content in (
            "",
            PAST,
            ROW + "," + ROW,
            ROW + "," + ROW.replace("1.234560", "2"),
            ROW.replace("3200000", "3200001"),
            ROW.replace("1797523200000", "true"),
            ROW.replace('"y":', '"y":1,"y":'),
            ROW.replace("1797523200000", "1797609600000") + "," + ROW,
        ):
            with self.subTest(content=content), self.assertRaises(NavGroupError):
                body = payload(content)
                inspect_primary_nav(
                    day=DAY,
                    fund_code=MEMBER.fund_code,
                    identity_sha256=IDENTITY,
                    intent=self.intent,
                    receipt={**self.receipt, "sha": digest(body)},
                    body=body,
                )

    def test_no_float_rounding_or_exponents(self) -> None:
        for value in (
            "1.0000001",
            "1e0",
            "true",
            "0",
            "1.2345600000000000001",
            '"NaN"',
            "1000000000000",
            "-1",
        ):
            body = payload(ROW.replace("1.234560", value))
            with self.subTest(value=value), self.assertRaises(NavGroupError):
                inspect_primary_nav(
                    day=DAY,
                    fund_code=MEMBER.fund_code,
                    identity_sha256=IDENTITY,
                    intent=self.intent,
                    receipt={**self.receipt, "sha": digest(body)},
                    body=body,
                )

    def test_malformed_or_wrong_body(self) -> None:
        for body in (
            payload() * 2,
            payload() + b"fetch();",
            b"\xff" + payload(),
            payload().replace(b'000000"', b'111111"'),
            payload() + b"var fS_code=1;",
        ):
            with self.assertRaises(NavGroupError):
                inspect_primary_nav(
                    day=DAY,
                    fund_code=MEMBER.fund_code,
                    identity_sha256=IDENTITY,
                    intent=self.intent,
                    receipt={**self.receipt, "sha": digest(body)},
                    body=body,
                )

    def test_canonical_request_and_receipt(self) -> None:
        for raw in (
            REQUEST + b"\n",
            REQUEST.replace(b"000000.SH", b"000000.SZ"),
            b"GET /pingzhongdata/000000.js",
        ):
            new = digest(raw)
            with self.assertRaises(NavGroupError):
                decode_primary_nav(
                    self.scope,
                    replace(self.req, request_bytes=raw, request_hash=new),
                    member=MEMBER,
                    endpoint=self.binding,
                    identity_sha256=IDENTITY,
                    intent={**self.intent, "request": new},
                    receipt={**self.receipt, "request": new},
                )
        for field, value in (
            ("attempts", True),
            ("redirects", False),
            ("status", 404),
            ("sha", "f" * 64),
            ("started", "2026-12-18T18:15:00+07:60"),
            ("at", "2026-12-18T18:15:01-00:00"),
        ):
            with self.assertRaises(NavGroupError):
                inspect_primary_nav(
                    day=DAY,
                    fund_code=MEMBER.fund_code,
                    identity_sha256=IDENTITY,
                    intent=self.intent,
                    receipt={**self.receipt, field: value},
                    body=payload(),
                )

    def test_literal_time_and_transport_must_not_be_rewritten(self) -> None:
        for req in (
            replace(self.req, requested_at_literal="2026-12-18T10:15:00Z"),
            replace(self.req, completed_at_literal="2026-12-18T18:15:01+07:60"),
            replace(self.req, completed_at=self.req.requested_at),
            replace(self.req, body_bytes=None),
            replace(self.req, body_bytes=payload() + b" "),
            replace(self.req, physical_attempts=2),
            replace(self.req, redirects=False),
            replace(self.req, body_hash="e" * 64),
            replace(self.req, status_code=500),
        ):
            with self.assertRaises(NavGroupError):
                decode_primary_nav(
                    self.scope,
                    req,
                    member=MEMBER,
                    endpoint=self.binding,
                    identity_sha256=IDENTITY,
                    intent=self.intent,
                    receipt=self.receipt,
                )

    def test_scope_and_window(self) -> None:
        for scope in (
            replace(self.scope, window_end_literal=END),
            replace(self.scope, window_start_literal=END),
            replace(self.scope, members=()),
            replace(self.scope, members=(MEMBER, MEMBER)),
            replace(self.scope, members=(replace(MEMBER, source="other"),)),
        ):
            with self.assertRaises(NavGroupError):
                decode_primary_nav(
                    scope,
                    self.req,
                    member=MEMBER,
                    endpoint=self.binding,
                    identity_sha256=IDENTITY,
                    intent=self.intent,
                    receipt=self.receipt,
                )

    def test_original_numeric_lexemes(self) -> None:
        for literal, expected in (
            ("1", "1"),
            ("0.000001", "0.000001"),
            ("1.2300000", "1.2300000"),
            ('"1.100000"', "1.100000"),
            ("999999999999.999999", "999999999999.999999"),
        ):
            body = payload(ROW.replace("1.234560", literal))
            with self.subTest(literal=literal):
                row = inspect_primary_nav(
                    day=DAY,
                    fund_code=MEMBER.fund_code,
                    identity_sha256=IDENTITY,
                    intent=self.intent,
                    receipt={**self.receipt, "sha": digest(body)},
                    body=body,
                )
                self.assertEqual(row.nav_decimal, expected)

    def test_invalid_original_offsets_before_conversion(self) -> None:
        for offset in ("+07:60", "+08:60", "-00:00", "+14:01", "-14:01", "", "+0800"):
            bad = "2026-12-18T18:15:00" + offset
            with (
                self.subTest(offset=offset),
                self.assertRaisesRegex(NavGroupError, "original timezone"),
            ):
                inspect_primary_nav(
                    day=DAY,
                    fund_code=MEMBER.fund_code,
                    identity_sha256=IDENTITY,
                    intent={**self.intent, "begin": bad},
                    receipt={**self.receipt, "started": bad},
                    body=payload(),
                )

    def test_request_identity_and_intent(self) -> None:
        for pin, intent in (
            ("f" * 64, self.intent),
            (IDENTITY, {**self.intent, "request": "b" * 64}),
            (IDENTITY, {**self.intent, "begin": "2026-12-18T10:15:00Z"}),
        ):
            with self.assertRaises(NavGroupError):
                decode_primary_nav(
                    self.scope,
                    self.req,
                    member=MEMBER,
                    endpoint=self.binding,
                    identity_sha256=pin,
                    intent=intent,
                    receipt=self.receipt,
                )

    def test_preclose_and_cross_day_capture(self) -> None:
        for start, finish in (
            ("2026-12-18T14:59:59+08:00", END),
            (START, "2026-12-19T00:00:00+08:00"),
            (END, START),
        ):
            with self.assertRaises(NavGroupError):
                inspect_primary_nav(
                    day=DAY,
                    fund_code=MEMBER.fund_code,
                    identity_sha256=IDENTITY,
                    intent={**self.intent, "begin": start},
                    receipt={**self.receipt, "started": start, "at": finish},
                    body=payload(),
                )

    def test_consistently_relabelled_source_is_rejected(self) -> None:
        for label in ("tushare", "eastmoney", "fixture", "AKSHARE", "unknown"):
            other = replace(MEMBER, source=label)
            scope = replace(
                self.scope,
                members=(other,),
                scope_hash=nav_group_scope_hash("test-only", DAY, (other,), START, UPPER),
            )
            binding = replace(
                self.binding, scope_hash=scope.scope_hash, source_type=label, provider_key=label
            )
            with self.subTest(label=label), self.assertRaises(NavGroupError):
                decode_primary_nav(
                    scope,
                    self.req,
                    member=other,
                    endpoint=binding,
                    identity_sha256=IDENTITY,
                    intent=self.intent,
                    receipt=self.receipt,
                )

    def test_endpoint_grant_and_transport_must_agree_exactly(self) -> None:
        for field in ("approved_url", "requested_url", "final_url"):
            for url in (
                URL.replace("000000", "000001"),
                URL + "?same=1",
                URL.replace("https:", "http:"),
                URL.replace(".com/", ".com.invalid/"),
                URL + "/",
                "",
            ):
                with self.subTest(field=field, url=url), self.assertRaises(NavGroupError):
                    decode_primary_nav(
                        self.scope,
                        self.req,
                        member=MEMBER,
                        identity_sha256=IDENTITY,
                        endpoint=(
                            replace(self.binding, approved_url=url)
                            if field == "approved_url"
                            else (
                                replace(self.binding, requested_url=url)
                                if field == "requested_url"
                                else replace(self.binding, final_url=url)
                            )
                        ),
                        intent=self.intent,
                        receipt=self.receipt,
                    )

    def test_mismatched_authority_or_receipt(self) -> None:
        for endpoint in (
            replace(self.binding, approval_id="other"),
            replace(self.binding, scope_hash="f" * 64),
            replace(self.binding, provider_id=0),
            replace(self.binding, provider_id=True),
            replace(self.binding, provider_key="tushare"),
            replace(self.binding, source_type="eastmoney"),
            replace(self.binding, request_id="other"),
            replace(self.binding, request_hash="c" * 64),
            replace(self.binding, audit_hash="d" * 64),
            replace(self.binding, audit_ref="other"),
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(NavGroupError):
                decode_primary_nav(
                    self.scope,
                    self.req,
                    member=MEMBER,
                    identity_sha256=IDENTITY,
                    endpoint=endpoint,
                    intent=self.intent,
                    receipt=self.receipt,
                )

    def test_member_label_alone_has_no_authority(self) -> None:
        other = replace(MEMBER, source="tushare")
        scope = replace(
            self.scope,
            members=(other,),
            scope_hash=nav_group_scope_hash("test-only", DAY, (other,), START, UPPER),
        )
        with self.assertRaises(NavGroupError):
            decode_primary_nav(
                scope,
                self.req,
                member=other,
                identity_sha256=IDENTITY,
                endpoint=self.binding,
                intent=self.intent,
                receipt=self.receipt,
            )

    def test_changed_window_needs_new_approval_digest(self) -> None:
        with self.assertRaises(NavGroupError):
            decode_primary_nav(
                replace(self.scope, window_end_literal="2026-12-18T20:00:00+08:00"),
                self.req,
                member=MEMBER,
                identity_sha256=IDENTITY,
                endpoint=self.binding,
                intent=self.intent,
                receipt=self.receipt,
            )

    def test_missing_independent_endpoint(self) -> None:
        with self.assertRaisesRegex(NavGroupError, "independent NAV endpoint"):
            decode_primary_nav(
                self.scope,
                self.req,
                member=MEMBER,
                identity_sha256=IDENTITY,
                endpoint=None,
                intent=self.intent,
                receipt=self.receipt,
            )


def test_l1_most_recent_row_preserves_day_and_exact_span():
    from scripts.decode_research_nav_primary import _decode

    previous = date(2026, 12, 17)
    data = payload(PAST)
    row = _decode(data, MEMBER.fund_code, DAY, previous)
    assert row.nav_date == previous and data[row.row_start : row.row_end] == PAST.encode()
    for rows in (ROW + "," + PAST, PAST + "," + ROW):
        assert _decode(payload(rows), MEMBER.fund_code, DAY, previous).nav_date == DAY
    for rows in (PAST + "," + PAST, PAST.replace("1797436800000", "1797350400000")):
        with unittest.TestCase().assertRaises(NavGroupError):
            _decode(payload(rows), MEMBER.fund_code, DAY, previous)

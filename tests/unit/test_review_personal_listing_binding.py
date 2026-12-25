"""Pure synthetic listings, never transport, source, or review authority."""

import hashlib
import json
import unittest
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import TypedDict

from apps.data_center.domain.enums import FinancialPeriodType, MarketExchange
from apps.data_center.domain.financial_market_dates import MarketFiling
from scripts.review_personal_financial import (
    FinancialAmendmentReview,
    IssuerListingPass,
    IssuerNotice,
)
from scripts.review_personal_listing_binding import (
    Reader,
    _decision_digest,
    _map_body,
    bind_listing_round,
)
from tests.unit import test_review_personal_listing_transport as transport


class _Changes(TypedDict, total=False):
    notices: tuple[IssuerNotice, ...]
    asset_code: str
    start_on: date
    end_on: date
    request_sha256: str
    completed_at: datetime


class BindingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = transport.ListingTests()
        self.source.setUp()
        self.when = self.source.end.astimezone(UTC)
        self.day = self.source.day
        self.pool = {
            code + "." + venue.upper(): MarketExchange.SSE if venue == "sh" else MarketExchange.SZSE
            for code, venue in self.source.pool.items()
        }
        self.reviews: dict[str, FinancialAmendmentReview] = {}
        self.pins: dict[str, str] = {}
        for idx, (asset, exchange) in enumerate(self.pool.items()):
            code = asset[:6]
            name = "样本"
            title = "2026年第三季度报告"
            if exchange is MarketExchange.SSE:
                path = f"/disclosure/listedinfo/announcement/c/new/2026-10-03/{code}_20261003_"
                rows = [
                    [
                        {
                            "SECURITY_CODE": code,
                            "SECURITY_NAME": name,
                            "ORG_FILE_TYPE": role,
                            "SSEDATE": "2026-10-03",
                            "ORG_BULLETIN_ID": "12",
                            "TITLE": name + "：" + text,
                            "URL": path + str(j) + ".pdf",
                        }
                        for j, (role, text) in enumerate(((0, title), (1, "附件一"), (1, "附件二")))
                    ]
                ]
                doc: dict[str, object] = {"result": rows}
            else:
                doc = {
                    "announceCount": 1,
                    "data": [
                        {
                            "secCode": [code],
                            "publishTime": "2026-10-03 00:00:00",
                            "title": title,
                            "annId": 12,
                            "attachFormat": "PDF",
                            "id": "12345678-1234-4234-9234-123456789012",
                            "attachPath": "/disc/disk01/finalpage/2026-10-03/12345678-1234-4234-9234-123456789013.PDF",
                        }
                    ],
                }
            for i in (idx, idx + 14):
                original = json.loads(self.source.items[i][2])
                if "result" in doc:
                    original["pageHelp"]["data"] = doc["result"]
                original.update(doc)
                self.reseal(i, original)
            notices, entries = _map_body(self.source.items[idx][2], asset, self.day)
            self.assertEqual(notices[0].announcement_id, "12")
            self.assertEqual(notices[0].title, title)
            if exchange is MarketExchange.SSE:
                self.assertEqual([r.sse_file_type for r in notices], [0, 1, 1])
                self.assertEqual([r.title for r in notices[1:]], ["附件一", "附件二"])
            filing = MarketFiling(
                asset,
                date(2026, 9, 30),
                FinancialPeriodType.QUARTERLY,
                exchange.value,
                date(2026, 10, 3),
                "12",
                "1" * 64,
                "2" * 64,
                self.when - timedelta(days=1),
                entries[0] if entries else None,
            )
            first = IssuerListingPass(
                asset,
                date(2026, 10, 1),
                self.day,
                str(self.source.items[idx][0]["id"]),
                datetime(2026, 12, 25, 7, 2, tzinfo=UTC),
                notices,
            )
            second = replace(first, request_sha256=str(self.source.items[idx + 14][0]["id"]))
            review = FinancialAmendmentReview(
                filing, notices[0].source_url, first, second, (), True
            )
            self.reviews[asset] = review
            self.pins[asset] = self.digest(review, idx)

    def digest(self, review: FinancialAmendmentReview, idx: int) -> str:
        return _decision_digest(
            review,
            self.when,
            "mock",
            tuple(str(self.source.items[i][1]["sha256"]) for i in (idx, idx + 14)),
        )

    def reseal(self, i: int, doc: dict[str, object]) -> None:
        a, b, _ = self.source.items[i]
        body = transport.encode(doc)
        b.update(length=len(body), sha256=hashlib.sha256(body).hexdigest())
        self.source.audit[str(b["audit_ref"])].update(length=len(body), sha256=b["sha256"])
        self.source.items[i] = (a, b, body)

    def bind(self) -> Reader:
        return bind_listing_round(
            pool=self.pool,
            cutoff=self.when,
            session=self.day,
            round_id="mock",
            captures=self.source.items,
            audit=self.source.audit,
            prior=(),
            decision_pins=self.pins,
            reopen=lambda filing, cutoff: self.reviews[filing.asset_code],
        )

    def test_formal_verifier_for_all_members(self) -> None:
        check = self.bind()
        for review in self.reviews.values():
            self.assertIs(check(review.filing, self.when), review)
        with self.assertRaises(ValueError):
            check(review.filing, self.when + timedelta(seconds=1))
        with self.assertRaises(ValueError):
            check(replace(review.filing, exchange="SZSE"), self.when)

    def test_changed_both_passes_with_matching_decision_pin(self) -> None:
        asset = list(self.pool)[1]
        review = self.reviews[asset]
        rows = review.first.notices
        changes: tuple[_Changes, ...] = (
            {"notices": rows[:-1]},
            {"notices": rows[::-1]},
            {"notices": rows + rows[1:]},
            {"notices": (replace(rows[0], title="替换"), *rows[1:])},
            {"notices": (rows[0], replace(rows[1], sse_file_type=True), rows[2])},
            {"notices": (rows[0], replace(rows[1], source_url="https://example.org"), rows[2])},
            {"notices": (rows[0], replace(rows[1], announcement_id="13"), rows[2])},
            {"asset_code": list(self.pool)[0]},
            {"start_on": date(2026, 9, 30)},
            {"end_on": date(2026, 12, 24)},
            {"request_sha256": "a" * 64},
            {"completed_at": review.first.completed_at + timedelta(seconds=1)},
        )
        for change in changes:
            for side in ("first", "second", "both"):
                bad = replace(
                    review,
                    first=review.first if side == "second" else replace(review.first, **change),
                    second=review.second if side == "first" else replace(review.second, **change),
                )
                self.reviews[asset] = bad
                self.pins[asset] = self.digest(bad, 1)
                with (
                    self.subTest(side=side, field=next(iter(change))),
                    self.assertRaises(ValueError),
                ):
                    self.bind()(review.filing, self.when)

    def test_native_szse_identity_and_approval(self) -> None:
        asset = next(iter(self.pool))
        review = self.reviews[asset]
        entry = review.filing.szse_listing
        assert entry is not None
        changed = replace(entry, listing_id="12345678-1234-4234-9234-123456789019")
        other = replace(review, filing=replace(review.filing, szse_listing=changed))
        self.reviews[asset] = other
        self.pins[asset] = self.digest(other, 0)
        with self.assertRaises(ValueError):
            self.bind()(other.filing, self.when)
        held = replace(review, cleared=False)
        self.pins[asset] = self.digest(held, 0)
        for candidate in (held, review):
            self.reviews[asset] = candidate
            with self.assertRaises(ValueError):
                self.bind()(review.filing, self.when)
        self.pins.pop(asset)
        with self.assertRaises(ValueError):
            self.bind()

    def test_failed_ledger_and_corrupt_group(self) -> None:
        self.source.audit.pop("synthetic-0")
        with self.assertRaises(ValueError):
            self.bind()
        _, _, body = self.source.items[1]
        doc = json.loads(body)
        doc["result"][0][1]["ORG_BULLETIN_ID"] = "13"
        with self.assertRaises(ValueError):
            _map_body(transport.encode(doc), list(self.pool)[1], self.day)

    def test_forged_raw_pair_cannot_reuse_prior_decision(self) -> None:
        asset = list(self.pool)[1]
        review = self.reviews[asset]
        for i in (1, 15):
            doc = json.loads(self.source.items[i][2])
            for group in (doc["result"], doc["pageHelp"]["data"]):
                group[0][0]["SECURITY_NAME"] = "另一个名称"
                group[0][0]["TITLE"] = "另一个名称：" + review.first.notices[0].title
            self.reseal(i, doc)
        with self.assertRaisesRegex(ValueError, "independent decision seal"):
            self.bind()(review.filing, self.when)

    def test_swapped_passes_wrong_venue_and_non_q3(self) -> None:
        asset = next(iter(self.pool))
        review = self.reviews[asset]
        swapped = replace(review, first=review.second, second=review.first)
        self.reviews[asset] = swapped
        self.pins[asset] = self.digest(swapped, 0)
        with self.assertRaisesRegex(ValueError, "original listing mismatch"):
            self.bind()(review.filing, self.when)
        with self.assertRaisesRegex(ValueError, "filing outside"):
            self.bind()(replace(review.filing, period_type=FinancialPeriodType.ANNUAL), self.when)
        self.pool[asset] = MarketExchange.SSE
        with self.assertRaisesRegex(ValueError, "approved venue"):
            self.bind()

    def test_formal_screen_cannot_be_replaced_by_a_sealed_clearance(self) -> None:
        asset = list(self.pool)[1]
        review = self.reviews[asset]
        title = "关于前期会计差错更正专项鉴证报告延期的公告"
        for i in (1, 15):
            doc = json.loads(self.source.items[i][2])
            for group in (doc["result"], doc["pageHelp"]["data"]):
                group[0][2]["TITLE"] = "样本：" + title
            self.reseal(i, doc)
        rows = review.first.notices
        bad = (*rows[:2], replace(rows[2], title=title))
        changed = replace(
            review,
            first=replace(review.first, notices=bad),
            second=replace(review.second, notices=bad),
        )
        self.reviews[asset] = changed
        self.pins[asset] = self.digest(changed, 1)
        with self.assertRaisesRegex(ValueError, "financial_amendment_hold"):
            self.bind()(review.filing, self.when)

    def test_missing_independent_review(self) -> None:
        asset = next(iter(self.pool))
        review = self.reviews[asset]
        check = bind_listing_round(
            pool=self.pool,
            cutoff=self.when,
            session=self.day,
            round_id="mock",
            captures=self.source.items,
            audit=self.source.audit,
            prior=(),
            decision_pins=self.pins,
            reopen=lambda filing, cutoff: None,
        )
        with self.assertRaisesRegex(ValueError, "independent decision"):
            check(review.filing, self.when)

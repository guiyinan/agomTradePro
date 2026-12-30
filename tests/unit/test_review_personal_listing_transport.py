"""Offline tests. In-memory documents are synthetic, never approval material."""

import hashlib
import json
import unittest
from datetime import date, datetime
from urllib.parse import urlencode

from scripts.review_personal_listing_transport import verify_listing_round


def encode(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


class ListingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._prepare_round(date(2026, 12, 25))

    def _prepare_round(self, day: date) -> None:
        self.day = day
        self.end = datetime.fromisoformat(f"{day}T20:30:00+08:00")
        self.pool = {f"{i:06}": ("sh" if i % 2 else "sz") for i in range(14)}
        self.items: list[tuple[dict[str, object], dict[str, object], bytes]] = []
        self.audit: dict[str, dict[str, object]] = {}
        for k in (1, 2):
            for code, venue in self.pool.items():
                if venue == "sz":
                    url = "https://www.szse.cn/api/disc/announcement/annList"
                    payload: dict[str, object] | None = {
                        "pageNum": 1,
                        "pageSize": 51 - k,
                        "stock": [code],
                        "channelCode": ["listedNotice_disc"],
                        "seDate": ["2026-10-01", str(self.day)],
                    }
                    body = encode(
                        {
                            "announceCount": 1,
                            "data": [
                                {
                                    "secCode": [code],
                                    "publishTime": "2026-10-03 00:00:00",
                                    "annId": 12,
                                }
                            ],
                        }
                    )
                    method = "POST"
                else:
                    params = {
                        "START_DATE": "2026-10-01",
                        "END_DATE": str(self.day),
                        "SECURITY_CODE": code,
                        "TITLE": "",
                        "BULLETIN_TYPE": "",
                        "stockType": "1",
                        "isPagination": "true",
                        "pageHelp.pageNo": 1,
                        "pageHelp.pageSize": 101 - k,
                        "pageHelp.beginPage": 1,
                        "pageHelp.endPage": 1,
                        "pageHelp.cacheSize": 1,
                    }
                    url = (
                        "https://query.sse.com.cn/security/stock/queryCompanyBulletinNew.do?"
                        + urlencode(params)
                    )
                    method = "GET"
                    payload = None
                    rows = [
                        [
                            {"SECURITY_CODE": code, "SSEDATE": "2026-10-03", "title": t}
                            for t in ("A", "B")
                        ]
                    ]
                    body = encode(
                        {
                            "result": rows,
                            "pageHelp": {
                                "total": 1,
                                "pageNo": 1,
                                "pageCount": 1,
                                "pageSize": 101 - k,
                                "data": rows,
                            },
                        }
                    )
                key = hashlib.sha256(encode([method, url, payload])).hexdigest()
                ref = "synthetic-" + str(len(self.items))
                intent: dict[str, object] = {
                    "id": key,
                    "method": method,
                    "url": url,
                    "payload": payload,
                    "at": f"{day}T15:00:00+08:00",
                    "round_id": "mock",
                }
                proof: dict[str, object] = {
                    "request_id": key,
                    "round_id": "mock",
                    "attempts": 1,
                    "redirects": 0,
                    "started_at": f"{day}T07:01:00Z",
                    "completed_at": f"{day}T15:02:00+08:00",
                    "status": 200,
                    "sha256": hashlib.sha256(body).hexdigest(),
                    "length": len(body),
                    "url": url,
                }
                self.audit[ref] = proof
                self.items.append(
                    (intent, dict(proof, at=f"{day}T15:02:01+08:00", audit_ref=ref), body)
                )

    def check(self, prior: tuple[tuple[str, str, str], ...] = ()) -> None:
        verify_listing_round(
            pool=self.pool,
            session=self.day,
            cutoff=self.end,
            round_id="mock",
            captures=self.items,
            audit=self.audit,
            prior=prior,
        )

    def test_complete(self) -> None:
        self.check()
        old = tuple(
            (f"old{i//28}", hashlib.sha256(str(i).encode()).hexdigest(), str(i)) for i in range(141)
        )
        self.check(old[:-1])
        with self.assertRaisesRegex(ValueError, "total"):
            self.check(old)
        for bad in [
            ("mock", "f" * 64, "used"),
            ("old", str(self.items[0][0]["id"]), "used"),
            ("old", "f" * 64, "synthetic-0"),
            ("old", "f" * 64, ""),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.check((bad,))

    def test_bad_receipts(self) -> None:
        for key, value in [
            ("started_at", "2026-12-25T14:59:59+08:00"),
            ("started_at", "2026-12-25T15:01:00+07:60"),
            ("started_at", "2026-12-25T15:01:00-00:00"),
            ("started_at", None),
            ("completed_at", "2026-12-25T15:00:59+08:00"),
            ("completed_at", "2026-12-25T20:30:01+08:00"),
            ("attempts", 2),
            ("attempts", True),
            ("redirects", 1),
            ("status", 504),
            ("round_id", "other"),
            ("request_id", "f" * 64),
        ]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.items[0][1][key] = value
                self.audit["synthetic-0"][key] = value
                if key == "started_at":
                    self.items[0][0]["at"] = "2026-12-25T14:58:00+08:00"
                self.check()
            self.setUp()

    def test_reject_unmatched(self) -> None:
        for i, key, value in [
            (0, "at", "2026-12-25T15:01:01+08:00"),
            (0, "round_id", "wrong"),
            (0, "url", "wrong"),
            (1, "at", "2026-12-25T20:30:01+08:00"),
            (1, "audit_ref", "synthetic-1"),
            (1, "started_at", "2026-12-25T15:00:58+08:00"),
        ]:
            (self.items[0][0] if i == 0 else self.items[0][1])[key] = value
            with self.assertRaises(ValueError):
                self.check()
            self.setUp()
        self.audit.pop("synthetic-1")
        with self.assertRaises(ValueError):
            self.check()

    def test_page(self) -> None:
        for i, patch in [
            (0, {"announceCount": 2}),
            (0, {"announceCount": True}),
            (0, {"data": [{"secCode": ["000000"], "publishTime": "2026-09-30 00:00:00"}]}),
            (0, {"data": [{"secCode": ["000002"], "publishTime": "2026-11-01 00:00:00"}]}),
            (1, {"pageCount": 2}),
            (1, {"pageNo": 2}),
            (1, {"total": 2}),
            (1, {"pageSize": 99}),
            (1, {"data": []}),
            (
                14,
                {
                    "data": [
                        {"secCode": ["000000"], "publishTime": "2026-10-04 00:00:00", "annId": 12}
                    ]
                },
            ),
        ]:
            a, b, body = self.items[i]
            doc = json.loads(body)
            (doc if i != 1 else doc["pageHelp"]).update(patch)
            body = encode(doc)
            b.update(sha256=hashlib.sha256(body).hexdigest(), length=len(body))
            self.audit[str(b["audit_ref"])].update(sha256=b["sha256"], length=len(body))
            self.items[i] = (a, b, body)
            with self.subTest(i=i, patch=patch), self.assertRaises(ValueError):
                self.check()
            self.setUp()

    def test_missing_and_extra(self) -> None:
        self.items.append(self.items[0])
        with self.assertRaises(ValueError):
            self.check()
        self.items.pop()
        last = self.items.pop()
        with self.assertRaises(ValueError):
            self.check()
        self.items.append(self.items[0])
        with self.assertRaises(ValueError):
            self.check()
        self.items[-1] = (last[0], {}, b"")
        with self.assertRaises(ValueError):
            self.check()

    def test_pending_timeout_and_scope(self) -> None:
        for field in (
            "round_id",
            "attempts",
            "redirects",
            "request_id",
            "started_at",
            "completed_at",
            "audit_ref",
        ):
            del self.items[0][1][field]
            with self.subTest(missing=field), self.assertRaises(ValueError):
                self.check()
            self.setUp()
        self.items[0][1].update(status="timeout")
        with self.assertRaises(ValueError):
            self.check()
        self.setUp()
        self.items[0][1].update(at="2026-12-25T20:30:00+08:00")
        self.check()
        self.items[0][1].update(at="2026-12-25T20:30:00.000001+08:00")
        with self.assertRaises(ValueError):
            self.check()

    def test_extended_listing_window(self) -> None:
        for day in (date(2027, 1, 8), date(2027, 1, 14)):
            with self.subTest(day=day):
                self._prepare_round(day)
                self.check()
        self._prepare_round(date(2027, 1, 15))
        with self.assertRaisesRegex(ValueError, "scope"):
            self.check()

    def test_ledger(self) -> None:
        old = tuple(("old", hashlib.sha256(str(i).encode()).hexdigest(), str(i)) for i in range(29))
        with self.assertRaisesRegex(ValueError, "prior round"):
            self.check(old)
        with self.assertRaises(ValueError):
            self.check((old[0], old[0]))
        with self.assertRaises(ValueError):
            self.check((("prior", "f" * 64, ""),))

    def test_start_before_close_only(self) -> None:
        self.items[0][0]["at"] = "2026-12-25T14:59:56+08:00"
        self.items[0][1]["started_at"] = self.audit["synthetic-0"]["started_at"] = (
            "2026-12-25T14:59:58+08:00"
        )
        with self.assertRaisesRegex(ValueError, "dispatch window"):
            self.check()

    def replace_dates(self, venue: str, value: str) -> None:
        """Mutate both whole synthetic responses and match their audit hashes."""
        first = 1 if venue == "sh" else 0
        for i in (first, first + 14):
            a, b, body = self.items[i]
            old = b"2026-10-03" if venue == "sh" else b"2026-10-03 00:00:00"
            self.assertEqual(body.count(old), 4 if venue == "sh" else 1)
            new = body.replace(old, value.encode())
            self.audit[str(b["audit_ref"])].update(
                length=len(new), sha256=hashlib.sha256(new).hexdigest()
            )
            b.update(length=len(new), sha256=hashlib.sha256(new).hexdigest())
            self.items[i] = a, b, new

    def test_entire_field(self) -> None:
        for venue in ("sh", "sz"):
            for value in (
                "2026-10-03invalid",
                "2026-10-03/2027-01-16",
                "2026-12-25 27:70:88",
                "2026-12-25 23:30:00",
                "2026-12-25 15:02:01",
                "2026-10-03 00:00:00Z",
                "2026-10-03 00:00:00+08:00",
                "2026-10-03 00:00:00extra",
                "2026-10-03 00:00:60",
                "2026-10-03 12:60:01",
                "2026-10-03 24:00:00",
                "2026-10-03 1:59:00",
                "2026-10-03 00:00:00.1",
                "2026-10-03 00:00:00\n",
                "2026-11-31",
                "2026-11-31 00:00:00",
                "2026-12-26",
                "2026-12-26 00:00:00",
            ):
                self.setUp()
                self.replace_dates(venue, value)
                with self.subTest(venue=venue, value=value), self.assertRaises(ValueError):
                    self.check()

    def test_native_formats(self) -> None:
        for venue, value in (
            ("sh", "2026-12-25"),
            ("sz", "2026-10-03 23:59:59"),
            ("sz", "2026-12-25 00:00:00"),
            ("sz", "2026-12-25 15:02:00"),
        ):
            self.setUp()
            self.replace_dates(venue, value)
            self.check()
        for venue, value in (("sh", "2026-10-03 00:00:00"), ("sz", "2026-10-03")):
            self.setUp()
            self.replace_dates(venue, value)
            with self.assertRaises(ValueError):
                self.check()

    def test_each_receipt_window(self) -> None:
        self.replace_dates("sz", "2026-12-25 15:02:00")
        for i in (0, 14):
            receipt = self.items[i][1]
            audit = self.audit[str(receipt["audit_ref"])]
            receipt["completed_at"] = audit["completed_at"] = "2026-12-25T07:01:59.999999Z"
            with self.subTest(i=i), self.assertRaisesRegex(ValueError, "future wall time"):
                self.check()
            receipt["completed_at"] = audit["completed_at"] = "2026-12-25T07:02:00Z"
        self.check()

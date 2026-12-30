"""Offline transport cross-check only. Never sends, reserves, approves or clears filings."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from apps.data_center.application.personal_research_nav_group import parse_nav_evidence_timestamp
from apps.data_center.domain.market_time import (
    CN_MARKET_TIMEZONE,
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)

Record = Mapping[str, object]
Capture = tuple[Record, Record, bytes]


def _need(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def _text(value: object) -> str:
    if type(value) is not str or not value or value.strip() != value:
        raise ValueError("missing identity or timestamp")
    return value


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def _unique(items: list[tuple[str, object]]) -> dict[str, object]:
    _need(len(items) == len(dict(items)), "duplicate response field")
    return dict(items)


def _request(code: str, venue: str, k: int, end: date) -> tuple[str, int]:
    start = str(date(2026, 9, 30) + timedelta(days=1))
    _need(
        re.fullmatch("[0-9]{6}", code) is not None and venue in ("sh", "sz") and k in (1, 2),
        "issuer",
    )
    if venue == "sz":
        payload = {
            "pageNum": 1,
            "pageSize": 51 - k,
            "stock": [code],
            "channelCode": ["listedNotice_disc"],
            "seDate": [start, str(end)],
        }
        request: list[object] = [
            "POST",
            "https://www.szse.cn/api/disc/announcement/annList",
            payload,
        ]
        size = 51 - k
    else:
        params = {
            "START_DATE": start,
            "END_DATE": str(end),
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
        request = [
            "GET",
            "https://query.sse.com.cn/security/stock/queryCompanyBulletinNew.do?"
            + urlencode(params),
            None,
        ]
        size = 101 - k
    return hashlib.sha256(_canonical(request)).hexdigest(), size


def _check_date(value: object, sh: bool, end: date, receipt: Record) -> None:
    """Preserve date precision. Clock text can contradict a receipt, never prove release."""
    literal = _text(value)
    pattern = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    if not sh:
        pattern += r" [0-9]{2}:[0-9]{2}:[0-9]{2}"
    _need(re.fullmatch(pattern, literal) is not None, "listing date shape")
    day, _, clock = literal.partition(" ")
    reported = date.fromisoformat(day)
    _need(date(2026, 9, 30) < reported <= end, "listing period")
    if not sh:
        # SZSE provides no offset. Do not attach a timezone or create an available_at.
        # Reject inconsistent wall text against each actual receipt, not its seal time.
        hour, minute, second = (int(part) for part in clock.split(":"))
        _need(hour < 24 and minute < 60 and second < 60, "listing clock")
        if reported == end:
            finish = parse_nav_evidence_timestamp(_text(receipt.get("completed_at")))
            local = finish.astimezone(CN_MARKET_TIMEZONE)
            _need(
                local.date() == end
                and (hour, minute, second) <= (local.hour, local.minute, local.second),
                "future wall time",
            )


def check_listing_page(capture: Capture, code: str, venue: str, k: int, end: date) -> str:
    """Check query, first-page coverage and row dates. Verify transport separately."""
    a, b, body = capture
    expected, size = _request(code, venue, k, end)
    _need(
        "payload" in a
        and expected
        == a.get("id")
        == hashlib.sha256(
            _canonical([a.get("method"), a.get("url"), a.get("payload")])
        ).hexdigest(),
        "request",
    )
    _need(
        a.get("url") == b.get("url")
        and type(b.get("status")) is int
        and b.get("status") == 200
        and type(b.get("length")) is int
        and b.get("length") == len(body)
        and b.get("sha256") == hashlib.sha256(body).hexdigest(),
        "body",
    )
    obj = json.loads(body.decode("utf-8-sig"), object_pairs_hook=_unique)
    _need(type(obj) is dict, "document")
    sh = venue == "sh"
    entries = obj.get("result" if sh else "data")
    if sh:
        page = obj.get("pageHelp")
        _need(
            type(page) is dict
            and all(
                type(page.get(key)) is int and page[key] == n
                for key, n in [("pageNo", 1), ("pageCount", 1), ("pageSize", size)]
            )
            and _canonical(page.get("data")) == _canonical(entries),
            "page metadata",
        )
        total = page.get("total")
    else:
        total = obj.get("announceCount")
    _need(
        type(total) is int and type(entries) is list and 0 < total == len(entries) <= size,
        "page incomplete",
    )
    for group in entries:
        rows = group if sh and type(group) is list else [group]
        _need(bool(rows), "empty group")
        for row in rows:
            _need(
                type(row) is dict
                and (row.get("SECURITY_CODE") == code if sh else row.get("secCode") == [code]),
                "issuer",
            )
            _check_date(row.get("SSEDATE" if sh else "publishTime"), sh, end, b)
    return hashlib.sha256(_canonical(entries)).hexdigest()


def verify_transport(
    capture: Capture, round_id: str, session: date, cutoff: datetime, audit: Mapping[str, Record]
) -> str:
    """Compare each receipt with a separately reopened physical request audit."""
    a, b, _ = capture
    _need(
        _text(round_id) == a.get("round_id") == b.get("round_id")
        and _text(a.get("id")) == b.get("request_id"),
        "round or receipt",
    )
    ref = _text(b.get("audit_ref"))
    record = audit.get(ref)
    fields = (
        "round_id",
        "request_id",
        "attempts",
        "redirects",
        "started_at",
        "completed_at",
        "status",
        "url",
        "sha256",
        "length",
    )
    _need(
        record is not None
        and all(
            k in b and k in record and _canonical(b[k]) == _canonical(record[k]) for k in fields
        ),
        "physical audit",
    )
    _need(
        type(b["attempts"]) is int
        and b["attempts"] == 1
        and type(b["redirects"]) is int
        and b["redirects"] == 0
        and type(b["status"]) is int
        and b["status"] == 200,
        "dispatch",
    )
    intent, start, finish, sealed = (
        parse_nav_evidence_timestamp(_text(v))
        for v in (a.get("at"), b["started_at"], b["completed_at"], b.get("at"))
    )
    _need(
        cn_market_date_from_observation(cutoff)
        == session
        == cn_market_date_from_observation(intent)
        and intent <= start
        and cn_market_session_close_utc(session) <= start <= finish <= sealed <= cutoff,
        "dispatch window",
    )
    return ref


def verify_listing_round(
    *,
    pool: Mapping[str, str],
    session: date,
    cutoff: datetime,
    round_id: str,
    captures: Sequence[Capture],
    audit: Mapping[str, Record],
    prior: Sequence[tuple[str, str, str]],
) -> None:
    """Reconcile a complete sealed round only. Prior rows are externally reconciled
    debits (round, request digest, physical reference). Unknowns must remain present
    with an empty reference. A trusted ledger, permissions, session and independently
    verified notices are caller obligations. No return value confers authority.
    """
    _need(
        type(session) is date and type(cutoff) is datetime and cutoff.utcoffset() is not None,
        "invalid cutoff",
    )
    _need(len(prior) + len(captures) <= 168, "total")
    _need(len(pool) == 14 and len(captures) == len(audit) == 28, "round incomplete or excess")
    _need(date(2026, 12, 25) <= session < date(2027, 1, 15), "scope")
    rounds = Counter(row[0] for row in prior)
    _need(
        round_id not in rounds and len(rounds) <= 5 and all(0 < n <= 28 for n in rounds.values()),
        "prior round",
    )
    requests: set[str] = set()
    refs: set[str] = set()
    for old, key, ref in prior:
        _need(
            bool(_text(old))
            and re.fullmatch("[0-9a-f]{64}", key) is not None
            and key not in requests
            and _text(ref) not in refs,
            "prior unresolved or repeated",
        )
        requests.add(key)
        refs.add(ref)
    expected = {
        _request(code, venue, k, session)[0]: (code, venue, k)
        for code, venue in pool.items()
        for k in (1, 2)
    }
    pages: dict[str, str] = {}
    for item in captures:
        key = _text(item[0].get("id"))
        _need(key in expected and key not in requests, "duplicate or unexpected")
        code, venue, k = expected[key]
        page = check_listing_page(item, code, venue, k, session)
        ref = verify_transport(item, round_id, session, cutoff, audit)
        _need(
            ref not in refs and pages.setdefault(code, page) == page,
            "reused audit or different pages",
        )
        requests.add(key)
        refs.add(ref)

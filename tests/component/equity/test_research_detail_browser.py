"""Exercise authenticated Classic research HTML and local JS with explicit API fixtures."""

import asyncio
import re
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.staticfiles import finders
from django.db import connection
from django.test.utils import CaptureQueriesContext
from playwright.sync_api import Page, Route, expect, sync_playwright

from apps.config_center.domain.entities import DecisionRuntimeState, DecisionRuntimeStatus
from tests.playwright.runtime_compatibility import ensure_subprocess_event_loop_policy

CODE = "600547.SH"
PATH = f"/equity/detail/{CODE}/"
ORIGIN = "http://127.0.0.1"


@pytest.fixture
def research_page(authenticated_client, test_user, request) -> Iterator[Page]:
    """Render a real page and serve only local HTML, static files and explicit test responses."""
    blocked = request.param == "blocked"
    if request.param == "staff":
        test_user.is_staff = True
        test_user.save(update_fields=["is_staff"])
    state = DecisionRuntimeState(
        status=DecisionRuntimeStatus.BLOCKED if blocked else DecisionRuntimeStatus.ACTIVE,
        reason="private-diagnostic" if blocked else "",
    )
    with (
        patch(
            "apps.config_center.application.use_cases.GetDecisionRuntimeStateUseCase.execute",
            return_value=state,
            side_effect=RuntimeError("private-diagnostic") if request.param == "failed" else None,
        ),
        CaptureQueriesContext(connection) as queries,
    ):
        response = authenticated_client.get(PATH)
    assert response.status_code == 200 and response["Content-Type"].startswith("text/html")
    assert all(
        q["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE ")) for q in queries
    )
    assert b"private-diagnostic" not in response.content
    rejected = []

    def local(route: Route) -> None:
        url = urlsplit(route.request.url)
        if route.request.method == "GET" and url.netloc == "127.0.0.1":
            if url.path == PATH:
                route.fulfill(content_type="text/html; charset=utf-8", body=response.content)
                return
            if url.path.startswith("/static/"):
                file = finders.find(url.path.removeprefix("/static/"))
                if file:
                    route.fulfill(path=Path(file))
                    return
        rejected.append((route.request.method, url.path))
        route.abort()

    policy = asyncio.get_event_loop_policy()
    changed = ensure_subprocess_event_loop_policy()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page(service_workers="block")
                page.route("**/*", local)
                page.on("pageerror", lambda e: rejected.append(("script", str(e))))
                yield page
                page.wait_for_load_state("networkidle")
                assert not rejected
            finally:
                browser.close()
    finally:
        if changed:
            asyncio.set_event_loop_policy(policy)


@pytest.mark.parametrize("research_page", ["blocked", "failed"], indirect=True)
def test_guard_prevents_restricted_reads_but_keeps_research(research_page: Page) -> None:
    page = research_page
    observed = []

    def local_data(route: Route) -> None:
        assert route.request.method == "GET"
        url = urlsplit(route.request.url)
        observed.append(url.path)
        if url.path == "/api/data-center/prices/quotes/":
            assert parse_qs(url.query) == {"asset_code": [CODE], "mode": ["published"]}
            route.fulfill(
                json={
                    "status": "blocked",
                    "must_not_use_for_decision": True,
                    "blocked_reason": "canonical_publication_missing",
                    "current_price": 99.99,
                }
            )
        elif url.path == "/api/data-center/news/":
            route.fulfill(json={"data": [{"title": "研究公告"}]})
        else:
            route.fulfill(json={"data": []})

    page.route("**/api/data-center/**", local_data)
    page.goto(ORIGIN + PATH)
    expect(page.locator("#researchRestriction")).to_contain_text("不可用于投资决策")
    expect(page.locator("#detailPrice")).to_have_text("暂无")
    expect(page.locator("#detailPriceTimestamp")).to_contain_text("尚未发布")
    expect(page.locator("#stockNewsList")).to_contain_text("研究公告")
    expect(page.locator("#refreshDataBtn")).to_have_count(0)
    expect(page.locator(".equity-header h1")).to_have_text(CODE)
    assert len(observed) == 3


@pytest.mark.parametrize("research_page", ["active"], indirect=True)
def test_equity_detail_isolates_missing_and_unavailable_panels(research_page: Page) -> None:
    """Keep a missing quote distinct from failed reads and never render raw diagnostics."""
    page = research_page
    code = CODE
    writes: list[str] = []

    def respond(route: Route) -> None:
        if route.request.method != "GET":
            writes.append(route.request.method)
            route.abort()
            return
        url = route.request.url
        if "/prices/quotes/" in url:
            route.fulfill(status=404, json={"detail": "No quote found."})
        elif "/news/" in url:
            route.fulfill(json={"data": []})
        elif "/regime-correlation/" in url:
            route.fulfill(json={"success": False, "error": "private-diagnostic"})
        else:
            route.fulfill(status=503, json={"detail": "HTTP 503 private-diagnostic"})

    page.route("**/api/{equity,data-center,pulse}/**", respond)
    page.goto(ORIGIN + PATH)
    expect(page.locator(".equity-header h1")).to_have_text(code)
    expect(page.locator("#detailPrice")).to_have_text("暂无")
    expect(page.locator("#detailPriceTimestamp")).to_contain_text("暂无行情快照")
    expect(page.locator("#pulseReasons")).to_contain_text("暂不可用")
    expect(page.locator("#regimeTableBody")).to_contain_text("暂不可用")
    expect(page.locator("#capitalFlowEmpty")).to_contain_text("暂不可用")
    expect(page.locator("#stockNewsEmpty")).to_contain_text("暂无新闻")
    expect(page.locator("#technicalSummary")).to_contain_text("暂不可用")
    expect(page.locator("#refreshDataBtn")).to_have_count(0)
    expect(page.locator(".equity-container")).not_to_contain_text(
        re.compile(r"private-diagnostic|HTTP \d+|NaN")
    )
    assert not writes


@pytest.mark.parametrize("quote_first", [True, False])
@pytest.mark.parametrize("research_page", ["active"], indirect=True)
def test_equity_detail_prefers_eligible_quote_over_close(
    research_page: Page, quote_first: bool
) -> None:
    """Control the response order so a slow valuation cannot replace a valid snapshot."""
    page = research_page
    code = CODE
    delayed: list[Route] = []
    quote = {
        "asset_code": code,
        "current_price": 27.15,
        "snapshot_at": "2026-09-23T10:05:00+08:00",
        "must_not_use_for_decision": False,
        "publication_id": "test-quote",
        "freshness_status": "fresh",
    }
    valuation = {
        "success": True,
        "stock_name": "山东黄金",
        "latest_valuation": {"price": 26.5, "trade_date": "2026-09-22"},
    }

    def respond(route: Route) -> None:
        url = route.request.url
        if "/prices/quotes/" in url or "/valuation/" in url:
            is_quote = "/prices/quotes/" in url
            if is_quote == quote_first:
                route.fulfill(json=quote if is_quote else valuation)
            else:
                delayed.append(route)
        else:
            route.fulfill(status=503, json={"detail": "unavailable"})

    page.route("**/api/{equity,data-center,pulse}/**", respond)
    page.goto(ORIGIN + PATH, wait_until="domcontentloaded")
    price = page.locator("#detailPrice")
    expect(price).to_have_text("27.15" if quote_first else "26.50")
    assert len(delayed) == 1
    delayed[0].fulfill(json=valuation if quote_first else quote)
    expect(page.locator("#stockName")).to_have_text("山东黄金")
    expect(price).to_have_text("27.15")
    expect(page.locator("#detailPriceTimestamp")).to_contain_text("行情快照时间")


@pytest.mark.parametrize("research_page", ["staff"], indirect=True)
def test_equity_detail_sync_and_reread_are_distinct(research_page: Page) -> None:
    """Intercept both writes and make the subsequent read fail after a valid close."""
    page = research_page
    posts: list[str] = []
    outcomes = ["partial", "success", "success", "success", "success"]

    def respond(route: Route) -> None:
        path = urlsplit(route.request.url).path
        if route.request.method == "POST":
            posts.append(path)
            outcome = outcomes[len(posts) - 1]
            if len(posts) == 3:
                route.fulfill(
                    status=409, json={"outcome": "blocked", "error": "private-diagnostic"}
                )
            else:
                route.fulfill(json={"outcome": outcome, "synced_count": 1})
        elif "/valuation/" in path and len(posts) < 5:
            route.fulfill(
                json={
                    "success": True,
                    "latest_valuation": {"pe": 12.5, "price": 26.5, "trade_date": "2026-09-22"},
                }
            )
        else:
            route.fulfill(status=503, json={"detail": "private-diagnostic"})

    page.route("**/api/{equity,data-center,pulse}/**", respond)
    page.goto(ORIGIN + PATH)
    expect(page.locator("#detailPrice")).to_have_text("26.50")
    assert page.evaluate("""async () => {
        const original = window.fetch;
        window.fetch = (_, {signal}) => new Response(new ReadableStream({
            start(controller) {
                const timer = setTimeout(() => controller.close(), 250);
                signal.addEventListener('abort', () => {
                    clearTimeout(timer);
                    controller.error(signal.reason);
                });
            }
        }), {headers: {'Content-Type': 'application/json'}});
        try { await fetchJsonOrThrowCompat('/body-only', {timeoutMs: 30}); }
        catch (error) { return error.name; }
        finally { window.fetch = original; }
    }""") == "AbortError"
    page.get_by_role("button", name="重新读取").click()
    expect(page.locator("#detailPe")).to_have_text("12.50")
    assert not posts
    sync = page.get_by_role("button", name="同步估值与财务数据")
    sync.click()
    expect(page.locator("#syncStatus")).to_contain_text("估值同步未完成")
    valuation = "/api/equity/valuation-data/sync/"
    financial = "/api/equity/financial-data/sync/"
    assert posts == [valuation]
    sync.click()
    expect(page.locator("#syncStatus")).to_contain_text("财务同步受限")
    assert posts == [valuation, valuation, financial]
    sync.click()
    expect(page.locator("#valuationStatus")).to_contain_text("暂不可用")
    expect(page.locator("#detailPrice")).to_have_text("暂无")
    expect(page.locator("#detailPe")).to_have_text("-")
    expect(page.locator(".equity-container")).not_to_contain_text(
        re.compile("已刷新|private-diagnostic|26.50")
    )
    assert posts == [valuation, valuation, financial, valuation, financial]

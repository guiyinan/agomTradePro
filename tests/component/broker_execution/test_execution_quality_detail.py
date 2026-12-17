"""Order-detail HTTP contract for the versioned execution-quality report."""

from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.utils import timezone

from apps.broker_execution.infrastructure.models import (
    BrokerAgentModel,
    BrokerFillModel,
    LiveOrderModel,
)

pytestmark = pytest.mark.django_db


def test_order_detail_publishes_limit_vwap_and_explicit_limitations() -> None:
    owner = User.objects.create_user(username="execution-quality-owner", password="test123")
    profile = owner.account_profile
    profile.rbac_role = "owner"
    profile.approval_status = "approved"
    profile.save(update_fields=["rbac_role", "approval_status", "updated_at"])
    agent = BrokerAgentModel.objects.create(
        agent_id="quality-agent",
        user=owner,
        display_name="Quality agent",
    )
    order = LiveOrderModel.objects.create(
        user=owner,
        agent=agent,
        account_id=7,
        asset_code="000001.SZ",
        side="BUY",
        quantity=Decimal("100"),
        limit_price=Decimal("10.15"),
        status="PARTIALLY_FILLED",
        filled_quantity=Decimal("60"),
        average_fill_price=Decimal("10.20"),
        broker_order_id="broker-order-1",
    )
    for trade_id, price, amount in (("f1", "10.10", "303.00"), ("f2", "10.30", "309.00")):
        occurred_at = timezone.now()
        BrokerFillModel.objects.create(
            order=order,
            agent=agent,
            broker_account_ref="broker-account",
            broker_trade_id=trade_id,
            quantity=Decimal("30"),
            price=Decimal(price),
            amount=Decimal(amount),
            occurred_at=occurred_at,
            payload={"broker_source_at": occurred_at.isoformat(), "clock_source": "broker"},
        )
    client = Client()
    client.force_login(owner)

    response = client.get(f"/api/broker-execution/orders/{order.client_order_id}/")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    report = response.json()["data"]["execution_quality"]
    assert report["schema_version"] == "execution-quality.v1"
    assert report["status"] == "limited"
    assert Decimal(report["actual_fill_vwap"]) == Decimal("10.20")
    assert Decimal(report["filled_quantity"]) == Decimal("60")
    assert Decimal(report["unfilled_quantity"]) == Decimal("40")
    comparisons = {row["benchmark_kind"]: row for row in report["benchmark_comparisons"]}
    assert Decimal(comparisons["limit"]["price_slippage"]) == Decimal("3.00")
    assert comparisons["decision"]["price_slippage"] is None
    assert comparisons["arrival"]["price_slippage"] is None
    assert report["actual_fees"] is None
    assert report["delay_cost"] is None
    assert report["opportunity_cost"] is None
    assert "DECISION_BENCHMARK_UNAVAILABLE" in report["reason_codes"]
    assert "ACTUAL_FEES_UNAVAILABLE" in report["reason_codes"]
    assert len(report["fill_source_observations"]) == 2

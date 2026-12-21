"""Application query workflows for decision rhythm read models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from apps.account.application.interface_services import list_investment_account_options
from core.exceptions import AuthorizationError, ResourceNotFoundError

from ..domain.entities import CooldownPeriod, DecisionQuota, DecisionRequest, QuotaPeriod


class QuotaRepositoryProtocol(Protocol):
    """Protocol for quota read operations."""

    def get_all_quotas(
        self,
        period: QuotaPeriod | None = None,
        account_id: str | None = None,
        *,
        account_ids: tuple[str, ...] | None = None,
    ) -> list[DecisionQuota]:
        """Return quota entities filtered by period and account."""

    def get_quota(
        self,
        period: QuotaPeriod,
        account_id: str = "default",
    ) -> DecisionQuota | None:
        """Return a single quota entity for the given period and account."""


class CooldownRepositoryProtocol(Protocol):
    """Protocol for cooldown read operations."""

    def get_all_active(self) -> list[CooldownPeriod]:
        """Return active cooldown entries."""

    def get_active_cooldown(
        self,
        asset_code: str,
        direction: str | None = None,
    ) -> CooldownPeriod | None:
        """Return the active cooldown for an asset when present."""

    def get_remaining_hours(
        self,
        asset_code: str,
        direction: str | None = None,
    ) -> float:
        """Return remaining cooldown hours for an asset."""


class DecisionRequestRepositoryProtocol(Protocol):
    """Protocol for decision request read operations."""

    def get_recent(
        self,
        days: int = 30,
        asset_code: str | None = None,
        *,
        account_ids: tuple[str, ...] | None,
        limit: int | None = None,
    ) -> list[DecisionRequest]:
        """Return recent requests filtered by time window and asset."""

    def get_by_id(
        self, request_id: str, *, account_ids: tuple[str, ...] | None = None
    ) -> DecisionRequest | None:
        """Fetch by identifier. Read endpoints must supply their resolved account scope."""

    def get_statistics(
        self, days: int = 30, *, account_ids: tuple[str, ...] | None
    ) -> dict[str, Any]:
        """Return request statistics for the selected window."""


@dataclass(frozen=True)
class DecisionReadScope:
    """Visible decision accounts. An empty tuple denies all and None denotes staff access."""

    account_ids: tuple[str, ...] | None

    @classmethod
    def for_reader(cls, *, user_id: int | None, is_staff: bool) -> DecisionReadScope:
        """Load current ownership on every read, including reads without an account filter."""
        if type(user_id) is not int or user_id <= 0:
            raise AuthorizationError()
        if is_staff:
            return cls(None)
        return cls(
            tuple(
                str(option["value"])
                for option in list_investment_account_options(user_id)
                if type(option.get("value")) is int and option["value"] > 0
            )
        )

    def resolve(self, account_id: str) -> str:
        """Resolve the legacy default only when a single owned account is unambiguous."""
        if self.account_ids is None:
            return account_id
        if account_id == "default":
            if len(self.account_ids) != 1:
                raise ResourceNotFoundError("请指定本人名下的账户")
            return self.account_ids[0]
        if account_id not in self.account_ids:
            raise AuthorizationError("无权查看该账户的数据")
        return account_id

    def history_accounts(self, account_id: str | None) -> tuple[str, ...] | None:
        """Narrow history to one authorized account when the reader selected it."""
        return self.account_ids if account_id is None else (self.resolve(account_id),)


@dataclass(frozen=True)
class ListDecisionQuotasRequest:
    """Request for listing decision quotas."""

    scope: DecisionReadScope
    period: QuotaPeriod | None = None
    account_id: str | None = None


@dataclass(frozen=True)
class GetDecisionQuotaByPeriodRequest:
    """Request for fetching one quota by period."""

    period: QuotaPeriod
    account_id: str = "default"


@dataclass(frozen=True)
class GetActiveCooldownByAssetRequest:
    """Request for fetching one active cooldown by asset."""

    asset_code: str
    direction: str | None = None


@dataclass(frozen=True)
class GetCooldownRemainingHoursRequest:
    """Request for cooldown remaining-hours query."""

    asset_code: str
    direction: str | None = None


@dataclass(frozen=True)
class CooldownRemainingHoursResult:
    """Cooldown remaining-hours result exposed to the interface layer."""

    asset_code: str
    remaining_hours: float

    @property
    def is_active(self) -> bool:
        """Whether the cooldown is still active."""
        return self.remaining_hours > 0


@dataclass(frozen=True)
class ListDecisionRequestsRequest:
    """Request for listing recent decision requests."""

    account_ids: tuple[str, ...] | None
    days: int = 30
    asset_code: str | None = None


@dataclass(frozen=True)
class GetDecisionRequestRequest:
    """Request for fetching a single decision request."""

    request_id: str
    account_ids: tuple[str, ...] | None


@dataclass(frozen=True)
class GetDecisionRequestStatisticsRequest:
    """Request for fetching decision request statistics."""

    account_ids: tuple[str, ...] | None
    days: int = 30


class ListDecisionQuotasUseCase:
    """List decision quotas outside the interface layer."""

    def __init__(self, quota_repo: QuotaRepositoryProtocol):
        self.quota_repo = quota_repo

    def execute(self, request: ListDecisionQuotasRequest) -> list[DecisionQuota]:
        """Return quotas for the requested filter set."""
        return self.quota_repo.get_all_quotas(
            period=request.period,
            account_id=request.scope.resolve(request.account_id) if request.account_id else None,
            account_ids=request.scope.account_ids,
        )


class GetDecisionQuotaByPeriodUseCase:
    """Fetch one decision quota by period."""

    def __init__(self, quota_repo: QuotaRepositoryProtocol):
        self.quota_repo = quota_repo

    def execute(
        self,
        request: GetDecisionQuotaByPeriodRequest,
    ) -> DecisionQuota | None:
        """Return the quota matching the requested period and account."""
        return self.quota_repo.get_quota(
            request.period,
            account_id=request.account_id,
        )


class ListActiveCooldownsUseCase:
    """List active cooldowns outside the interface layer."""

    def __init__(self, cooldown_repo: CooldownRepositoryProtocol):
        self.cooldown_repo = cooldown_repo

    def execute(self) -> list[CooldownPeriod]:
        """Return all active cooldowns."""
        return self.cooldown_repo.get_all_active()


class GetActiveCooldownByAssetUseCase:
    """Fetch one active cooldown by asset code."""

    def __init__(self, cooldown_repo: CooldownRepositoryProtocol):
        self.cooldown_repo = cooldown_repo

    def execute(
        self,
        request: GetActiveCooldownByAssetRequest,
    ) -> CooldownPeriod | None:
        """Return the active cooldown for the requested asset."""
        return self.cooldown_repo.get_active_cooldown(
            request.asset_code,
            request.direction,
        )


class GetCooldownRemainingHoursUseCase:
    """Fetch cooldown remaining hours outside the interface layer."""

    def __init__(self, cooldown_repo: CooldownRepositoryProtocol):
        self.cooldown_repo = cooldown_repo

    def execute(
        self,
        request: GetCooldownRemainingHoursRequest,
    ) -> CooldownRemainingHoursResult:
        """Return remaining-hours summary for the requested asset."""
        return CooldownRemainingHoursResult(
            asset_code=request.asset_code,
            remaining_hours=self.cooldown_repo.get_remaining_hours(
                request.asset_code,
                request.direction,
            ),
        )


class ListDecisionRequestsUseCase:
    """List recent decision requests outside the interface layer."""

    def __init__(self, request_repo: DecisionRequestRepositoryProtocol):
        self.request_repo = request_repo

    def execute(
        self,
        request: ListDecisionRequestsRequest,
    ) -> list[DecisionRequest]:
        """Return recent decision requests."""
        return self.request_repo.get_recent(
            days=request.days,
            asset_code=request.asset_code,
            account_ids=request.account_ids,
        )


class GetDecisionRequestUseCase:
    """Fetch one decision request outside the interface layer."""

    def __init__(self, request_repo: DecisionRequestRepositoryProtocol):
        self.request_repo = request_repo

    def execute(
        self,
        request: GetDecisionRequestRequest,
    ) -> DecisionRequest | None:
        """Return one decision request by identifier."""
        return self.request_repo.get_by_id(request.request_id, account_ids=request.account_ids)


class GetDecisionRequestStatisticsUseCase:
    """Fetch request statistics outside the interface layer."""

    def __init__(self, request_repo: DecisionRequestRepositoryProtocol):
        self.request_repo = request_repo

    def execute(
        self,
        request: GetDecisionRequestStatisticsRequest,
    ) -> dict[str, Any]:
        """Return request statistics for the requested window."""
        return self.request_repo.get_statistics(request.days, account_ids=request.account_ids)

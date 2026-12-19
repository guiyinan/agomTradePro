"""Offline regression tests for the calendar-only response capture limit."""

import unittest
from unittest.mock import Mock, patch

from apps.data_center.application import egress_service
from apps.data_center.domain.egress_routing import EgressRouteDecision, EgressStrategy
from apps.data_center.infrastructure import tushare_client
from core.exceptions import DataFetchError


class CalendarCaptureLimitTests(unittest.TestCase):
    """Exercise the real routed loop with a synthetic transport and no network."""

    def setUp(self) -> None:
        self.session = Mock()
        self.session.headers = {}
        self.session_patch = patch.object(
            tushare_client, "_create_requests_session", return_value=self.session
        )
        self.session_patch.start()
        self.addCleanup(self.session_patch.stop)
        self.route = EgressRouteDecision(
            rule_id=1,
            strategy=EgressStrategy.DIRECT_FALLBACK,
            candidates=(None, 2),
            reason="matched_rule",
        )
        self.transport = Mock()
        self.transport.request_provider_response.return_value = (
            egress_service.EgressTransportResult(
                outcome="failed", error_code="TEST_TIMEOUT", retryable=True
            ),
            None,
        )
        for target, name, value in (
            (egress_service, "preview_route", Mock(return_value=self.route)),
            (egress_service, "_transport", self.transport),
            (egress_service, "_audit_writer", None),
        ):
            context = patch.object(target, name, value)
            context.start()
            self.addCleanup(context.stop)

    def client(self, **options: object) -> object:
        """Construct the routed client without a real HTTP session."""
        return tushare_client._UnifiedRelayClient(
            token="synthetic",
            http_url="https://example.invalid",
            provider_id=1,
            dataset_key="calendar",
            capture_provider_responses=True,
            **options,
        )

    def test_explicit_single_attempt_stops_after_retryable_failure(self) -> None:
        """A second candidate must never be invoked for the bounded capture."""
        client = self.client(provider_capture_max_attempts=1)
        with self.assertRaises(DataFetchError):
            client._request_through_egress(
                "https://example.invalid", method="POST", api_name="trade_cal"
            )
        self.assertEqual(self.transport.request_provider_response.call_count, 1)
        self.assertIsNone(self.transport.request_provider_response.call_args.kwargs["egress_id"])

    def test_default_capture_keeps_two_candidates(self) -> None:
        """Existing non-calendar callers retain the prior retry behavior."""
        client = self.client()
        with self.assertRaises(DataFetchError):
            client._request_through_egress(
                "https://example.invalid", method="POST", api_name="daily"
            )
        self.assertEqual(self.transport.request_provider_response.call_count, 2)

    def test_non_capture_keeps_existing_limit(self) -> None:
        """The ordinary provider request remains unchanged."""
        client = self.client(provider_capture_max_attempts=1)
        client._capture_provider_responses = False
        execute = Mock(return_value={})
        with patch.object(egress_service, "execute_provider_request", execute):
            client._request_through_egress(
                "https://example.invalid", method="POST", api_name="daily"
            )
        self.assertEqual(execute.call_args.kwargs["max_attempts"], 2)

    def test_direct_capture_is_single_call(self) -> None:
        """A direct HTTP failure is not retried or redirected."""
        client = self.client(provider_capture_max_attempts=1)
        self.session.post.return_value.status_code = 503
        with self.assertRaises(tushare_client.TushareError):
            client._request_direct_provider_response("https://example.invalid", method="POST")
        self.session.post.assert_called_once()
        self.assertFalse(self.session.post.call_args.kwargs["allow_redirects"])
        self.session.post.return_value.close.assert_called_once()
        self.transport.request_provider_response.assert_not_called()

    def test_sdk_routed_client_preserves_single_attempt(self) -> None:
        """The SDK-shaped calendar client must forward the limit to its base."""
        client = tushare_client._RoutedSdkClient(
            sdk_client=Mock(),
            token="synthetic",
            http_url="https://example.invalid",
            provider_id=1,
            deployment_region="test",
            dataset_key="calendar",
            capture_provider_responses=True,
            provider_capture_max_attempts=1,
        )
        with self.assertRaises(DataFetchError):
            client._request_through_egress(
                "https://example.invalid", method="POST", api_name="trade_cal"
            )
        self.assertEqual(self.transport.request_provider_response.call_count, 1)

    def test_invalid_limits_rejected(self) -> None:
        """Reject invalid values instead of silently widening the bound."""
        for value in (0, 3, True, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.client(provider_capture_max_attempts=value)


if __name__ == "__main__":
    unittest.main()

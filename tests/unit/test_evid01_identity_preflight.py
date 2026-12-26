"""Only new evidence and transition cases, with no controller or external resources."""

import unittest
from dataclasses import replace
from decimal import Decimal

from scripts.evid01_identity_preflight import NS, Check, Sample, Scope, TrustedTime

SCOPE = Scope("1" * 64, "2" * 64, "3" * 64, "4" * 64, "5" * 64)
SOURCE = TrustedTime(SCOPE, "a" * 64, 90 * NS, 120 * NS, 10)
PATH = "/fixture/v1"
NONCE = b"b" * 32
REPLY = [b"1", b"{}", b"ROLLBACK", NONCE + b" 00000 false"]


def begin(proof: TrustedTime | None) -> Check:
    return Check.begin(SCOPE, lambda scope, now: proof, 99 * NS)


def reading(phase: str, sec: int) -> Sample:
    t = sec * NS
    stamp = Decimal(sec) if phase == "identify" else str(sec)
    return Sample(phase, t - 1, t, t, t + 50, t + 50, t + 51, stamp, t + 60)


BEFORE = reading("before", 100)
DB = reading("identify", 101)
AFTER = reading("after", 102)


class TestEntry(unittest.TestCase):
    def setUp(self) -> None:
        self.start = begin(SOURCE)
        self.host = self.start.host(BEFORE, PATH, PATH, "v1")
        self.sent = self.host.deployment("c" * 64).intent(100 * NS + 100)
        self.ack = self.sent.acknowledge(REPLY, NONCE)
        self.after = self.ack.identity(DB, True)

    def test_no_clock_authority_from_time_agreement_or_crosscheck(self) -> None:
        for bad in (
            None,
            replace(SOURCE, evidence_sha256=""),
            replace(SOURCE, uncertainty_ns=-1),
            replace(SOURCE, valid_from_ns=100 * NS),
            replace(SOURCE, valid_until_ns=99 * NS),
        ):
            state = begin(bad)
            self.assertEqual((state.stage, state.rollback), ("source", "not_requested"))
            self.assertIsNotNone(state.error)
            self.assertEqual(state.host(BEFORE, PATH, PATH, "v1"), state)

    def test_untrusted_material_cannot_supply_verification(self) -> None:
        crosscheck = {"purpose": "support only", "verified": True}
        for raw in (None, SOURCE, crosscheck, True):
            state = Check.begin(SCOPE, raw, 99 * NS)
            self.assertEqual((state.status, state.rollback), ("BLOCKED", "not_requested"))
        self.assertEqual(Check.begin(SCOPE, lambda *_: crosscheck, 99 * NS).status, "BLOCKED")

    def test_verifier_must_bind_target_attempt_authority_channel_and_entry(self) -> None:
        seen: list[tuple[Scope, int]] = []

        def verify(scope: Scope, now: int) -> TrustedTime:
            seen.append((scope, now))
            return SOURCE

        for field in (
            "target_sha256",
            "attempt_sha256",
            "authorization_sha256",
            "channel_sha256",
            "entry_sha256",
        ):
            for value in ("", "f" * 64):
                other = replace(SCOPE, **{field: value})
                denied = Check.begin(other, verify, 99 * NS)
                self.assertEqual(
                    (denied.stage, denied.status, denied.rollback),
                    ("source", "BLOCKED", "not_requested"),
                )
        self.assertEqual(len(seen), 5)
        self.assertEqual(Check.begin(SCOPE, verify, 99 * NS).stage, "before")
        self.assertEqual(seen[-1], (SCOPE, 99 * NS))

    def test_unavailable_trust_channel_stops_before_intent(self) -> None:
        def unavailable(scope: Scope, now: int) -> TrustedTime:
            raise TimeoutError("private diagnostic")

        state = Check.begin(SCOPE, unavailable, 99 * NS)
        self.assertEqual((state.stage, state.error), ("source", "verifier unavailable"))
        self.assertEqual(state.intent(100 * NS).rollback, "not_requested")

    def test_before_path_distinct_from_clock_even_when_both_fail(self) -> None:
        bad = self.start.host(BEFORE, "/else/v1", PATH, "v1")
        self.assertEqual(
            (bad.stage, bad.error, bad.path_ok, bad.suffix_ok), ("before", "path", False, True)
        )
        both = self.start.host(replace(BEFORE, stamp="104"), "/else", PATH, "v1")
        self.assertEqual((both.error, both.path_ok, both.suffix_ok), ("clock", False, False))
        self.assertEqual(both.samples, ())
        self.assertIsNotNone(self.start.host(BEFORE, PATH, PATH, "").error)

    def test_source_uncertainty_reaches_either_open_endpoint(self) -> None:
        for stamp, skew in (("103", 10), ("96", 40)):
            # At the upper edge the wall starts 10 ns later. At the lower it ends 10 ns earlier.
            offset = skew if stamp == "103" else -skew - 20
            edge = replace(
                BEFORE,
                stamp=stamp,
                wall0=BEFORE.wall0 + offset,
                wall1=BEFORE.wall1 + offset,
                checked_wall=BEFORE.wall1 + offset,
            )
            self.assertEqual(self.start.host(edge, PATH, PATH, "v1").error, "source uncertainty")
            tighter = begin(replace(SOURCE, uncertainty_ns=9))
            self.assertIsNone(tighter.host(edge, PATH, PATH, "v1").error)

    def test_missing_stage_or_lost_response_never_confirms(self) -> None:
        for state in (self.start, self.host, self.sent, self.ack, self.after):
            self.assertEqual(state.status, "INCOMPLETE")
            self.assertIsNotNone(state.finish(103 * NS, True).error)
        self.assertEqual(self.sent.rollback, "unknown")
        for lines in ([], REPLY[:-1], REPLY + [b""], REPLY[:-1] + [b"wrong 00000 false"]):
            refused = self.sent.acknowledge(lines, NONCE)
            self.assertEqual((refused.stage, refused.rollback), ("rollback", "unknown"))
            self.assertEqual(refused.status, "BLOCKED")
            self.assertEqual(refused.acknowledge(REPLY, NONCE), refused)

    def test_ack_survives_decode_identity_clock_and_late_failures(self) -> None:
        self.assertEqual((self.ack.stage, self.ack.rollback), ("identity", "confirmed"))
        final = self.after.host(AFTER, PATH, PATH, "v1")
        for state, stage, reason in (
            (self.ack.identity(DB, False), "identity", "db binding"),
            (
                self.ack.identity(replace(DB, stamp=Decimal("102.100000")), True),
                "identity",
                "remote conflict",
            ),
            (self.after.host(AFTER, "/bad", PATH, "v1"), "after", "path"),
            (final.deployment("d" * 64), "after_binding", "deployment drift"),
            (final.deployment("c" * 64).finish(103 * NS, False), "postcheck", "window"),
            (final.deployment("c" * 64).finish(120 * NS, True), "postcheck", "source validity"),
        ):
            self.assertEqual(
                (state.stage, state.error, state.rollback), (stage, reason, "confirmed")
            )

    def test_expired_source_and_reordered_material(self) -> None:
        state = begin(replace(SOURCE, valid_until_ns=101 * NS))
        ack = (
            state.host(BEFORE, PATH, PATH, "v1")
            .deployment("c" * 64)
            .intent(100 * NS + 100)
            .acknowledge(REPLY, NONCE)
        )
        self.assertEqual(ack.identity(DB, True).error, "source validity")
        self.assertIsNotNone(self.after.host(BEFORE, PATH, PATH, "v1").error)
        self.assertIsNotNone(self.start.intent(100 * NS + 100).error)
        self.assertIsNotNone(self.ack.identity(BEFORE, True).error)
        self.assertIsNotNone(self.host.deployment("").error)
        stale = self.host.deployment("c" * 64).intent(120 * NS)
        self.assertEqual((stale.error, stale.rollback), ("source validity", "not_requested"))
        future = self.host.deployment("c" * 64).intent(102 * NS).acknowledge(REPLY, NONCE)
        self.assertEqual(future.identity(DB, True).error, "source validity")

    def test_only_full_bound_trace_reports_offline_consistency(self) -> None:
        full = self.after.host(AFTER, PATH, PATH, "v1").deployment("c" * 64)
        self.assertEqual(full.status, "INCOMPLETE")
        done = full.finish(103 * NS, True)
        self.assertEqual((done.status, done.rollback), ("OFFLINE_ONLY", "confirmed"))
        self.assertEqual(done.samples, (BEFORE, DB, AFTER))
        self.assertIsNotNone(done.finish(103 * NS, True).error)

    def test_complete_label_cannot_replace_evidence(self) -> None:
        done = self.after.host(AFTER, PATH, PATH, "v1").deployment("c" * 64).finish(103 * NS, True)
        for missing in (
            replace(done, source=None),
            replace(done, samples=done.samples[:2]),
            replace(done, rollback="unknown"),
            replace(done, deployment_digest=None),
            replace(done, suffix_ok=False),
        ):
            self.assertEqual(missing.status, "BLOCKED")

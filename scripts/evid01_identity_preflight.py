"""Pure EVID-01 preflight. No clock access, I/O, calibration or operational authorization."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal

NS = 1_000_000_000
BOUND = 4 * NS
ORDER = ("before", "identify", "after")


class Conflict(ValueError):
    """The paper trace has no acceptable interpretation."""


@dataclass(frozen=True)
class Sample:
    """Local observations bracketed on both sides by monotonic timestamps, in ns."""

    phase: str
    outer0: int
    wall0: int
    mono0: int
    mono1: int
    wall1: int
    outer1: int
    stamp: str | Decimal | int
    checked_wall: int


def interval(value: str | Decimal | int, db: bool) -> tuple[int, int]:
    """Use closed uncertainty envelopes, including the next unit at the upper edge."""
    if not db:
        if type(value) is not str or not (
            1 <= len(value) <= 11
            and value.isascii()
            and value.isdecimal()
            and str(int(value)) == value
        ):
            raise Conflict("host encoding")
        n = int(value) * NS
        return n, n + NS
    if type(value) is int:
        value = Decimal(value)
    if (
        type(value) is not Decimal
        or not value.is_finite()
        or not 0 <= value < 10**11
        or int(value.as_tuple().exponent) < -6
    ):
        raise Conflict("database encoding")
    num, den = value.as_integer_ratio()
    n, rem = divmod(num * NS, den)
    if rem or n % 1000:
        raise Conflict("database precision")
    return n, n + 1000


def _overlap(prev: tuple[int, int] | None, lo: int, hi: int, reason: str) -> tuple[int, int]:
    if prev is not None:
        lo = max(prev[0], lo)
        hi = min(prev[1], hi)
    if lo > hi:
        raise Conflict(reason)
    return lo, hi


def bounds(sample: Sample) -> tuple[int, int]:
    """Return the full signed remote-minus-local interval, without midpoint estimates."""
    lower, upper = interval(sample.stamp, sample.phase == "identify")
    return lower - sample.wall1, upper - sample.wall0


def _review(samples: tuple[Sample, ...], *, complete: bool = True) -> None:
    """Check complete traces or prefixes for contradictions only. Never issues a permit."""
    if (
        type(samples) is not tuple
        or len(samples) not in (1, 2, 3)
        or (complete and len(samples) != 3)
    ):
        raise Conflict("incomplete or duplicate")
    local = remote = common = None
    last = None
    earliest: int | None = None
    for i, x in enumerate(samples):
        if type(x) is not Sample or x.phase != ORDER[i]:
            raise Conflict("phase")
        a, s, b, c, e, d = x.outer0, x.wall0, x.mono0, x.mono1, x.wall1, x.outer1
        if not all(type(v) is int and v >= 0 for v in (a, s, b, c, e, d, x.checked_wall)):
            raise Conflict("integer ns")
        if not a <= b <= c <= d or not s <= e <= x.checked_wall or e - s < c - b or e - s > d - a:
            raise Conflict("clock reversal or jump")
        if last is not None and (last.outer1 > a or last.checked_wall > s):
            raise Conflict("phase order")
        if d - a >= (8 if i == 1 else 10) * NS or d - samples[0].outer0 >= 65 * NS:
            raise Conflict("timeout")
        low, high = interval(x.stamp, i == 1)
        lo, hi = bounds(x)
        if lo <= -BOUND or hi >= BOUND or abs(low - x.checked_wall) >= BOUND:
            raise Conflict("clock")
        # Local reads must share a possible wall-minus-monotonic offset.
        local = _overlap(local, s - b, s - a, "local conflict")
        local = _overlap(local, e - d, e - c, "local conflict")
        # The sampling instant must be inside the inner monotonic interval.
        remote = _overlap(remote, low - c, high - b, "remote conflict")
        common = _overlap(common, lo, hi, "cross-stage conflict")
        if max(remote[0] - local[1], common[0]) > min(remote[1] - local[0], common[1]):
            raise Conflict("joint conflict")
        earliest = low if earliest is None else max(low, earliest)
        if earliest > high:
            raise Conflict("remote order")
        last = x


def _digest(value: object) -> bool:
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


@dataclass(frozen=True)
class Scope:
    """Exact expected bindings derived independently of the time evidence."""

    target_sha256: str
    attempt_sha256: str
    authorization_sha256: str
    channel_sha256: str
    entry_sha256: str

    def complete(self) -> bool:
        """Reject missing or non-canonical identifiers before consulting the verifier."""
        return all(
            _digest(value)
            for value in (
                self.target_sha256,
                self.attempt_sha256,
                self.authorization_sha256,
                self.channel_sha256,
                self.entry_sha256,
            )
        )


@dataclass(frozen=True)
class TrustedTime:
    """Caller-verified evidence, never inferred from clock agreement or a digest alone.

    Validity is the intersection for clock, unused attempt, grant and available channel.
    Use UTC nanoseconds and an absolute error bound, never a correction.
    """

    scope: Scope
    evidence_sha256: str
    valid_from_ns: int
    valid_until_ns: int
    uncertainty_ns: int

    def covers(self, start: int, end: int) -> bool:
        """Require the full uncertain observation inside the verified validity window."""
        u = self.uncertainty_ns
        return (
            type(self.scope) is Scope
            and self.scope.complete()
            and _digest(self.evidence_sha256)
            and all(
                type(t) is int and t >= 0
                for t in (self.valid_from_ns, self.valid_until_ns, u, start, end)
            )
            and u < BOUND
            and self.valid_from_ns <= start - u <= end + u < self.valid_until_ns
            and start <= end
        )


Verifier = Callable[[Scope, int], TrustedTime | None]


@dataclass(frozen=True)
class Check:
    """Immutable prefix. Stage names the next required observation or the stopped phase."""

    source: TrustedTime | None
    not_before_ns: int
    stage: str
    error: str | None = None
    rollback: str = "not_requested"
    samples: tuple[Sample, ...] = ()
    deployment_digest: str | None = None
    path_ok: bool | None = None
    suffix_ok: bool | None = None
    finished_ns: int | None = None

    @classmethod
    def begin(cls, scope: Scope, verify: Verifier | None, now_ns: int) -> Check:
        """Use an independent trusted caller's pure verifier, never one from request data.

        It must validate source provenance, exact target, fresh unused attempt,
        effective authorization and available channel, returning None on any doubt.
        This module cannot authenticate a caller or establish trust from raw evidence.
        """
        if (
            type(scope) is not Scope
            or not scope.complete()
            or type(now_ns) is not int
            or now_ns < 0
        ):
            return cls(None, now_ns, "source", "scope missing")
        if not callable(verify):
            return cls(None, now_ns, "source", "verifier missing")
        try:
            source = verify(scope, now_ns)
        except (OSError, ValueError):
            return cls(None, now_ns, "source", "verifier unavailable")
        if type(source) is not TrustedTime or not source.covers(now_ns, now_ns):
            return cls(None, now_ns, "source", "source validity")
        if source.scope != scope:
            return cls(None, now_ns, "source", "scope mismatch")
        return cls(source, now_ns, "before")

    @property
    def status(self) -> str:
        """No result grants authority, including a complete compatible trace."""
        if self.error:
            return "BLOCKED"
        if self.stage != "complete":
            return "INCOMPLETE"
        if (
            self.rollback != "confirmed"
            or self.path_ok is not True
            or self.suffix_ok is not True
            or not _digest(self.deployment_digest)
            or self.finished_ns is None
            or type(self.source) is not TrustedTime
        ):
            return "BLOCKED"
        try:
            _review(self.samples)
        except Conflict:
            return "BLOCKED"
        if not self.source.covers(self.samples[0].wall0, self.finished_ns) or (
            self.finished_ns < self.samples[-1].checked_wall
            or any(self._uncertain(x) for x in self.samples)
        ):
            return "BLOCKED"
        return "OFFLINE_ONLY"

    def _stop(self, reason: str = "stage order") -> Check:
        return self if self.error else replace(self, error=reason)

    def _clock_error(self, sample: Sample) -> str | None:
        if type(sample) is not Sample or sample.phase != (
            "identify" if self.stage == "identity" else self.stage
        ):
            return "phase"
        try:
            _review((*self.samples, sample), complete=self.stage == "after")
        except Conflict as exc:
            return str(exc)
        if (
            self.source is None
            or sample.wall0 < self.not_before_ns
            or not self.source.covers(sample.wall0, sample.checked_wall)
        ):
            return "source validity"
        if self._uncertain(sample):
            return "source uncertainty"
        return None

    def _uncertain(self, sample: Sample) -> bool:
        lo, hi = bounds(sample)
        low, _ = interval(sample.stamp, sample.phase == "identify")
        worst = max(-lo, hi, abs(low - sample.checked_wall))
        return self.source is None or worst + self.source.uncertainty_ns >= BOUND

    def host(self, sample: Sample, path: str, expected: str, release: str) -> Check:
        """Keep exact path and release checks visible even when timing also fails."""
        if self.error or self.stage not in ("before", "after"):
            return self._stop()
        valid = type(path) is str and bool(path)
        result = replace(
            self,
            path_ok=valid and type(expected) is str and path == expected,
            suffix_ok=valid and type(release) is str and bool(release) and path.endswith(release),
        )
        error = self._clock_error(sample)
        if error or not result.path_ok or not result.suffix_ok:
            return result._stop(error or "path")
        return replace(result, stage=self.stage + "_binding", samples=(*self.samples, sample))

    def deployment(self, digest: str) -> Check:
        """Accept only the digest produced after all existing service and build checks."""
        if self.error or self.stage not in ("before_binding", "after_binding"):
            return self._stop()
        if not _digest(digest):
            return self._stop("deployment digest")
        if self.stage == "before_binding":
            return replace(self, stage="identity_request", deployment_digest=digest)
        if self.deployment_digest != digest:
            return self._stop("deployment drift")
        return replace(self, stage="postcheck")

    def intent(self, now_ns: int) -> Check:
        """A request may be lost. Neither delivery nor rollback is implied."""
        if self.error or self.stage != "identity_request":
            return self._stop()
        if (
            len(self.samples) != 1
            or self.source is None
            or not self.source.covers(self.samples[-1].checked_wall, now_ns)
        ):
            return self._stop("source validity")
        return replace(
            self,
            stage="rollback",
            not_before_ns=now_ns,
            rollback="unknown",
            path_ok=None,
            suffix_ok=None,
        )

    def acknowledge(self, lines: list[bytes], nonce: bytes) -> Check:
        """Match the complete four-line receipt before decoding the identity row."""
        if self.error or self.stage != "rollback":
            return self._stop()
        if not (
            type(nonce) is bytes
            and re.fullmatch(rb"[0-9a-f]{32}", nonce)
            and type(lines) is list
            and len(lines) == 4
            and all(type(line) is bytes for line in lines)
            and lines[0] == b"1"
            and lines[2] == b"ROLLBACK"
            and lines[3] == nonce + b" 00000 false"
        ):
            return self._stop("rollback unconfirmed")
        return replace(self, stage="identity", rollback="confirmed")

    def identity(self, sample: Sample, bound: bool) -> Check:
        """Require clock agreement and the independently checked database binding."""
        if self.error or self.stage != "identity" or self.rollback != "confirmed":
            return self._stop()
        error = self._clock_error(sample)
        if error or bound is not True:
            return self._stop(error or "db binding")
        return replace(self, stage="after", samples=(*self.samples, sample))

    def finish(self, now_ns: int, in_window: bool) -> Check:
        """Keep existing reserve and elapsed limits separate from source validity."""
        if (
            self.error
            or self.stage != "postcheck"
            or self.rollback != "confirmed"
            or len(self.samples) != 3
        ):
            return self._stop()
        if in_window is not True:
            return self._stop("window")
        if self.source is None or not self.source.covers(self.samples[-1].checked_wall, now_ns):
            return self._stop("source validity")
        return replace(self, stage="complete", finished_ns=now_ns)

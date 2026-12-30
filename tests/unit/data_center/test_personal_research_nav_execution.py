"""Synthetic tests of the isolated NAV execution preflight contract."""

import unittest
from dataclasses import replace
from datetime import date, timedelta
from uuid import UUID

from apps.data_center.application.personal_research_nav_execution import (
    NavActor,
    NavConnectionEvidence,
    NavDatabaseBinding,
    NavDatabaseIdentity,
    NavExcludedDatabase,
    NavExcludedKind,
    NavExecutionAction,
    NavExecutionError,
    NavExecutionLease,
    NavExecutionMeter,
    NavExecutionRequest,
    NavMeterKey,
    NavPointer,
    NavPointerHead,
    NavPoolBinding,
    NavPoolKind,
    NavPoolMember,
    NavPublication,
    NavPublicationMember,
    NavRoleEvidence,
    NavTransition,
    nav_database_binding_hash,
    nav_execution_lease_hash,
    nav_execution_request_hash,
    nav_pool_etf_hash,
    nav_pool_hash,
    nav_publication_members_hash,
    validate_nav_execution,
)
from apps.data_center.application.personal_research_nav_group import (
    ApprovedNavMember,
    FrozenNavGroupScope,
    NavGroupManifest,
    nav_group_scope_hash,
)
from apps.data_center.domain.market_time import cn_market_session_close_utc


def identifier(n):
    return str(UUID(int=n))


class SyntheticVerifier:
    """A test-only trust boundary. It is never a production authority."""

    def __init__(self):
        self.allowed = True
        self.denied = set()
        self.clock_now = None
        self.events = []

    def verify_group(self, scope, group, now):
        return self.allowed and "group" not in self.denied

    def verify_database(self, scope, binding):
        return self.allowed and "database" not in self.denied

    def verify_pool(self, scope, pool):
        return self.allowed and "pool" not in self.denied

    def verify_connection(self, scope, binding, connection, actor, lease, now):
        self.events.append("connection")
        return self.allowed and "connection" not in self.denied

    def verify_lease(self, scope, group, binding, connection, actor, request, lease, now):
        self.events.append("lease")
        return self.allowed and "lease" not in self.denied

    def verify_clock(self, scope, connection, lease, now):
        self.events.append("clock")
        return (
            self.allowed
            and "clock" not in self.denied
            and (self.clock_now is None or self.clock_now == now)
        )

    def verify_head(self, scope, binding, connection, head, operation_id):
        return self.allowed and "head" not in self.denied

    def verify_publication(self, scope, group, binding, connection, publication, state):
        return self.allowed and "publication" not in self.denied

    def verify_meter(self, scope, group, connection, request, meter):
        return self.allowed and "meter" not in self.denied


def pool_for(scope):
    equities = tuple(
        NavPoolMember(f"E{i:02}", NavPoolKind.EQUITY, f"{i + 1:064x}", None) for i in range(14)
    )
    etfs = tuple(
        NavPoolMember(m.fund_code, NavPoolKind.LISTED_ETF, f"{i + 30:064x}", m.source)
        for i, m in enumerate(scope.members)
    )
    members = tuple(sorted(equities + etfs, key=lambda member: member.fund_code))
    return NavPoolBinding(
        "pool-1",
        "pool-approval",
        nav_pool_hash("pool-1", members),
        nav_pool_etf_hash(members),
        members,
    )


def publication(scope, group_hash, number, day=None):
    day = day or scope.nav_date
    members = tuple(
        NavPublicationMember(
            member.fund_code,
            day,
            member.source,
            str(number * 100 + i + 1),
            f"{number * 100 + i + 1:064x}",
            str(number * 100 + i + 1),
            f"{number * 100 + i + 30:064x}",
            identifier(i + 30),
            identifier(i + 50),
            "a" * 64,
        )
        for i, member in enumerate(scope.members)
    )
    scope_hash = scope.scope_hash if day == scope.nav_date else "e" * 64
    pool = pool_for(scope)
    return NavPublication(
        identifier(number),
        f"{number:064x}",
        scope_hash,
        group_hash,
        day,
        members,
        nav_publication_members_hash(members),
        pool.pool_id,
        pool.pool_hash,
        pool.etf_hash,
        scope.approval_id if day == scope.nav_date else "prior-approval",
        "a" * 64,
        "b" * 64,
    )


def fixture():
    day = date(2026, 12, 25)
    close = cn_market_session_close_utc(day)
    first, last = (close + timedelta(seconds=5)).isoformat(), (
        close + timedelta(hours=2)
    ).isoformat()
    members = tuple(ApprovedNavMember(f"F{i:02}", "vendor") for i in range(10))
    scope = FrozenNavGroupScope(
        "approval-1",
        day,
        members,
        nav_group_scope_hash("approval-1", day, members, first, last),
        first,
        last,
    )
    group = NavGroupManifest(scope.scope_hash, "a" * 64, 10, 20, 10, 10)
    target = NavDatabaseIdentity("instance-research", "12345", 42, "research")
    excluded = (
        NavExcludedDatabase(
            NavExcludedKind.MARKET, NavDatabaseIdentity("instance-market", "12345", 43, "market")
        ),
        NavExcludedDatabase(
            NavExcludedKind.READ_ONLY, NavDatabaseIdentity("instance-read", "12345", 44, "readonly")
        ),
    )
    binding = NavDatabaseBinding(
        "binding-1", "", target, excluded, "research_writer", "runtime-1", 1, pool_for(scope)
    )
    binding = replace(binding, binding_hash=nav_database_binding_hash(binding))
    role = NavRoleEvidence(False, False, False, False, False, False, False, False, True)
    connection = NavConnectionEvidence(
        target,
        "default",
        "research_writer",
        "research_writer",
        role,
        "conn-1",
        "tx-1",
        "runtime-1",
        123,
        close + timedelta(seconds=10),
        True,
        True,
        True,
        True,
        True,
        True,
        1,
        "",
    )
    actor = NavActor("tenant", "owner", "operator")
    candidate = publication(scope, group.manifest_hash, 100)
    empty = NavPointer(None, None)
    head = NavPointerHead(empty, None, "")
    request = NavExecutionRequest(NavExecutionAction.ACTIVATE, identifier(101), empty, candidate)
    now = close + timedelta(seconds=11)
    lease = NavExecutionLease(
        "lease-1",
        scope.approval_id,
        scope.scope_hash,
        group.manifest_hash,
        binding.binding_hash,
        "research_writer",
        actor,
        request.action,
        request.operation_id,
        nav_execution_request_hash(request),
        123,
        "runtime-1",
        "conn-1",
        "tx-1",
        1,
        "b" * 64,
        close + timedelta(seconds=9),
        close + timedelta(minutes=1),
        close + timedelta(seconds=9, microseconds=500000),
    )
    connection = replace(connection, lease_hash=nav_execution_lease_hash(lease))
    keys = tuple(
        NavMeterKey(m.fund_code, day, m.source, m.fact_content_hash) for m in candidate.members
    )
    meter = NavExecutionMeter(
        "meter-1",
        "c" * 64,
        scope.scope_hash,
        group.manifest_hash,
        request.operation_id,
        request.action,
        day,
        keys,
        (),
        24,
        24,
        14,
        140,
        10,
    )
    return (
        scope,
        group,
        binding,
        connection,
        actor,
        lease,
        head,
        request,
        meter,
        now,
        SyntheticVerifier(),
    )


def rebound(values, **changes):
    names = (
        "scope",
        "group",
        "binding",
        "connection",
        "actor",
        "lease",
        "head",
        "request",
        "meter",
        "now",
        "verifier",
    )
    return tuple(changes.get(name, value) for name, value in zip(names, values, strict=True))


def for_request(values, request, head):
    scope, group, binding, connection, actor, lease, _, _, meter, now, verifier = values
    lease = replace(
        lease,
        action=request.action,
        operation_id=request.operation_id,
        request_hash=nav_execution_request_hash(request),
    )
    connection = replace(connection, lease_hash=nav_execution_lease_hash(lease))
    meter = replace(
        meter,
        action=request.action,
        operation_id=request.operation_id,
        charged_nav_count=0 if request.action is NavExecutionAction.ROLLBACK else 10,
        prior_nav_keys=meter.nav_keys if request.action is NavExecutionAction.ROLLBACK else (),
    )
    return scope, group, binding, connection, actor, lease, head, request, meter, now, verifier


def at_time(values, now):
    """Build synthetic observations around one test clock reading."""

    lease = replace(
        values[5],
        checked_at=now - timedelta(seconds=3),
        acquired_at=now - timedelta(seconds=2),
        valid_until=now + timedelta(minutes=1),
    )
    connection = replace(
        values[3],
        observed_at=now - timedelta(seconds=1),
        lease_hash=nav_execution_lease_hash(lease),
    )
    return rebound(values, now=now, lease=lease, connection=connection)


class ExecutionContractTests(unittest.TestCase):
    def test_lease_then_fresh_probe_and_live_clock_are_mandatory(self):
        values = fixture()
        lease, connection, verifier = values[5], values[3], values[-1]
        validate_nav_execution(*values)
        self.assertEqual(verifier.events[:3], ["lease", "connection", "clock"])
        before_acquisition = replace(connection, observed_at=lease.checked_at)
        for conn in (
            before_acquisition,
            replace(connection, transaction_id="other"),
            replace(connection, connection_id="other"),
            replace(connection, lease_hash="0" * 64),
        ):
            with self.subTest(conn=conn), self.assertRaises(NavExecutionError):
                validate_nav_execution(*rebound(values, connection=conn))
        verifier.clock_now = values[9] + timedelta(minutes=2)
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(*values)

    def test_activation_respects_close_and_start_but_not_request_window_end(self):
        values = fixture()
        scope = values[0]
        close = cn_market_session_close_utc(scope.nav_date)
        for now in (
            close - timedelta(microseconds=1),
            close + timedelta(seconds=5, microseconds=-1),
        ):
            with self.subTest(now=now), self.assertRaises(NavExecutionError):
                validate_nav_execution(*at_time(values, now))
        for now in (close + timedelta(seconds=5), close + timedelta(hours=2, seconds=1)):
            with self.subTest(now=now):
                validate_nav_execution(*at_time(values, now))

    def test_expiry_during_validation_cannot_return_a_decision(self):
        values = fixture()
        verifier = values[-1]

        def clock_check(scope, connection, lease, now):
            verifier.events.append("clock")
            return verifier.events.count("clock") == 1

        verifier.verify_clock = clock_check
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(*values)
        self.assertEqual(verifier.events, ["lease", "connection", "clock", "clock"])

    def test_same_day_conflict_and_repeated_charge_are_rejected(self):
        values = fixture()
        activation = values[7]
        current = activation.target
        before = NavPointer(current, identifier(110))
        head = NavPointerHead(
            before,
            NavTransition(
                NavExecutionAction.ACTIVATE, identifier(110), NavPointer(None, None), before
            ),
            "d" * 64,
        )
        new_target = replace(current, publication_id=identifier(120), publication_hash="c" * 64)
        request = NavExecutionRequest(
            NavExecutionAction.ACTIVATE, identifier(121), before, new_target
        )
        bound = for_request(values, request, head)
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(*bound)
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(
                *rebound(bound, meter=replace(bound[8], prior_nav_keys=bound[8].nav_keys))
            )
        validate_nav_execution(
            *rebound(
                bound,
                meter=replace(bound[8], prior_nav_keys=bound[8].nav_keys, charged_nav_count=0),
            )
        )
        changed_members = (
            replace(new_target.members[0], fact_content_hash="0" * 64),
        ) + new_target.members[1:]
        changed = replace(
            new_target,
            members=changed_members,
            members_hash=nav_publication_members_hash(changed_members),
        )
        bad = for_request(values, replace(request, target=changed), head)
        keys = (replace(bad[8].nav_keys[0], fact_content_hash="0" * 64),) + bad[8].nav_keys[1:]
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(*rebound(bad, meter=replace(bad[8], nav_keys=keys)))

    def test_cross_day_fact_audit_and_publication_identity_cannot_be_reused(self):
        values = fixture()
        scope, activation = values[0], values[7]
        current = activation.target
        prior = publication(scope, "f" * 64, 90, scope.nav_date - timedelta(days=1))
        for changed_member in (
            replace(prior.members[0], fact_id=current.members[0].fact_id),
            replace(prior.members[0], raw_audit_id=current.members[0].raw_audit_id),
        ):
            members = (changed_member,) + prior.members[1:]
            bad_prior = replace(
                prior, members=members, members_hash=nav_publication_members_hash(members)
            )
            before, after = NavPointer(bad_prior, identifier(91)), NavPointer(
                current, identifier(101)
            )
            head = NavPointerHead(
                after,
                NavTransition(NavExecutionAction.ACTIVATE, identifier(101), before, after),
                "d" * 64,
            )
            rollback = NavExecutionRequest(
                NavExecutionAction.ROLLBACK, identifier(102), after, bad_prior
            )
            with self.subTest(member=changed_member), self.assertRaises(NavExecutionError):
                validate_nav_execution(*for_request(values, rollback, head))
            old_head = NavPointerHead(
                before,
                NavTransition(
                    NavExecutionAction.ACTIVATE, before.epoch, NavPointer(None, None), before
                ),
                "d" * 64,
            )
            next_activation = replace(activation, expected=before)
            with (
                self.subTest(activation_member=changed_member),
                self.assertRaises(NavExecutionError),
            ):
                validate_nav_execution(*for_request(values, next_activation, old_head))
        bad_prior = replace(prior, publication_id=current.publication_id)
        before, after = NavPointer(bad_prior, identifier(91)), NavPointer(current, identifier(101))
        head = NavPointerHead(
            after,
            NavTransition(NavExecutionAction.ACTIVATE, identifier(101), before, after),
            "d" * 64,
        )
        rollback = NavExecutionRequest(
            NavExecutionAction.ROLLBACK, identifier(102), after, bad_prior
        )
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(*for_request(values, rollback, head))

    def test_reactivation_checks_the_withdrawn_edge_and_exact_prior_charge(self):
        values = fixture()
        scope, _, _, _, _, _, _, request, meter, _, _ = values
        current = request.target
        previous = publication(scope, "f" * 64, 90, scope.nav_date - timedelta(days=1))
        same_day = publication(scope, "f" * 64, 90)
        older = publication(scope, "b" * 64, 80, scope.nav_date - timedelta(days=2))

        def after_withdrawal(withdrawn, restored=None, charged=10):
            before = NavPointer(withdrawn, identifier(91))
            after = NavPointer(restored, identifier(92))
            head = NavPointerHead(
                after,
                NavTransition(NavExecutionAction.ROLLBACK, after.epoch, before, after),
                "d" * 64,
            )
            bound = for_request(values, replace(request, expected=after), head)
            return rebound(
                bound,
                meter=replace(
                    meter, prior_nav_keys=meter.nav_keys[charged:], charged_nav_count=charged
                ),
            )

        def reuse_identity(field):
            members = (
                replace(previous.members[0], **{field: getattr(current.members[0], field)}),
            ) + previous.members[1:]
            return replace(
                previous, members=members, members_hash=nav_publication_members_hash(members)
            )

        exact = replace(current, publication_id=identifier(90), publication_hash="3" * 64)
        for bound in (
            after_withdrawal(previous),
            after_withdrawal(previous, older),
            after_withdrawal(exact, charged=0),
        ):
            validate_nav_execution(*bound)
        for label, bound in (
            ("empty_same_day", after_withdrawal(same_day)),
            ("restored_same_day", after_withdrawal(same_day, older)),
            (
                "publication_id",
                after_withdrawal(replace(previous, publication_id=current.publication_id)),
            ),
            ("fact_id", after_withdrawal(reuse_identity("fact_id"))),
            ("audit_id", after_withdrawal(reuse_identity("raw_audit_id"))),
            ("double_debit", after_withdrawal(exact)),
        ):
            with self.subTest(label=label), self.assertRaises(NavExecutionError):
                validate_nav_execution(*bound)

    def test_rollback_cannot_reuse_the_predecessor_epoch(self):
        values = fixture()
        scope, activation = values[0], values[7]
        prior = publication(scope, "f" * 64, 90, scope.nav_date - timedelta(days=1))
        before, after = NavPointer(prior, identifier(91)), NavPointer(
            activation.target, identifier(101)
        )
        head = NavPointerHead(
            after,
            NavTransition(NavExecutionAction.ACTIVATE, identifier(101), before, after),
            "d" * 64,
        )
        rollback = NavExecutionRequest(NavExecutionAction.ROLLBACK, before.epoch, after, prior)
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(*for_request(values, rollback, head))

    def test_pool_replacement_needs_independent_full_pool_approval(self):
        values = fixture()
        binding, verifier = values[2], values[-1]
        pool = binding.pool
        members = (replace(pool.members[0], identity_hash="0" * 64),) + pool.members[1:]
        forged = replace(
            pool,
            members=members,
            pool_hash=nav_pool_hash(pool.pool_id, members),
            etf_hash=nav_pool_etf_hash(members),
        )
        verifier.verify_pool = lambda scope, candidate: candidate == pool
        forged_binding = replace(binding, pool=forged)
        forged_binding = replace(
            forged_binding, binding_hash=nav_database_binding_hash(forged_binding)
        )
        lease = replace(values[5], database_binding_hash=forged_binding.binding_hash)
        connection = replace(values[3], lease_hash=nav_execution_lease_hash(lease))
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(
                *rebound(values, binding=forged_binding, lease=lease, connection=connection)
            )

    def test_previous_publication_cannot_change_pool_or_source(self):
        values = fixture()
        scope, activation = values[0], values[7]
        prior = publication(scope, "f" * 64, 90, scope.nav_date - timedelta(days=1))
        changed_members = (replace(prior.members[0], source="other-vendor"),) + prior.members[1:]
        for candidate in (
            replace(prior, pool_id="other-pool"),
            replace(prior, pool_hash="0" * 64),
            replace(prior, etf_hash="0" * 64),
            replace(
                prior,
                members=changed_members,
                members_hash=nav_publication_members_hash(changed_members),
            ),
        ):
            before = NavPointer(candidate, identifier(91))
            after = NavPointer(activation.target, activation.operation_id)
            head = NavPointerHead(
                after,
                NavTransition(activation.action, activation.operation_id, before, after),
                "d" * 64,
            )
            rollback = NavExecutionRequest(
                NavExecutionAction.ROLLBACK, identifier(102), after, candidate
            )
            with (
                self.subTest(candidate=candidate.publication_id),
                self.assertRaises(NavExecutionError),
            ):
                validate_nav_execution(*for_request(values, rollback, head))

    def test_two_exclusion_labels_cannot_hide_one_physical_database(self):
        values = fixture()
        binding, lease = values[2], values[5]
        market, read_only = binding.excluded
        duplicated = replace(
            binding, excluded=(market, replace(read_only, identity=market.identity))
        )
        duplicated = replace(duplicated, binding_hash=nav_database_binding_hash(duplicated))
        lease = replace(lease, database_binding_hash=duplicated.binding_hash)
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(*rebound(values, binding=duplicated, lease=lease))

    def test_each_independent_proof_is_required(self):
        values = fixture()
        verifier = values[-1]
        for missing in (
            "group",
            "database",
            "pool",
            "connection",
            "lease",
            "clock",
            "head",
            "publication",
            "meter",
        ):
            verifier.denied = {missing}
            with self.subTest(missing=missing), self.assertRaises(NavExecutionError):
                validate_nav_execution(*values)

    def test_activation_and_first_withdrawal_keep_empty_epoch(self):
        values = fixture()
        result = validate_nav_execution(*values)
        request = values[7]
        self.assertEqual(result.after, NavPointer(request.target, request.operation_id))
        edge = NavTransition(request.action, request.operation_id, request.expected, result.after)
        head = NavPointerHead(result.after, edge, "d" * 64)
        rollback = NavExecutionRequest(
            NavExecutionAction.ROLLBACK, identifier(102), result.after, None
        )
        withdrawn = validate_nav_execution(*for_request(values, rollback, head))
        self.assertEqual(withdrawn.after, NavPointer(None, identifier(102)))
        self.assertEqual(withdrawn.charged_nav_count, 0)
        stale = replace(request, expected=NavPointer(None, None))
        next_head = NavPointerHead(
            withdrawn.after,
            NavTransition(
                rollback.action, rollback.operation_id, rollback.expected, withdrawn.after
            ),
            "e" * 64,
        )
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(*for_request(values, stale, next_head))

    def test_only_exact_previous_publication_can_be_restored(self):
        values = fixture()
        scope, group, _, _, _, _, _, activation, _, _, _ = values
        prior = publication(scope, "f" * 64, 90, scope.nav_date - timedelta(days=1))
        before = NavPointer(prior, identifier(91))
        current = NavPointer(activation.target, activation.operation_id)
        head = NavPointerHead(
            current,
            NavTransition(activation.action, activation.operation_id, before, current),
            "d" * 64,
        )
        rollback = NavExecutionRequest(NavExecutionAction.ROLLBACK, identifier(102), current, prior)
        result = validate_nav_execution(*for_request(values, rollback, head))
        self.assertEqual(result.after, NavPointer(prior, identifier(102)))
        for target in (
            None,
            replace(prior, publication_hash="0" * 64),
            replace(prior, members=prior.members[:-1]),
        ):
            with self.assertRaises(NavExecutionError):
                validate_nav_execution(*for_request(values, replace(rollback, target=target), head))
        after = NavPointer(prior, rollback.operation_id)
        rolled_head = NavPointerHead(
            after, NavTransition(rollback.action, rollback.operation_id, current, after), "e" * 64
        )
        repeated = NavExecutionRequest(NavExecutionAction.ROLLBACK, identifier(103), after, None)
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(*for_request(values, repeated, rolled_head))

    def test_rehashed_member_substitution_needs_independent_group_verification(self):
        values = fixture()
        request, verifier = values[7], values[-1]
        original = request.target
        changed_members = (
            replace(original.members[0], fact_content_hash="0" * 64),
        ) + original.members[1:]
        changed = replace(
            original,
            members=changed_members,
            members_hash=nav_publication_members_hash(changed_members),
        )
        verifier.verify_publication = (
            lambda scope, group, binding, conn, pub, state: pub == original
        )
        meter = values[8]
        changed_keys = (replace(meter.nav_keys[0], fact_content_hash="0" * 64),) + meter.nav_keys[
            1:
        ]
        rebound_values = for_request(values, replace(request, target=changed), values[6])
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(
                *rebound(rebound_values, meter=replace(meter, nav_keys=changed_keys))
            )

    def test_wrong_database_role_lease_and_transaction_fail_closed(self):
        values = fixture()
        binding, conn, actor, lease, request, now = (values[i] for i in (2, 3, 4, 5, 7, 9))
        wrong = replace(binding.target, database_oid=43)
        for change in (
            {"binding": replace(binding, target=wrong)},
            {"connection": replace(conn, database=wrong)},
            {"connection": replace(conn, current_role="ordinary")},
            {"connection": replace(conn, transaction_id="other-tx")},
            {"connection": replace(conn, role=replace(conn.role, direct_write=True))},
            {"connection": replace(conn, role=replace(conn.role, controlled_writer=False))},
            {"connection": replace(conn, role=replace(conn.role, superuser=True))},
            {"connection": replace(conn, role=replace(conn.role, privileged_membership=True))},
            {"connection": replace(conn, role=replace(conn.role, owns_objects=True))},
            {"connection": replace(conn, excluded_access_denied=False)},
            {"connection": replace(conn, isolated_routing=False)},
            {"connection": replace(conn, local_cache=False)},
            {"connection": replace(conn, outer_transaction=False)},
            {"connection": replace(conn, read_write=False)},
            {"connection": replace(conn, writer_generation=2)},
            {"lease": replace(lease, valid_until=now)},
            {"lease": replace(lease, actor=replace(actor, owner_id="other"))},
            {"lease": replace(lease, request_hash="0" * 64)},
            {"request": replace(request, operation_id=identifier(999))},
        ):
            with self.subTest(change=tuple(change)), self.assertRaises(NavExecutionError):
                validate_nav_execution(*rebound(values, **change))

    def test_missing_trust_scope_and_meter_cannot_qualify(self):
        values = fixture()
        _, group, binding, _, _, _, _, _, meter, _, verifier = values
        verifier.allowed = False
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(*values)
        verifier.allowed = True
        for change in (
            {"group": replace(group, physical_request_count=21)},
            {"binding": replace(binding, excluded=())},
            {"meter": replace(meter, nav_keys=meter.nav_keys[:-1])},
            {"meter": replace(meter, quote_count=25)},
            {"meter": replace(meter, valuation_count=15)},
            {"meter": replace(meter, q3_total_count=141)},
        ):
            with self.subTest(change=tuple(change)), self.assertRaises(NavExecutionError):
                validate_nav_execution(*rebound(values, **change))
        for q3 in (0, 140):
            validate_nav_execution(*rebound(values, meter=replace(meter, q3_total_count=q3)))

    def test_cross_day_rollback_never_recredits_the_current_day(self):
        values = fixture()
        activation = values[7]
        current = NavPointer(activation.target, activation.operation_id)
        head = NavPointerHead(
            current,
            NavTransition(activation.action, activation.operation_id, activation.expected, current),
            "d" * 64,
        )
        rollback = NavExecutionRequest(NavExecutionAction.ROLLBACK, identifier(102), current, None)
        bound = for_request(values, rollback, head)
        next_day = bound[9] + timedelta(days=1)
        lease = replace(
            bound[5],
            checked_at=next_day - timedelta(seconds=3),
            acquired_at=next_day - timedelta(seconds=2),
            valid_until=next_day + timedelta(minutes=1),
        )
        conn = replace(
            bound[3],
            observed_at=next_day - timedelta(seconds=1),
            lease_hash=nav_execution_lease_hash(lease),
        )
        result = validate_nav_execution(*rebound(bound, now=next_day, lease=lease, connection=conn))
        self.assertEqual(result.charged_nav_count, 0)
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(*rebound(bound, meter=replace(bound[8], charged_nav_count=1)))
        with self.assertRaises(NavExecutionError):
            validate_nav_execution(
                *rebound(
                    values,
                    now=next_day,
                    connection=conn,
                    lease=replace(
                        values[5],
                        checked_at=lease.checked_at,
                        acquired_at=lease.acquired_at,
                        valid_until=lease.valid_until,
                    ),
                )
            )


if __name__ == "__main__":
    unittest.main()

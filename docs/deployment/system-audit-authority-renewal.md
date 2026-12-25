# System Audit authority renewal

The production scheduler may remain enabled while protected tasks are blocked.
Every Data Center writer performs a current actor/scope preflight before a
provider call or database write.  Renewal must therefore create a new,
append-only actor source and owner/tenant authority successor before the Audit
runtime can be enabled.

The renewal command is now connected to a fifteen-minute Celery guard:
`apps.audit.application.tasks.system_audit_authority_renewal_guard_task`.  The
guard checks the configured lease before protected work reaches the provider.
When the remaining window is within six hours it executes the request at
`AGOM_SYSTEM_AUDIT_RENEWAL_REQUEST_PATH`; the request is still parsed by the
strict command below and is protected by profile/source predecessor hashes.
Without that server-supplied request, or when the runtime is explicitly
`off`, the guard records a critical operational alert and returns `blocked`.
It never extends a row in place or manufactures an approval.

The guard samples the server clock on both sides of the lease read. A clock
regression or an invalid second observation blocks execution. At the second
observation a lease above six hours is healthy, exactly six hours is in scope
and a nonpositive balance requires reapproval. Any reported seconds_remaining
describes the original lease at this observation. It cannot establish the
remaining validity of a successor.

One confirmed execute receipt counts one authority_bundle. Actor, scope,
selector, expiry and the activated profile must agree with the command
response contract. Task Monitor receives the stable blocked_reason as well as
the guard's block_reason_code. A rejection before commit can report zero
writes. On a transaction exit error, lost response or ambiguous receipt,
the guard reports counts_unavailable. On a transaction exit error both
renewal and recovery commands report null for authority_persisted and
runtime_enabled. Older commands can return false even after a commit.
Treat an unconfirmed outcome as unresolved and stop. Reopen the request,
sources and activated profile from an independent backend and verify their
earliest deadline before allowing any further action. A worker completion
status or an alert alone cannot resolve a commit. Never resend to probe it.

The VPS compose contract passes the request path to both the web process and
the default Celery worker.  Its fail-closed default is
`/app/var/system-audit-authority-renewal.json`, backed by the persistent
`var_data` volume, so a code/image replacement does not silently remove the
configured renewal channel.  A missing file still produces
`renewal_request_not_found`; deployment must place only a reviewed,
non-secret request envelope at that path.

The supported entry point is:

```text
python manage.py renew_system_audit_authority --input <renewal.json>
python manage.py renew_system_audit_authority --input <renewal.json> --execute
```

The command is dry-run by default.  Its JSON envelope contains only
server-issued selectors, hashes, timestamps, the owner/policy scope, and
hash-bound Config Center predecessor values.  It must not contain passwords,
session keys, API tokens, or provider secrets.  The actor capture selectors
must refer to fresh raw authentication, User, and RBAC sources already
published by the authenticated Account authority publisher.

Both dry-run and execute read the Authority V3 successor slot and current head
before actor capture.  An occupied successor identity returns
`authority_renewal_envelope_consumed`; a missing or changed predecessor returns
`authority_renewal_predecessor_changed`.  The scheduled adapter keeps these
stable codes and the guard emits a critical alert without forwarding dynamic
diagnostics.

Execution performs the following steps in one PostgreSQL transaction:

1. capture the fresh actor authority source;
2. append the owner/tenant Authority V3 successor with predecessor CAS;
3. revalidate the actor/scope identity and minimum validity window;
4. publish a Config Center successor with `mode=required`, `outbox_enabled=true`,
   and the exact V3 selector
5. read the server clock again after activation returns and validate the
   remaining window before leaving the command transaction.

The active profile and snapshot IDs, versions, and hashes are mandatory for
execution.  A changed predecessor, expired upstream source, missing Evidence
V5, or insufficient validity window returns a stable `blocked` result and
rolls back the authority writes.  Existing authority rows are never extended
or edited in place.

Both execute paths require an independent transaction on the default database.
Run them outside any caller-managed transaction, with autocommit enabled and
an idle PostgreSQL connection. A pending rollback prevents a success result.
Both commands compare the server clock used for the identity preflight
with the clock before capture and check again when capture returns.
If profile activation waits for a lock, its recorded timestamp can precede
the wait. Both commands recheck the original expiry against a fresh server
clock after activation. A backwards clock or less than the requested window
aborts the transaction. Exact equality satisfies this check. Workloads may
require more time under their own rules.

For both commands, the minimum window and the returned `authority_valid_until`
use the earliest expiry of the actor, the V3 decision and its exact V5
assignment. V5 includes the subject and approval limits. After activation,
independently read the current heads, effective policy and live runtime.
Recovery requires a current actor before issuing the receipt.
It also checks the issued actor, scope and assignment against the
server clock before activation. A future record cannot authorize the switch.
The reported expiry is an upper bound. Revocation can end access earlier.
The final check precedes commit. Verify the actual remaining time independently
from a separate connection after commit, including the active V5 assignment.
The scheduled guard measures `seconds_remaining` on the previous lease before
renewal. Do not use it as evidence of the new window. If commit acknowledgement
is missing, reconcile the durable heads and configuration before any further action.

When Evidence V5 itself has expired, use the recovery entry point:

```text
python manage.py recover_system_audit_authority --input <recovery.json>
python manage.py recover_system_audit_authority --input <recovery.json> --execute
```

Recovery is also dry-run by default and uses the renewal envelope plus fresh
receipt, subject, Evidence V5, and Authority V3 identities.  Both dry-run and
execute read the exact predecessor and check all four target identities before
actor capture or any write.  A fully occupied envelope returns
`block_reason_code=recovery_envelope_consumed`; a partial or incompatible
identity collision returns `recovery_identity_conflict`.  These results are
secret-free and do not capture an actor or change state.  Use fresh successor
identities for a new recovery attempt; the preflight never manufactures or
reuses approval evidence.

Execution checks the selected predecessor's V5 expiry against the server
clock before actor capture. A still-valid assignment blocks recovery even
when all four successor slots are free. A dry-run `noop` only confirms
request and identity checks. It cannot authorize early recovery.

After the preflight passes, recovery appends a new provenance receipt and
Evidence V5 successor, issues a fresh Authority V3 root against that successor,
and activates the runtime in the same PostgreSQL transaction.  Evidence roots
keep their original canonical hashes; successors bind the exact predecessor
content hash.  Repository CAS requires both account and underlying mappings to
name the same head, so history cannot be overwritten, forked, or backfilled.  A
failed profile activation rolls the entire recovery back.  The scheduled
renewal adapter preserves the recovery blocker codes and the guard raises a
critical alert with the stable code while redacting dynamic diagnostics.

The periodic guard continues to use ordinary Authority V3 renewal while the
Evidence V5 lease is current.  Operators must run recovery only after that
assignment lease has expired; it does not weaken actor, policy, physical-row,
profile, or source-freshness validation.

After a successful execution, run the read-only Audit/Data Center preflight,
then one bounded full-market publication.  Count the run as restored only when
the business outcome is `success`, `stored` is positive, the Audit outbox and
delivery receipts are present, and the Alpha page no longer reports the
authority blocker.  Observe two natural scheduler cycles before promoting the
runtime as recovered.  Financial Publication/source-time blockers remain an
independent gate.

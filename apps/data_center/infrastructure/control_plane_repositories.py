"""Django repositories for the Data Center ingestion control plane."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import TypeVar
from uuid import UUID, uuid4

from django.db import IntegrityError, models, transaction
from django.db.models import Q

from apps.data_center.application.publication_utils import member_reference, publication_hash
from apps.data_center.application.sync_identity import SyncExecutionIdentity
from apps.data_center.domain.control_plane import (
    CanonicalPublication,
    PublicationMember,
    PublicationRollback,
    PublicationState,
    QuarantineRecord,
    SyncBatch,
    SyncCheckpoint,
    SyncRun,
)
from apps.data_center.domain.publication_evidence import validate_publication_evidence
from apps.data_center.domain.publication_snapshot_policy import (
    validate_publication_snapshot_policy,
)

from .fact_and_operational_models import (
    _activate_sync_identity_uow,
    _claim_sync_identity_insert,
)
from .instrument_reference_capture_write_guard import (
    ensure_generic_run_write_allowed,
    guarded_generic_batch_write,
    guarded_generic_checkpoint_write,
    lock_run_rows,
)
from .market_structure_snapshot import MARKET_STRUCTURE_DATASET
from .models import (
    QuarantineRecordModel,
    SyncBatchModel,
    SyncCheckpointModel,
    SyncExecutionIdentityModel,
    SyncRunModel,
)
from .publication_member_store import (
    add_immutable_publication_member,
    publication_fact_content_hashes,
)
from .publication_models import (
    CanonicalPublicationModel,
    CanonicalPublicationPointerModel,
    CoverageSnapshotModel,
    PublicationMemberModel,
    PublicationRollbackModel,
)
from .publication_policy_repository import PublicationPolicyRepository
from .sync_item_attempt_repository import SyncItemAttemptRepository


def _uuid(value: str) -> UUID:
    """Convert a domain identifier to a Django UUID."""

    return UUID(value)


ModelT = TypeVar("ModelT", bound=models.Model)


def _identity_checked_update_or_create(
    model_class: type[ModelT],
    *,
    lookup: Mapping[str, object],
    identity: Mapping[str, object],
    defaults: Mapping[str, object],
    label: str,
) -> tuple[ModelT, bool]:
    """Upsert mutable state without allowing stable identities to be reused.

    ``update_or_create`` is convenient for retries but, by itself, will also
    overwrite identity columns when a caller reuses an idempotency key with a
    different run/batch/checkpoint.  This helper preflights the identity and
    keeps the check inside a transaction; the integrity-error path repeats the
    check after a concurrent insert before applying mutable state.
    """

    manager = model_class._default_manager
    # Both the lookup key and the explicit identity fields are immutable.  A
    # primary-key collision can occur before the natural-key lookup matches
    # (for example, a checkpoint id reused for another cursor), so retain the
    # complete stable identity for the post-race conflict check.
    stable_identity = {**lookup, **identity}
    with transaction.atomic():
        existing = manager.select_for_update().filter(**lookup).first()
        if existing is None:
            try:
                # Keep the expected uniqueness race in a savepoint so the
                # outer transaction remains usable for the identity recheck.
                with transaction.atomic():
                    return manager.create(**lookup, **defaults), True
            except IntegrityError:
                existing = manager.select_for_update().filter(**lookup).first()
                if existing is None:
                    primary_field = model_class._meta.pk.name
                    if primary_field in stable_identity:
                        existing = (
                            manager.select_for_update()
                            .filter(**{primary_field: stable_identity[primary_field]})
                            .first()
                        )
                if existing is None:
                    raise
        _assert_identity_matches(existing, identity=stable_identity, label=label)
        for field_name, value in defaults.items():
            setattr(existing, field_name, value)
        existing.save()
        return existing, False


def _assert_identity_matches(
    model: models.Model,
    *,
    identity: Mapping[str, object],
    label: str,
) -> None:
    """Reject a stable-key retry whose immutable identity differs."""

    for field_name, expected in identity.items():
        if getattr(model, field_name) != expected:
            raise ValueError(f"{label} identity conflict for {field_name}")


class SyncRunRepository:
    """Persist and query business-level sync runs."""

    def save(self, run: SyncRun) -> SyncRun:
        """Create or replace one non-capture run by its immutable identifier."""

        run_id = _uuid(run.run_id)
        with transaction.atomic():
            lock_run_rows((run_id,))
            ensure_generic_run_write_allowed(run_id, run.trigger)
            identity = {
                "dataset_key": run.dataset_key,
                "trigger": run.trigger,
                "provider_name": run.provider_name,
                "contract_version": run.contract_version,
                "config_snapshot_hash": run.config_snapshot_hash,
            }
            defaults = {
                **identity,
                "status": run.status.value,
                "outcome": run.outcome,
                "requested": run.requested,
                "fetched": run.fetched,
                "validated": run.validated,
                "quarantined": run.quarantined,
                "succeeded": run.succeeded,
                "failed": run.failed,
                "stored": run.stored,
                "published": run.published,
                "unchanged": run.unchanged,
                "started_at": run.started_at,
                "finished_at": run.finished_at,
                "error_code": run.error_code,
                "error_message": run.error_message,
            }
            model, _ = _identity_checked_update_or_create(
                SyncRunModel,
                lookup={"run_id": run_id},
                identity=identity,
                defaults=defaults,
                label="sync run",
            )
            return model.to_domain()

    def get(self, run_id: str) -> SyncRun | None:
        """Return one run or ``None`` when it does not exist."""

        model = SyncRunModel._default_manager.filter(run_id=_uuid(run_id)).first()
        return model.to_domain() if model is not None else None

    def list_recent(self, *, dataset_key: str | None = None, limit: int = 100) -> list[SyncRun]:
        """Return bounded newest runs for operational views."""

        queryset = SyncRunModel._default_manager.all()
        if dataset_key:
            queryset = queryset.filter(dataset_key=dataset_key)
        return [model.to_domain() for model in queryset.order_by("-started_at")[:limit]]


class SyncBatchRepository:
    """Idempotent persistence for bounded sync batches."""

    def save(self, batch: SyncBatch) -> SyncBatch:
        """Upsert one ordinary batch after locking run parents before batch rows."""

        batch_id = _uuid(batch.batch_id)
        run_id = _uuid(batch.run_id)
        with guarded_generic_batch_write(
            batch_id=batch_id,
            run_id=run_id,
            idempotency_key=batch.idempotency_key,
        ):
            identity = {
                "batch_id": batch_id,
                "run_id": run_id,
                "dataset_key": batch.dataset_key,
                "provider_name": batch.provider_name,
            }
            defaults = {
                **identity,
                "state": batch.state.value,
                "requested": batch.requested,
                "fetched": batch.fetched,
                "validated": batch.validated,
                "quarantined": batch.quarantined,
                "succeeded": batch.succeeded,
                "failed": batch.failed,
                "stored": batch.stored,
                "published": batch.published,
                "window_start": batch.window_start,
                "window_end": batch.window_end,
                "started_at": batch.started_at,
                "finished_at": batch.finished_at,
                "error_code": batch.error_code,
                "error_message": batch.error_message,
            }
            model, _ = _identity_checked_update_or_create(
                SyncBatchModel,
                lookup={"idempotency_key": batch.idempotency_key},
                identity=identity,
                defaults=defaults,
                label="sync batch",
            )
            return model.to_domain()

    def get_by_idempotency_key(self, idempotency_key: str) -> SyncBatch | None:
        """Return an existing batch for retry/resume handling."""

        model = SyncBatchModel._default_manager.filter(idempotency_key=idempotency_key).first()
        return model.to_domain() if model is not None else None

    def list_for_run(self, run_id: str) -> list[SyncBatch]:
        """Return all bounded batches for one run."""

        return [
            model.to_domain()
            for model in SyncBatchModel._default_manager.filter(run_id=_uuid(run_id)).order_by(
                "created_at"
            )
        ]


class SyncExecutionIdentityRepository:
    """Persist complete server-issued sync execution identities."""

    @property
    def unit_of_work_key(self) -> str:
        """Return the fixed transaction identity used by this repository."""

        return "django:default"

    def persist(self, identity: SyncExecutionIdentity) -> SyncExecutionIdentity:
        """Idempotently persist an identity without generating any field."""

        if not isinstance(identity, SyncExecutionIdentity):
            raise TypeError("identity must be a SyncExecutionIdentity")
        run_uuid = _uuid(identity.run_id)
        ingested_run_uuid = _uuid(identity.ingested_run_id)
        batch_uuid = _uuid(identity.batch_id)
        expected_values: dict[str, object] = {
            "identity_hash": identity.identity_hash,
            "run_id": run_uuid,
            "ingested_run_id": ingested_run_uuid,
            "batch_id": batch_uuid,
            "dataset_key": identity.dataset_key,
            "provider_name": identity.provider_name,
        }
        # Keep the insert in a repository-owned savepoint so a uniqueness
        # conflict cannot poison a caller's surrounding UOW.
        with transaction.atomic():
            with _activate_sync_identity_uow() as token:
                with _claim_sync_identity_insert(
                    token=token,
                    model_type=SyncExecutionIdentityModel,
                    expected_values=expected_values,
                ):
                    model, _ = SyncExecutionIdentityModel._default_manager.get_or_create(
                        identity_hash=identity.identity_hash,
                        defaults={
                            "run_id": run_uuid,
                            "ingested_run_id": ingested_run_uuid,
                            "batch_id": batch_uuid,
                            "dataset_key": identity.dataset_key,
                            "provider_name": identity.provider_name,
                        },
                    )
        persisted = model.to_identity()
        if persisted != identity:
            raise ValueError("sync execution identity collision or tampered row")
        return persisted

    def get_by_identity_hash(self, identity_hash: str) -> SyncExecutionIdentity | None:
        """Return one validated identity by its canonical hash."""

        if (
            not isinstance(identity_hash, str)
            or len(identity_hash) != 64
            or any(character not in "0123456789abcdef" for character in identity_hash)
        ):
            raise ValueError("identity_hash must be a lowercase sha256 digest")
        model = SyncExecutionIdentityModel._default_manager.filter(
            identity_hash=identity_hash
        ).first()
        return model.to_identity() if model is not None else None


class SyncCheckpointRepository:
    """Durable cursor repository used by resumable sync tasks."""

    def save(self, checkpoint: SyncCheckpoint) -> SyncCheckpoint:
        """Upsert one ordinary checkpoint after run and batch namespace checks."""

        run_id = _uuid(checkpoint.run_id)
        batch_id = _uuid(checkpoint.batch_id)
        checkpoint_id = _uuid(checkpoint.checkpoint_id)
        with guarded_generic_checkpoint_write(
            run_id=run_id,
            batch_id=batch_id,
            checkpoint_id=checkpoint_id,
            cursor_name=checkpoint.cursor_name,
        ):
            identity = {"checkpoint_id": checkpoint_id, "run_id": run_id}
            defaults = {
                **identity,
                "state": checkpoint.state.value,
                "processed": checkpoint.processed,
                "failed": checkpoint.failed,
                "recorded_at": checkpoint.recorded_at,
                "error_code": checkpoint.error_code,
            }
            model, _ = _identity_checked_update_or_create(
                SyncCheckpointModel,
                lookup={
                    "batch_id": batch_id,
                    "cursor_name": checkpoint.cursor_name,
                    "cursor_value": checkpoint.cursor_value,
                },
                identity=identity,
                defaults=defaults,
                label="sync checkpoint",
            )
            return model.to_domain()

    def latest_for_batch(self, batch_id: str) -> SyncCheckpoint | None:
        """Return the newest checkpoint for a batch."""

        model = (
            SyncCheckpointModel._default_manager.filter(batch_id=_uuid(batch_id))
            .order_by("-recorded_at")
            .first()
        )
        return model.to_domain() if model is not None else None


class QuarantineRepository:
    """Append-only rejected-payload repository."""

    def add(self, record: QuarantineRecord) -> QuarantineRecord:
        """Persist one quarantine record without overwriting prior evidence."""

        model = QuarantineRecordModel._default_manager.create(
            quarantine_id=_uuid(record.quarantine_id),
            dataset_key=record.dataset_key,
            provider_name=record.provider_name,
            natural_key=record.natural_key,
            reason_code=record.reason_code,
            reason=record.reason,
            payload_hash=record.payload_hash,
            schema_fingerprint=record.schema_fingerprint,
            payload=record.payload,
            observed_at=record.observed_at,
            run_id=_uuid(record.run_id) if record.run_id else None,
            batch_id=_uuid(record.batch_id) if record.batch_id else None,
            resolution=record.resolution.value,
            quarantined_at=record.quarantined_at,
            resolved_at=record.resolved_at,
            resolved_by=record.resolved_by,
        )
        return model.to_domain()

    def list_open(
        self, *, dataset_key: str | None = None, limit: int = 100
    ) -> list[QuarantineRecord]:
        """Return open quarantine records for operator remediation."""

        queryset = QuarantineRecordModel._default_manager.filter(resolution="open")
        if dataset_key:
            queryset = queryset.filter(dataset_key=dataset_key)
        return [model.to_domain() for model in queryset.order_by("-quarantined_at")[:limit]]


class CanonicalPublicationRepository:
    """Persist publication decisions and selected fact references."""

    @property
    def unit_of_work_key(self) -> str:
        """Return the fixed transaction identity used by this repository."""

        return "django:default"

    @transaction.atomic
    def save(self, publication: CanonicalPublication) -> CanonicalPublication:
        """Save a publication and its immutable coverage snapshot atomically.

        A published row is never written without its selected member set.  The
        staged ``publish_with_members`` path writes candidates first and only
        calls this method after the member count has been verified.
        """

        if publication.dataset_key == "equity.price.limit":
            raise ValueError("Price-limit publications require their dedicated reference writer")
        if publication.policy_version.startswith("p2:"):
            if publication.state is PublicationState.PUBLISHED:
                members = tuple(self.list_members(publication.publication_id))
                self._validate_publish_batch(publication, members)
                self._validate_versioned_publication(publication, members, lock_rows=True)
            else:
                self._validate_versioned_candidate_metadata(publication, members=None)
            self._assert_versioned_publication_identity(publication)
        elif publication.state is PublicationState.PUBLISHED:
            persisted_count = PublicationMemberModel._default_manager.filter(
                publication_id=_uuid(publication.publication_id)
            ).count()
            if persisted_count != publication.member_count:
                raise ValueError("Published publication requires a complete persisted member set")
        return self._save_unchecked(publication)

    @transaction.atomic
    def save_candidate_with_members(
        self,
        publication: CanonicalPublication,
        members: tuple[PublicationMember, ...],
    ) -> CanonicalPublication:
        """Save candidate metadata using its selected members for policy checks."""

        if publication.state is not PublicationState.CANDIDATE:
            raise ValueError("save_candidate_with_members() requires a CANDIDATE publication")
        self._validate_member_snapshot(publication, members)
        if publication.policy_version.startswith("p2:"):
            self._validate_versioned_candidate_metadata(publication, members=members)
            self._assert_versioned_publication_identity(publication)
        return self._save_unchecked(publication)

    @staticmethod
    def _validate_versioned_candidate_metadata(
        publication: CanonicalPublication,
        *,
        members: tuple[PublicationMember, ...] | None,
    ) -> None:
        """Validate active policy and snapshot metadata before candidate persistence."""

        policy = PublicationPolicyRepository().get_locked_active(publication.dataset_key)
        if policy is None or policy.identity != publication.policy_version:
            raise ValueError("Publication active policy changed before publication commit")
        validate_publication_snapshot_policy(policy, publication, members=members)

    @transaction.atomic
    def _save_unchecked(self, publication: CanonicalPublication) -> CanonicalPublication:
        """Persist a candidate or a publication after caller-side checks."""

        if publication.dataset_key == "equity.price.limit":
            raise ValueError("Price-limit publications require their dedicated reference writer")
        if publication.dataset_key == MARKET_STRUCTURE_DATASET:
            raise ValueError("R2 publication requires audited candidate activation")
        model, _ = CanonicalPublicationModel._default_manager.update_or_create(
            publication_id=_uuid(publication.publication_id),
            defaults={
                "dataset_key": publication.dataset_key,
                "publication_key": publication.publication_key,
                "policy_version": publication.policy_version,
                "state": publication.state.value,
                "selected_source": publication.selected_source,
                "publication_hash": publication.publication_hash,
                "member_count": publication.member_count,
                "conflict_count": publication.conflict_count,
                "coverage_requested_count": publication.coverage.requested_count,
                "coverage_eligible_count": publication.coverage.eligible_count,
                "coverage_selected_count": publication.coverage.selected_count,
                "coverage_missing_count": publication.coverage.missing_count,
                "coverage_conflict_count": publication.coverage.conflict_count,
                "as_of": publication.as_of,
                "published_at": publication.published_at,
                "superseded_at": publication.superseded_at,
                "reinstated_at": publication.reinstated_at,
                "must_not_use_for_decision": publication.must_not_use_for_decision,
                "blocked_reason": publication.blocked_reason,
                "created_by": publication.created_by,
                "run_id": _uuid(publication.run_id) if publication.run_id else None,
                "scope_blocks": [block.to_dict() for block in publication.scope_blocks],
            },
        )
        coverage_id = _uuid(publication.coverage.coverage_id)
        generated_at = publication.coverage.generated_at
        if publication.policy_version.startswith("p2:"):
            existing_coverage = CoverageSnapshotModel._default_manager.filter(
                publication_id=model.publication_id
            ).first()
            if existing_coverage is not None:
                # ``CanonicalPublicationModel.to_domain`` normalizes the
                # coverage id/time for reads.  Preserve the stored p2 row on
                # an exact replay so that this read normalization cannot
                # rewrite immutable coverage provenance.
                coverage_id = existing_coverage.coverage_id
                generated_at = existing_coverage.generated_at
        CoverageSnapshotModel._default_manager.update_or_create(
            publication_id=model.publication_id,
            defaults={
                "coverage_id": coverage_id,
                "requested_count": publication.coverage.requested_count,
                "eligible_count": publication.coverage.eligible_count,
                "selected_count": publication.coverage.selected_count,
                "missing_count": publication.coverage.missing_count,
                "conflict_count": publication.coverage.conflict_count,
                "generated_at": generated_at,
            },
        )
        return model.to_domain()

    @transaction.atomic
    def publish(self, publication: CanonicalPublication) -> CanonicalPublication:
        """Publish one candidate and supersede the previous scope version."""

        if publication.state is not PublicationState.PUBLISHED:
            raise ValueError("publish() requires a PUBLISHED publication")
        now = publication.published_at
        if now is None:
            raise ValueError("Published publication requires published_at")
        if publication.as_of is None:
            raise ValueError("Published publication requires an explicit as_of boundary")
        if publication.as_of > now:
            raise ValueError("Publication as_of cannot be later than published_at")
        if publication.policy_version.startswith("p2:"):
            members = tuple(self.list_members(publication.publication_id))
            self._validate_versioned_publication(publication, members, lock_rows=True)
            self._assert_versioned_publication_identity(publication)
        self._ensure_publish_time_is_monotonic(publication)
        if publication.coverage.publication_id != publication.publication_id:
            raise ValueError("Publication coverage must reference the same publication")
        if publication.coverage.selected_count != publication.member_count:
            raise ValueError("Publication member_count must match selected coverage count")
        persisted_count = PublicationMemberModel._default_manager.filter(
            publication_id=_uuid(publication.publication_id)
        ).count()
        if persisted_count != publication.member_count:
            raise ValueError("Published publication requires a complete persisted member set")
        persisted_members = list(
            PublicationMemberModel._default_manager.filter(
                publication_id=_uuid(publication.publication_id)
            ).values("member_id", "fact_table", "fact_pk", "observed_at")
        )
        if any(
            row["observed_at"] is None or row["observed_at"] > publication.as_of
            for row in persisted_members
        ):
            raise ValueError("Published publication members exceed publication as_of")
        if len({row["member_id"] for row in persisted_members}) != persisted_count:
            raise ValueError("Published publication members must have unique member_id values")
        if (
            len({(row["fact_table"], row["fact_pk"]) for row in persisted_members})
            != persisted_count
        ):
            raise ValueError("Published publication members must reference unique canonical facts")
        CanonicalPublicationModel._default_manager.filter(
            dataset_key=publication.dataset_key,
            publication_key=publication.publication_key,
            state=PublicationState.PUBLISHED.value,
        ).exclude(publication_id=_uuid(publication.publication_id)).update(
            state=PublicationState.SUPERSEDED.value,
            superseded_at=now,
        )
        return self._save_unchecked(publication)

    @transaction.atomic
    def publish_with_members(
        self,
        publication: CanonicalPublication,
        members: tuple[PublicationMember, ...],
    ) -> CanonicalPublication:
        """Atomically stage, attach, verify and publish one member snapshot.

        Facts are never exposed through the published state while members are
        being written.  Any member mismatch or persistence failure rolls back
        both the candidate and its member rows, leaving the previous
        publication untouched.
        """

        self._validate_publish_batch(publication, members)
        if publication.policy_version.startswith("p2:"):
            self._validate_versioned_publication(publication, members, lock_rows=True)
            self._assert_versioned_publication_identity(publication)
        self._ensure_publish_time_is_monotonic(publication)
        publication_id = _uuid(publication.publication_id)
        expected_keys = {member.natural_key for member in members}
        existing_keys = set(
            PublicationMemberModel._default_manager.filter(
                publication_id=publication_id
            ).values_list("natural_key", flat=True)
        )
        if existing_keys and existing_keys != expected_keys:
            raise ValueError("Existing publication members do not match requested snapshot")

        # Keep the row invisible to current readers until all members are
        # present and verified.  ``published_at``/``as_of`` remain attached to
        # the candidate for auditability but its state is not current.
        self._save_unchecked(replace(publication, state=PublicationState.CANDIDATE))
        for member in members:
            self.add_member(member)

        persisted_members = PublicationMemberModel._default_manager.filter(
            publication_id=publication_id
        )
        persisted_keys = set(persisted_members.values_list("natural_key", flat=True))
        persisted_count = persisted_members.count()
        if persisted_count != publication.member_count or persisted_keys != expected_keys:
            raise ValueError("Persisted publication member snapshot is incomplete")

        now = publication.published_at
        if now is None:
            raise ValueError("Published publication requires published_at")
        CanonicalPublicationModel._default_manager.filter(
            dataset_key=publication.dataset_key,
            publication_key=publication.publication_key,
            state=PublicationState.PUBLISHED.value,
        ).exclude(publication_id=publication_id).update(
            state=PublicationState.SUPERSEDED.value,
            superseded_at=now,
        )
        return self._save_unchecked(publication)

    @staticmethod
    def _validate_versioned_publication(
        publication: CanonicalPublication,
        members: tuple[PublicationMember, ...],
        *,
        lock_rows: bool,
    ) -> None:
        """Validate one p2 snapshot against its locked policy and fact rows."""

        fact_hashes = publication_fact_content_hashes(members, lock_rows=lock_rows)
        if any(
            fact_hashes.get((member.fact_table, member.fact_pk)) != member.fact_content_hash
            for member in members
        ):
            raise ValueError("Publication frozen evidence does not match its canonical facts")
        policy = PublicationPolicyRepository().get_locked_active(publication.dataset_key)
        if policy is None or policy.identity != publication.policy_version:
            raise ValueError("Publication active policy changed before publication commit")
        validate_publication_snapshot_policy(policy, publication, members=members)
        if publication.published_at is None:
            raise ValueError("Published publication requires published_at")
        validate_publication_evidence(policy, members, published_at=publication.published_at)
        references = [
            member_reference(member)
            for member in sorted(members, key=lambda item: item.natural_key)
        ]
        if (
            publication_hash(
                references,
                policy_identity=policy.identity,
                scope_blocks=publication.scope_blocks,
            )
            != publication.publication_hash
        ):
            raise ValueError("Publication versioned evidence hash mismatch")

    @staticmethod
    def _assert_versioned_publication_identity(publication: CanonicalPublication) -> None:
        """Reject p2 rewrites while allowing a byte-identical lifecycle replay."""

        publication_id = _uuid(publication.publication_id)
        existing = (
            CanonicalPublicationModel._default_manager.select_for_update()
            .filter(publication_id=publication_id)
            .first()
        )
        if existing is None:
            return
        expected = {
            "dataset_key": publication.dataset_key,
            "publication_key": publication.publication_key,
            "policy_version": publication.policy_version,
            "selected_source": publication.selected_source,
            "publication_hash": publication.publication_hash,
            "member_count": publication.member_count,
            "conflict_count": publication.conflict_count,
            "coverage_requested_count": publication.coverage.requested_count,
            "coverage_eligible_count": publication.coverage.eligible_count,
            "coverage_selected_count": publication.coverage.selected_count,
            "coverage_missing_count": publication.coverage.missing_count,
            "coverage_conflict_count": publication.coverage.conflict_count,
            "as_of": publication.as_of,
            "published_at": publication.published_at,
            "must_not_use_for_decision": publication.must_not_use_for_decision,
            "blocked_reason": publication.blocked_reason,
            "created_by": publication.created_by,
            "run_id": _uuid(publication.run_id) if publication.run_id else None,
            "scope_blocks": [block.to_dict() for block in publication.scope_blocks],
        }
        if any(getattr(existing, field_name) != value for field_name, value in expected.items()):
            raise ValueError("Versioned publication identity is immutable")

        coverage = (
            CoverageSnapshotModel._default_manager.select_for_update()
            .filter(publication_id=publication_id)
            .first()
        )
        if coverage is None:
            raise ValueError("Versioned publication coverage identity is missing")
        coverage_values = {
            "requested_count": publication.coverage.requested_count,
            "eligible_count": publication.coverage.eligible_count,
            "selected_count": publication.coverage.selected_count,
            "missing_count": publication.coverage.missing_count,
            "conflict_count": publication.coverage.conflict_count,
        }
        if any(
            getattr(coverage, field_name) != value for field_name, value in coverage_values.items()
        ):
            raise ValueError("Versioned publication identity is immutable")
        if str(publication.coverage.coverage_id) not in {
            str(coverage.coverage_id),
            str(publication_id),
        }:
            raise ValueError("Versioned publication identity is immutable")
        generated_at = publication.coverage.generated_at
        allowed_generated_at = {coverage.generated_at}
        if existing.published_at is not None:
            allowed_generated_at.add(existing.published_at)
        else:
            allowed_generated_at.add(existing.created_at)
        if generated_at not in allowed_generated_at:
            raise ValueError("Versioned publication identity is immutable")

    @staticmethod
    def _validate_publish_batch(
        publication: CanonicalPublication,
        members: tuple[PublicationMember, ...],
    ) -> None:
        """Defend the atomic writer when called outside its Application port."""

        if publication.state is not PublicationState.PUBLISHED:
            raise ValueError("publish_with_members() requires a PUBLISHED publication")
        if publication.as_of is None:
            raise ValueError("Published publication requires an explicit as_of boundary")
        if publication.published_at is None:
            raise ValueError("Published publication requires published_at")
        if publication.as_of > publication.published_at:
            raise ValueError("Publication as_of cannot be later than published_at")
        CanonicalPublicationRepository._validate_member_snapshot(publication, members)

    @staticmethod
    def _validate_member_snapshot(
        publication: CanonicalPublication,
        members: tuple[PublicationMember, ...],
    ) -> None:
        """Validate immutable member identities shared by staging and publishing."""

        if publication.coverage.publication_id != publication.publication_id:
            raise ValueError("Publication coverage must reference the same publication")
        if publication.coverage.selected_count != publication.member_count:
            raise ValueError("Publication member_count must match selected coverage count")
        if len(members) != publication.member_count:
            raise ValueError("Publication member_count does not match supplied members")
        blocked_codes = {block.asset_code.strip().upper() for block in publication.scope_blocks}
        member_codes = {member.natural_key.split(":", 1)[0].strip().upper() for member in members}
        if blocked_codes & member_codes:
            raise ValueError("Publication scope blocks cannot also be selected members")
        natural_keys = [member.natural_key for member in members]
        if len(set(natural_keys)) != len(natural_keys):
            raise ValueError("Publication members must have unique natural_key values")
        member_ids = [member.member_id for member in members]
        if len(set(member_ids)) != len(member_ids):
            raise ValueError("Publication members must have unique member_id values")
        fact_refs = [(member.fact_table, member.fact_pk) for member in members]
        if len(set(fact_refs)) != len(fact_refs):
            raise ValueError("Publication members must reference unique canonical facts")
        if publication.as_of is None:
            raise ValueError("Publication member snapshot requires an as_of boundary")
        for member in members:
            if member.dataset_key != publication.dataset_key:
                raise ValueError("Publication member dataset_key mismatch")
            if member.publication_id != publication.publication_id:
                raise ValueError("Publication member publication_id mismatch")
            if member.observed_at is None:
                raise ValueError("Publication members require observed_at")
            if member.observed_at > publication.as_of:
                raise ValueError("Publication member observed_at exceeds publication as_of")

    @staticmethod
    def _ensure_publish_time_is_monotonic(publication: CanonicalPublication) -> None:
        """Reject a late publication that would rewind the current scope.

        ``get_as_of`` relies on published/superseded timestamps forming valid
        intervals.  Superseding an already-current row with an earlier (or
        equal) ``published_at`` would make its interval end before it starts
        and could expose an out-of-order snapshot as current.  Keep this
        invariant at the repository boundary for both publication entry
        points.
        """

        published_at = publication.published_at
        if published_at is None:
            raise ValueError("Published publication requires published_at")

        active = CanonicalPublicationModel._default_manager.filter(
            dataset_key=publication.dataset_key,
            publication_key=publication.publication_key,
            state=PublicationState.PUBLISHED.value,
        ).exclude(publication_id=_uuid(publication.publication_id))
        if active.filter(published_at__isnull=True).exists():
            raise ValueError("Cannot publish while current publication has no published_at")
        latest = active.order_by("-published_at").first()
        if (
            latest is not None
            and latest.published_at is not None
            and published_at <= latest.published_at
        ):
            raise ValueError("Publication published_at must be later than current publication")

    @transaction.atomic
    def rollback(self, rollback: PublicationRollback) -> CanonicalPublication:
        """Restore a prior publication with explicit, durable operator evidence."""

        rollback_id = _uuid(rollback.rollback_id) if rollback.rollback_id else uuid4()
        existing_rollback = (
            PublicationRollbackModel._default_manager.select_for_update()
            .filter(rollback_id=rollback_id)
            .first()
        )
        if existing_rollback is not None:
            return self._replay_existing_rollback(existing_rollback, rollback)

        target_id = _uuid(rollback.target_publication_id)
        target = (
            CanonicalPublicationModel._default_manager.select_for_update()
            .filter(publication_id=target_id)
            .first()
        )
        if target is None:
            raise ValueError("Rollback target publication does not exist")
        if target.dataset_key == "equity.price.limit":
            raise ValueError("Price-limit rollback requires its dedicated reference writer")
        if target.state != PublicationState.SUPERSEDED.value:
            raise ValueError("Rollback target must be a superseded published publication")
        if target.must_not_use_for_decision:
            raise ValueError("Rollback target is blocked for decisions")
        if not target.selected_source or not target.publication_hash:
            raise ValueError("Rollback target is missing publication evidence")
        if target.published_at is None or target.as_of is None:
            raise ValueError("Rollback target is missing publication time evidence")
        if target.as_of > target.published_at:
            raise ValueError("Rollback target has inconsistent publication time evidence")
        if target.superseded_at is None or target.superseded_at < target.published_at:
            raise ValueError("Rollback target has inconsistent supersede time evidence")
        self._ensure_persisted_member_evidence(target)

        scope = CanonicalPublicationModel._default_manager.filter(
            dataset_key=target.dataset_key,
            publication_key=target.publication_key,
        )
        current_rows = list(
            scope.select_for_update()
            .filter(state=PublicationState.PUBLISHED.value)
            .exclude(publication_id=target_id)
            .order_by("-published_at")
        )
        if len(current_rows) != 1:
            raise ValueError("Rollback requires exactly one current published publication")
        current = current_rows[0]
        if current.published_at is None or current.as_of is None:
            raise ValueError("Current publication is missing publication time evidence")
        if current.as_of > current.published_at:
            raise ValueError("Current publication has inconsistent publication time evidence")
        if rollback.observed_at <= current.published_at:
            raise ValueError("Rollback observed_at must be later than current published_at")
        if rollback.observed_at < target.published_at:
            raise ValueError("Rollback observed_at cannot precede target published_at")

        CanonicalPublicationModel._default_manager.filter(
            publication_id=current.publication_id,
        ).update(
            state=PublicationState.SUPERSEDED.value,
            superseded_at=rollback.observed_at,
        )
        CanonicalPublicationModel._default_manager.filter(
            publication_id=target_id,
        ).update(
            state=PublicationState.PUBLISHED.value,
            reinstated_at=rollback.observed_at,
        )
        PublicationRollbackModel._default_manager.create(
            rollback_id=rollback_id,
            target_publication_id=target.publication_id,
            previous_publication_id=current.publication_id,
            dataset_key=target.dataset_key,
            publication_key=target.publication_key,
            reason=rollback.reason,
            operator=rollback.operator,
            observed_at=rollback.observed_at,
        )
        restored = CanonicalPublicationModel._default_manager.get(publication_id=target_id)
        return restored.to_domain()

    @staticmethod
    def _replay_existing_rollback(
        persisted: PublicationRollbackModel,
        requested: PublicationRollback,
    ) -> CanonicalPublication:
        """Replay only an exact rollback whose resulting state is still current."""

        if (
            str(persisted.target_publication_id) != requested.target_publication_id
            or persisted.reason != requested.reason
            or persisted.operator != requested.operator
            or persisted.observed_at != requested.observed_at
            or (
                requested.previous_publication_id
                and str(persisted.previous_publication_id) != requested.previous_publication_id
            )
        ):
            raise ValueError("publication rollback identity already contains different evidence")
        target = (
            CanonicalPublicationModel._default_manager.select_for_update()
            .filter(publication_id=persisted.target_publication_id)
            .first()
        )
        previous = (
            CanonicalPublicationModel._default_manager.select_for_update()
            .filter(publication_id=persisted.previous_publication_id)
            .first()
        )
        if (
            target is None
            or previous is None
            or target.state != PublicationState.PUBLISHED.value
            or target.reinstated_at != persisted.observed_at
            or previous.state != PublicationState.SUPERSEDED.value
            or previous.superseded_at != persisted.observed_at
        ):
            raise ValueError("publication rollback replay no longer matches current state")
        return target.to_domain()

    def get_rollback_by_id(self, rollback_id: str) -> PublicationRollback | None:
        """Return one exact durable rollback evidence identity."""

        try:
            identity = _uuid(rollback_id)
        except (AttributeError, TypeError, ValueError):
            return None
        row = PublicationRollbackModel._default_manager.filter(rollback_id=identity).first()
        return row.to_domain() if row is not None else None

    @staticmethod
    def _ensure_persisted_member_evidence(publication: CanonicalPublicationModel) -> None:
        """Require a complete selected member set before restoring a snapshot."""

        publication_id = publication.publication_id
        member_count = publication.member_count
        if member_count <= 0:
            raise ValueError("Rollback target is missing publication member evidence")
        members = list(
            PublicationMemberModel._default_manager.filter(
                publication_id=publication_id,
            ).values("fact_table", "fact_pk", "observed_at")
        )
        if len(members) != member_count:
            raise ValueError("Rollback target is missing publication member evidence")
        if publication.as_of is None:
            raise ValueError("Rollback target has inconsistent member time evidence")
        for row in members:
            observed_at = row["observed_at"]
            if observed_at is None:
                raise ValueError("Rollback target is missing publication member evidence")
            if observed_at > publication.as_of:
                raise ValueError("Rollback target has inconsistent member time evidence")
        if len({(row["fact_table"], row["fact_pk"]) for row in members}) != member_count:
            raise ValueError("Rollback target has duplicate publication member evidence")
        coverage = CoverageSnapshotModel._default_manager.filter(
            publication_id=publication_id,
        ).first()
        if coverage is None or coverage.selected_count != member_count:
            raise ValueError("Rollback target is missing coverage evidence")

    def get_current(self, dataset_key: str, publication_key: str) -> CanonicalPublication | None:
        """Return only the active published publication for a scope."""

        pointer = CanonicalPublicationPointerModel._default_manager.filter(
            dataset_key=dataset_key,
            publication_key=publication_key,
        ).first()
        if pointer is None or pointer.publication_id is None or not pointer.publication_hash:
            return None
        model = CanonicalPublicationModel._default_manager.filter(
            dataset_key=dataset_key,
            publication_key=publication_key,
            publication_id=pointer.publication_id,
            state=PublicationState.PUBLISHED.value,
            must_not_use_for_decision=False,
            publication_hash=pointer.publication_hash,
        ).first()
        return model.to_domain() if model is not None else None

    def get_by_id(self, publication_id: str) -> CanonicalPublication | None:
        """Return one exact canonical publication identity or ``None``."""

        try:
            publication_uuid = _uuid(publication_id)
        except (AttributeError, TypeError, ValueError):
            return None
        model = CanonicalPublicationModel._default_manager.filter(
            publication_id=publication_uuid
        ).first()
        return model.to_domain() if model is not None else None

    def get_as_of(
        self,
        dataset_key: str,
        publication_key: str,
        as_of: datetime,
    ) -> CanonicalPublication | None:
        """Return the latest publication visible at an historical boundary."""

        model = (
            CanonicalPublicationModel._default_manager.filter(
                dataset_key=dataset_key,
                publication_key=publication_key,
                published_at__lte=as_of,
            )
            .filter(
                # A superseded version is valid until its supersede time.  A
                # rollback-restored version becomes valid again only at the
                # explicit rollback observation boundary.
                Q(
                    state=PublicationState.SUPERSEDED.value,
                    superseded_at__gt=as_of,
                )
                | Q(
                    state=PublicationState.PUBLISHED.value,
                    superseded_at__isnull=True,
                )
                | Q(
                    state=PublicationState.PUBLISHED.value,
                    reinstated_at__lte=as_of,
                )
                | Q(
                    state=PublicationState.PUBLISHED.value,
                    superseded_at__gt=as_of,
                    reinstated_at__gt=as_of,
                )
            )
            .order_by("-published_at")
            .first()
        )
        return model.to_domain() if model is not None else None

    def add_member(self, member: PublicationMember) -> PublicationMember:
        """Append or replay exact immutable member content."""

        return add_immutable_publication_member(member)

    def get_fact_content_hashes(
        self, members: tuple[PublicationMember, ...]
    ) -> dict[tuple[str, str], str]:
        """Return exact normalized hashes from whitelisted persisted facts."""

        return publication_fact_content_hashes(members)

    def list_members(self, publication_id: str) -> list[PublicationMember]:
        """Return selected members in deterministic natural-key order."""

        return [
            model.to_domain()
            for model in PublicationMemberModel._default_manager.filter(
                publication_id=_uuid(publication_id)
            ).order_by("natural_key")
        ]

    def get_oldest_member_observed_at(self, publication_id: str) -> datetime | None:
        """Return the oldest source observation represented by a publication."""

        value = (
            PublicationMemberModel._default_manager.filter(
                publication_id=_uuid(publication_id),
                observed_at__isnull=False,
            )
            .order_by("observed_at")
            .values_list("observed_at", flat=True)
            .first()
        )
        return value


__all__ = [
    "CanonicalPublicationRepository",
    "QuarantineRepository",
    "SyncBatchRepository",
    "SyncCheckpointRepository",
    "SyncExecutionIdentityRepository",
    "SyncItemAttemptRepository",
    "SyncRunRepository",
]

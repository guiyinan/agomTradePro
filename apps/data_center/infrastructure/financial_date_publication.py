"""Publish the completed first ten with a fresh release and no acquisition authority."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path

from django.conf import settings
from django.db import connection

from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityCheckpoint,
    _canonical_sha256,
)
from apps.data_center.application.publication_utils import (
    current_publication_id_for_hash,
    publication_hash,
)
from apps.data_center.composition import preflight_financial_capacity_isolation
from apps.data_center.domain.financial_batch_dates import (
    DATE_POLICY,
    FirstBatchDateContract,
    NoticeProof,
)
from apps.data_center.infrastructure.financial_capacity_checkpoint_codec import (
    _checkpoint_to_payload,
)
from apps.data_center.infrastructure.financial_date_approval import (
    DateApprovalRequest,
    verify_date_approval,
)
from apps.data_center.infrastructure.financial_date_scope import (
    FACT_MEMBERSHIP,
    FIRST_RUN,
    SOURCE_COMMIT,
    SOURCE_RUN,
    SOURCE_SCOPE,
)
from apps.data_center.infrastructure.financial_fact_hydration import financial_fact_from_model
from apps.data_center.infrastructure.financial_first_batch_authority import first_batch_binding
from apps.data_center.infrastructure.financial_first_batch_runtime import FirstFinancialBatch
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from apps.data_center.infrastructure.financial_native_capacity_publication import (
    NativeFinancialPublicationSelection,
)
from apps.data_center.infrastructure.financial_reviewed_batch_publication import (
    publish_or_read_reviewed_batch,
)
from apps.data_center.infrastructure.financial_scope_capacity_import_runtime import (
    _require_production_database,
)
from apps.data_center.infrastructure.market_rehearsal_runner import verify_candidate_release_image
from apps.data_center.infrastructure.models import FinancialFactModel
from apps.data_center.infrastructure.publication_fact_evidence import canonical_fact_content_hash
from apps.data_center.infrastructure.publication_models import (
    CanonicalPublicationModel,
    CanonicalPublicationPointerModel,
)
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from core.exceptions import DataValidationError


def market_current_digest() -> str:
    """Fingerprint all market pointers independently of the batch pointer."""
    rows = list(
        CanonicalPublicationPointerModel.objects.filter(publication_key="current")
        .order_by("dataset_key", "pointer_id")
        .values("dataset_key", "pointer_id", "publication_id", "publication_hash", "activation_id")
    )
    return hashlib.sha256(
        json.dumps(rows, default=str, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def verify_date_facts(selection: NativeFinancialPublicationSelection) -> FirstBatchDateContract:
    """Join fresh V3 qualification, original-response and session checks to the retained PKs."""
    refs = selection.list_current_publication_candidates(tuple(selection.evidence))
    members = {m.item.asset_code: m for m in selection.inputs.members}
    retained = {str(r["fact_pk"]): s.evidence.asset_code for s in selection.reused for r in s.rows}
    rows = FinancialFactModel.objects.filter(ingested_run_id__in=(FIRST_RUN, SOURCE_RUN)).in_bulk()
    if (
        selection.run_id != SOURCE_RUN
        or selection.batch_scope_sha256 != SOURCE_SCOPE
        or len(selection.reused) != 5
        or any(s.run_id != FIRST_RUN for s in selection.reused)
        or len(retained) != 39
        or len(rows) != 79
        or len(refs) != 79
        or {r.fact_pk for r in refs} != {str(pk) for pk in rows}
        or not retained.keys() <= {r.fact_pk for r in refs}
        or sum(len(item.missing_metrics) for item in selection.evidence.values()) != 21
    ):
        raise DataValidationError("The retained first ten have changed shape.")
    proofs: list[NoticeProof] = []
    hashes: list[tuple[int, str, str, str]] = []
    for ref in refs:
        row = rows[int(ref.fact_pk)]
        member = members.get(row.asset_code)
        writer = FIRST_RUN if ref.fact_pk in retained else SOURCE_RUN
        fact = financial_fact_from_model(row)
        decision = fact.decision_evidence
        witness = decision.source_time_witness_v3 if decision else None
        if (
            member is None
            or row.ingested_run_id != writer
            or retained.get(ref.fact_pk, row.asset_code) != row.asset_code
            or ref.natural_key.split(":", 1)[0] != row.asset_code
            or row.revision_number != 1
            or ref.revision_number != 1
            or row.announced_at is not None
            or row.available_at != ref.available_at
            or ref.source_published_at is not None
            or ref.fact_content_hash != canonical_fact_content_hash(row)
            or ref.source_record_id != row.source_record_id
            or ref.raw_payload_hash != row.raw_payload_hash
            or witness is None
            or witness.financial_row.notice_date != member.item.announcement_date
            or row.report_date != member.item.announcement_date
            or row.metric_code not in member.fields
            or not member.fields[row.metric_code].agrees(fact)
        ):
            raise DataValidationError("A financial date, value, original, or writer differs.")
        proofs.append(NoticeProof(ref, member.item.announcement_date, writer))
        hashes.append((int(ref.fact_pk), str(writer), ref.natural_key, ref.fact_content_hash))
    digest = hashlib.sha256(json.dumps(sorted(hashes), separators=(",", ":")).encode()).hexdigest()
    if digest != FACT_MEMBERSHIP:
        raise DataValidationError(
            "The 79 retained financial facts differ from the original snapshot."
        )
    contract = FirstBatchDateContract(SOURCE_SCOPE, SOURCE_RUN, FIRST_RUN, tuple(proofs))
    active = PublicationPolicyRepository().get_active(DATE_POLICY.dataset.value)
    if active is None:
        raise DataValidationError("The source financial policy disappeared.")
    contract.policy_for(active, "batch-" + SOURCE_SCOPE, str(SOURCE_RUN), refs)
    return contract


@dataclass(frozen=True, slots=True)
class DateRecovery:
    """Bind the one completed native writer to a separate publish-only decision."""

    request: DateApprovalRequest
    native: FirstFinancialBatch
    checkpoint: FinancialCapacityCheckpoint
    selection: NativeFinancialPublicationSelection
    contract: FirstBatchDateContract

    def identity(self) -> dict[str, object]:
        """Project only reproducible evidence shared by rehearsal and production."""
        request = self.request
        digest = publication_hash(
            sorted((p.reference for p in self.contract.proofs), key=lambda r: r.natural_key),
            policy_identity=DATE_POLICY.identity,
        )
        key = "batch-" + SOURCE_SCOPE
        return {
            "schema": "financial.first-ten-date-publication.v1",
            "candidate_sha": request.binding.candidate_sha,
            "source_candidate_sha": SOURCE_COMMIT,
            "candidate_image_id": request.image_id,
            "checkpoint_sha256": request.checkpoint_sha256,
            "source_owner_sha256": request.source_owner_sha256,
            "source_scope_sha256": SOURCE_SCOPE,
            "scope_sha256": request.inputs.scope_sha256(),
            "inputs_sha256": request.inputs.sha256,
            "fact_membership_sha256": request.fact_sha256,
            "date_contract_sha256": request.contract_sha256,
            "publication_policy": DATE_POLICY.identity,
            "publication_key": key,
            "publication_hash": digest,
            "publication_id": current_publication_id_for_hash(
                DATE_POLICY.dataset.value, key, digest
            ),
            "run_id": str(SOURCE_RUN),
            "maximum_physical_attempts": 0,
        }

    def require_unpublished(self) -> None:
        """Do not sign a second approval for an existing or staged batch."""
        lane = {
            "dataset_key": DATE_POLICY.dataset.value,
            "publication_key": "batch-" + SOURCE_SCOPE,
        }
        if (
            CanonicalPublicationModel.objects.filter(**lane).exists()
            or CanonicalPublicationPointerModel.objects.filter(**lane).exists()
        ):
            raise DataValidationError("The financial date batch is already staged or published.")

    def publish_or_read(self, *, publish: bool) -> dict[str, object]:
        """Require the live new grant before staging and again under the actual activation fence."""
        approval = verify_date_approval(self.request)
        expected = self.identity()

        def lock() -> None:
            if (
                not connection.in_atomic_block
                or verify_date_approval(self.request, lock=True) != approval
            ):
                raise DataValidationError("The date publication grant changed before activation.")
            self.native.check_batch_publication(self.checkpoint, SOURCE_SCOPE)

        result = publish_or_read_reviewed_batch(
            self.native,
            self.checkpoint,
            self.selection,
            lock,
            publish=publish,
            date_contract=self.contract,
        )
        if (
            result.pop("candidate_sha") != SOURCE_COMMIT
            or any(
                result.get(k) != expected[k]
                for k in ("publication_id", "publication_key", "publication_hash", "run_id")
            )
            or result.get("member_manifest_sha256") != expected["publication_hash"]
            or result.get("published_fields") != 79
            or result.get("missing_fields") != 21
            or result.get("securities_written") != 10
            or result.get("required_fields") != 100
            or verify_date_approval(self.request) != approval
        ):
            raise DataValidationError(
                "The date publication readback differs from the approved snapshot."
            )
        return {
            **expected,
            **result,
            "approval_sha256": approval,
            "isolation_sha256": self.request.isolation_sha256,
        }


def open_date_recovery(
    *,
    environment: str,
    inputs: NativeBatchInputs,
    expected_database_name: str,
    expected_database_host: str,
) -> DateRecovery:
    """Open native originals and authenticate the actual candidate build, DB and source lineage."""
    if (
        connection.in_atomic_block
        or not connection.get_autocommit()
        or connection.vendor != "postgresql"
    ):
        raise DataValidationError("Date publication requires a fresh PostgreSQL session.")
    candidate = inputs.candidate_sha
    isolation = ""
    if environment == "isolated":
        isolation = preflight_financial_capacity_isolation(
            candidate_sha=candidate,
            expected_database_name=expected_database_name,
            expected_database_host=expected_database_host,
        )
    elif environment == "production" and not expected_database_name and not expected_database_host:
        _require_production_database()
    else:
        raise DataValidationError("Invalid date publication environment.")
    _, image_id = verify_candidate_release_image(Path(settings.BASE_DIR), candidate)
    binding = first_batch_binding(environment, candidate, isolation)
    original = replace(binding.for_environment("production"), candidate_sha=SOURCE_COMMIT)
    native = FirstFinancialBatch(original, production_attempt=3, historical_source=True)
    source = native.inputs()
    checkpoint = native.checkpoints.get(native.checkpoint_id())
    if (
        checkpoint is None
        or checkpoint.binding != original
        or source.scope_sha256() != SOURCE_SCOPE
        or candidate == SOURCE_COMMIT
        or replace(source, sha256=inputs.sha256, candidate_sha=candidate) != inputs
        or replace(inputs, candidate_sha=SOURCE_COMMIT).scope_sha256() != SOURCE_SCOPE
    ):
        raise DataValidationError(
            "Date publication requires the identical historical scope and a new build."
        )
    selection = NativeFinancialPublicationSelection.verify(
        native, original, SOURCE_RUN, batch_scope_sha256=SOURCE_SCOPE
    )
    contract = verify_date_facts(selection)
    request = DateApprovalRequest(
        source=source,
        inputs=inputs,
        binding=binding,
        run_id=SOURCE_RUN,
        checkpoint_sha256=_canonical_sha256(_checkpoint_to_payload(checkpoint)),
        source_owner_sha256=native.approval_digest,
        fact_sha256=FACT_MEMBERSHIP,
        contract_sha256=contract.digest,
        image_id=image_id,
        isolation_sha256=isolation,
    )
    return DateRecovery(request, native, checkpoint, selection, contract)

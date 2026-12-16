# Financial publication capacity gate

## First ten securities

The first production batch uses `data02-first-financial-batch`. One authenticated Owner approves the ordered ten securities, reporting period, issuer documents, directly disclosed values and missing fields in each database. The number of disclosed fields can vary by issuer. The native collector permits one Main request and one Balance request per security. Each source has its own announcement date, original response and audit. Each write has a forecast.

In the disposable PostgreSQL clone, run `run_first_financial_batch approve`, then `run` and `verify` with `--environment isolated`. Supply the exact image commit and isolated database identity. The clone uses its copy of the production settings profile with private source storage. The verify command opens a new database connection. Retain the resulting JSON file and its SHA-256.

If the first issuer stops at `FIN_AVAILABILITY_GOVERNANCE_SOURCE_CHANGED` after both captures and before any fact write, restore and verify the governed source first. In the same clone, use `--recover-from <failed-run-uuid>` on all three commands with the corrected candidate and the same ten filings. The original Owner approves one child run. Its first commit cites the original Main and Balance audits. The other nine issuers use up to 18 new requests. The version 2 trial receipt records the two prior sends, the two reused responses, and the 20 cumulative sends. The production command accepts that sealed trial under its own current approval.

If that child later stops at `financial_native_issuer_value_mismatch`, reconcile the two original responses against the filing and correct the failed issuer's input. Preserve both failed runs and their original approvals and facts. Prepare a fresh isolated database with the verified pre-trial financial fact table and the original acquisition records, egress audits and encrypted bodies. Verify the source and restored table digests before writing.

Use `--replay-reviewed-from <failed-child-uuid>` for the isolated `approve`, `run` and `verify` commands. At approval supply the corrected index and the prior signed index with `--previous-inputs`. The same authenticated Owner binds both original runs and the corrected scope. The final candidate reopens each previously acquired pair, collects one pair for each remaining security and writes all ten to the fresh target. The version 3 receipt identifies the acquisition run and writer per security and records prior, new and cumulative physical sends. A separate connection checks the newly written rows and their original audits before production approval.

If the reviewed writer acquired the eighth pair and stopped at financial readback, the Owner can approve a successor with the same ten plans, disclosures and gaps. Restore its sealed run history and the pre-write financial table into a fresh isolated database. Pass the reviewed writer's UUID to `--replay-reviewed-from` and its signed index to `--previous-inputs`. Mount the earlier issuer index at the path recorded in the original approval. The successor verifies all eight pairs against their acquisition runs, requests the remaining two pairs and independently reads all ten writes. Its receipt accounts for sixteen prior physical requests and four new ones. Exact decimal source conditions accept both integer and fractional JSON numbers when their values equal the approved amount.

A completed eight-pair replay can supply all ten pairs to a fresh isolated trial after a candidate change. At approval pass its writer UUID with `--replay-reviewed-from`, its signed index with `--previous-inputs`, and the original independently verified v3 receipt and its file digest with `--isolated-receipt` and `--isolated-receipt-sha256`. The Owner approves the same issuer plans, disclosures and gaps on the new build. When current qualifications are renewed, only their identities and the dependent plan-file/scope hashes may differ; values, units, comparisons, issuer bindings, accounts, routes and all other plan fields must remain identical. The retained source set seals each prior plan/qualification mapping so independent verification can recompute historical run scopes after renewal. The writer still resolves and checks every new qualification before each write. The writer verifies the four acquisition runs, the completed evidence ledger, all twenty encrypted responses and their egress audits in the restored database. It writes all ten securities to a clean financial target with zero new provider requests. Independent verification records a v4 receipt with the new writer, the original receipt digest, and the acquisition and audit identities for every response.

Provider identity hashes bind stable route configuration, not mutable health observations such as latency, success counts, probe times, or recent status. When a retained receipt used a prior provider hash, the new Owner-signed index must list that exact hash in `historical_provider_identity_sha256`; the new scope binds this list, while historical run scopes remain unchanged. The verifier substitutes only a listed provider hash and still requires every other binding field to match.

Production approval binds the independently verified isolated file and its SHA-256, the deployed candidate, and either a validated full S6 bundle or the separately governed `first-financial-batch` release profile. The bounded profile replaces the historical full-market S6 prerequisite only for the exact first ten. Each production forecast must agree with its measured isolated values, source units and announcement times. A failed or indeterminate reservation stays recorded. Run `publish_native_financial_batch --publish` with the workflow, run, candidate and scope digest to activate the separate `batch-<scope-sha256>` Publication. Run the same command without `--publish` on another connection to read the members, missing fields, audit event and outbox record. Expansion beyond these ten requires a separate scope-specific capacity release; the current full-market workflow retains its full-scope contract.

### First-ten production continuation

Each new candidate requires its own authenticated production approval, isolated trial and release bundle. Use the next sequential production attempt. An approval without a checkpoint can be superseded only when its signed predecessor identifies the same terminally failed unpublished writer. Approval and checkpoint creation lock the same governance record. A superseded approval cannot start work.

The signed scope still has ten issuers. The continuation ledger binds the previous Owner events, ordered manifest and evidence seals, writer UUIDs, successful slice cursors, fact PKs, endpoint and egress audits and independent field readback. Only a complete prefix with the same disclosures and current source eligibility may be reused. Qualification renewal preserves the original writer and plan and requires revalidation against the current filing, numeric contract and availability witness. Foreign or revised keys, prior publication, uncertain request counts and partial slices block the continuation.

The physical checkpoint, sync run and request reservations cover only the remaining issuers. A five-issuer prefix with 39 facts leaves five new commits, 40 new facts and at most ten physical sends. Restart only from a settled checkpoint. An unresolved reservation remains blocked. Publication checks the full manifest and exact writer for each PK, then activates only the scoped batch pointer. Run independent readback on a separate backend and compare writer IDs, original PKs, all 79 values, 21 declared gaps, audit delivery and the unchanged market pointer.

### Bounded first-ten release profile (2026-12-09)

The Owner authorized a separate notice-date contract on 2026-12-14 for the completed third attempt only. Each new build must independently replay the ten sealed response pairs in isolation with zero external requests. In a separate restored copy of the completed production run, use `recover_first_financial_publication` to check the original scope, authenticate the Owner, publish, deliver the exact audit event and read back the batch on a second read-only PostgreSQL backend. Pin the readback and delivery together by file digest for production approval. The bounded release and the independent isolated write receipt still apply. Approval expires within both evidence windows. At approval and activation, the transaction locks the original approval, checkpoint and run before locking the active Owner account. It holds these locks until commit so concurrent account deactivation cannot race the batch pointer change.

The source index, approvals, checkpoints, ingestion runs and fact rows stay immutable. The new index changes only the build SHA and its file digest. Its scope is signed separately. The batch pointer uses the original scope. The `first-ten-date-v1` policy requires the V3 announcement day and verified next-session availability alongside the original payload, value, unit and writer. Activation rechecks the locked catalog, the 79 exact members, 21 missing fields and the live publish-only grant. All regular acquisition and market publication gates remain in force. The exact-instant policy continues to reject these rows. A successful batch confers no market decision eligibility.

`governance/release_rehearsal_policy.json` defines the profile, its distinct manifest schema, five required reports, ten securities, twenty physical production attempts, and at most 24 hours of evidence age. `candidate_ci_runs` in the first-ten report and `standby_ci_runs` in the compatibility proof map each of the seven configured workflow names to a positive official run ID. Both sets must independently pass live same-SHA/repository/name/status/freshness checks; the Publication run must equal that candidate's independently verified PostgreSQL/JUnit regression run. Static, security, full Nightly and both PostgreSQL workflows remain required. The default builder and validator remain full-market. A first-ten manifest is rejected by full S6 validation and full-scope receipt import. It grants `first_financial_batch=true` only; `market_refresh`, `financial_refresh` and `data02_exit` are false. No eleventh security, automatic refresh, full-market `current` change, decision/trading activation or DATA-03 start follows from this receipt. An initial batch can retain explicitly approved missing metrics, with security and field coverage reported separately; those gaps do not qualify a complete financial dataset.

Keep these producer reports on the same candidate, image, ten-code universe digest, provider identities, target-date context and frozen provider settings: `production_policy_parity`, `isolated_database_migrations`, `isolated_write_rehearsal`, `candidate_regression_evidence`. The existing policy-parity, PostgreSQL migration, atomic write/rollback and live official GitHub/JUnit validators are reused. No global required report is removed. The fifth report, `first_financial_batch`, binds the original independent native trial plus the deployment safety proofs below. Financial announcement/availability, C2 rule/calendar witness, D1 native number/units, filing precision, Owner/account scope, audit, budget, restricted database role, per-write forecast and independent post-write readback retain their existing checks. The target-date context is an evidence identity, not proof of current market freshness or a new source observation time.

Produce the native trial with `run_first_financial_batch verify --environment isolated` on a separate connection. Its original bytes and independently recorded digest are the same bytes supplied at production approval. Changed candidates require their own isolated writes/readback; unchanged retained acquisition originals may be reused through the existing reviewed-replay path. The trial is not relabelled as a full-scope capacity receipt.

The three deployment proof schemas are `release.first-ten-backup-restore.v1`, `release.first-ten-compatibility.v1`, and `release.first-ten-environment.v1`. Every proof carries `candidate_sha`, `candidate_image_id`, `batch_scope_sha256`, `database_identity_sha256`, aware `started_at`/`finished_at`, and `outcome=success`. They are retained measured results, never pre-filled pass flags:

- Backup/restore binds `backup_sha256`, positive `backup_bytes`, actual `source_fact_count`/`restored_fact_count`, equal `source_fingerprint`/`restored_fingerprint`, and `restore_exit_code=0`. The ordinary production pre-write backup and recovery checks still apply at the real deployment window.
- Compatibility binds the exact `standby_candidate_sha`, `standby_image_id` and `standby_release_tag`; its measured `migration_plan` must equal the primary migration report's `pending_before`. `steps` records primary write, standby read/write, primary reread in that order with matching positive `fact_count` and `fingerprint`, and each step binds the same `database_identity_sha256`. It also records successful legacy-reader/writer, audit rollback and permission revocation verification. `standby_regression` references its own candidate regression report and official JUnit graph. The validator independently checks both candidates' official successful CI; two full-market S6 collections are not required for this pilot.
- Environment binds the migration report's `database_name`/`database_host`, `database_scope=disposable`, zero `production_writes`, and `automatic_refresh_enabled=false`. Its `checks` contains all six existing environment categories, each with `status=pass` and a `path`/`sha256` reference to the retained secret-free JSON observation. Include the existing `evaluate_stage_environment` result (`categories`, `stages`, `issues`, `matrix`, `observations`) for the six stages in the profile's `environment_stages`; the report envelope retains `outcome=success`. The existing matrix validator enforces the unchanged policy disk/memory thresholds, complete category coverage and timeout hierarchy; stale observation clocks block. Filesystem safety, transfer integrity, route/network restrictions, secrets/identity and external state remain required. The first-ten report's database digest must equal the atomic-write report's database digest.

Assemble these original proofs without database or provider access:

```bash
python -m scripts.build_first_financial_batch_report \
  --trial <independent-native-trial.json> --trial-sha256 <independent-file-sha256> \
  --backup-restore <backup-restore.json> --compatibility <main-standby-main.json> \
  --environment <environment.json> --identity-report <isolated-write-rehearsal.json> \
  --candidate-ci-runs <workflow-name-to-official-run-id.json> \
  --output-dir <new-first-ten-report-directory>

python -m scripts.build_release_rehearsal_manifest \
  --profile first-financial-batch --batch-scope-sha256 <approved-ten-scope> \
  --first-financial-batch <first-ten-report-directory/first-financial-batch.json> \
  --production-policy-parity <policy-parity.json> \
  --isolated-database-migrations <migrations.json> \
  --isolated-write-rehearsal <isolated-write.json> \
  --candidate-regression-evidence <regression.json> \
  <existing candidate/image/date/provider/settings identity options> --output-dir <new-bundle>

python -m scripts.validate_release_rehearsal \
  --profile first-financial-batch --expected-batch-scope-sha256 <approved-ten-scope> \
  --manifest <new-bundle/release-rehearsal-manifest.json> \
  <existing exact expected candidate/image/date/provider/settings/official-CI options>
```

Use `--release-bundle` and `--release-manifest-sha256` at the existing production `approve` command (`--s6-*` spellings remain aliases). Production verifies the actual deployed image, exact ten plans and independently pinned trial, re-executes the candidate's validator with the same inherited GitHub authentication used by official evidence collection, then rehashes the complete graph before persisting Owner authority. Failed/unknown validator results, expired evidence, changed bytes, different scope or an approval expiry beyond any report's 24-hour window block before provider requests. Current runtime Owner/account authority and pre-send/post-write checks remain mandatory; the profile alone is not a deployment or write instruction.

For the bounded prebuilt upgrade, pass `-ReleaseRehearsalProfile first-financial-batch` and `-RehearsalBatchScopeSha256 <approved-ten-scope>` to `scripts/deploy-vps.ps1`. Supply the validated `release.first-ten-compatibility.v1` file and its SHA-256 through the existing `-CompatibleRollbackReceipt` and `-CompatibleRollbackReceiptSha256` options; the deployment entry binds that exact graph member to the standby release and migration plan without requiring a second full-market S6 receipt. The default remains `full-market`, which rejects this pilot manifest.

The first batch exits only after actual production 10/10 writes, its separate batch Publication, independent value/unit/time/gap reconciliation and delivered audit evidence. The 100-security stage needs separate measured capacity, request authority and release implementation; this profile cannot authorize it. Full S6, full frozen coverage/history/freshness/metrics and four-Publication reconciliation remain mandatory for full-market activation and DATA-02 closure. Existing same-stage repeated-failure stop rules and request ledgers remain in force; this change allocates no new provider budget.

### Offline selection of the next 100 issuers

The Owner approved document research for 100 additional securities in ascending code order. The first ten and the separately completed E1 are excluded. The external request and production write budgets are both zero.

From the repository root, use a new output path for each run.

```console
python -m scripts.screen_financial_expansion --evidence-root .tmp --output .tmp/next-hundred-screen.json
```

The command reads the pinned inputs in `current_first_hundred_preparation` and the original production readback digest in `current_first_ten_date_recovery` from `docs/testing/data02-current-acceptance-2026-11-15.json`. Retain the corresponding local evidence tree. Each historical S6 financial discovery receipt is checked against its own manifest, candidate, provider identities and report. The screen compares metadata across the three runs. It does not certify body retention or carry any historical release approval forward.

Intersect the active-stock snapshot with all three histories. For this SZSE screen, require one native row for the original period and notice date, no quarantined or unavailable rows and matching availability and response digests. Remove the previously published securities before taking the first 100 codes. A shortfall stops the screen. The ordered membership digest covers the compact JSON array of codes.

The output is a research list. It cannot be supplied as native batch inputs, a frozen release universe, a capacity measurement or an approval. Verify issuer originals, field-level qualifications, source times and Main/Balance evidence separately. The original date exception stays with the first ten. A new measured release and explicit request authority are still required.

#### Offline review of retained SZSE originals

After separately authorized collection, retain the original `<code>.source.json` per issuer, both listing reads under `listing-pages/<sha256>.json` and the report under `pdf/<sha256>.pdf`. The two reads may reference identical bytes. Keep a separately pinned `issuer-index.json` in that directory with the screen's `membership_sha256`, the exact query dates `start_on` and `end_on` and a `source_sha256` object mapping each available code to its source JSON digest. Supply the SHA-256 of the exact index bytes from the capture handoff.

```console
python -m scripts.review_financial_issuer_documents --evidence-root .tmp --issuer-root <retained-directory> --index-sha256 <pinned-digest> --as-of <YYYY-MM-DD> --output <new-local-file>
```

The command recomputes the hundred from the original evidence. It accepts a nonempty subset for incremental review and lists all missing codes in screen order. The query must start on the day after the reporting period ends. Supply the intended review date independently with `--as-of`. Both the end date and the Shanghai date of the listing observation must match it. Each listing pass must fit one complete page of at most 50 entries. The checker rebuilds both listing manifests, checks the unique third-quarter report against the notice date and inspects the PDF code and title. Pagination, conflicting versions, possible financial amendments or unmatched documents stop review before any output is written. Preserve the original inputs for investigation.

The result covers only the supplied listing window as observed. The index binds retained files, and cannot independently prove that two HTTP requests occurred or that no subsequent correction exists. Capture times do not establish the exact publication instant. The review confers no date exception, field qualification, capacity approval or production authority.

#### Reconcile the twelve retained exceptions

The original 88-document report and all twelve stops remain immutable. The supplemental reviewer uses the same screen, the original receipt digest in `current_hundred_szse_review` and the separately pinned file inventory. Its input root is the directory containing `issuers`, `intents`, `summary` and `followup`.

```console
python -m scripts.reconcile_financial_issuer_holds --evidence-root .tmp --root <capture-root> --index-sha256 <followup-pins-digest> --output <new-local-file>
```

Reopen both listing passes in order, including the supplemental pages where necessary. Check every page count, announcement ID, stock and document link. Preserve lowercase paths for unrelated attachments exactly as supplied. Only a unique Chinese original can be selected. A narrowly identified meeting notice, financial officer change or same-day English edition must be a separate announcement. A competing original or possible financial amendment still blocks selection.

Where a standalone cover omits the security code, require the same legal name and reporting period on both pages and a unique matching code and short name on the second page. The one multiple-code issuer also requires the separately listed redemption bulletin and prospectus. The stock code and issuer must agree and both additional code/name pairs must belong to the issuer's public bonds.

The supplemental output describes document identity only. Keep the source notice date separate from the historical screen. Any date disagreement remains in `date_conflicts` and blocks use of that historical match. Neither a board signature nor an HTTP timestamp supplies the missing disclosure time. The report cannot be used to import facts or authorize a release.

#### Check notice dates after the isolated hundred-issuer review

The separate diagnostic budget covers one Main and one Balance request per screened issuer. The previously disputed issuer comes first. Keep the original screen and the first-ten contract unchanged. Preserve the first Main response, its original request ID and its audit even if the receipt writer stops. Reopening a saved response consumes no send. A pending request without an authenticated original and matching audit remains unresolved.

The twentieth reservation ended at DNS resolution. The isolated audit must confirm a single blocked attempt without a body. Keep this slot spent. Verify each earlier intent and audit before resuming at the twenty-first slot. A DNS failure cannot provide dates, fields or a receipt for a successful response.

The 180th reservation ended in a request timeout after dispatch. Keep it separate from a DNS denial and keep all attempts spent. The next preflight also timed out during DNS resolution, before a new reservation. Check that the second audit still matches all 180 reservations and 172 originals. The last process may only consume slots 181 through 200.

After the isolated job finishes, reopen encrypted originals and corresponding egress audits from a separate process in a read-only repeatable-read transaction. Keep its result separate. Pin the SHA-256 of each of these files by name in `date-inputs.json` and pin the index separately.

- Preserve the pilot and first interruption in `preflight1-result.json`, `pilot-result.json`, `recover-result.json`, `remaining-result.json` and `audit-through-20.json`.
- Preserve the second interruption and preflight in `suffix20-result.json`, `audit-through-180.json`, `suffix180-intent.json`, `suffix180-result.json` and `reaudit-through-180.json`.
- Bind the final continuation and independent read in `last20-intent.json`, `last20-result.json` and `independent-result.json`.

```console
python -m scripts.reconcile_financial_source_dates --evidence-root .tmp --filings <capture-root> --root <review-directory> --index-sha256 <date-inputs-digest> --output <new-local-file>
```

The reader checks the pilot pair, both interrupted ledgers, the final 20 reservations, the ordered request schedule and the independent projection digest. Each notice is compared separately with the exchange filing. Review both `source_disagreements` and `unverified` in the result. A successful replay can report conflicts. Never substitute the board signature, another endpoint's notice, a majority vote or an assumed midnight for a missing or conflicting publication time. The original dates and calculated historical availability remain evidence only. The report grants no source qualification, capacity receipt, write budget or publication authority.

#### Isolated notice rule for the separate hundred

The Owner authorized an independent review of the same hundred. Its two hundred reservations cover the diagnostic Main and Balance captures described above. This rule does not extend the first-ten policy. All replays run offline, with zero new requests and zero production writes.

Use the same capture directory under `<evidence-root>/data02-capacity-review-20261215`. In `exit-recheck/review-inputs.json`, bind the exact SHA-256 of `date-inputs.json`, `suffix20-intent.json`, `consolidated-pairs.json` and `production-coverage-4.json` by file name. Include `earlier_inventory` for the previous read-only inventory, `calendar_read` for the saved calendar and a `calendar` map for its read intent and successful read and publication receipts. The `acceptance_sections` digest covers the canonical JSON object containing the four original acceptance sections for first-ten date recovery, hundred preparation, SZSE review and SZSE follow-up. This keeps later appended results outside their own input digest.

```console
python -m scripts.review_financial_hundred_dates --evidence-root .tmp --index-sha256 <review-inputs-digest> --output <new-isolated-report>
```

Reopen the entire original cohort and every filing PDF. Preserve the historical, Main, Balance and SZSE dates separately. Compare each endpoint with the official filing day, quarantine the conflicting endpoint and never copy dates across sources. A missing response cannot prove a notice. An opening day in the saved calendar must be strictly after the official date, within contiguous verified coverage. The report checks expiry at the later of the catalog read and the last capture. A historical calendar day cannot supply a live session witness or an exact publication time.

Use consolidated total revenue for the Main total. A summary growth rate for operating revenue is at most a numeric comparison when both periods agree with consolidated totals. With different bases, require an explicit total growth disclosure. Do not derive the rate. Compare amounts exactly and percentages at the reported decimal precision. A numerical match does not establish the source unit or qualification.

This review checks two read-only snapshots of the same production database for the absence of matching source qualifications. Changed inventory requires separate verification. Individual fields remain held without an authoritative source contract and an independently validated live trading session. The output cannot serve as a capacity receipt, approval, publication, availability timestamp or market input.

#### Rebuild the isolated roster after a native parser readback

Keep the original capture and the first independent readback. On a different backend, reopen each retained body in a read-only repeatable-read snapshot of the same isolated database. Check the audit lease before and after the snapshot. Run the native Main and Balance scope checks, compare the selected row and values with the original projection, and preserve the original scope basis. Parser field bindings confer no qualification. A failed transport keeps its slot and audit link without a body.

Under `exit-recheck`, pin the SHA-256 of `review-inputs.json`, `native-reopen-a-intent.json` and `native-reopen-a-result.json` by file name in `scope-inputs.json`. Supply the independently recorded index digest.

```bash
python -m scripts.prepare_financial_hundred_scope --evidence-root .tmp --index-sha256 <scope-inputs-digest> --output <new-isolated-roster>
```

The offline command replays the original review and checks the saved native result against the ordered ledger of successful slots. Each entry binds the slot, role, security, audit, request, body digest, original notice and parser result. The output sorts by security code and preserves request order through the slot numbers. Inspect both endpoints for each issuer. An aligned date does not resolve field holds. Keep missing responses and conflicts separate, never substitute an update date, and leave availability unset. This roster cannot authorize egress, seed production facts, replace a full capacity manifest or activate market current.

For the pilot, the first independent readback also retained the literal date columns. The roster binds both rows to their original audit and body, verifies the issuer and report period, and compares the two notice dates in calendar days. Midnight text carries date precision only. The Main update column remains a separate diagnostic value with no publication authority.

## Full-market financial workflow

The capacity workflow, production import and import revalidation use the same discovery identity as S6. Its contract and parser describe the full notice query. The separate `execution_identity_sha256` covers the writer's provider configuration, notice matcher, parser, candidate, region and policy. Compute it from the execution binding projected to production so an isolated rehearsal can compare the same writer configuration. The isolated binding still carries its own attestation. The production import and the execution ceiling must each match both identities. A change to either requires fresh review. An older record without the execution digest can be decoded for audit but cannot equal a new full-scope binding. The dedicated first-ten workflow retains its original binding.

The workflow has three explicit stages. `qualification` is the ordinary N=1 contract check: it freezes one deterministic asset/date pair only when the isolated database already contains typed AKShare source-time evidence written by the controlled S6 dual-capture path. It independently revalidates both retained bodies and their RawAudit links. Legacy `available_at` or `announced_at` values never qualify.

`capacity_rehearsal` is the separate, explicitly approved full-workload measurement. It runs only in the isolated environment, freezes the complete active asset universe, and requires an exact owner-authenticated database ceiling whose manifest digest, maximum slices, and maximum requests equal the full frozen manifest. Any missing or mismatched ceiling blocks before provider egress. Its successful receipt records the measured full workload. A qualification receipt always has stage `qualification` and can never authorize formal start, even when the isolated manifest has one slice.

The formal production workflow independently freezes the complete active asset universe and requires trusted typed AKShare source-time evidence for every active asset. Missing evidence blocks before provider egress. Formal start accepts only a successful `capacity_rehearsal` receipt with the identical full-manifest digest, then requires a reviewed production ceiling bound to the exact runtime provider, contract, parser, deployment region, policy, candidate, receipt, and manifest. The workflow rechecks that binding and ceiling before each provider slice and before atomic policy-v3 activation.

### Formal publication time requirement

Before consuming an import or reserving requests on resume, the formal native writer reads the active financial policy and verifies its version and digest against the workflow binding. A missing or changed policy blocks with `financial_native_publication_policy_drift`. If the policy requires `published_at`, the date-only writer blocks with `financial_native_source_timestamp_required`. A filing date and the next trading session cannot establish the exact release time. Stop before acquisition in this case. Preserve the originals and the existing policy. The first-ten batch has its own approval and cannot authorize market publication.

### Isolated whole-market date rehearsal

`rehearse_market_dates` takes an isolated capacity binding and a complete discovery manifest. Independently reopen the active universe, the metric matrix, the baseline policy, both original responses and their audits, the issuer listing and document, the numeric catalog and the formal calendars at the same cutoff. Preserve each source's own notice date. Reject an endpoint disagreement even if the two dates produce the same opening. A held field prevents full coverage. The discovery clock at the start of the next civil day only identifies the scope. The member uses the first verified trading session after the notice and keeps its source publication instant empty.

The isolated policy `market-date-isolated-v1` requires all governed metrics, exact native observations and issuer amounts, one writer, a fresh matching calendar for every exchange and zero conflicts. The rehearsal compares exact amounts only. A printed approximation requires separate review. The candidate has no publication timestamp. Its separate evidence digest covers the binding, manifest, numeric matrix, both execution originals and audited qualifications, disclosure references, V3 witnesses, run, cutoff and member hash. Use `verify_market_date_readback` with independently reopened inputs to compare both the seal and the complete candidate.

For each issuer, reopen the original execution plan with `load_pinned_financial_e1_plan` using the independent review's digest. Pass that pinned plan and the separate native checkpoint evidence to `MarketNativePair`. The rehearsal requires a unique file per issuer and one simulated account across the manifest. It compares each file digest with the checkpoint and reconstructs the writer's forecast from the exact observations, units, row identities, captures, body hashes and availability times. Readback also checks the account, official source profile, qualification selection and Main notice contract.

This check cannot establish the authenticity of caller-supplied catalog rows or document references. Retained originals, approved source checks, the existing S6 reviews and separate execution authority remain prerequisites. Simulations only exercise the supplied fixtures. The generic publication validator rejects this version. The formal timestamp gate, first-ten scope, occupied-key protection and production pointers remain unchanged.

#### Replay the hundred archived SZSE filings

Run `python -m scripts.reopen_financial_followup_filings --evidence-root .tmp --output <new-file>` against the pinned archive. The reader reopens both listing passes and the PDFs for the 88 ordinary disclosures and the 12 reconciled exceptions, including the pagination and bond identity checks. It compares each issuer with the retained Main and Balance responses. It preserves different dates even when the next opening would be identical. The local evidence clock records when the required material was available for inspection. It supplies neither a release instant nor a verified market session. The output identifies missing endpoints and conflicts separately. The archive covers this Shenzhen cohort only.

### Independently reviewed first freeze

The six offline expansion tools screen the next hundred issuers, review original filings and held documents, reconcile source dates and rebuild the isolated scope. Their exact paths are registered in `governance/data_center_operational_entrypoints.json`. They consume local files and cannot issue capture or publication authority. After changing these tools or the capacity commands, regenerate both Data Center inventories and the module map. Verify all three with `python scripts/check_data_center_governance_projections.py` and check the script registrations with `python scripts/check_data_center_legacy_entrypoints.py`.

Version 1 scope reviews still require existing policy-v3 facts. For an initial full freeze, two authenticated `data-center.financial-scope-manifest-review.v2` events must bind the same `typed_seed_sha256`. The import seals this digest and revalidates it against live approvals. The existing separation of roles and any applicable single-owner policy still apply. Neither the ten-security approval nor qualification authorizes a full freeze. Missing or invalid evidence stops the selected path. There is no automatic fallback.

Prepare the ordered native index with a null import UUID. Run `prepare_native_financial_batch_inputs --inputs <absolute-index> --sha256 <index-digest> --show-capacity-scope` offline. The resulting `financial.full-native-plan.v1` digest commits to each security, report period, announcement date, issuer original, numeric plan and fields. Keep the original index and its local files under `capacity-seeds/<index-digest>/inputs.json` and its parent directory in the configured artifact store. Production also reloads the active Config Center pin with an allocated import UUID and requires the same plan digest. The writer separately checks the workflow and import UUID.

Retain the approved JSON at `capacity-seeds/<typed_seed_sha256>.json` under that store. Its exact keys are `schema` (`financial.capacity-typed-seed.v1`), `candidate_sha`, `scope_manifest_sha256` (discovery candidate), `scope_report_sha256` (canonical reviewed report), `execution_identity_sha256`, `native_index_sha256`, `native_plan_sha256` and `rows`. Each ordered row contains a canonical `run_id` and the lossless v2 `decision_evidence` projection. The verifier reopens separate encrypted financial and source-time responses, checks both audit links and recomputes the witness. Reused discovery captures, conflicting persisted identities, a different period on the same date, incomplete coverage or an unavailable original block the freeze. The seed contributes only to the frozen source revision. It performs zero provider requests, writes no facts and grants no publication or market-current authority.

Collecting new pairs requires a separately approved scope and physical request budget. The two S6 discovery bodies remain discovery evidence. They cannot substitute for the two typed responses. Measure full replay cost on the same candidate before any production enablement. For rollback, stop the unconsumed workflow and revoke the new approvals through the existing governance process. Retain all originals. Return to v1 only with its own valid reviews and complete persisted evidence.

### First freeze with separate audit databases

When a v1 document does not yet exist, use the isolated command below to rebuild it from completed acquisition runs. Keep the original discovery report at `capacity-seeds/<scope-report-file-sha256>.json` and mount the pending native index as above. The file digest pins the exact discovery bytes. The seed binds the canonical parsed report digest used by the review events.

```bash
python manage.py prepare_financial_seed_custody \
  --candidate-sha <full-commit> --expected-database-name <isolated-db> \
  --expected-database-host <isolated-host> --scope-report-file-sha256 <report-file-digest> \
  --native-index-sha256 <index-digest> --source-run-id <acquisition-uuid>
```

Repeat `--source-run-id` only for distinct runs covering disjoint assets. Together they must cover the complete active universe exactly once per role. Each issuer needs two successful retained audits from the same acquisition run. A duplicate, extra row, missing original, split pair, foreign provider, mismatched period or changed universe blocks assembly. The reader rejects noncanonical encrypted files even when an otherwise valid envelope has trailing bytes. An identical v1 file can be reused after exact readback. Existing files are never overwritten.

The command reads the retained financial and source-time bodies and derives witnesses in native plan order. It does not contact the provider, write business facts, approve the seed, or install a scope pointer. A discovery report alone cannot supply the two acquisition bodies. Native Main and Balance capture, numeric qualification and publication retain their own gates. The command returns the v2 digest for review.

The `financial.capacity-typed-seed.v1` document requires both original RawAudit rows in the verifier's database. When the two environments have separate audit stores, prepare the following transfer **before** the isolated and production scope reviews. Start from the exact v1 document and the live isolated capture database. The command validates its isolated deployment, candidate and provider. It only reads existing captures and writes new content-addressed files under the configured artifact root.

```sh
python manage.py prepare_financial_seed_custody \
  --candidate-sha <full-commit> --expected-database-name <isolated-db> \
  --expected-database-host <isolated-host> --seed-sha256 <v1-document-digest>
```

The returned `typed_seed_sha256` identifies a `financial.capacity-typed-seed.v2` wrapper. It binds the source v1 document, the isolation attestation and an encrypted audit archive by SHA-256. The archive covers each original redacted row including its source ID, content hash, run and ingestion identities, exact request projection, artifact link and corresponding ciphertext digest. The command checks the source rows, opens both original bodies and recomputes the witness before sealing. It then independently reopens the new files. Retain any partial outputs after failure. A newly encrypted archive yields a different digest and requires its own review.

Use the same verified wrapper for the two authenticated reviews in each environment. Transfer the following files through the trusted custody channel, retaining their relative paths and mounting the reviewed inputs read-only.

- `capacity-seeds/<typed_seed_sha256>.json`, `capacity-seeds/<source_seed_sha256>.json` and `capacity-seeds/<audit_archive_sha256>.audit`
- The pending native index directory, issuer documents and pinned plans referenced by the original seed
- Every original encrypted response and source-time artifact referenced by the decisions

The receiving runtime must already have governed decryption access with the required key reference and version. Never include keys in the transfer. The ordinary production verifier continues to require its own database audit rows. Only the explicitly reviewed wrapper selects archived audits for a first freeze. Isolated verification requires both live rows to match the archive exactly. In production, if either local capture exists then both must match exactly. A partial or conflicting local pair, mismatched ciphertext, unreadable envelope or contract drift blocks verification. This path inserts no audit rows or facts, grants no additional requests, and leaves all S6, execution and publication approvals in force.

S6 now emits a required `financial_scope_capacity` report from the existing isolated scope-discovery stage. It covers every active financial asset with two independently retained provider bodies and RawAudit identities per asset, derives a source revision and separate evidence/artifact ledger hashes, and records the full logical and physical request ceilings. The receipt binds the exact source-report SHA, candidate image, release provider-identity digest, release universe, financial universe, and a scope-pointer digest. Its nested discovery report and encrypted artifact graph travel in the bundle so the validator can recompute the hashes and check freshness, path safety, complete coverage, and zero fact/publication writes.

This S6 stage uses its own pre-egress scope-discovery owner event. It does not claim production `data_owner` plus `independent_reviewer` approval, and it does not create a production owner ceiling. The receipt is a content-hash graph carried across the trusted handoff boundary; it is not a cryptographic signature or proof of source identity. Production formal publication still requires exact production-side review and an approved owner ceiling. The market `full_universe_capacity` report and the N=1 `akshare_financial_slice` report remain separate evidence and cannot establish full financial scope capacity.

`import_financial_scope_capacity_receipt` is the production-side handoff boundary. It requires an interactively authenticated Django superuser and a non-debug PostgreSQL deployment database. It reads only the exact release manifest, full-scope capacity receipt, nested scope report, and listed encrypted artifacts; it rejects duplicate JSON keys, path traversal, symlinks, special files, unlisted artifacts, digest changes, and file replacement observed during descriptor reads. It reads that graph again inside the import transaction, then rechecks the running candidate and provider binding, active financial universe, production owner and independent-reviewer events, and the exact production owner ceiling before inserting one append-only import-ledger row. Database uniqueness on receipt and scope-pointer hashes plus all three approval event identities prevents importing the same authority chain twice. This command does not run a financial refresh or write financial facts or publications.

Single-owner approval policy (off by default, Owner decision 2026-12-12). With no policy record, the full-market review path keeps dual control exactly as above: distinct `data_owner` and `independent_reviewer` people, and an approver who differs from the recorder. The Owner can append one `single_owner_approval_policy` governance record per environment (`isolated` or `production`) with `record_financial_capacity_governance --stage single_owner_approval_policy`. The same Owner must record it, authenticate it with `approve_financial_capacity_governance`, and may give it an `expires_at`. Revoke it with the existing governance revoke action; revocation, expiry or an environment mismatch returns the path to dual control at the next read. While it is active, the same Owner may fill both review roles through two separate approval events. Each review payload then sets `review_mode` to `single_owner` and names the policy in `single_owner_policy_approval_id`. Event ID and approval ID must still differ, and the approver may record their own review, production ceiling or rehearsal ceiling. Digest, candidate, provider, universe, environment, expiry, ceiling, one-time consumption and per-boundary revalidation checks are unchanged. A single-owner review is never reported as independent: the reviewed manifest, the import-ledger `review` object and its record hash carry `review_mode`, and `review_mode` is part of each hashed review payload, so a later change fails the owner-event digest check. The import authority rechecks the mode against the sealed ledger and locks the policy row with the review and ceiling rows. The first-ten path is unaffected, and the S6 discovery authorization keeps its own recorder rule.

### Read-only rehearsal handoff across databases

Formal task `formal_start` requires the persisted `scope_capacity_import_id` and a successful `capacity_rehearsal_workflow_id`. The discovery approval covers the S6 receipt and discovery manifest. The execution approval covers the measured v3 rehearsal receipt and ordered publication slices. Caller-supplied JSON and hashes cannot replace either authority. The existing local checkpoint path remains available for a local ledger. A local workflow ID colliding with a transferred ledger blocks the transfer.

1. In the original isolated deployment, finish the full rehearsal under a current authenticated ceiling. While that approval is still valid, run the following command with a dedicated existing absolute output root. It checks the ephemeral database identity, build, execution configuration and owner event, streams both ordered ledgers, rechecks the terminal revision and exclusively creates one file. A second verified read must match the exported bytes.

   ```sh
   python manage.py export_financial_capacity_rehearsal \
     --workflow-id <rehearsal-id> --candidate-sha <full-commit> \
     --expected-database-name <isolated-db> --expected-database-host <isolated-host> \
     --output-root <absolute-directory>
   ```

2. Transfer the exact `capacity-rehearsals/<sha256-of-utf8-workflow-id>.json` through the reviewed custody channel. Mount it read-only under the configured artifact root. Preserve the original database, raw responses and audit records. The canonical JSON file has a 64 MiB limit and holds the compact checkpoint, ordered manifest and per-slice evidence. It does not contain the original provider responses or install a runnable database checkpoint.
3. Independently compare the file SHA-256, receipt SHA-256, manifest digest, candidate, times and counters to the isolated run. Bind the file digest as `rehearsal_ledger_sha256` on the authenticated **execution** ceiling only. That approval must follow rehearsal completion, cover the complete measured workload and carry the execution identity. A batch approval, S6 discovery ceiling or approval without the exact digest cannot authorize the mounted file.
4. Use the existing task IDs. The reader rechecks file identity, unique capture and audit references, per-ordinal membership, the evidence hash chain, totals and scope revision. Runtime checks reopen the file on resume and at execution boundaries. Missing, changed or conflicting evidence stops further requests. Keep the same file available for the active workflow. Revoke the execution approval to stop further work and retain the original file for audit. Never substitute another rehearsal under the same workflow ID.

This transfer covers the measured workload. Initial freeze still requires independent access to the approved typed seed, issuer inputs, original bodies and both audit links. Validate those separately before consuming the S6 import. Neither the transfer nor a local synthetic test confers production qualification.

The workflow loads the stored record hash, and its repository locks and revalidates the import, runtime binding, current production scope pointer and both review events, production owner ceiling, and typed manifest/universe/provider/source revision inside one transaction. It appends a separate one-time consumption event with a unique import reference in the same transaction as the formal workflow checkpoint and frozen manifest. A failure rolls back all three writes. An exact retry of the same workflow reconciles by read-back, while any other workflow replay of that import is rejected. Every resume, slice boundary, live-claim return, and activation boundary rechecks the persisted import hash, production review and ceiling authority, current runtime identity, and typed source snapshot, and confirms that the append-only consumption event still belongs to that workflow.

The bundle hash graph has no cryptographic signature or external source-identity proof. Its integrity depends on the existing trusted transfer and custody boundary until a stronger signing authority is established. Production import still binds the exact received bytes to current candidate/runtime and separately authenticated production authorities; a hash alone is not proof that the bundle came from CI.

All three task stages use durable checkpoints with a lease on each in-flight slice. A live duplicate delivery reads the current checkpoint without changing it or repeating provider work. After claim expiry, the workflow records an indeterminate outcome and keeps the orphan claim evidence; it never replays that slice automatically. Each AKShare dual capture uses one route candidate in capacity workflows, so a slice uses at most its two approved logical provider requests.

The production batch uses the issuer plans selected by `prepare_native_financial_batch_inputs`. Before consuming an import, the workflow checks the approved securities, the Main and Balance route, the issuer disclosures and the destination keys. It preserves each security's ordinal in the frozen manifest. The writer records its per-security forecast before committing the facts and audit event. An independent read verifies the committed values, units and source references against both retained responses and the issuer's disclosed precision. A bounded selection or an uncovered required field yields a partial result. The market-wide `equity.financial.fact/current` pointer requires a reconciled full manifest.

For native market activation, reconcile the completed writer run with its checkpoint. Count securities, two originals and audits per security, one committed transaction per security, and one typed witness per stored fact. Check each prewrite forecast and settled batch in writer order, preserving the independent manifest ordinal. A missing writer or changed trigger cannot select a legacy reader. Staging recovery and pointer retries recheck the same manifest, last Main audit and native ledger before reporting success. On a discrepancy, preserve the existing pointer and investigate the original run without sending another request.

The final native pointer check recomputes member content hashes and verifies the ingestion run for each fact, including any explicitly approved continuation. Legacy recovery still acknowledges an already committed activation by its sealed pointer and member identities. The PostgreSQL regression checks native activation from another backend in a read-only repeatable-read transaction. It compares the stored amount, unit, notice, publication identity, audit and outbox. The separate pre-activation verifier retains its row locks and read-committed transaction.

### Reviewed ten-security Publication

Run `prepare_native_financial_batch_inputs --inputs <index> --sha256 <file-digest> --show-batch-scope` before signing. Set `scope_import_id` to JSON `null` for this offline review. The scope digest binds one workflow, build, source manifest, operator and report period through the ten ordered plans. It also binds every filing digest, selected field, qualification, issuer value, unit, precision rule and required metric. After import, fill in the allocated UUID and verify that the scope digest still matches both approvals. Activation requires the final index file digest, and the writer checks its actual import UUID.

The data owner and independent reviewer each use the batch digest as their approval receipt for the same S6 scope report. The production ceiling contains `batch_scope_sha256`, ten slices and twenty requests. Where the import and formal workload bind different capacity receipts, each owner ceiling names its exact receipt and the same batch digest. The original full-scope rehearsal, import validation and one-time consumption apply. The native writer stops after the ten signed securities and records an undisclosed field in each affected slice.

After all ten securities have committed, use `publish_native_financial_batch --candidate-sha <sha> --workflow-id <workflow> --run-id <run> --batch-scope-sha256 <digest> --publish`. The command publishes under `equity.financial.fact/batch-<digest>` using the fenced publication transaction and its required audit event and outbox. The header counts required, eligible, selected and missing fields. Its run links each security to its immutable forecast, both original response audits and its missing metric names. A second process runs the same command without `--publish` to reopen the published pointer, sealed members, issuer evidence and actual values. The receipt reports security coverage and field coverage separately. Readers of the full-market `current` pointer retain their existing coverage contract.

After the import is recorded, an authenticated operator can select its sealed scope report with `record_financial_scope_manifest_pointer --production-import-id` and the expected pointer revision. The selection checks the active universe, live build and provider binding, both signed reviews and the current production ceiling. The transaction reads back the selected report before committing. Repeating an exact selection returns its existing revision. The formal workflow subsequently validates the typed source-time evidence for every active asset.

Ceilings are deployment database records entered from an externally reviewed payload. The superuser entry command requires the payload's approving owner to differ from the authenticated recorder; it cannot synthesize approval evidence. The admin can inspect and revoke an approval, but cannot append one or reactivate a revoked record. Production manifests stream typed-evidence rows in bounded batches, keep only the latest valid source-time fact for each active asset, and stop with a stable block if an asset exceeds the per-asset scan guard.

The global typed-evidence scan guard is 600,000 rows. It is calibrated above the observed production snapshot of 487,624 rows while remaining a fail-closed resource ceiling. Increasing it requires a new production-scale measurement and review. The guard limits evidence discovery only and does not relax the requirement for valid, current, typed AKShare source-time evidence for every active asset.

Generic current-publication rebuilds own only quote, price, and valuation. Their preview and execution result explicitly identify `equity.financial.fact` as deferred with `financial_capacity_receipt_required`; repair and backfill report `partial` while preserving successfully committed market pointers and completed market progress. Any explicit generic financial selection fails before candidate lookup or publication transaction, and the generic financial batch/canonical publisher reject financial execution with stable code `FINANCIAL_CAPACITY_RECEIPT_REQUIRED`. These generic paths do not create financial candidates, current-pointer changes, audit events, or outbox events. `prepare_candidate()` remains a read-and-build boundary for the dedicated formal workflow, which stages and activates only after the full-scope capacity receipt and authenticated production approval checks succeed.

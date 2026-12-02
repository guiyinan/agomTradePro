# Coverage governance

## Source of truth

Repository coverage configuration is owned by `.coveragerc`. Thresholds and completion targets are owned by
`governance/testing_quality_baseline.json`. Workflows must not duplicate those values.

Fast Feedback reads `coverage.domain_module_minimum` through
`run_incremental_domain_coverage.py`; `--fail-under` may only request a stricter
local threshold. RC calls Fast Feedback and the full Nightly workflow at the same
candidate commit. It has no independent coverage threshold or last-commit-only
substitute for the full regression. Coverage XML availability is reported separately
from test step outcomes: a coverage report alone never establishes a passing suite.
See [gate evidence boundaries](../../governance/ARCHITECTURE_GUARDRAILS.md#evidence-levels-and-rc-composition)
for what CI, rehearsal and production acceptance each prove.

Full Nightly collects branch coverage in the main job and in the isolated PostgreSQL
pytest suites. The PostgreSQL job appends its batches to a single raw coverage file.
The main job downloads that input from the same workflow run and commit, records both
input digests in `reports/quality/coverage-inputs.sha256`, and combines executed lines
and arcs before enforcing the repository thresholds. A missing input fails the full
gate. Manual unit-only and PostgreSQL-only runs provide diagnostics independently.

Registered SQLite current-data and Celery checks run on their own hosted runner alongside
PostgreSQL. The main quality report checks each manifest outcome. Covered pytest slices
append raw measurements and defer cumulative terminal output to finalization. Integration
and guardrail suites still produce their required XML reports.

The full unit suite has its own SQLite runner and 45-minute pytest limit. It publishes
its JUnit result, lifecycle diagnostics and raw branch measurements under a run- and
commit-specific artifact name. After verifying the unit job passed, the main runner
restores that raw file as the starting coverage database. A separate step renders the
unit text, XML and HTML reports before the remaining suites append their measurements.
The final gate still consumes the main database and the matching PostgreSQL database.

The native financial suites cover retained statutory sources, publication locking,
and snapshot provenance on disposable databases. The publication suite measures its
5,001-member lock-latency case once with the tracer disabled. All other snapshot
cases append to the PostgreSQL coverage file. The financial JUnit reports must
contain executed cases with zero skips.

The native owner browser journeys and ownership ledger tests use separate disposable
PostgreSQL databases. The gate checks their JUnit receipts for executed cases.

The combined Python coverage data is projected into these reports:

| Scope | Included source | Report |
|---|---|---|
| `apps` | `apps/` | `reports/quality/coverage-apps.xml` |
| `core` | `core/` | `reports/quality/coverage-core.xml` |
| `shared` | `shared/` | `reports/quality/coverage-shared.xml` |
| `sdk` | `sdk/agomtradepro/`, `sdk/agomtradepro_mcp/` | `reports/quality/coverage-sdk.xml` |
| combined/final | all configured Python sources | `reports/quality/coverage-final.xml` |

`scripts/generate_coverage_reports.py` is the only report projection command. It also writes
`coverage-manifest.json` with the commit SHA, UTC generation time, configuration digest and report
digests. `git_dirty` must be `false` for release evidence.

`coverage-final-details.json` preserves coverage.py's executable/missing line and branch-arc data.
`coverage-inventory.json` aggregates the same evidence by source scope, app module, architecture
layer, and file so prioritization does not depend on manually reading XML.

`scripts/generate_quality_report.py` reads those four scope reports and publishes their line and
branch values independently. Its `overall_coverage` is the `apps` repository value, not an average
of cumulative Unit/Integration/Guardrail reports.

## Script reliability pilot

GOV-05 measures its three Python entrypoints with the independent
`config/coverage/gov05-script-reliability.coveragerc` profile. The profile measures branches and
includes Python subprocesses so CLI refusals count. The initial per-entrypoint floors live under
`coverage.script_reliability` in the quality baseline. The POSIX restore script is measured
separately by the outcomes of its isolated CLI safety tests, including whether mocked destructive
commands were reached. The pilot uses a separate coverage data file and denominator.

For an isolated Python coverage run, use coverage.py 7.10 or newer and a fresh output directory.

```bash
mkdir -p .tmp
output=$(mktemp -d .tmp/gov05-coverage.XXXXXX)
export COVERAGE_FILE="$PWD/$output/.coverage"
profile=config/coverage/gov05-script-reliability.coveragerc
python -m coverage run --rcfile="$profile" -m pytest -q \
  tests/unit/test_decision_write_surface_freeze.py \
  tests/unit/test_web_to_tui_cutover_readiness.py \
  tests/unit/data_center/test_data02_reconciliation_evidence.py
python -m coverage combine --rcfile="$profile" --keep
python -m coverage json --rcfile="$profile" -o "$output/coverage.json"
```

Compare `covered_lines / num_statements` and `covered_branches / num_branches` for each entrypoint
with its own floor. Fast Feedback selects each entrypoint's CLI contract tests on a source-only
change through the existing `logic_guardrails` profile.

## Branch measurement

Branch measurement is enabled globally. A report with `branches-valid=0` is rejected for every
required scope, even when its temporary branch threshold is zero. This prevents an old line-only
report from satisfying the gate.

The ratchet evaluates:

- `apps` repository line and branch coverage;
- per-App line coverage;
- optional per-App overrides from `coverage.module_minimums`, used to lock completed remediation
  modules above the shared core/default floor;
- Domain line and branch coverage, with `domain_module_minimums` and
  `domain_branch_minimums` providing explicit per-Domain floors while the shared defaults remain
  unchanged;
- independent line and branch totals for `apps/core/shared/sdk`;
- missing required reports.

New scopes begin with an observed baseline after a complete merged run. A temporary zero threshold
means “baseline collection is not complete”; it is not an accepted completion state. After T0
evidence is generated, each value must be replaced with the rounded-down reproducible result and
may only increase.

When independently developed branches change a scope's executable-branch denominator before they
are integrated, the integration branch must run the complete collection again and record a fresh
merged baseline. This is a denominator reconciliation, not permission to lower a threshold for an
unchanged code tree. The 2026-07-29 consolidation rebuilt the Domain branch baselines after 64
Domain files changed by 4,710 insertions and 2,178 deletions; subsequent changes ratchet from that
merged result.

The 2026-09-05 reconciliation is bound to commit
`d5f5e86963029e7c1dc353d2d2b7db2ef7c31d83`, Nightly run `33938041618`, coverage artifact
`9962383584`, and manifest SHA-256
`ec5a0dee1344f0bf7e38e00911e9af7c5198b1fbd703258f2b21d797a379088e`. The manifest reports
`git_dirty=false`; every report digest was reverified after download. All four source scopes passed
their existing line and branch floors, while 44 current Domains were remeasured after denominator
growth since the previous green Nightly. Four line floors use explicit per-Domain overrides instead
of weakening the shared 90% default, and every Domain branch floor is the complete run's
one-decimal rounded-down result. Restoring those four line exceptions to 90% and the ten decreased
branch floors to their pre-reconciliation values remains P2 test debt; the reconciliation itself is
not evidence that missing behavior has become tested.

The first restoration slice completed on 2026-09-06 at commit
`9467ef288d4683164abb2e6ffa41868908673087`, Nightly run `33976314247`, coverage artifact
`9974233955`, and manifest SHA-256
`e1dd207bd83f12940bc7c7e302ef56261d8e15163725ccad0df2c849a1517e9a`. The git-clean,
internally hash-verified artifact reports Broker Execution Domain at `1424/1571` lines and
`447/578` branches and Macro Factor Domain at `2656/2948` lines. The Broker Execution and Macro
Factor line overrides were therefore removed so the shared 90% line floor applies, and the Broker
Execution branch floor was raised from 75.9% to 77.2%. No floor was lowered. Research and Signal
line exceptions and nine branch restoration targets remain explicit P2 debt.

The final restoration slice completed on 2026-09-06 at commit
`79f91c2e6536ffca550a3c19c03b96fcf8dcc75d`, Nightly run `34025990248`, coverage artifact
`9988878086`, and manifest SHA-256
`12afdb01fe3bd5025388708122ca88a2039204c2a98c23ff3ff5950c32275efb`. The git-clean,
internally hash-verified artifact restores Research and Signal Domain line coverage to `90.0%`
and `94.7%`, respectively. It also verifies the nine registered branch targets: Agent Runtime
`100.0%`, Audit `84.9%`, Data Center `87.5%`, Operational Readiness `100.0%`, Policy `80.0%`,
Portfolio `85.5%`, Regime `79.9%`, Risk Center `97.8%`, and Signal `87.8%`. The last two line
overrides were removed and all nine branch floors were raised to their pre-registered restoration
targets. No floor was lowered; DATA-12 closes the reconciled Domain coverage debt.

## Local evidence workflow

Each pytest layer appends to the same coverage data:

```powershell
python -m coverage erase
python -m pytest tests/unit/ -q --cov --cov-config=.coveragerc
python -m pytest tests/component/ -q --cov --cov-config=.coveragerc --cov-append
python -m pytest tests/api/ tests/migrations/ -q `
  --cov --cov-config=.coveragerc --cov-append
python -m pytest tests/integration/ `
  -m "not live_required and not optional_runtime and not diagnostic" `
  -q --cov --cov-config=.coveragerc --cov-append
python -m pytest apps/ sdk/tests/ tests/e2e/ tests/guardrails/ -q `
  --cov --cov-config=.coveragerc --cov-append
python scripts/generate_coverage_reports.py --check
```

Do not run a second non-append pytest-cov command while a merged collection is in progress; it can
erase the shared `.coverage` file.

## Browser and frontend evidence

Browser coverage and Python import coverage are different evidence:

- `npm run test:tui-js:ci` writes `reports/quality/frontend-node-tests.xml`;
- Playwright writes JUnit, logs, screenshots, video or trace for user journeys;
- Playwright does not publish Python line coverage;
- Node and Playwright results are never merged into Python XML.

This keeps “Django modules were imported while a browser test ran” from being presented as proof
that frontend behavior or server branches were exercised.

## Failure handling

A complete baseline records every suite exit code. A failed layer does not authorize lowering a
threshold, increasing `omit`, or adding a skip. Fix the failure or record the suite as an explicit
unverified risk. Live network and optional runtime suites remain separately reported.

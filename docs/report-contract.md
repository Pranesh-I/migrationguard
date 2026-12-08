# Report contract `report-v1`

This contract covers analysis reports for the dashboard (tasks 069–078) and the GitHub check (tasks 061–068). It is frozen. Build against it and the [example reports](../backend/tests/contract/reports/v1/), not against the current behavior of the analyzer.

| Source of truth | Location |
| --- | --- |
| Response schemas (`ReportDetail`, `ReportSummary`, `JobStatus`, `Finding`) | [`openapi.json`](../backend/tests/contract/openapi.json), served at `/api/v1/openapi.json` |
| Example reports | [`backend/tests/contract/reports/v1/`](../backend/tests/contract/reports/v1/) |
| Frozen enumerations and the shareable excerpt | [`app/analysis/report_contract.py`](../backend/app/analysis/report_contract.py) |
| Tests that enforce all of the above | [`tests/contract/test_report_fixtures.py`](../backend/tests/contract/test_report_fixtures.py) |

## Example reports

Each fixture holds the uploaded `migration_files`, the `job` returned by `GET /api/v1/jobs/{id}`, the `report` returned by `GET /api/v1/reports/{id}` (or `null`), and the `excerpt` that may be shared outside the platform. The real parser, rules, verdict policy, worker report assembly and API models generate the fixtures. A test fails if the analyzer's output drifts from them.

| Fixture | Change | Verdict | Why |
| --- | --- | --- | --- |
| `01_destructive` | `DROP COLUMN users.email` | BLOCK, HIGH | User and Order read the column. Payment only reads `users.id` and is excluded. |
| `02_additive` | Nullable column, no default | PASS, LOW | Supported change, full coverage, rehearsal passed |
| `03_uncertainty` | Same nullable column | REVIEW, LOW | The active Order version has a stale heartbeat, so coverage is `UNKNOWN`. |
| `04_unsupported` | Defaulted column, `UPDATE`, `CREATE FUNCTION` | REVIEW, MEDIUM | Unmodeled statements stop projection (`unsupported_change`). |
| `05_platform_failure` | Any | No report | The job is `FAILED` with `attempts_exhausted`. The check fails with a retry message. |

The analyzer skips rehearsal when the static verdict is already BLOCK, so `01_destructive` reports `rehearsal: SKIPPED`.

## Report fields

`report_format` is always `"report-v1"`. Clients should check it and refuse unknown formats.

The verdict, max severity, coverage and rehearsal are stored separately. The final verdict applies this precedence:

| Verdict | Any of these `verdict_reasons` |
| --- | --- |
| BLOCK | `high_or_critical_severity`, `rehearsal_failed` |
| REVIEW | `medium_severity`, `rehearsal_error`, `rehearsal_skipped`, `unknown_coverage`, `baseline_mismatch`, `unsupported_change` |
| PASS | None. Requires LOW severity, `OBSERVED` coverage and a `PASSED` rehearsal. |

A BLOCK report also lists any REVIEW reasons that apply.

| Field | Values |
| --- | --- |
| `max_severity`, `findings[].severity` | `LOW`, `MEDIUM`, `HIGH`, `CRITICAL` |
| `coverage` | `OBSERVED`, `UNKNOWN` |
| `coverage_reasons` | `missing_inventory`, `missing_baseline`, `missing_heartbeat`, `stale_heartbeat`, `snapshot_mismatch`, `unresolved_queries`, `dropped_queries`, `cutoff_overlap` |
| `rehearsal` | `PASSED`, `FAILED` (deterministic SQL or invariant failure), `SKIPPED`, `ERROR` |

Findings are ordered by severity (highest first), then by file and statement position.

## Findings and evidence

Each finding has these fields:

- **`rule_id`:** which rule fired.
- **`object_key` and `original_object`:** the object before and after earlier renames.
- **`source`:** the file `path`, the 1-based `file_sequence` and `statement_index`, and character offsets.
- **`reasons`:** machine codes that explain the finding.
- **`coverage`:** coverage status and reasons for this finding.
- **`affected_versions`, `historical_evidence`, `uncertain_evidence`:** service and version pairs, each with the dependency evidence behind it.
- **`remediation`:** suggested steps, in order.

Rule IDs under the `postgresql-v1` catalog:

| Group | Rule IDs |
| --- | --- |
| Destructive (HIGH, or CRITICAL across several configured critical objects) | `schema.drop_table`, `schema.drop_column`, `schema.rename_table`, `schema.rename_column` |
| Review (MEDIUM, or HIGH when incompatibility is proven) | `schema.alter_column_type`, `schema.set_not_null`, `schema.drop_not_null`, `schema.create_index`, `schema.drop_index`, `schema.add_constraint`, `schema.drop_constraint`, `schema.custom_expression`, `schema.add_not_null_column`, `schema.add_column_default`, `schema.add_column_shape_dependency` |
| Low risk | `schema.add_nullable_column`, `schema.create_table` |
| Not modeled | `schema.unsupported_operation` |

Each dependency evidence item has `source: "observed"` (from the runtime adapter, with counts and first and last observation times) or `source: "declared"` (added by a user, with an expiry and provenance). Finding and evidence reasons form an open set of snake_case codes that match `[a-z][a-z0-9_]{0,63}`. Show unknown codes as-is, and never parse them as text.

## Jobs, status codes and failures

Job `state` is one of `QUEUED`, `RUNNING`, `COMPLETED` or `FAILED`. `report_id` is set only for `COMPLETED` jobs. On a `QUEUED` job, `error_code` explains a pending retry. On a `FAILED` job, it is final.

| `error_code` | Meaning | Retry by requesting a new check? |
| --- | --- | --- |
| `temporary_worker_failure`, `lease_expired`, `attempts_exhausted` | Infrastructure failure | Yes |
| `invalid_frozen_input`, `invalid_static_result` | The installed analyzer cannot use these inputs | No, an admin must review |

| HTTP status | Report and job routes |
| --- | --- |
| 200 | Report or job returned |
| 202 | Analysis or rerun accepted. The response contains `job_id` and `status_url`. |
| 401 | Not signed in |
| 403 | Role cannot perform the action, such as a Viewer requesting a rerun |
| 404 | Unknown ID, or a resource belonging to another organization |
| 409 | State conflict: `job_pending` (rerun before the job finishes), `rerun_generation_exhausted`, `idempotency_conflict` (key reused for a different payload), `baseline_required`, `fixture_unavailable`, `analysis_evidence_too_large` |
| 422 | Malformed ID, cursor or field |

Error bodies contain `code`, `message`, `request_id` and optional `field_errors`.

## Shareable excerpt

`shareable_excerpt(report)` is the only report data that may leave the platform, for example in a GitHub check summary. It keeps the verdict fields and up to 20 findings, with the total in `findings_total`. For each finding it keeps the rule ID, severity, object name, file and statement number, reason codes, affected and uncertain service versions, and remediation. It drops evidence provenance, declaring users, snapshot digests, observation details and byte offsets, and it removes any reason that is not a plain code. `failure_excerpt(job)` covers a failed job that has no report.

Reports never contain SQL text. Findings point to statements by file and position, and remediation names only schema objects. Every fixture's SQL contains private literals and comments, and the tests check that none of them appear in a report or an excerpt.

## Changing the contract

- **Compatible changes:** a new rule ID, reason code or optional field. Update `report_contract.py`, regenerate the fixtures and update this page in the same pull request:

  ```powershell
  docker compose run --rm --build -v ./backend:/src -w /src tests python -m tests.contract.reports.scenarios --write
  ```

- **Breaking changes:** renaming or removing a value, or changing a field's meaning or a verdict rule. These need `report-v2`: a new format value, a new `reports/v2/` fixture set, and support for both formats until the dashboard and GitHub check move over.

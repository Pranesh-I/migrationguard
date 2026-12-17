# Architecture decision records

These records explain the first-release implementation choices and their operational consequences. Each is accepted for the PostgreSQL v1 scope.

| Decision | Record |
| --- | --- |
| Platform stack, durable state, queue recovery and tenant identity | [0001 Platform and job state](0001-platform-and-job-state.md) |
| Metadata-only collection, opt-in telemetry and deterministic verdicts | [0002 Evidence and analysis](0002-evidence-and-analysis.md) |
| Restricted synthetic rehearsal and runner protocol | [Runner execution profile](runner.md) |
| GitHub current-head checks, immutable delivery, and recovery | [0003 GitHub and release operations](0003-github-and-release-operations.md) |

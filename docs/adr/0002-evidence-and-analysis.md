# ADR 0002 — Evidence collection and compatibility analysis

**Accepted — PostgreSQL v1**

## Context

Compatibility assessment needs stable schema inputs and service-linked evidence without centralizing target credentials, raw runtime SQL or query parameter values. Unsupported operations and missing observation coverage need visible outcomes.

## Decision

Use a metadata-only PostgreSQL catalog collector to export an immutable, canonical schema manifest and its hash. Keep the target connection on the collector host. An organization administrator selects the approved baseline. The opt-in SQLAlchemy adapter maps supported queries to object and deployed-version dependencies, builds bounded telemetry batches and reports unresolved/dropped observations and heartbeats. Declared dependencies supplement otherwise uninstrumented work. Storage and reporting retain provenance for each finding.

Use SQLGlot for supported PostgreSQL migration projection, a deterministic versioned rule catalog for severity and impact, and the explicit PASS/REVIEW/BLOCK verdict policy. Unknown coverage or incomplete modeling requires review; high/critical findings and deterministic rehearsal failures block. PASS requires successful eligible rehearsal. Freeze baseline and evidence on job submission so later observations do not alter historical findings. Restrict execution to the versioned approved synthetic fixture policy in the [runner profile](runner.md).

## Consequences

A destructive migration can execute successfully in the synthetic guest and still be incompatible with known readers. The report distinguishes observed, uncertain and historical versions. Treat an absent observation as evidence of absence only with OBSERVED coverage. Unsupported SQL, unresolved search paths, uninstrumented clients and missing heartbeats remain limitations. The analyzer handles metadata and schema projection; it cannot guarantee arbitrary production queries, workload behavior or safe data migration. See [supported operations](../../README.md#analysis-milestone-supported-operations-and-coverage-gaps), [report contract](../report-contract.md), and [demo evidence](../demo.md).

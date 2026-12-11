from copy import deepcopy

from app.analysis.operations import MigrationProjection
from app.api.schemas.internal_runner import MAX_REHEARSAL_CHANGES, MAX_RESULT_BYTES, SandboxResult
from tools.runner_controller.outcome import rehearsal_diff
from tools.runner_controller.tests.test_controller import MANIFEST


def test_diff_bounds_catalog_references_and_omits_definitions():
    after = deepcopy(MANIFEST)
    columns = after["schemas"][0]["tables"][0]["columns"]
    for i in range(MAX_REHEARSAL_CHANGES + 1):
        columns.append({
            "name": "long_" + str(i).zfill(2) + "a" * 56,
            "default": "fixture value should not appear",
        })
    columns.append({"name": "Unsafe name with spaces", "default": "private literal"})
    projection = MigrationProjection(operations=(), tables=(), complete=True)
    diff = rehearsal_diff(MANIFEST, after, projection)
    document = SandboxResult(status="PASSED", duration_ms=1, schema_diff=diff)
    output = document.model_dump_json(exclude_none=True)
    assert diff.total_changes == MAX_REHEARSAL_CHANGES + 2
    assert len(diff.changes) == MAX_REHEARSAL_CHANGES
    assert "Unsafe name" not in output
    assert "default" not in output and "fixture value" not in output
    assert len(output.encode()) < MAX_RESULT_BYTES
    assert SandboxResult.model_validate_json(output) == document

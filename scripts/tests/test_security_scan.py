"""Security scan coverage and exceptions must fail closed."""

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "security_scan", Path(__file__).resolve().parents[2] / "scripts/security-scan.py",
)
scan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scan)
pytestmark = pytest.mark.unit


def test_empty_or_partial_dependency_scan_never_passes():
    pip = {"Type": "pip", "Packages": [{"Name": "fixture"}]}
    npm = {"Type": "npm", "Packages": [{"Name": "fixture"}]}
    for report in ({}, {"Results": [pip, npm]},
                   {"Results": [pip, pip, npm | {"Packages": []}]}):
        with pytest.raises(ValueError, match="both Python locks"):
            scan.validate_dependencies(report)
    scan.validate_dependencies({"Results": [pip, pip, npm]})


def test_review_is_scoped_to_exact_target_package_version_and_advisory():
    finding = {"target": "backend", "id": "CVE-fixture", "package": "fixture", "version": "1"}
    review = finding | {"reason": "Fixture-only test", "owner": "maintainer",
                        "expires": (datetime.now(UTC).date() + timedelta(days=1)).isoformat()}
    assert scan.reviewed(finding, [review])
    for field in finding:
        assert not scan.reviewed(finding | {field: "different"}, [review])
    for invalid in (review | {"owner": ""}, review | {"reason": ""},
                    review | {"expires": "2000-01-01"}):
        with pytest.raises(ValueError):
            scan.reviewed(finding, [invalid])

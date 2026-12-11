"""Fail-closed eligibility policy for the first PostgreSQL rehearsal profile."""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from types import MappingProxyType
from typing import Literal

from app.analysis.operations import OperationKind
from app.analysis.parser import MigrationSource, project_migration
from app.analysis.schema import canonicalize_manifest


@dataclass(frozen=True, slots=True)
class ExecutionProfile:
    name: str
    postgres_major: int = 16
    max_files: int = 10
    max_bytes: int = 512 * 1024
    max_statements: int = 100
    statement_timeout_seconds: int = 15
    lock_timeout_seconds: int = 2
    wall_timeout_seconds: int = 60
    memory_mib: int = 512
    cpu_count: int = 1
    tmpfs_mib: int = 256
    pids_limit: int = 128
    max_concurrent_guests: int = 1


@dataclass(frozen=True, slots=True)
class FixtureRecipe:
    bootstrap_path: str
    bootstrap_sha256: str
    allowed_tables: frozenset[str]


PROFILE = ExecutionProfile("postgres16-v1")
RECIPES = MappingProxyType({
    "shopsphere-v1": FixtureRecipe(
        "demo/shopsphere/baseline/010-schema-and-seed.sql",
        "df0f9717c3e9f8fd4d5ab0f02afd2e5cd62b3e8f7f826128effe02af538b65ab",
        frozenset({"public.users"}),
    ),
})


@dataclass(frozen=True, slots=True)
class Eligibility:
    decision: Literal["ELIGIBLE", "REVIEW"]
    reason: str | None = None
    file_sequence: int | None = None
    statement_index: int | None = None


_IDENTIFIER = r"[a-z_][a-z_0-9]{0,62}"
_SPACE = r"[ \t\r\n]+"
_TARGET = rf"ALTER{_SPACE}TABLE{_SPACE}(?P<table>{_IDENTIFIER}\.{_IDENTIFIER}){_SPACE}"
_GRAMMAR = (
    (OperationKind.ADD_COLUMN, re.compile(
        rf"{_TARGET}ADD{_SPACE}COLUMN{_SPACE}{_IDENTIFIER}{_SPACE}"
        r"(?:text|bigint|integer|boolean)", re.ASCII | re.IGNORECASE,
    )),
    (OperationKind.RENAME_COLUMN, re.compile(
        rf"{_TARGET}RENAME{_SPACE}COLUMN{_SPACE}{_IDENTIFIER}{_SPACE}TO{_SPACE}{_IDENTIFIER}",
        re.ASCII | re.IGNORECASE,
    )),
    (OperationKind.DROP_COLUMN, re.compile(
        rf"{_TARGET}DROP{_SPACE}COLUMN{_SPACE}{_IDENTIFIER}(?:{_SPACE}RESTRICT)?",
        re.ASCII | re.IGNORECASE,
    )),
)
_IMAGE_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_PATH_COMPONENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*")


def assess_execution(
    files: Sequence[MigrationSource], baseline: dict, *, profile_name: str,
    fixture_key: str, bootstrap_sha256: str, baseline_sha256: str,
    image_digest: str, approved_image_digest: str | None,
) -> Eligibility:
    """Check a candidate against trusted profile inputs, without running SQL."""
    if profile_name != PROFILE.name:
        return Eligibility("REVIEW", "unknown_execution_profile")
    recipe = RECIPES.get(fixture_key)
    if recipe is None or recipe.bootstrap_sha256 != bootstrap_sha256:
        return Eligibility("REVIEW", "unapproved_fixture")
    if not _IMAGE_DIGEST.fullmatch(image_digest) or image_digest != approved_image_digest:
        return Eligibility("REVIEW", "unapproved_runner_image")
    try:
        manifest = canonicalize_manifest(json.dumps(baseline).encode())
    except (TypeError, ValueError, RecursionError):
        return Eligibility("REVIEW", "invalid_baseline")
    if manifest.sha256 != baseline_sha256:
        return Eligibility("REVIEW", "baseline_mismatch")
    if not 1 <= len(files) <= PROFILE.max_files:
        return Eligibility("REVIEW", "file_count_limit")

    ordered = sorted(files, key=lambda file: file.sequence)
    seen_paths = set()
    expected = []
    total_bytes = 0
    for sequence, file in enumerate(ordered, 1):
        if (
            file.sequence != sequence or len(file.path) > 255
            or not file.path.lower().endswith(".sql")
            or any(not _PATH_COMPONENT.fullmatch(part) or part.endswith(".")
                   for part in file.path.split("/"))
            or file.path.lower() in seen_paths
        ):
            return Eligibility("REVIEW", "invalid_migration_bundle", sequence)
        seen_paths.add(file.path.lower())
        try:
            encoded = file.sql_text.encode("utf-8")
        except UnicodeError:
            return Eligibility("REVIEW", "invalid_migration_bundle", sequence)
        total_bytes += len(encoded)
        if total_bytes > PROFILE.max_bytes:
            return Eligibility("REVIEW", "bundle_size_limit", sequence)
        if sha256(encoded).hexdigest() != file.sha256:
            return Eligibility("REVIEW", "migration_checksum_mismatch", sequence)

        # Accepted statements contain no strings, comments, quoted names, or embedded delimiters.
        statements = file.sql_text.split(";")
        if len(statements) < 2 or statements.pop().strip(" \t\r\n"):
            return Eligibility("REVIEW", "unsupported_execution_grammar", sequence)
        for index, statement in enumerate(statements, 1):
            if len(expected) >= PROFILE.max_statements:
                return Eligibility("REVIEW", "statement_count_limit", sequence, index)
            for kind, pattern in _GRAMMAR:
                match = pattern.fullmatch(statement.strip(" \t\r\n"))
                if match and match["table"].lower() in recipe.allowed_tables:
                    expected.append((kind, sequence, index))
                    break
            else:
                return Eligibility("REVIEW", "unsupported_execution_grammar", sequence, index)

    # Check the analyzer's AST-derived operation and the projected baseline at every ordinal.
    projection = project_migration(ordered, json.loads(manifest.canonical_bytes))
    if len(projection.operations) != len(expected):
        return Eligibility("REVIEW", "unsupported_execution_ast")
    for operation, (kind, sequence, index) in zip(projection.operations, expected, strict=True):
        if (
            operation.kind != kind or operation.status != "applied" or operation.reason
            or operation.source.file_sequence != sequence
            or operation.source.statement_index != index
        ):
            return Eligibility("REVIEW", "unsupported_execution_ast", sequence, index)
    return Eligibility("ELIGIBLE")

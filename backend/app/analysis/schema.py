"""Validate and fingerprint PostgreSQL 16 collector manifests."""

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

MANIFEST_VERSION = 1
POSTGRES_MAJOR = 16
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_SCHEMAS = 32
MAX_TABLES = 1024
MAX_COLUMNS = 1600
MAX_CONSTRAINTS = 512
MAX_INDEXES = 512
MAX_UNSUPPORTED_FEATURES = 2048


class ManifestError(ValueError):
    """A safe error for rejected schema inputs."""


@dataclass(frozen=True, slots=True)
class CanonicalManifest:
    canonical_bytes: bytes
    sha256: str


def _valid_identifier(value: str) -> str:
    if "\0" in value or len(value.encode("utf-8")) > 63:
        raise ValueError("Expected a PostgreSQL identifier")
    return value


Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=63), AfterValidator(_valid_identifier),
]
Definition = Annotated[
    str, StringConstraints(min_length=1, max_length=32768, pattern=r"^[^\x00]+$"),
]
FeatureKind = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,47}$")]
CollectionTime = Annotated[str, StringConstraints(min_length=1, max_length=64)]


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class _Column(_Model):
    name: Identifier
    position: Annotated[int, Field(ge=1, le=MAX_COLUMNS)]
    type: Definition
    nullable: bool
    default: Definition | None
    identity: Literal["a", "d"] | None
    generated: Definition | None


class _Constraint(_Model):
    name: Identifier
    kind: Literal["c", "f", "p", "u", "t", "x"]
    definition: Definition
    validated: bool


class _Index(_Model):
    name: Identifier
    definition: Definition
    unique: bool
    primary: bool
    valid: bool


class _Table(_Model):
    name: Identifier
    columns: Annotated[list[_Column], Field(max_length=MAX_COLUMNS)]
    constraints: Annotated[list[_Constraint], Field(max_length=MAX_CONSTRAINTS)]
    indexes: Annotated[list[_Index], Field(max_length=MAX_INDEXES)]


class _Schema(_Model):
    name: Identifier
    tables: Annotated[list[_Table], Field(max_length=MAX_TABLES)]


class _Feature(_Model):
    schema_name: Identifier = Field(alias="schema")
    relation: Identifier | None
    name: Identifier
    kind: FeatureKind


class _Manifest(_Model):
    manifest_version: int
    postgres_major: int
    collected_at: CollectionTime | None = Field(default=None, exclude=True)
    schemas: Annotated[list[_Schema], Field(min_length=1, max_length=MAX_SCHEMAS)]
    unsupported_features: Annotated[list[_Feature], Field(max_length=MAX_UNSUPPORTED_FEATURES)]


def _unique(values: Iterable[object], label: str) -> None:
    seen = set()
    for value in values:
        if value in seen:
            raise ManifestError(f"Duplicate {label} in schema manifest")
        seen.add(value)


def _json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ManifestError("Duplicate JSON property in schema manifest")
    return fields


def _normalize(manifest: _Manifest) -> None:
    if manifest.manifest_version != MANIFEST_VERSION:
        raise ManifestError("Unsupported schema manifest version")
    if manifest.postgres_major != POSTGRES_MAJOR:
        raise ManifestError("Schema manifests require PostgreSQL major version 16")
    if sum(len(schema.tables) for schema in manifest.schemas) > MAX_TABLES:
        raise ManifestError("Schema manifest contains too many tables")

    schema_names = {schema.name for schema in manifest.schemas}
    _unique((schema.name for schema in manifest.schemas), "schema name")
    manifest.schemas.sort(key=lambda schema: schema.name)
    for schema in manifest.schemas:
        if schema.name.startswith("pg_") or schema.name == "information_schema":
            raise ManifestError("System schemas are excluded from schema manifests")
        _unique((table.name for table in schema.tables), "table name")
        schema.tables.sort(key=lambda table: table.name)
        for table in schema.tables:
            _unique((column.name for column in table.columns), "column name")
            _unique((column.position for column in table.columns), "column position")
            _unique((constraint.name for constraint in table.constraints), "constraint name")
            _unique((index.name for index in table.indexes), "index name")
            table.columns.sort(key=lambda column: column.position)
            table.constraints.sort(key=lambda constraint: constraint.name)
            table.indexes.sort(key=lambda index: index.name)

    def feature_key(feature: _Feature) -> tuple[str, str, str, str]:
        return feature.schema_name, feature.relation or "", feature.kind, feature.name

    if any(feature.schema_name not in schema_names for feature in manifest.unsupported_features):
        raise ManifestError("An unsupported feature is outside the manifest schema scope")
    _unique(map(feature_key, manifest.unsupported_features), "unsupported feature")
    manifest.unsupported_features.sort(key=feature_key)


def canonicalize_manifest(raw: bytes) -> CanonicalManifest:
    """Return compact UTF-8 JSON and SHA-256 over its structural fields.

    Collection arrival order and the optional collected_at value have no effect.
    PostgreSQL column positions and DDL definitions remain significant.
    """
    if not 1 <= len(raw) <= MAX_MANIFEST_BYTES:
        raise ManifestError("Schema manifest exceeds the byte limit or is empty")
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_json_object)
    except ManifestError:
        raise
    except (ValueError, RecursionError):
        raise ManifestError("Schema manifest must be valid UTF-8 JSON") from None
    try:
        manifest = _Manifest.model_validate(payload)
    except (ValidationError, UnicodeError):
        raise ManifestError("Schema manifest contains invalid or oversized fields") from None
    _normalize(manifest)
    try:
        canonical_bytes = json.dumps(
            manifest.model_dump(by_alias=True),
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
    except UnicodeError:
        raise ManifestError("Schema manifest contains invalid Unicode") from None
    if len(canonical_bytes) > MAX_MANIFEST_BYTES:
        raise ManifestError("Canonical schema manifest exceeds the byte limit")
    return CanonicalManifest(canonical_bytes, hashlib.sha256(canonical_bytes).hexdigest())

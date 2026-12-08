"""The rehearsal profile admits only reviewed SQL with independently pinned inputs."""

import json
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

import pytest

from app.analysis.executable import PROFILE, RECIPES, assess_execution
from app.analysis.schema import canonicalize_manifest

pytestmark = pytest.mark.unit

_RECIPE = "shopsphere-v1"
_IMAGE = "sha256:" + "a" * 64
_MANIFEST = {
    "manifest_version": 1, "postgres_major": 16, "unsupported_features": [],
    "schemas": [{
        "name": "public",
        "tables": [{
            "name": "users", "indexes": [], "constraints": [],
            "columns": [
                {"name": "email", "position": 1, "type": "text", "nullable": False,
                 "default": None, "identity": None, "generated": None},
            ],
        }],
    }],
}
_BASELINE_HASH = canonicalize_manifest(json.dumps(_MANIFEST).encode()).sha256


@dataclass(frozen=True)
class File:
    sequence: int
    path: str
    sql_text: str
    sha256: str


def source(sql, number=1):
    return File(number, f"change-{number}.sql", sql, sha256(sql.encode()).hexdigest())


def assess(files, baseline=_MANIFEST, **overrides):
    pins = {
        "profile_name": PROFILE.name, "fixture_key": _RECIPE,
        "bootstrap_sha256": RECIPES[_RECIPE].bootstrap_sha256, "baseline_sha256": _BASELINE_HASH,
        "image_digest": _IMAGE, "approved_image_digest": _IMAGE,
    }
    return assess_execution(files, baseline, **(pins | overrides))


def test_reviewed_column_operations_follow_bundle_order():
    files = [
        source("ALTER TABLE public.users DROP COLUMN nickname RESTRICT;", 3),
        source("ALTER TABLE public.users RENAME COLUMN note TO nickname;", 2),
        source("alter table PUBLIC.USERS add column note text;\n"),
    ]
    verdict = assess(files)
    assert verdict.decision == "ELIGIBLE" and verdict.reason is None


@pytest.mark.parametrize("sql", [
    "BEGIN; ALTER TABLE public.users ADD COLUMN note text; COMMIT;",
    "ALTER TABLE public.users ADD COLUMN note text DEFAULT 'synthetic';",
    "ALTER TABLE public.users ADD COLUMN note text NOT NULL;",
    "ALTER TABLE public.users ADD COLUMN IF NOT EXISTS note text;",
    "ALTER TABLE public.users ADD COLUMN note text, DROP COLUMN email;",
    "ALTER TABLE public.users DROP COLUMN email CASCADE;",
    "ALTER TABLE public.users ALTER COLUMN email TYPE varchar(40);",
    "ALTER TABLE public.users ADD COLUMN note text[];",
    "ALTER TABLE public.users ADD COLUMN note public.custom_type;",
    "ALTER TABLE public.orders ADD COLUMN note text;",
    "ALTER TABLE users ADD COLUMN note text;",
    'ALTER TABLE public."users" ADD COLUMN note text;',
    "CREATE TABLE public.sample (id integer);",
    "CREATE INDEX CONCURRENTLY idx ON public.users (email);",
    "CREATE VIEW public.people AS SELECT email FROM public.users;",
    "ALTER TABLE public.users ADD COLUMN note text;\n\\echo demo;",
    "/* comment */ ALTER TABLE public.users ADD COLUMN note text;",
    "ALTER TABLE public.users ADD COLUMN note text",
])
def test_unreviewed_grammar_is_review(sql):
    result = assess([source(sql)])
    assert result.decision == "REVIEW"
    assert result.reason == "unsupported_execution_grammar"
    assert result.file_sequence == 1


def test_unresolved_ast_is_review_with_statement_ordinal():
    result = assess([source(
        "ALTER TABLE public.users ADD COLUMN note text;"
        "ALTER TABLE public.users RENAME COLUMN absent TO renamed;",
    )])
    assert result.decision == "REVIEW" and result.reason == "unsupported_execution_ast"
    assert (result.file_sequence, result.statement_index) == (1, 2)


@pytest.mark.parametrize(("overrides", "reason"), [
    ({"profile_name": "postgres16-v2"}, "unknown_execution_profile"),
    ({"fixture_key": "live-database"}, "unapproved_fixture"),
    ({"bootstrap_sha256": "0" * 64}, "unapproved_fixture"),
    ({"baseline_sha256": "0" * 64}, "baseline_mismatch"),
    ({"image_digest": "postgres:16"}, "unapproved_runner_image"),
    ({"approved_image_digest": None}, "unapproved_runner_image"),
    ({"approved_image_digest": "sha256:" + "0" * 64}, "unapproved_runner_image"),
])
def test_mismatched_or_missing_pins_require_review(overrides, reason):
    result = assess([source("ALTER TABLE public.users DROP COLUMN email;")], **overrides)
    assert result.decision == "REVIEW" and result.reason == reason


def test_checks_bundle_limits_paths_and_file_hash():
    sql = "ALTER TABLE public.users ADD COLUMN note text;"
    file = source(sql)
    assert assess([]).reason == "file_count_limit"
    excessive = [source(sql, index) for index in range(1, PROFILE.max_files + 2)]
    assert assess(excessive).reason == "file_count_limit"
    assert assess([source(sql, 2)]).reason == "invalid_migration_bundle"
    assert assess([replace(file, path="../change.sql")]).reason == "invalid_migration_bundle"
    assert assess([replace(file, sha256="x" * 64)]).reason == "migration_checksum_mismatch"
    assert assess([source(" " * PROFILE.max_bytes + sql)]).reason == "bundle_size_limit"
    assert assess([source(sql * (PROFILE.max_statements + 1))]).reason == "statement_count_limit"


def test_approved_recipe_digest_matches_checked_in_bootstrap():
    repository = Path(__file__).resolve().parents[3]
    recipe = RECIPES[_RECIPE]
    assert sha256((repository / recipe.bootstrap_path).read_bytes()).hexdigest() == (
        recipe.bootstrap_sha256
    )

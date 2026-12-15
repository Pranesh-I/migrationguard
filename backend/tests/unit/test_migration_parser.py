from copy import deepcopy
from hashlib import sha256

import pytest

from app.analysis.operations import ObjectKey, OperationKind
from app.analysis.parser import project_migration
from app.db.models import MigrationFile

pytestmark = pytest.mark.unit


def _file(sql, *, path="fixture.sql", sequence=1):
    return MigrationFile(
        path=path, sequence=sequence, sql_text=sql, sha256=sha256(sql.encode()).hexdigest(),
    )


@pytest.fixture
def baseline():
    def table(name, column):
        return {
            "name": name, "indexes": [], "constraints": [],
            "columns": [
                {"name": "id", "position": 1, "type": "bigint", "nullable": False, "default": None},
                {"name": column, "position": 2, "type": "text", "nullable": True, "default": None},
            ],
        }

    return {
        "schemas": [
            {"name": "public", "tables": [table("users", "email")]},
            {"name": "Archive", "tables": [table("Users", "Email")]},
        ],
        "unsupported_features": [
            {"schema": "public", "kind": "view", "relation": "user_view", "name": "user_view"},
        ],
    }


def test_bundle_uses_file_sequence_and_tracks_renames_with_exact_offsets(baseline):
    original = deepcopy(baseline)
    one = _file(
        '-- café; ignored\r\nALTER TABLE public.USERS RENAME COLUMN email TO "Email;Address";\r\n'
        '/* semicolon; ignored */ ALTER TABLE public.users RENAME TO "People";',
        path="z-first.sql",
    )
    two = _file(
        'ALTER TABLE "People" ALTER COLUMN "Email;Address" TYPE varchar(80);'
        ' ALTER TABLE "People" ALTER COLUMN "Email;Address" SET NOT NULL;',
        path="a-second.sql", sequence=2,
    )
    result = project_migration([two, one], baseline, search_path=("public",))
    assert result.complete
    assert [item.kind for item in result.operations] == [
        OperationKind.RENAME_COLUMN, OperationKind.RENAME_TABLE,
        OperationKind.ALTER_COLUMN_TYPE, OperationKind.SET_NOT_NULL,
    ]
    sql_by_path = {item.path: item.sql_text for item in (one, two)}
    statements = [
        sql_by_path[item.source.path][item.source.start_offset:item.source.end_offset]
        for item in result.operations
    ]
    assert statements == [
        'ALTER TABLE public.USERS RENAME COLUMN email TO "Email;Address";',
        'ALTER TABLE public.users RENAME TO "People";',
        'ALTER TABLE "People" ALTER COLUMN "Email;Address" TYPE varchar(80);',
        'ALTER TABLE "People" ALTER COLUMN "Email;Address" SET NOT NULL;',
    ]
    assert [(item.source.file_sequence, item.source.statement_index)
            for item in result.operations] == [(1, 1), (1, 2), (2, 1), (2, 2)]
    first_identity = ObjectKey("public", "users", "column", "email")
    assert result.operations[0].original == result.operations[2].original == first_identity
    assert result.operations[3].target == ObjectKey("public", "People", "column", "Email;Address")
    archive, people = result.tables
    assert (archive.schema, archive.name) == ("Archive", "Users")
    assert people.original == ObjectKey("public", "users", "table", "users")
    assert [column.name for column in people.columns] == ["id", "Email;Address"]
    assert people.columns[1].original == first_identity
    assert people.columns[1].data_type == "varchar(80)" and not people.columns[1].nullable
    assert baseline == original


def test_new_dropped_and_recreated_columns_do_not_inherit_baseline_identity(baseline):
    sql = """
        BEGIN;
        CREATE TABLE public.notes (id bigint NOT NULL, body text);
        ALTER TABLE public.notes DROP COLUMN body;
        ALTER TABLE public.users DROP COLUMN email;
        ALTER TABLE public.users ADD COLUMN email text DEFAULT 'name;placeholder';
        ALTER TABLE public.users ALTER COLUMN email TYPE bytea USING convert_to(email, 'UTF8');
        DROP TABLE public.notes;
        COMMIT;
    """
    result = project_migration([_file(sql)], baseline)
    assert result.complete
    assert [item.status for item in result.operations] == [
        "noop", "applied", "applied", "applied", "applied", "applied", "applied", "noop",
    ]
    _, create, drop_body, drop_email, add, change, drop_table, _ = result.operations
    assert create.kind == OperationKind.CREATE_TABLE and create.columns[0].nullable is False
    assert drop_body.original is None and drop_table.original is None
    assert drop_email.original == ObjectKey("public", "users", "column", "email")
    assert add.columns[0].has_default and add.original is None
    assert change.data_type == "bytea" and change.has_expression and change.original is None
    assert [(table.schema, table.name) for table in result.tables] == [
        ("Archive", "Users"), ("public", "users"),
    ]


@pytest.mark.parametrize(("sql", "kind", "reason"), [
    ("ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;", "unsupported", "parser_fallback"),
    ("CREATE VIEW public.v AS SELECT id FROM public.users;", "unsupported", "unsupported_view"),
    ("ALTER TABLE public.users DROP COLUMN email CASCADE;", "drop_column", "cascade"),
    ("CREATE INDEX ix_users_email ON public.users (email);", "create_index", "index_unmodeled"),
    ("DROP INDEX public.ix_users_email;", "drop_index", "index_unmodeled"),
    ("ALTER TABLE public.users DROP CONSTRAINT unique_email;",
     "drop_constraint", "constraint_unmodeled"),
    ("ALTER TABLE public.users ADD CONSTRAINT un UNIQUE (email);",
     "add_constraint", "constraint_unmodeled"),
    ("CREATE TABLE public.staging AS SELECT id FROM public.users;",
     "create_table", "unsupported_create_table"),
    ("ALTER TABLE public.users ADD COLUMN x custom_type;", "add_column", "unsupported_data_type"),
    ("ALTER TABLE public.user_view DROP COLUMN id;", "drop_column", "unsupported_relation"),
    ("ALTER TABLE public.users DROP COLUMN absent;", "drop_column", "unknown_column"),
    ("ALTER TABLE other.users DROP COLUMN email;", "drop_column", "schema_outside_baseline"),
    ("ALTER TABLE users DROP COLUMN email;", "drop_column", "unproven_search_path"),
])
def test_unknown_operations_preserve_intent_and_stop_projecting_state(
    baseline, caplog, sql, kind, reason,
):
    result = project_migration([
        _file(sql), _file("DROP TABLE public.users;", path="next.sql", sequence=2),
    ], baseline)
    assert not result.complete
    first, later = result.operations
    assert (first.kind, first.reason, first.status) == (kind, reason, "unknown")
    assert (later.kind, later.reason, later.status) == (
        "drop_table", "prior_state_unknown", "unknown",
    )
    assert any(table.name == "users" for table in result.tables)
    assert "Falling back" not in caplog.text


def test_atomic_and_dollar_quoted_bodies_do_not_invent_inner_operations(baseline):
    dollar_quoted = _file(
        "CREATE FUNCTION f() RETURNS int LANGUAGE SQL AS $$ SELECT 1; $$; "
        "ALTER TABLE public.users DROP COLUMN email;"
    )
    result = project_migration([dollar_quoted], baseline)
    assert [item.kind for item in result.operations] == ["unsupported", "drop_column"]
    assert result.operations[1].source.statement_index == 2

    atomic = _file(
        "CREATE FUNCTION f() RETURNS int LANGUAGE SQL BEGIN ATOMIC "
        "SELECT 1; END; ALTER TABLE public.users DROP COLUMN email;"
    )
    result = project_migration([atomic], baseline)
    operation, = result.operations
    assert operation.reason == "unsupported_atomic_body"
    assert operation.source.end_offset == len(atomic.sql_text)


def test_unparseable_statement_and_guarded_noop_are_distinct(baseline):
    result = project_migration([_file(
        "DROP TABLE IF EXISTS public.missing;"
        " ALTER TABLE public.users DROP COLUMN IF EXISTS absent;"
        " ALTER TABLE public.users ADD COLUMN IF NOT EXISTS email text;",
    )], baseline)
    assert result.complete
    assert [item.status for item in result.operations] == ["noop", "noop", "noop"]

    broken = project_migration([_file("ALTER TABLE public.users DROP COLUMN 'unclosed")], baseline)
    assert not broken.complete
    assert broken.operations[0].reason == "tokenization_error"


def test_compound_alter_has_one_statement_ordinal_and_no_partial_projection(baseline):
    result = project_migration([
        _file("ALTER TABLE public.users ADD COLUMN nickname text, DROP COLUMN email;"),
    ], baseline)
    assert not result.complete
    assert [item.kind for item in result.operations] == ["add_column", "drop_column"]
    assert {item.source.statement_index for item in result.operations} == {1}
    assert {item.reason for item in result.operations} == {"multi_action_alter"}
    assert [column.name for column in result.tables[-1].columns] == ["id", "email"]


def test_parser_requires_file_sequence_and_matching_digest(baseline):
    with pytest.raises(ValueError, match="contiguous sequence"):
        project_migration([_file("DROP TABLE public.users;", sequence=2)], baseline)
    corrupt = _file("DROP TABLE public.users;")
    corrupt.sql_text = "DROP TABLE public.other;"
    with pytest.raises(ValueError, match="hash does not match"):
        project_migration([corrupt], baseline)


@pytest.mark.parametrize("statement", [
    "TRUNCATE TABLE public.users;",
    "GRANT SELECT ON public.users TO PUBLIC;",
    "COMMENT ON TABLE public.users IS 'private-literal';",
    "DO $$ BEGIN RAISE NOTICE 'private-literal'; END $$;",
])
def test_unsupported_nodes_block_later_projection_without_echoing_sql(baseline, statement):
    result = project_migration([
        _file(statement, path="first.sql"),
        _file("ALTER TABLE public.users DROP COLUMN email;", path="second.sql", sequence=2),
    ], baseline)
    assert not result.complete
    assert all(operation.status == "unknown" for operation in result.operations)
    assert result.operations[-1].reason == "prior_state_unknown"
    assert result.operations[-1].source.path == "second.sql"
    assert "private-literal" not in repr(result)
    assert [column.name for column in result.tables[-1].columns] == ["id", "email"]

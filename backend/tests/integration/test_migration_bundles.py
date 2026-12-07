from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, delete, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.db.models import ApprovedFixtureRecipe, Migration, MigrationFile
from tests.integration.browser import browser_headers, use_session
from tests.integration.tenants import API

pytestmark = pytest.mark.integration

FILES = [
    {"path": "changes/02-note.sql",
     "sql": "-- résumé\r\nALTER TABLE users ADD COLUMN note text;\r\n"},
    {"path": "01-index.sql", "sql": "CREATE INDEX users_note_idx ON users (note);\n"},
]


def upload_url(tenant):
    return f"{API}/environments/{tenant.inventory.environment_id}/migrations"


def upload(client, tenant, files, *, status=201, **fields):
    response = client.post(upload_url(tenant), json={"files": files, **fields},
                           headers=browser_headers(client))
    assert response.status_code == status, response.text
    return response.json()


def test_ordered_upload_round_trip_and_tenant_permissions(client, tenants):
    owner, other = tenants
    use_session(client, owner.developer["token"])
    original = upload(client, owner, FILES, source="upload")
    assert original["environment_id"] == owner.inventory.environment_id
    assert original["submitted_by"] == owner.developer["id"]
    assert original["source"] == "upload" and original["recipe_id"] is None
    assert original["file_count"] == 2 and "files" not in original
    url = f"{API}/migrations/{original['id']}"
    detail = client.get(url)
    assert detail.status_code == 200
    assert detail.json()["files"] == [
        {**file, "sequence": index, "sha256": sha256(file["sql"].encode("utf-8")).hexdigest()}
        for index, file in enumerate(FILES, 1)
    ]
    assert upload(client, owner, FILES)["sha256"] == original["sha256"]
    assert upload(client, owner, FILES[::-1])["sha256"] != original["sha256"]
    use_session(client, owner.viewer["token"])
    assert client.get(upload_url(owner), params={"limit": 1}).json()["next_cursor"]
    assert client.get(url).status_code == 403
    upload(client, owner, FILES, status=403)
    use_session(client, other.admin["token"])
    assert client.get(url).status_code == 404
    assert client.get(upload_url(owner)).status_code == 404
    upload(client, owner, FILES, status=404)


def test_rejects_invalid_uploads_without_partial_rows(client, tenants):
    owner, _ = tenants
    use_session(client, owner.admin["token"])
    url = upload_url(owner)
    for path in ("../change.sql", "nested/../change.sql", "/change.sql", "C:\\change.sql",
                 "nested//change.sql", "change.txt"):
        assert upload(client, owner, [FILES[0] | {"path": path}], status=422)["code"] == (
            "invalid_sql_path"
        )
    duplicate = FILES[0] | {"path": FILES[0]["path"].upper()}
    assert upload(client, owner, [FILES[0], duplicate], status=422)["code"] == "duplicate_sql_path"
    for text in (" ", "SELECT '\0';"):
        assert upload(client, owner, [FILES[0] | {"sql": text}], status=422)["code"] == (
            "invalid_sql_file"
        )
    upload(client, owner, [], status=422)
    upload(client, owner, [FILES[0]] * 33, status=422)
    upload(client, owner, FILES, source="github", status=422)
    huge = [file | {"sql": "é" * 70000} for file in FILES]
    assert upload(client, owner, huge, status=413)["code"] == "migration_too_large"
    headers = browser_headers(client)
    assert client.post(url, content=b"{}", headers=headers).status_code == 415
    malformed_utf8 = b'{"files":[{"path":"change.sql","sql":"\xff"}]}'
    for raw, status in ((malformed_utf8, 422), (b" " * (2097152 + 1), 413)):
        response = client.post(
            url, content=raw, headers=headers | {"Content-Type": "application/json"},
        )
        assert response.status_code == status
    assert client.post(url, json={"files": FILES}).status_code == 403
    assert client.get(url).json()["items"] == []


def test_approved_recipe_scope_and_database_immutability(
    client, tenants, engine, platform_database,
):
    owner, other = tenants
    use_session(client, owner.admin["token"])
    project = client.get(f"{API}/projects/{owner.inventory.project_id}").json()
    approved_id = uuid4()
    attributes = {
        "org_id": UUID(project["org_id"]), "project_id": UUID(owner.inventory.project_id),
        "environment_id": UUID(owner.inventory.environment_id), "recipe_key": "shopsphere-v1",
    }
    with pytest.raises(DBAPIError, match="requires the table owner"), Session(engine) as db:
        db.add(ApprovedFixtureRecipe(**attributes))
        db.flush()
    owner_engine = create_engine(platform_database.migration, hide_parameters=True)
    try:
        with Session(owner_engine) as db, db.begin():
            db.add(ApprovedFixtureRecipe(id=approved_id, **attributes))
    finally:
        owner_engine.dispose()

    upload(client, owner, FILES, recipe_id=str(uuid4()), status=404)
    result = upload(client, owner, FILES, recipe_id=str(approved_id))
    assert result["recipe_id"] == str(approved_id)
    use_session(client, other.admin["token"])
    upload(client, other, FILES, recipe_id=str(approved_id), status=404)
    migration_id = UUID(result["id"])
    for statement in (
        update(Migration).where(Migration.id == migration_id).values(file_count=3),
        delete(MigrationFile).where(MigrationFile.migration_id == migration_id),
    ):
        with pytest.raises(DBAPIError, match="immutable"), Session(engine) as db:
            db.execute(statement)
    with pytest.raises(DBAPIError, match="complete, fixed file sequence"), Session(engine) as db:
        db.add(MigrationFile(migration_id=migration_id, sequence=3, path="extra.sql",
                             sql_text="SELECT 1;", sha256="a" * 64))
        db.commit()

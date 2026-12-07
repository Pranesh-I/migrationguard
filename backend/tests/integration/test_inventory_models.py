from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import (
    Deployment,
    Environment,
    Membership,
    Organization,
    Project,
    Service,
    ServiceToken,
    User,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def db(platform_database):
    engine = create_engine(platform_database.runtime, hide_parameters=True)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def add(db, *rows):
    db.add_all(rows)
    db.flush()


def project_scope(db, organization, slug):
    project = Project(org_id=organization.id, slug=slug)
    add(db, project)
    scope = {"org_id": organization.id, "project_id": project.id}
    environment = Environment(
        **scope, name="staging", target_key=f"{slug}-staging", allowed_schemas=["public"]
    )
    service = Service(**scope, slug="checkout")
    add(db, environment, service)
    return scope | {"environment_id": environment.id, "service_id": service.id}


@pytest.fixture
def inventory(db):
    suffix = uuid4().hex
    org_a = Organization(slug=f"inventory-a-{suffix}")
    org_b = Organization(slug=f"inventory-b-{suffix}")
    actor = User(normalized_email=f"operator-{suffix}@example.test", password_hash="test-hash")
    outsider = User(normalized_email=f"outsider-{suffix}@example.test", password_hash="test-hash")
    add(db, org_a, org_b, actor, outsider)
    add(
        db,
        Membership(org_id=org_a.id, user_id=actor.id, role="developer"),
        Membership(org_id=org_b.id, user_id=outsider.id, role="developer"),
    )
    first = project_scope(db, org_a, "shop-sphere")
    second = project_scope(db, org_a, "payments")
    other_tenant = project_scope(db, org_b, "shop-sphere")
    return first, second, other_tenant, actor.id, outsider.id


def reject(db, row, constraint, sqlstate="23503"):
    with pytest.raises(IntegrityError) as error, db.begin_nested():
        add(db, row)
    assert error.value.orig.sqlstate == sqlstate
    assert error.value.orig.diag.constraint_name == constraint


def test_inventory_keeps_overlapping_active_versions(db, inventory):
    scope, _, _, actor, _ = inventory
    add(
        db,
        Deployment(**scope, version="1.0.0", asserted_by=actor),
        Deployment(**scope, version="1.1.0", asserted_by=actor),
    )
    rows = db.scalars(select(Deployment).where(
        Deployment.environment_id == scope["environment_id"], Deployment.ended_at.is_(None)
    )).all()
    assert {deployment.version for deployment in rows} == {"1.0.0", "1.1.0"}


def test_project_children_cannot_mix_tenants(db, inventory):
    first, _, other, _, _ = inventory
    foreign = {"org_id": first["org_id"], "project_id": other["project_id"]}
    reject(
        db,
        Environment(**foreign, name="wrong", target_key="wrong", allowed_schemas=["public"]),
        "fk_environments_project_scope",
    )
    reject(db, Service(**foreign, slug="wrong"), "fk_services_project_scope")


def test_deployment_and_token_reject_cross_project_or_tenant_references(db, inventory):
    first, second, other, actor, _ = inventory
    hashed = sha256(b"synthetic-service-token").hexdigest()
    add(db, ServiceToken(**first, target_key="shop-sphere-staging", token_hash=hashed))
    for invalid in (second, other):
        for resource in ("environment", "service"):
            field = f"{resource}_id"
            mismatched = first | {field: invalid[field]}
            reject(
                db, Deployment(**mismatched, version="1.0.0", asserted_by=actor),
                f"fk_deployments_{resource}_scope",
            )
            reject(
                db,
                ServiceToken(**mismatched, target_key="shop-sphere-staging", token_hash="a" * 64),
                f"fk_service_tokens_{resource}_scope",
            )


def test_inventory_rejects_invalid_actor_dates_and_raw_tokens(db, inventory):
    first, _, _, actor, outsider = inventory
    reject(
        db, Deployment(**first, version="1.0.0", asserted_by=outsider),
        "fk_deployments_asserted_by_membership",
    )
    now = datetime.now(UTC)
    reject(
        db,
        Deployment(
            **first, version="1.0.0", asserted_by=actor,
            started_at=now, ended_at=now - timedelta(seconds=1),
        ),
        "ck_deployments_time_order", "23514",
    )
    reject(
        db,
        ServiceToken(**first, target_key="shop-sphere-staging", token_hash="synthetic-raw-token"),
        "ck_service_tokens_token_hash", "23514",
    )

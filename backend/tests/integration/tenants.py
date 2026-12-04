"""Shared seed data for testing organization-scoped routes."""

from dataclasses import dataclass

API = "/api/v1"
ENVIRONMENT = {"name": "Production", "target_key": "shopsphere-prod", "allowed_schemas": ["public"]}


@dataclass(frozen=True)
class Inventory:
    project_id: str
    environment_id: str
    service_id: str
    deployment_id: str


@dataclass(frozen=True)
class Tenant:
    admin: dict[str, str]
    developer: dict[str, str]
    viewer: dict[str, str]
    inventory: Inventory

    @property
    def org(self) -> str:
        return self.admin["org"]

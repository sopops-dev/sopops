"""PR 1 tests: workspace ui_mode/prompt_source migration, mode switching, and OTel 1-screen connect."""

from datetime import datetime, timezone

from conftest import SOP_BIN, downgrade, fresh_db_url
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlmodel import Session

from sopops_server import Sop, Store, create_app
from sopops_server.db import upgrade
from sopops_server.orm import FileVersion, Org, Workspace


def test_migration_0056_preserves_existing_workspaces_as_classic(tmp_path):
    engine = create_engine(fresh_db_url(tmp_path))
    upgrade(engine)
    downgrade(engine, "0055")

    now = datetime.now(timezone.utc)
    with Session(engine) as db, db.begin():
        org_id = "org-pieline"
        db.add(Org(id=org_id, name="Pieline", slug="pieline", created_at=now))
        # 1. Existing customer with a published release -> must become classic
        db.execute(
            text("INSERT INTO workspaces (workspace, current_release, org_id) VALUES (:ws, :rel, :org)"),
            {"ws": "pieline-prod", "rel": 3, "org": org_id},
        )
        # 2. Existing customer with authored draft files -> must become classic
        db.execute(
            text("INSERT INTO workspaces (workspace, current_release, org_id) VALUES (:ws, NULL, :org)"),
            {"ws": "pieline-drafts", "org": org_id},
        )
        db.add(
            FileVersion(
                workspace="pieline-drafts",
                path="sop.yaml",
                version=1,
                content="version: 1\n",
                deleted=False,
                created_at=now,
            )
        )
        # 3. Empty brand-new workspace with no release or files -> stays qa
        db.execute(
            text("INSERT INTO workspaces (workspace, current_release, org_id) VALUES (:ws, NULL, :org)"),
            {"ws": "brand-new", "org": org_id},
        )

    upgrade(engine)

    with Session(engine) as db:
        assert db.get(Workspace, "pieline-prod").ui_mode == "classic"
        assert db.get(Workspace, "pieline-drafts").ui_mode == "classic"
        assert db.get(Workspace, "brand-new").ui_mode == "qa"

    # Verify downgrade cleanly reverses 0056 and re-upgrade works.
    downgrade(engine, "0055")
    upgrade(engine)


def test_config_exposes_ui_mode_and_patch_switches_modes(tmp_path):
    store = Store(fresh_db_url(tmp_path), Sop(SOP_BIN))
    client = TestClient(create_app(store))

    cfg = client.get("/v1/workspaces/acme/config")
    assert cfg.status_code == 200, cfg.text
    assert cfg.json()["ui_mode"] == "qa"
    assert cfg.json()["prompt_source"] is None

    for target in ("studio", "classic", "qa"):
        res = client.patch("/v1/workspaces/acme/ui-mode", json={"ui_mode": target})
        assert res.status_code == 200, res.text
        assert res.json() == {"workspace": "acme", "ui_mode": target}
        assert client.get("/v1/workspaces/acme/config").json()["ui_mode"] == target

    bad = client.patch("/v1/workspaces/acme/ui-mode", json={"ui_mode": "unknown"})
    assert bad.status_code == 422


def test_connect_otel_mints_token_once_and_records_prompt_source(tmp_path):
    store = Store(fresh_db_url(tmp_path), Sop(SOP_BIN))
    client = TestClient(create_app(store))

    first = client.post("/v1/workspaces/harbor/connect/otel", json={"platform": "livekit"})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["endpoint_path"] == "/v1/workspaces/harbor/otel"
    assert body["prompt_source"] == "otel_span"
    assert body["token"] and body["token"].startswith("sopops_")
    assert body["has_existing_token"] is False

    cfg = client.get("/v1/workspaces/harbor/config").json()
    assert cfg["prompt_source"] == "otel_span"

    # Calling again reuses the active ingest token without minting duplicates
    second = client.post("/v1/workspaces/harbor/connect/otel", json={"platform": "livekit"})
    assert second.status_code == 200
    body2 = second.json()
    assert body2["has_existing_token"] is True
    assert body2["token"] is None
    assert body2["token_prefix"] == body["token_prefix"]

    # Explicit rotation mints a new token
    rotated = client.post("/v1/workspaces/harbor/connect/otel", json={"platform": "otel", "create_new_token": True})
    assert rotated.status_code == 200
    assert rotated.json()["token"] and rotated.json()["token"] != body["token"]
    assert rotated.json()["has_existing_token"] is False

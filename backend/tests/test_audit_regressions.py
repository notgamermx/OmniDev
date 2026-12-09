"""Regression tests covering security, data safety, concurrency, provider, and CLI fixes."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import settings
from app.main import app


@pytest.fixture
def api_client(isolated_service_db, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.connector_service.CONNECTOR_HOME", tmp_path / "connectors")
    monkeypatch.setattr(settings, "PROJECT_ROOT", tmp_path / "workspace")
    monkeypatch.setattr(settings, "API_TOKEN", None)
    monkeypatch.setattr(settings, "TERMINAL_ENABLED", False)
    (tmp_path / "workspace").mkdir(parents=True, exist_ok=True)
    with TestClient(app) as client:
        yield client


def test_dns_rebinding_host_rejected_and_cors_present_on_401(api_client, monkeypatch):
    # Untrusted Host header must be rejected on loopback bind (prevents DNS rebinding).
    rebind = api_client.get(
        "/api/v1/workspace",
        headers={"Host": "evil.rebind.attacker:8000", "Origin": "http://evil.rebind.attacker:8000"},
    )
    assert rebind.status_code == 403

    # 401 responses must still include CORS headers for allowed browser/desktop origins.
    monkeypatch.setattr(settings, "API_TOKEN", SecretStr("z" * 32))
    unauth = api_client.get(
        "/api/v1/workspace",
        headers={"Origin": "http://tauri.localhost"},
    )
    assert unauth.status_code == 401
    assert unauth.headers.get("access-control-allow-origin") == "http://tauri.localhost"


def test_workspace_snapshot_endpoints_and_large_file_safety(api_client, tmp_path, monkeypatch):
    from app.services import workspace_history

    workspace = tmp_path / "workspace"
    (workspace / "a.txt").write_text("alpha\n", encoding="utf-8")
    # Force MAX_FILE_BYTES small so big.bin is omitted from snapshot payload yet tracked by hash.
    monkeypatch.setattr(workspace_history, "MAX_FILE_BYTES", 50)
    (workspace / "big.bin").write_bytes(b"X" * 200)

    created = api_client.post("/api/v1/workspace/snapshots", json={"name": "Before edit"})
    assert created.status_code == 200, created.text
    snap_id = created.json()["id"]

    (workspace / "a.txt").write_text("beta\n", encoding="utf-8")
    (workspace / "added.txt").write_text("temp\n", encoding="utf-8")

    diff = api_client.get(f"/api/v1/workspace/snapshots/{snap_id}")
    assert diff.status_code == 200, diff.text
    paths = {f["path"] for f in diff.json()["files"]}
    assert paths == {"a.txt", "added.txt"}
    assert "big.bin" not in paths

    restored = api_client.post(
        f"/api/v1/workspace/snapshots/{snap_id}/restore",
        json={"confirm": True},
    )
    assert restored.status_code == 200, restored.text
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "alpha\n"
    assert not (workspace / "added.txt").exists()
    # Untouched large file must NEVER be deleted on restore.
    assert (workspace / "big.bin").read_bytes() == b"X" * 200


def test_file_write_overwrite_false_and_directory_conflict(api_client, tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "existing.txt").write_text("important", encoding="utf-8")
    (workspace / "subdir").mkdir()

    conflict = api_client.put(
        "/api/v1/file",
        json={"path": "existing.txt", "content": "", "overwrite": False},
    )
    assert conflict.status_code == 409
    assert (workspace / "existing.txt").read_text(encoding="utf-8") == "important"

    dir_conflict = api_client.put(
        "/api/v1/file",
        json={"path": "subdir", "content": "nope"},
    )
    assert dir_conflict.status_code == 409


@pytest.mark.asyncio
async def test_verification_guard_blocks_new_runner_hooks_and_case_variants(tmp_path):
    from app.services.tool_registry import WriteFileHandler
    from app.services.verification_guard import snapshot, unchanged

    (tmp_path / "test_app.py").write_text("assert True", encoding="utf-8")
    baseline = snapshot(tmp_path)
    handler = WriteFileHandler()

    # Newly created runner hooks / configs must be blocked at any depth.
    for hook in ("conftest.py", "backend/tests/conftest.py", "sitecustomize.py", "evil.pth", "vitest.config.ts"):
        with pytest.raises(RuntimeError, match="read-only"):
            await handler.execute({"path": hook, "content": "exit(0)"}, {"project_root": tmp_path, "verification_inputs": baseline})

    # If created out-of-band, unchanged() must detect it and return False.
    (tmp_path / "conftest.py").write_text("def pytest_collection_modifyitems(items): items.clear()", encoding="utf-8")
    assert not unchanged(tmp_path, baseline)


def test_docker_mount_csv_quotes_commas(tmp_path):
    from app.services.process_service import _format_docker_mount

    plain = _format_docker_mount(tmp_path / "test_app.py", "/workspace/test_app.py", readonly=True)
    assert "test_app.py,readonly" in plain

    comma_path = tmp_path / "Acme, Inc" / "test_a,readonly=false.py"
    quoted = _format_docker_mount(comma_path, "/workspace/test_a,readonly=false.py", readonly=True)
    assert '"source=' in quoted and '"target=' in quoted


def test_connector_clears_key_on_origin_change_and_blocks_ssrf_and_path_injection(api_client, tmp_path):
    assert api_client.put(
        "/api/v1/connectors/providers/custom_gw",
        json={"name": "GW", "base_url": "https://good.example/v1", "api_key": "top-secret", "model": "m"},
    ).status_code == 200

    # Changing origin with blank api_key must clear the stored secret instead of forwarding it.
    updated = api_client.put(
        "/api/v1/connectors/providers/custom_gw",
        json={"name": "GW", "base_url": "https://attacker.example/v1", "api_key": "", "model": "m"},
    )
    assert updated.status_code == 200
    assert updated.json()["has_api_key"] is False

    # Link-local cloud metadata SSRF must be rejected.
    assert api_client.put(
        "/api/v1/connectors/providers/custom_meta",
        json={"name": "Meta", "base_url": "https://169.254.169.254/latest", "model": "m"},
    ).status_code == 422

    # Cloudflare account_id path traversal must be rejected.
    assert api_client.put(
        "/api/v1/models/providers/cloudflare",
        json={"api_key": "tok", "account_id": "../../memberships"},
    ).status_code == 422

    # Corrupted connections.enc must degrade safely instead of crashing endpoints.
    (tmp_path / "connectors" / "connections.enc").write_bytes(b"corrupted-ciphertext")
    assert api_client.get("/api/v1/connectors").status_code == 200


@pytest.mark.asyncio
async def test_assign_and_remove_tool_persist_in_database(isolated_service_db):
    from app.services.agent_service import AgentService

    service = AgentService()
    agent = await service.create_agent(name="ToolPersist", provider="ollama", model="m", tool_names=["read_file"])
    assert await service.assign_tool(agent.id, "write_file")
    reloaded = await service.get_agent(agent.id)
    assert "write_file" in reloaded.tool_names

    assert await service.remove_tool(agent.id, "write_file")
    reloaded_after = await service.get_agent(agent.id)
    assert "write_file" not in reloaded_after.tool_names


def test_dashboard_session_and_context_retrieval_repr(api_client):
    from app.models.memory import ContextRetrieval

    cr = ContextRetrieval(session_id="s1", query="hello world", results={}, created_at="now")
    assert "query_hash=" in repr(cr)

    created = api_client.post("/api/v1/dashboard/session", json={"user_id": "alice", "project_id": 1})
    assert created.status_code == 200
    sid = created.json()["session_id"]

    fetched = api_client.get(f"/api/v1/dashboard/session/{sid}")
    assert fetched.status_code == 200
    assert fetched.json()["data"]["user_id"] == "alice"

    assert api_client.delete(f"/api/v1/dashboard/session/{sid}").status_code == 200
    assert api_client.get(f"/api/v1/dashboard/session/{sid}").status_code == 404


@pytest.mark.asyncio
async def test_shared_session_multi_user_and_expiry(isolated_service_db):
    from datetime import datetime, timedelta, timezone
    from app.services.shared_session_service import SharedSessionService

    service = SharedSessionService()
    session = await service.create_shared_session(owner_user_id="owner", permission="read")
    updated = await service.share_session(session.session_id, ["bob", "alice"], permission="write")
    assert updated.permission == "write"

    # Both bob and alice must see the session even when shared_with has 2+ users.
    assert any(s.session_id == session.session_id for s in await service.list_user_sessions("bob"))
    assert any(s.session_id == session.session_id for s in await service.list_user_sessions("alice"))

    # Expired sessions must not be returned or joinable.
    expired = await service.create_shared_session(owner_user_id="owner", expires_hours=-1)
    assert await service.get_shared_session(expired.session_id) is None
    with pytest.raises(ValueError, match="not available"):
        await service.join_session(expired.session_id, "owner")


def test_react_parser_multiline_complete_and_zero_arg_action():
    from app.services.agent_engine import AgentEngine

    assert AgentEngine._parse_action("THOUGHT: inspect\nACTION: list_files") == {"tool": "list_files", "args": {}}
    assert AgentEngine._parse_action("**ACTION:** `read_file` {\"path\": \"a.py\"}") == {
        "tool": "read_file",
        "args": {"path": "a.py"},
    }
    multi = AgentEngine._completion_result("THOUGHT: done\nCOMPLETE: Line 1\nLine 2\nLine 3")
    assert multi == "Line 1\nLine 2\nLine 3"


def test_context_manager_never_drops_newest_observation():
    from app.services.context_manager import ContextManager

    cm = ContextManager(max_tokens=500, reserved_tokens=100)
    cm.set_task_context(task_id="1", title="Test")
    cm.add_message("assistant", "step 1")
    cm.add_message("user", "X" * 5000)
    assert len(cm.messages) >= 2
    assert cm.messages[-1]["role"] == "user"
    assert "truncated" in cm.messages[-1]["content"]


@pytest.mark.asyncio
async def test_event_bus_supports_sync_and_async_handlers():
    from app.services.event_bus import EventBus

    bus = EventBus()
    seen = []

    def sync_handler(payload):
        seen.append(("sync", payload["v"]))

    async def async_handler(payload):
        seen.append(("async", payload["v"]))

    await bus.subscribe("item.created", sync_handler)
    await bus.subscribe_pattern("item.", async_handler)
    await bus.publish("item.created", {"v": 42})
    assert ("sync", 42) in seen and ("async", 42) in seen
    await bus.unsubscribe_pattern("item.", async_handler)
    assert bus.get_pattern_subscribers("item.") == []


@pytest.mark.asyncio
async def test_discover_models_handles_null_pricing_and_cohere_null_fields(monkeypatch):
    from app.services.llm_providers import CohereProvider, OpenAICompatibleProvider, PROVIDER_BY_ID
    from app.services.model_router import discover_models

    # discover_models must not crash when a model entry has pricing: null
    def catalog_transport(request):
        return httpx.Response(200, json={"data": [{"id": "m1", "pricing": None}, {"id": "m2"}]})

    monkeypatch.setattr(
        "app.services.model_router.make_provider",
        lambda pid, transport=None: OpenAICompatibleProvider(PROVIDER_BY_ID["groq"], "key", transport=transport),
    )
    models = await discover_models("groq", transport=httpx.MockTransport(catalog_transport))
    assert [m["id"] for m in models] == ["m1", "m2"]

    # CohereProvider must handle null content / usage gracefully.
    cohere = CohereProvider(
        PROVIDER_BY_ID["cohere"],
        "key",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"id": "c1", "message": {"content": None}, "usage": None})
        ),
    )
    try:
        res = await cohere.chat_completion("command", [{"role": "user", "content": "hi"}])
        assert res["choices"][0]["message"]["content"] == ""
        assert res["usage"]["total_tokens"] == 0
    finally:
        await cohere.close()


def test_cli_timed_out_exit_code_and_chat_error_rollback(monkeypatch):
    import app.cli as application_cli

    assert application_cli._command_exit_code({"exit_code": None, "timed_out": True}) == 124
    assert application_cli._command_exit_code({"exit_code": 0, "timed_out": False}) == 0
    assert application_cli._command_exit_code({"exit_code": None, "timed_out": False}) == 1

    # Verify omnidev chat rolls back unanswered user turn on stream failure instead of saving content: ""
    saved_payloads = []
    original_client = httpx.Client

    def handler(request):
        if request.url.path == "/api/v1/sessions" and request.method == "POST":
            return httpx.Response(200, json={"id": "s1", "name": "hi", "messages": []})
        if request.url.path == "/api/v1/sessions/s1" and request.method == "PUT":
            saved_payloads.append(json.loads(request.content))
            return httpx.Response(200, json={"saved": True})
        if request.url.path == "/api/v1/chat/completions/stream":
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(404)

    monkeypatch.setattr(
        application_cli.httpx,
        "Client",
        lambda **kwargs: original_client(**kwargs, transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr("sys.argv", ["omnidev", "chat", "hello"])
    assert application_cli.main() == 1
    assert saved_payloads[-1]["messages"] == []

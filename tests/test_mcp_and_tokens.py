import json
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from app import db, main


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "inbox.sqlite"))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    with TestClient(main.app, base_url="http://localhost") as client:
        yield client


def rpc(client, method, params=None, **kwargs):
    return client.post("/mcp", json={
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {},
    }, **kwargs)


def tool(client, name, **arguments):
    response = rpc(client, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200
    return response.json()["result"]


def payload(result):
    return json.loads(result["content"][0]["text"])


def test_local_api_token_lifecycle(local):
    assert local.get("/api/tokens").json() == []
    assert local.post("/api/tokens", json={"name": "  "}).status_code == 422
    created = local.post("/api/tokens", json={"name": "  My client  "})
    assert created.status_code == 201
    assert created.headers["cache-control"] == "no-store"
    metadata = created.json()
    token = metadata.pop("token")
    assert metadata["name"] == "My client"
    assert metadata["last_used_at"] is None
    assert token.startswith(metadata["prefix"])
    assert local.get("/api/tokens").json() == [metadata]
    with db.connect() as connection:
        stored = dict(connection.execute("SELECT * FROM api_tokens").fetchone())
    assert stored == {**metadata, "token_hash": sha256(token.encode()).hexdigest()}
    assert all(value != token for value in stored.values())

    for authorization in ("", "Bearer", "Basic example", "Bearer wrong"):
        assert rpc(local, "ping", headers={"Authorization": authorization}).status_code == 401
    bearer = {"Authorization": f"Bearer {token}"}
    assert rpc(local, "ping", headers=bearer).json()["result"] == {}
    assert local.get("/api/tokens").json()[0]["last_used_at"]
    path = f"/api/tokens/{metadata['id']}"
    assert local.delete(path).status_code == 204
    assert rpc(local, "ping", headers=bearer).status_code == 401
    assert local.delete(path).status_code == 404
    assert local.get("/api/tokens").json() == []
    assert rpc(local, "ping").status_code == 200


def test_streamable_http_transport(local):
    initialized = rpc(local, "initialize", {"protocolVersion": "2025-03-26"})
    assert initialized.status_code == 200
    assert initialized.json()["result"] == {
        "protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
        "serverInfo": {"name": "simple-inbox", "version": "1.0.0"},
    }
    notification = local.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert notification.status_code == 202 and not notification.content
    tools = rpc(local, "tools/list").json()["result"]["tools"]
    assert {entry["name"] for entry in tools} == {"search_inbox", "get_item", "list_recent_items", "delete_item"}
    assert all(entry["inputSchema"]["type"] == "object" for entry in tools)
    assert local.get("/mcp").status_code == 405
    assert local.post("/mcp", content="{").json()["error"]["code"] == -32700
    empty_batch = local.post("/mcp", json=[])
    assert empty_batch.status_code == 400
    assert empty_batch.json()["error"]["code"] == -32600
    assert rpc(local, "unsupported").json()["error"]["code"] == -32601
    assert rpc(local, "tools/call", {"name": "unknown"}).json()["error"]["code"] == -32602
    assert rpc(local, "ping", headers={"MCP-Protocol-Version": "invalid"}).status_code == 400
    assert rpc(local, "ping", headers={"Origin": "https://other.example"}).status_code == 403
    assert rpc(local, "ping", headers={"Origin": "http://localhost"}).status_code == 200
    assert rpc(local, "ping", headers={"Origin": "http://other.example", "Host": "other.example"}).status_code == 403


def test_json_rpc_batch(local):
    initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    ping = {"jsonrpc": "2.0", "method": "ping"}
    notifications = local.post("/mcp", json=[initialized, ping])
    assert notifications.status_code == 202 and not notifications.content

    batch = local.post("/mcp", json=[
        initialized,
        {**ping, "id": 0},
        {"jsonrpc": "2.0", "method": "missing", "id": "second"},
        {**ping, "method": "tools/call", "id": 3, "params": {"name": "list_recent_items"}},
        42,
    ])
    assert batch.status_code == 200
    first, second, third, invalid = batch.json()
    assert first == {"jsonrpc": "2.0", "id": 0, "result": {}}
    assert second["id"] == "second" and second["error"]["code"] == -32601
    assert third["id"] == 3 and payload(third["result"]) == {"items": []}
    assert invalid["id"] is None and invalid["error"]["code"] == -32600


@pytest.mark.parametrize(("name", "arguments", "errors"), [
    ("get_item", {"item_id": True}, ("item_id: Input should be a valid integer",)),
    ("list_recent_items", {"limit": 0}, ("limit: Input should be greater than or equal to 1",)),
    ("search_inbox", {"limit": 101}, ("query: Field required", "limit: Input should be less than or equal to 100")),
    ("delete_item", [], ("arguments: Input should be a valid dictionary",)),
    ("list_recent_items", {"unexpected": "private-value"}, ("unexpected: Extra inputs are not permitted",)),
])
def test_invalid_arguments_are_tool_errors(local, name, arguments, errors):
    response = rpc(local, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200
    body = response.json()
    assert body["jsonrpc"] == "2.0" and body["id"] == 1
    assert "error" not in body
    result = body["result"]
    assert result["isError"] is True
    content, = result["content"]
    assert content["type"] == "text"
    assert all(error in content["text"] for error in errors)
    assert "private-value" not in content["text"]


def test_local_mcp_tools(local):
    assert payload(tool(local, "list_recent_items")) == {"items": []}
    expected_text = {
        "summary": "Budget review", "caption": "Caption", "transcript": "Transcript",
        "extracted_text": "Report", "screen_text": "Heading", "uncertain_notes": "Check a number",
    }
    image = db.create_uploaded_item("image", "meeting.png", "meeting.png")
    image_id = image["id"]
    db.finish_item(image_id, status="ready", title="Meeting", **expected_text)
    path = main.upload_directory() / "meeting.png"
    path.parent.mkdir()
    path.write_bytes(b"upload")
    video = db.create_item("https://example.org/video")
    match = payload(tool(local, "search_inbox", query="budget", item_type="image", limit=1))["items"][0]
    assert match["id"] == image_id and match["original_filename"] == "meeting.png"
    assert {field: match[field] for field in expected_text} == expected_text
    assert "file_path" not in match
    assert payload(tool(local, "search_inbox", query="budget", item_type="pdf")) == {"items": []}
    recent = payload(tool(local, "list_recent_items", limit=1))["items"]
    assert [row["id"] for row in recent] == [video["id"]]
    assert recent[0]["url"] == video["url"]
    assert payload(tool(local, "get_item", item_id=image_id))["item"]["summary"] == expected_text["summary"]
    assert payload(tool(local, "delete_item", item_id=image_id)) == {"deleted": True, "item_id": image_id}
    assert not path.exists()
    assert tool(local, "get_item", item_id=image_id)["isError"]
    assert tool(local, "delete_item", item_id=image_id)["isError"]

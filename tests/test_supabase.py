import json
from hashlib import sha256
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main, supabase_client
from app.extractor import Extraction


PROJECT = "https://example.supabase.co"
USER_A = "00000000-0000-4000-8000-000000000001"
USER_B = "00000000-0000-4000-8000-000000000002"
AUTH_A = {"Authorization": "Bearer token-a"}
AUTH_B = {"Authorization": "Bearer token-b"}
PNG = b"\x89PNG\r\n\x1a\n"
PDF = b"%PDF-1.7\n"


@pytest.fixture
def remote(monkeypatch, tmp_path, request):
    keys = getattr(request, "param", "legacy")
    publishable_key = "sb_publishable_test" if keys in ("modern", "both") else "public-key"
    secret_key = "sb_secret_test" if keys in ("modern", "both") else "server-key"
    monkeypatch.setenv("SUPABASE_URL", PROJECT + "/")
    monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY", raising=False)
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_ANON_KEY", "public-key")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "server-key")
    if keys in ("modern", "both"):
        monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", f" {publishable_key} ")
        monkeypatch.setenv("SUPABASE_SECRET_KEY", f" {secret_key} ")
    if keys == "modern":
        monkeypatch.delenv("SUPABASE_ANON_KEY")
        monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY")
    monkeypatch.delenv("SUPABASE_STORAGE_BUCKET", raising=False)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "unused.sqlite"))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "unused"))
    rows, objects, requests, tokens = {}, {}, [], {}
    errors = {}

    def handle(request):
        requests.append(request)
        assert str(request.url).startswith(PROJECT)
        path = request.url.path
        if (request.method, path) in errors:
            return httpx.Response(errors[request.method, path])
        if path == "/auth/v1/user":
            assert request.headers["apikey"] == publishable_key
            token = request.headers["authorization"]
            user = {"Bearer token-a": USER_A, "Bearer token-b": USER_B}.get(token)
            if not user:
                return httpx.Response(401)
            return httpx.Response(200, json={"id": user, "email": f"{token[-1]}@example.com"})
        assert request.headers["apikey"] == secret_key
        if keys in ("modern", "both"):
            assert "authorization" not in request.headers
        else:
            assert request.headers["authorization"] == "Bearer server-key"
        if path == "/rest/v1/api_tokens":
            params = request.url.params
            if request.method == "POST":
                record = json.loads(request.content)
                assert record["user_id"] in (USER_A, USER_B)
                tokens[record["id"]] = {"created_at": "2026-01-01T12:00:00Z", "last_used_at": None, **record}
                matches = [tokens[record["id"]]]
            elif request.method == "PATCH":
                assert set(params) == {"token_hash", "select"}
                matches = [row for row in tokens.values() if params["token_hash"] == f"eq.{row['token_hash']}"]
                for row in matches:
                    row.update(json.loads(request.content))
            else:
                assert params["user_id"] in (f"eq.{USER_A}", f"eq.{USER_B}")
                matches = [row for row in tokens.values() if all(
                    params.get(field, f"eq.{row[field]}") == f"eq.{row[field]}"
                    for field in ("user_id", "id")
                )]
                if request.method == "DELETE":
                    for row in matches:
                        del tokens[row["id"]]
            return httpx.Response(200, json=[
                {field: row[field] for field in params["select"].split(",")} for row in matches
            ])
        if path == "/rest/v1/items":
            params = request.url.params
            if request.method == "PATCH" and "id" not in params:
                assert dict(params) == {"status": "eq.processing"}
                change = json.loads(request.content)
                for row in rows.values():
                    if row["status"] == "processing":
                        row.update(change)
                return httpx.Response(204)
            if request.method == "POST":
                record = json.loads(request.content)
                assert record["user_id"] in (USER_A, USER_B)
                item_id = max(rows, default=0) + 1
                rows[item_id] = {"id": item_id, "item_type": "video", "file_path": None, **record}
                return httpx.Response(201, json=[rows[item_id]])
            matches = [row for row in rows.values() if all(
                params.get(field, f"eq.{row.get(field)}") == f"eq.{row.get(field)}"
                for field in ("id", "user_id", "item_type", "status")
            )]
            assert params["user_id"] in (f"eq.{USER_A}", f"eq.{USER_B}")
            if request.method == "PATCH":
                for row in matches:
                    row.update(json.loads(request.content))
            if request.method == "DELETE":
                for row in matches:
                    del rows[row["id"]]
            if "limit" in params:
                matches = sorted(matches, key=lambda row: row["id"], reverse=True)[:int(params["limit"])]
            return httpx.Response(200, json=matches)
        prefix = "/storage/v1/object/simple-inbox/"
        assert path.startswith(prefix), path
        key = path.removeprefix(prefix)
        if request.method == "POST":
            objects[key] = request.content
            return httpx.Response(200)
        if key not in objects:
            return httpx.Response(404)
        if request.method == "DELETE":
            del objects[key]
            return httpx.Response(200)
        return httpx.Response(200, content=objects[key])

    with httpx.Client(transport=httpx.MockTransport(handle)) as upstream:
        monkeypatch.setattr(httpx, "request", upstream.request)
        yield SimpleNamespace(rows=rows, objects=objects, requests=requests, errors=errors, path=tmp_path, tokens=tokens)


@pytest.mark.parametrize("url", [None, "  "])
def test_local_auth_config_and_me(monkeypatch, tmp_path, url):
    if url is None:
        monkeypatch.delenv("SUPABASE_URL", raising=False)
    else:
        monkeypatch.setenv("SUPABASE_URL", url)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "local.sqlite"))
    with TestClient(main.app) as client:
        assert client.get("/api/auth/config").json() == {"mode": "local"}
        assert client.get("/api/me").json() == {"mode": "local", "user": None}
        assert client.get("/api/items").json() == []


def test_supabase_config_me_and_startup(remote):
    remote.errors["PATCH", "/rest/v1/items"] = 503
    with TestClient(main.app) as client:
        assert client.get("/api/auth/config").json() == {
            "mode": "supabase", "supabase_url": PROJECT, "supabase_anon_key": "public-key",
        }
        assert client.get("/api/me", headers=AUTH_A).json() == {
            "mode": "supabase", "user": {"id": USER_A, "email": "a@example.com"},
        }
        assert not list(remote.path.iterdir())


@pytest.mark.parametrize("remote", ["modern", "both"], indirect=True)
def test_modern_keys_for_config_auth_postgrest_and_storage(remote, monkeypatch):
    monkeypatch.setattr(main, "extract_image_with_groq", lambda *args: SimpleNamespace(
        title="Title", summary=None, extracted_text=None, uncertain_notes=None,
    ))
    with TestClient(main.app) as client:
        assert client.get("/api/auth/config").json() == {
            "mode": "supabase", "supabase_url": PROJECT, "supabase_anon_key": "sb_publishable_test",
        }
        assert client.get("/api/me", headers=AUTH_A).json() == {
            "mode": "supabase", "user": {"id": USER_A, "email": "a@example.com"},
        }
        upload = client.post("/api/items/upload", headers=AUTH_A, files={"file": ("capture.png", PNG)})
        assert upload.status_code == 201
        item_url = f"/api/items/{upload.json()['id']}"
        assert client.get(item_url + "/file", headers=AUTH_A).content == PNG
        assert client.delete(item_url, headers=AUTH_A).status_code == 204
        assert not remote.rows and not remote.objects


def test_blank_modern_keys_fall_back_to_legacy(remote, monkeypatch):
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", " ")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", " ")
    config = supabase_client.get_supabase_config()
    assert config.anon_key == "public-key"
    assert config.service_role_key == "server-key"


def test_startup_recovers_processing_items_for_all_users(remote):
    remote.rows.update({
        1: {"user_id": USER_A, "status": "processing", "updated_at": "2000-01-01T00:00:00Z"},
        2: {"user_id": USER_B, "status": "processing", "updated_at": "2099-01-01T00:00:00Z"},
        3: {"user_id": USER_A, "status": "ready", "updated_at": "2000-01-01T00:00:00Z"},
    })
    with TestClient(main.app):
        for item_id in (1, 2):
            row = remote.rows[item_id]
            assert row["status"] == "failed"
            assert row["error_reason"] == "Processing was interrupted. Retry to try again."
        assert remote.rows[3]["status"] == "ready"


@pytest.mark.parametrize("key", ["SUPABASE_ANON_KEY", "SUPABASE_SERVICE_ROLE_KEY"])
def test_supabase_requires_both_keys(remote, monkeypatch, key):
    monkeypatch.setenv(key, " ")
    with pytest.raises(RuntimeError, match="SUPABASE_URL requires"):
        with TestClient(main.app):
            pytest.fail("Startup accepted missing Supabase configuration")


def test_invalid_supabase_url_does_not_fall_back_to_local(remote, monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "/")
    with pytest.raises(RuntimeError, match="SUPABASE_URL must be an HTTP"):
        with TestClient(main.app):
            pytest.fail("Startup fell back to local mode with an invalid Supabase URL")


@pytest.mark.parametrize("url", ["http://example.supabase.co", "http://localhost.example.com"])
def test_supabase_rejects_non_loopback_http(remote, monkeypatch, url):
    monkeypatch.setenv("SUPABASE_URL", url)
    with pytest.raises(RuntimeError, match=r"SUPABASE_URL must use HTTPS \(or HTTP for localhost\)\."):
        supabase_client.get_supabase_config()


@pytest.mark.parametrize("url", [PROJECT, "http://127.0.0.1:54321", "http://localhost:54321", "http://[::1]:54321"])
def test_supabase_accepts_https_and_loopback_http(remote, monkeypatch, url):
    monkeypatch.setenv("SUPABASE_URL", url)
    assert supabase_client.get_supabase_config().url == url


@pytest.mark.parametrize("authorization", [None, "Basic token-a", "Bearer", "Bearer two words", "Bearer invalid"])
def test_all_private_routes_reject_unauthenticated_requests(remote, authorization):
    headers = {} if authorization is None else {"Authorization": authorization}
    with TestClient(main.app) as client:
        remote.requests.clear()
        for method, path, kwargs in (
            ("GET", "/api/me", {}),
            ("GET", "/api/items", {}),
            ("POST", "/api/items", {"json": {"url": "https://example.org/video"}}),
            ("POST", "/api/items/upload", {"files": {"file": ("test.png", PNG)}}),
            ("GET", "/api/items/1", {}),
            ("GET", "/api/items/1/file", {}),
            ("POST", "/api/items/1/retry", {}),
            ("DELETE", "/api/items/1", {}),
            ("GET", "/api/tokens", {}),
            ("POST", "/api/tokens", {"json": {"name": "Client"}}),
            ("DELETE", f"/api/tokens/{USER_A}", {}),
            ("POST", "/mcp", {"json": {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}}),
        ):
            response = client.request(method, path, headers=headers, **kwargs)
            assert response.status_code == 401, (method, path, response.text)
            assert response.headers["WWW-Authenticate"] == "Bearer"
        assert {request.url.path for request in remote.requests} <= {"/auth/v1/user"}
        assert not remote.requests or authorization == "Bearer invalid"


def test_user_isolation_and_search_filters(remote):
    remote.rows[1] = {
        "id": 1, "user_id": USER_B, "item_type": "pdf", "status": "failed",
        "file_path": f"{USER_B}/{'f' * 32}.pdf", "original_filename": "Notes.pdf",
    }
    with TestClient(main.app) as client:
        assert client.get("/api/items", headers=AUTH_A).json() == []
        for method, suffix in (
            ("GET", ""), ("GET", "/file"), ("POST", "/retry"), ("DELETE", ""),
        ):
            assert client.request(method, f"/api/items/1{suffix}", headers=AUTH_A).status_code == 404
        assert all(request.method == "GET" for request in remote.requests[1:])
        response = client.get("/api/items", headers=AUTH_B, params={"q": "Meeting notes", "item_type": "pdf"})
        assert [row["id"] for row in response.json()] == [1]
        params = remote.requests[-1].url.params
        assert params["user_id"] == f"eq.{USER_B}"
        assert params["search_vector"] == "plfts(english).Meeting notes"
        assert params["item_type"] == "eq.pdf"
        assert params["order"] == "id.desc"


@pytest.mark.parametrize("remote", ["legacy", "modern"], indirect=True)
def test_remote_api_tokens_and_mcp_tools(remote):
    upload = f"{USER_A}/{'a' * 32}.pdf"
    source = {
        "url": "", "original_filename": "Meeting.pdf", "summary": "Minutes", "caption": "Caption",
        "transcript": "Transcript", "extracted_text": "Notes", "screen_text": "Heading",
        "uncertain_notes": "Page 1",
    }
    remote.rows.update({
        1: {"id": 1, "user_id": USER_A, "item_type": "pdf", "status": "ready", "file_path": upload, **source},
        2: {"id": 2, "user_id": USER_B, "item_type": "video", "status": "ready",
            "url": "https://example.org/private", "file_path": None},
        3: {"id": 3, "user_id": USER_A, "item_type": "video", "status": "ready",
            "url": "https://example.org/own", "file_path": None},
    })
    remote.objects[upload] = b"PDF"
    with TestClient(main.app) as client:
        def rpc(method, params=None, headers=AUTH_A):
            return client.post("/mcp", headers=headers, json={
                "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {},
            })

        def tool(name, headers, **arguments):
            response = rpc("tools/call", {"name": name, "arguments": arguments}, headers)
            assert response.status_code == 200
            result = response.json()["result"]
            return result if result.get("isError") else json.loads(result["content"][0]["text"])

        assert rpc("initialize").status_code == 200
        assert rpc("initialize", headers={}).status_code == 401
        assert rpc("initialize", headers={"Authorization": "Bearer si_not_found"}).status_code == 401
        assert client.get("/api/tokens", headers=AUTH_A).json() == []
        response = client.post("/api/tokens", headers=AUTH_A, json={"name": "My AI client"})
        assert response.status_code == 201
        metadata = response.json()
        token = metadata.pop("token")
        token_id = metadata["id"]
        bearer = {"Authorization": f"Bearer {token}"}
        assert remote.tokens[token_id] == {
            **metadata, "user_id": USER_A, "token_hash": sha256(token.encode()).hexdigest(),
        }
        assert client.get("/api/tokens", headers=AUTH_A).json() == [metadata]
        assert client.get("/api/tokens", headers=AUTH_B).json() == []
        assert client.get("/api/tokens", headers=bearer).status_code == 401
        assert client.delete(f"/api/tokens/{token_id}", headers=AUTH_B).status_code == 404

        recent = tool("list_recent_items", bearer, limit=1)["items"]
        assert [item["id"] for item in recent] == [3]
        assert recent[0]["url"] == remote.rows[3]["url"]
        search = tool("search_inbox", bearer, query="Minutes", item_type="pdf", limit=2)["items"]
        assert remote.requests[-1].url.params["search_vector"] == "plfts(english).Minutes"
        assert [item["id"] for item in search] == [1]
        assert {key: search[0][key] for key in source} == source
        assert "user_id" not in search[0] and "file_path" not in search[0]
        assert tool("search_inbox", AUTH_B, query="Minutes", item_type="pdf") == {"items": []}
        assert tool("get_item", bearer, item_id=1)["item"]["original_filename"] == source["original_filename"]
        assert tool("get_item", bearer, item_id=2)["isError"]
        assert tool("delete_item", bearer, item_id=2)["isError"]
        assert tool("delete_item", bearer, item_id=1) == {"deleted": True, "item_id": 1}
        assert upload not in remote.objects and set(remote.rows) == {2, 3}
        assert client.get("/api/tokens", headers=AUTH_A).json()[0]["last_used_at"]
        assert client.delete(f"/api/tokens/{token_id}", headers=AUTH_A).status_code == 204
        assert rpc("ping", headers=bearer).status_code == 401
        assert rpc("ping").status_code == 200


@pytest.mark.parametrize(("filename", "mime", "data", "extractor"), [
    ("capture.png", "image/png", PNG, "extract_image_with_groq"),
    ("notes.pdf", "application/pdf", PDF, "extract_pdf"),
])
def test_scoped_upload_preview_retry_and_delete(remote, monkeypatch, filename, mime, data, extractor):
    monkeypatch.setattr(main, extractor, lambda *args, **kwargs: SimpleNamespace(
        title="Extracted title", summary="Summary", extracted_text="Text", uncertain_notes=None,
    ))
    with TestClient(main.app) as client:
        invalid = client.post("/api/items/upload", headers=AUTH_A, files={"file": (filename, b"")})
        assert invalid.status_code == 422
        response = client.post("/api/items/upload", headers=AUTH_A, files={"file": (filename, data)})
        assert response.status_code == 201
        item = response.json()
        path = item["file_path"]
        assert path.startswith(USER_A + "/")
        assert path.endswith(filename[-4:])
        assert remote.objects == {path: data}
        upload = next(req for req in remote.requests if req.method == "POST" and "/object/" in req.url.path)
        assert upload.headers["content-type"] == mime
        assert remote.rows[item["id"]]["status"] == "ready"
        item_url = f"/api/items/{item['id']}"
        response = client.get(item_url + "/file", headers=AUTH_A)
        assert response.status_code == 200 and response.content == data
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["content-type"] == mime
        if mime == "application/pdf":
            assert response.headers["Content-Disposition"].startswith("inline;")
        assert client.post(item_url + "/retry", headers=AUTH_A).status_code == 409
        remote.rows[item["id"]]["status"] = "failed"
        assert client.post(item_url + "/retry", headers=AUTH_A).status_code == 200
        assert remote.rows[item["id"]]["status"] == "ready"
        del remote.objects[path]
        assert client.get(item_url + "/file", headers=AUTH_A).status_code == 404
        remote.objects[path] = b"<script>not a document</script>"
        assert client.get(item_url + "/file", headers=AUTH_A).status_code == 404
        assert client.delete(item_url, headers=AUTH_A).status_code == 204
        assert not remote.rows and not remote.objects and not list(remote.path.iterdir())


@pytest.mark.parametrize("path", [f"{USER_B}/{'a' * 32}.pdf", f"{USER_A}/../outside.pdf"])
def test_stored_path_cannot_escape_owner(remote, path):
    remote.rows[1] = {
        "id": 1, "user_id": USER_A, "item_type": "pdf", "status": "failed",
        "file_path": path, "original_filename": "notes.pdf",
    }
    with TestClient(main.app) as client:
        assert client.get("/api/items/1/file", headers=AUTH_A).status_code == 404
        assert client.delete("/api/items/1", headers=AUTH_A).status_code == 204
        assert not any("/storage/" in request.url.path for request in remote.requests)


def test_video_creation_and_completion_retains_owner(remote, monkeypatch):
    url = "https://example.org/video"
    monkeypatch.setattr(main, "validate_url", lambda url: url)
    monkeypatch.setattr(main, "extract_video", lambda url: Extraction("Title", "Caption", "Transcript", "subtitles"))
    with TestClient(main.app) as client:
        response = client.post("/api/items", headers=AUTH_A, json={"url": url})
        assert response.status_code == 201 and response.json()["status"] == "processing"
        item = client.get(f"/api/items/{response.json()['id']}", headers=AUTH_A).json()
        assert item["status"] == "ready" and item["transcript"] == "Transcript"


def test_storage_cleanup_when_insert_fails(remote):
    remote.errors["POST", "/rest/v1/items"] = 503
    with TestClient(main.app) as client:
        response = client.post("/api/items/upload", headers=AUTH_A, files={"file": ("capture.png", PNG)})
        assert response.status_code == 502
        assert not remote.objects

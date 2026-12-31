import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.openapi.models import OpenAPI
from fastapi.testclient import TestClient
from test_mcp_and_tokens import local
from test_supabase import AUTH_A, AUTH_B, USER_B, remote

from app import db, main


ITEMS = "/api/ai/items"
SCHEMA = "/api/ai/openapi.json"
SUMMARY_FIELDS = {
    "id", "item_type", "title", "status", "url", "original_filename", "summary",
    "snippet", "error_reason", "created_at", "updated_at",
}


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_local_ai_auth(local):
    assert local.get(ITEMS).json() == {"items": []}
    token = local.post("/api/tokens", json={"name": "ChatGPT Actions"}).json()
    assert local.get(ITEMS, headers=bearer(token["token"])).status_code == 200
    for headers in (bearer("si_invalid"), {"Authorization": "Basic invalid"}):
        response = local.get(ITEMS, headers=headers)
        assert response.status_code == 401
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["www-authenticate"] == "Bearer"
    assert local.delete(f"/api/tokens/{token['id']}").status_code == 204
    assert local.get(ITEMS, headers=bearer(token["token"])).status_code == 401


def test_ai_read_search_and_delete(local):
    text = {
        "summary": "Budget review", "screen_text": "Heading", "caption": "Caption",
        "extracted_text": "Page contents", "transcript": "Transcript",
        "uncertain_notes": "Check a number",
    }
    image_id = db.create_uploaded_item("image", "Budget.png", "private.png")["id"]
    db.finish_item(image_id, status="ready", title="Budget", **text)
    upload = main.upload_directory() / "private.png"
    upload.parent.mkdir()
    upload.write_bytes(b"upload")
    video_url = "https://example.org/video"
    video_id = db.create_item(video_url)["id"]
    for index in range(9):
        db.create_item(f"https://example.org/other/{index}")

    response = local.get(ITEMS)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert len(response.json()["items"]) == 10
    assert image_id not in [row["id"] for row in response.json()["items"]]
    assert local.get(ITEMS, params={"item_type": "video", "limit": 1}).json()["items"][0]["id"] > video_id
    search = local.get(ITEMS, params={"q": "budget", "item_type": "image", "limit": 1}).json()["items"]
    assert [row["id"] for row in search] == [image_id]
    assert "budget" in search[0]["snippet"].lower()
    assert search[0]["original_filename"] == "Budget.png"
    assert "file_path" not in search[0]
    assert set(search[0]) == SUMMARY_FIELDS
    assert search[0]["summary"] == text["summary"]
    assert local.get(ITEMS, params={"q": "budget", "item_type": "pdf"}).json() == {"items": []}

    path = f"{ITEMS}/{image_id}"
    response = local.get(path)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    item = response.json()
    assert {key: item[key] for key in text} == text
    assert item["original_filename"] == "Budget.png"
    assert "file_path" not in item
    assert local.get(f"{ITEMS}/{video_id}").json()["url"] == video_url
    deleted = local.delete(path)
    assert deleted.status_code == 200
    assert deleted.headers["cache-control"] == "no-store"
    assert deleted.json() == {"deleted": True, "item_id": image_id}
    assert not upload.exists()
    for method in ("GET", "DELETE"):
        missing = local.request(method, path)
        assert missing.status_code == 404
        assert missing.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path", [
    f"{ITEMS}?limit=0", f"{ITEMS}?limit=101", f"{ITEMS}?item_type=other",
    f"{ITEMS}/0", f"{ITEMS}/{2**63}", f"{ITEMS}/not-a-number",
])
def test_invalid_ai_params(local, path):
    response = local.get(path)
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"


def test_supabase_ai_auth_and_isolation(remote):
    upload = f"{USER_B}/{'b' * 32}.pdf"
    remote.rows[1] = {
        "id": 1, "user_id": USER_B, "item_type": "pdf", "status": "ready",
        "original_filename": "Report.pdf", "extracted_text": "Report text", "file_path": upload,
    }
    remote.objects[upload] = b"upload"
    path = f"{ITEMS}/1"
    with TestClient(main.app) as client:
        assert client.get(ITEMS).status_code == 401
        assert client.get(ITEMS, headers=bearer("si_invalid")).status_code == 401
        assert client.get(SCHEMA).status_code == 200
        token = client.post("/api/tokens", headers=AUTH_A, json={"name": "AI client"}).json()
        headers_a = bearer(token["token"])
        assert client.get(ITEMS, headers=headers_a).json() == {"items": []}
        assert client.get(path, headers=headers_a).status_code == 404
        assert client.delete(path, headers=headers_a).status_code == 404
        assert client.delete(f"/api/tokens/{token['id']}", headers=AUTH_A).status_code == 204
        assert client.get(ITEMS, headers=headers_a).status_code == 401

        rows = client.get(ITEMS, headers=AUTH_B).json()["items"]
        assert [row["id"] for row in rows] == [1]
        assert rows[0]["original_filename"] == "Report.pdf"
        assert "user_id" not in rows[0] and "file_path" not in rows[0]
        assert client.get(path, headers=AUTH_B).json()["extracted_text"] == "Report text"
        assert client.delete(path, headers=AUTH_B).json() == {"deleted": True, "item_id": 1}
        assert remote.rows == remote.objects == {}


def test_ai_openapi(local):
    response = local.get(SCHEMA, headers={"Host": "inbox.example:8000", **bearer("ignored")})
    assert response.status_code == 200
    schema = response.json()
    OpenAPI.model_validate(schema)
    assert schema["openapi"] == "3.1.0"
    assert schema["servers"] == [{"url": "http://inbox.example:8000"}]
    assert schema["security"] == [{"BearerAuth": []}]
    assert schema["components"]["securitySchemes"] == {"BearerAuth": {"type": "http", "scheme": "bearer"}}
    assert set(schema["paths"]) == {ITEMS, f"{ITEMS}/{{item_id}}"}
    list_op = schema["paths"][ITEMS]["get"]
    detail = schema["paths"][f"{ITEMS}/{{item_id}}"]
    assert [list_op["operationId"], detail["get"]["operationId"], detail["delete"]["operationId"]] == [
        "listItems", "getItem", "deleteItem",
    ]
    assert detail["delete"]["x-openai-isConsequential"] is True
    params = {param["name"]: param for param in list_op["parameters"]}
    assert set(params) == {"q", "item_type", "limit"}
    assert params["limit"]["schema"]["default"] == 10
    assert params["limit"]["schema"]["minimum"] == 1
    assert params["limit"]["schema"]["maximum"] == 100
    for operation, model in ((list_op, "AIItems"), (detail["get"], "AIItem"), (detail["delete"], "DeletedItem")):
        assert operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"] == (
            f"#/components/schemas/{model}"
        )
        assert model in schema["components"]["schemas"]
    assert "file_path" not in schema["components"]["schemas"]["AIItem"]["properties"]
    models = schema["components"]["schemas"]
    assert models["AIItems"]["properties"]["items"]["items"]["$ref"] == "#/components/schemas/AIItemSummary"
    assert set(models["AIItemSummary"]["properties"]) == SUMMARY_FIELDS
    headers = {"X-Forwarded-Proto": "https, http", "X-Forwarded-Host": "inbox.example, internal.example"}
    assert local.get(SCHEMA, headers=headers).json()["servers"] == [{"url": "https://inbox.example"}]
    assert local.get(SCHEMA, headers={"X-Forwarded-Host": "bad.example/wrong"}).json()["servers"] == [
        {"url": "http://localhost"},
    ]


def test_ai_markdown():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to run the Markdown formatter tests")
    script = Path(__file__).with_name("ai_markdown_test.cjs")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr

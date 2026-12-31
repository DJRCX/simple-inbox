import base64
import io
import json
import socket
import sqlite3
import subprocess
from pathlib import Path
from unicodedata import normalize
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.errors import DependencyError
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from yt_dlp.utils import DownloadError

from app import db, extractor, main, pdf, vision
from app.extractor import Extraction, ExtractionError


URL = "https://example.org/video"
VTT = """WEBVTT

NOTE ignore this comment

00:00:01.000 --> 00:00:02.000 align:start
<c.color>Welcome &amp; hello</c>

00:00:02.000 --> 00:00:03.000
Welcome &amp; hello
<00:00:02.300>to the inbox.

00:00:03.000 --> 00:00:04.000
to the inbox.
"""


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "inbox.sqlite"))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    with TestClient(main.app) as client:
        yield client


def test_home_health_and_empty_inbox(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert "Save link" in client.get("/").text
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/api/items").json() == []


def test_web_manifest(client):
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/manifest+json"
    assert response.json()["name"] == "Simple Inbox"
    for icon in response.json()["icons"]:
        assert client.get(icon["src"]).status_code == 200


def test_cors_configuration(client, monkeypatch):
    headers = {"Origin": "https://localhost"}
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)
    assert "access-control-allow-origin" not in client.get("/api/items", headers=headers).headers

    monkeypatch.setenv("ALLOWED_ORIGINS", " https://localhost, ,capacitor://localhost ")
    response = client.options("/api/items", headers={
        **headers,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization, content-type",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == headers["Origin"]
    assert response.headers["access-control-allow-methods"] == "GET, POST, DELETE, OPTIONS"
    assert "access-control-allow-credentials" not in response.headers
    assert client.get("/api/items", headers=headers).headers["access-control-allow-origin"] == headers["Origin"]

    response = client.options("/api/items", headers={
        "Origin": "https://untrusted.example",
        "Access-Control-Request-Method": "POST",
    })
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers

    monkeypatch.setenv("ALLOWED_ORIGINS", "*")
    response = client.get("/api/items", headers=headers)
    assert response.headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-credentials" not in response.headers


@pytest.mark.parametrize(("item_type", "field", "text"), [
    ("video", "title", "titlemarker"),
    ("image", "summary", "summarymarker"),
    ("video", "caption", "captionmarker"),
    ("video", "transcript", "transcriptmarker"),
    ("pdf", "extracted_text", "extractionmarker"),
    ("video", "screen_text", "onscreenmarker"),
    ("image", "original_filename", "filenamemarker.png"),
    ("video", "url", "https://example.org/urlmarker"),
])
def test_search_indexes_each_field(client, item_type, field, text):
    fields = {"url": "", field: text}
    with db.connect() as connection:
        item_id = connection.execute(f"""
            INSERT INTO items (status, item_type, {", ".join(fields)})
            VALUES ('ready', ?, {", ".join("?" for _ in fields)})
        """, (item_type, *fields.values())).lastrowid

    response = client.get("/api/items", params={"q": text, "item_type": item_type})
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [item_id]
    assert text in response.json()[0]["snippet"]


@pytest.mark.parametrize(("query", "matches"), [
    ("github.com/DJRCX/simple-inbox", True),
    ("--reload", True),
    ('"hot-reload"', True),
    ('hot"reload', True),
    ("app/static", True),
    ("sub-command", True),
    ("mode:fast", True),
    ("naïve 東京", True),
    ("reload OR NOT AND", True),
    ("reload ---", True),
    ("reload OR missing", False),
    ("github.com/DJRCX/other-inbox", False),
    ("app-static-file", False),
    ("---", False),
    ("???", False),
    ('"???/*_', False),
])
def test_search_treats_technical_queries_as_text(client, query, matches):
    item = db.create_item("https://github.com/DJRCX/simple-inbox")
    db.finish_item(
        item["id"], status="ready", title="Run --reload for hot-reload",
        caption="app/static sub-command mode:fast notes say OR NOT AND naïve 東京",
    )

    response = client.get("/api/items", params={"q": query})
    assert response.status_code == 200
    assert [result["id"] for result in response.json()] == ([item["id"]] if matches else [])


@pytest.mark.parametrize(("filename_form", "query_form"), [("NFC", "NFD"), ("NFD", "NFC")])
def test_search_matches_vietnamese_filename_across_unicode_forms(client, filename_form, query_form):
    name = "Tiếng Việt"
    filename = normalize(filename_form, f"{name}.pdf")
    item = db.create_uploaded_item("pdf", filename, "document.pdf", title="Language notes")
    response = client.get("/api/items", params={"q": normalize(query_form, name)})
    assert response.status_code == 200
    assert [result["id"] for result in response.json()] == [item["id"]]
    assert response.json()[0]["original_filename"] == filename


def test_search_matches_indexed_symbol_in_filename(client):
    item = db.create_uploaded_item("pdf", "🧪.pdf", "document.pdf", title="Lab notes")
    db.create_uploaded_item("pdf", "other.pdf", "other.pdf", title="Unrelated notes")
    response = client.get("/api/items", params={"q": "🧪"})
    assert response.status_code == 200
    assert [result["id"] for result in response.json()] == [item["id"]]


def test_search_type_filters_combine_with_query_and_keep_default_order(client):
    video = db.create_item("https://example.org/launch")
    image = db.create_uploaded_item("image", "launch.png", "img.png")
    pdf = db.create_uploaded_item("pdf", "checklist.pdf", "doc.pdf")
    for item, matches in ((video, True), (image, True), (pdf, False)):
        for query, expected in (("", [item["id"]]), ("launch", [item["id"]] if matches else [])):
            response = client.get("/api/items", params={"q": query, "item_type": item["item_type"]})
            assert response.status_code == 200
            assert [result["id"] for result in response.json()] == expected

    response = client.get("/api/items", params={"q": " \t "})
    assert response.json() == [pdf, image, video]
    assert client.get("/api/items", params={"item_type": "other"}).status_code == 422


def test_search_ranks_relevance_then_prefers_newer_items_for_ties(client):
    with db.connect() as connection:
        ids = [
            connection.execute(
                "INSERT INTO items (url, status, title) VALUES ('', 'ready', ?)", (title,)
            ).lastrowid
            for title in ("ranking ranking ranking", "one ranking result", "one ranking result")
        ]

    response = client.get("/api/items", params={"q": "ranking"})
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [ids[0], ids[2], ids[1]]
    assert response.json()[0]["snippet"] == "ranking ranking ranking"


def test_search_index_tracks_updates_and_deletes(client):
    item = db.create_uploaded_item("image", "diagram.png", "diagram.png", title="Draft")
    item_id = item["id"]

    def search(query):
        response = client.get("/api/items", params={"q": query})
        assert response.status_code == 200
        return [result["id"] for result in response.json()]

    assert search("diagram") == [item_id]
    assert search("draft") == [item_id]
    db.finish_item(item_id, status="ready", title="Revised", caption=None, extracted_text="coordinates")
    assert search("revised") == [item_id]
    assert search("draft") == []
    assert search("coordinates") == [item_id]
    assert client.delete(f"/api/items/{item_id}").status_code == 204
    assert search("coordinates") == []
    with db.connect() as connection:
        assert connection.execute("SELECT count(*) FROM items_fts WHERE items_fts MATCH 'coordinates'").fetchone()[0] == 0


def test_save_extract_and_list_newest_first(client, monkeypatch):
    extracted = Extraction("Public video", "Description", "Hello world.", "auto_captions")
    calls = []

    def extract(url):
        calls.append(url)
        return extracted

    monkeypatch.setattr(main, "extract_video", extract)
    response = client.post("/api/items", json={"url": f" {URL} "})
    assert response.status_code == 201
    item = response.json()
    assert item["status"] == "processing"
    assert item["transcript"] is None
    assert item["created_at"] and item["updated_at"]
    assert calls == [URL]

    detail = client.get(f'/api/items/{item["id"]}').json()
    assert detail == {
        **item, "url": URL, "status": "ready", "title": "Public video", "caption": "Description",
        "transcript": "Hello world.", "transcript_source": "auto_captions", "error_reason": None,
        "updated_at": detail["updated_at"],
    }
    assert detail["updated_at"] >= item["created_at"]
    assert client.post(f'/api/items/{item["id"]}/retry').status_code == 409
    second = client.post("/api/items", json={"url": "https://example.org/other"}).json()
    assert [entry["id"] for entry in client.get("/api/items").json()] == [second["id"], item["id"]]


def test_video_enrichment_persists_on_api_and_database(client, monkeypatch):
    fields = {
        "summary": "A tour of a repository.",
        "screen_text": "DJRCX/simple-inbox\n  git status",
        "uncertain_notes": "The last line is cut off.",
    }
    monkeypatch.setattr(main, "extract_video", lambda _: Extraction(transcript="Spoken words.", **fields))
    response = client.post("/api/items", json={"url": URL})
    assert response.status_code == 201
    item_id = response.json()["id"]
    for item in (db.get_item(item_id), client.get(f"/api/items/{item_id}").json()):
        assert item["status"] == "ready"
        assert {key: item[key] for key in fields} == fields


@pytest.mark.parametrize("url", ["", "not a URL", "file:///tmp/video", "https://", "https://x:bad/"])
def test_rejects_malformed_link(client, url):
    response = client.post("/api/items", json={"url": url})
    assert response.status_code == 422
    assert "valid public video URL" in response.json()["detail"]
    assert client.get("/api/items").json() == []


def test_failure_stays_visible_and_can_be_retried_and_deleted(client, monkeypatch):
    def fail(url):
        raise ExtractionError("Video is unavailable.", title="Video", caption="Description")

    monkeypatch.setattr(main, "extract_video", fail)
    item_id = client.post("/api/items", json={"url": URL}).json()["id"]
    path = f"/api/items/{item_id}"
    saved = client.get("/api/items").json()
    assert len(saved) == 1
    assert saved[0] == client.get(path).json()
    assert saved[0]["url"] == URL
    assert saved[0]["status"] == "failed"
    assert saved[0]["title"] == "Video"
    assert saved[0]["caption"] == "Description"
    assert saved[0]["error_reason"] == "Video is unavailable."

    monkeypatch.setattr(main, "extract_video", lambda _: Extraction(transcript="Recovered."))
    response = client.post(f"{path}/retry")
    assert response.status_code == 200
    assert response.json()["status"] == "processing"
    assert response.json()["error_reason"] is None
    assert client.get(path).json()["status"] == "ready"
    assert client.get(path).json()["transcript"] == "Recovered."

    assert client.delete(path).status_code == 204
    assert client.get(path).status_code == 404
    assert client.post(f"{path}/retry").status_code == 404
    assert client.delete(path).status_code == 404
    assert client.get("/api/items").json() == []


def test_interrupted_processing_remains_visible(client):
    item = db.create_item(URL)
    db.initialize()
    saved = client.get(f'/api/items/{item["id"]}').json()
    assert saved["status"] == "failed"
    assert "interrupted" in saved["error_reason"]


def test_failed_retry_keeps_previous_metadata(client, monkeypatch):
    results = iter([
        ExtractionError("No captions.", title="Saved title", caption="Saved description"),
        ExtractionError("Site could not be reached."),
        ExtractionError("Caption download failed.", title="Updated title"),
    ])

    def fail(url):
        raise next(results)

    monkeypatch.setattr(main, "extract_video", fail)
    item_id = client.post("/api/items", json={"url": URL}).json()["id"]
    path = f"/api/items/{item_id}"
    assert client.post(f"{path}/retry").status_code == 200
    item = client.get(path).json()
    assert item["status"] == "failed"
    assert item["error_reason"] == "Site could not be reached."
    assert (item["title"], item["caption"]) == ("Saved title", "Saved description")

    assert client.post(f"{path}/retry").status_code == 200
    item = client.get(path).json()
    assert item["error_reason"] == "Caption download failed."
    assert (item["title"], item["caption"]) == ("Updated title", "Saved description")


def test_unexpected_failure_does_not_publish_exception_details(client, monkeypatch):
    def fail(url):
        raise RuntimeError("Internal details")

    monkeypatch.setattr(main, "extract_video", fail)
    client.post("/api/items", json={"url": URL})
    item, = client.get("/api/items").json()
    assert item["status"] == "failed"
    assert "unexpected error" in item["error_reason"]
    assert "Internal details" not in item["error_reason"]


PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
WEBP = b"RIFF\x04\x00\x00\x00WEBP"


def test_legacy_database_migrates_without_changing_video_data(tmp_path, monkeypatch):
    database_path = tmp_path / "legacy.sqlite"
    monkeypatch.setenv("DATABASE_PATH", str(database_path))
    with db.connect() as connection:
        connection.executescript("""
            CREATE TABLE items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL,
                status TEXT NOT NULL,
                title TEXT,
                caption TEXT,
                transcript TEXT,
                transcript_source TEXT,
                error_reason TEXT,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );
            INSERT INTO items (url, status, title, caption, transcript, transcript_source)
            VALUES ('https://example.org/video', 'ready', 'Legacy', 'Description', 'Transcript', 'whisper');
        """)
    legacy = db.get_item(1)
    db.initialize()
    assert [item["id"] for item in db.list_items(q="Legacy transcript")] == [1]
    db.initialize()
    assert [item["id"] for item in db.list_items(q="Legacy transcript")] == [1]
    assert db.get_item(1) == {
        **legacy, "item_type": "video", "original_filename": None, "file_path": None,
        "summary": None, "extracted_text": None, "screen_text": None, "uncertain_notes": None,
    }
    assert db.create_item(URL)["item_type"] == "video"
    pdf = db.create_uploaded_item("pdf", "source.pdf", "stored.pdf")
    db.finish_item(pdf["id"], status="ready", title="Document", caption=None, screen_text="On screen")
    assert db.get_item(pdf["id"])["screen_text"] == "On screen"
    with pytest.raises(sqlite3.IntegrityError):
        db.create_uploaded_item("unknown", "example", "example")


@pytest.mark.parametrize(("filename", "image", "mime_type"), [
    ("screenshot.PNG", PNG, "image/png"),
    ("screenshot.jpg", JPEG, "image/jpeg"),
    ("screenshot.jpeg", JPEG, "image/jpeg"),
    ("screenshot.webp", WEBP, "image/webp"),
])
def test_upload_extract_and_serve_image(client, monkeypatch, tmp_path, filename, image, mime_type):
    extracted_text = "  git clone https://github.com/DJRCX/simple-inbox\n  cd simple-inbox\n"
    expected = {
        "title": "Project setup", "summary": "Terminal with repository setup commands.",
        "extracted_text": extracted_text, "uncertain_notes": "Last line is cut off.",
    }
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("GROQ_VISION_MODEL", raising=False)

    def post(url, *, headers, json, timeout):
        assert url == vision.GROQ_VISION_URL
        assert headers["Authorization"] == "Bearer test-key"
        assert timeout == 60
        assert json["model"] == "qwen/qwen3.8-27b"
        assert json["max_completion_tokens"] == 600
        content = json["messages"][0]["content"]
        assert "only one uploaded image" in content[0]["text"]
        assert "repository names, commands, URLs" in content[0]["text"]
        assert content[1]["image_url"]["url"] == f"data:{mime_type};base64,{base64.b64encode(image).decode()}"
        return groq_response(expected)

    monkeypatch.setattr(vision.httpx, "post", post)
    response = client.post("/api/items/upload", files={"file": (filename, image, "application/octet-stream")})
    assert response.status_code == 201
    item = response.json()
    assert (item["item_type"], item["status"], item["original_filename"]) == ("image", "processing", filename)
    assert item["url"] == ""
    assert item["file_path"] != filename
    assert (tmp_path / "uploads" / item["file_path"]).read_bytes() == image
    path = f'/api/items/{item["id"]}'
    saved, = client.get("/api/items").json()
    assert client.get(path).json() == saved == {**item, **expected, "status": "ready", "updated_at": saved["updated_at"]}
    file_response = client.get(f"{path}/file")
    assert file_response.status_code == 200
    assert file_response.headers["content-type"] == mime_type
    assert file_response.content == image


def test_image_without_key_stays_visible_and_can_be_retried_and_deleted(client, monkeypatch, tmp_path):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    response = client.post("/api/items/upload", files={"file": ("setup.png", PNG)})
    assert response.status_code == 201
    item, = client.get("/api/items").json()
    assert item["status"] == "failed"
    assert item["error_reason"] == "GROQ_API_KEY is not configured. Set GROQ_API_KEY to extract text from images."
    disk_path = tmp_path / "uploads" / item["file_path"]
    path = f'/api/items/{item["id"]}'
    assert disk_path.is_file()
    assert client.get(f"{path}/file").status_code == 200

    monkeypatch.setattr(main, "extract_image_with_groq", lambda *_: vision.VisionExtraction(summary="Setup."))
    retry = client.post(f"{path}/retry")
    assert retry.status_code == 200 and retry.json()["status"] == "processing"
    saved = client.get(path).json()
    assert (saved["status"], saved["title"], saved["summary"]) == ("ready", "setup.png", "Setup.")
    assert saved["error_reason"] is None
    assert client.delete(path).status_code == 204
    assert not disk_path.exists()
    assert client.get(f"{path}/file").status_code == 404
    assert client.get("/api/items").json() == []


def test_image_file_is_preserved_if_database_rejects_delete(client, monkeypatch, tmp_path):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    response = client.post("/api/items/upload", files={"file": ("setup.png", PNG)})
    assert response.status_code == 201
    item = response.json()
    with db.connect() as connection:
        connection.execute("""
            CREATE TRIGGER prevent_item_delete BEFORE DELETE ON items
            BEGIN SELECT RAISE(ABORT, 'Item delete rejected'); END;
        """)

    path = f'/api/items/{item["id"]}'
    with pytest.raises(sqlite3.IntegrityError, match="Item delete rejected"):
        client.delete(path)
    assert client.get(path).status_code == 200
    assert (tmp_path / "uploads" / item["file_path"]).read_bytes() == PNG


def test_image_delete_still_succeeds_if_file_cleanup_fails(client, monkeypatch, caplog):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    response = client.post("/api/items/upload", files={"file": ("setup.png", PNG)})
    assert response.status_code == 201
    item = response.json()

    def fail_cleanup(self, *, missing_ok):
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(main.Path, "unlink", fail_cleanup)
        path = f'/api/items/{item["id"]}'
        assert client.delete(path).status_code == 204
    assert client.get(path).status_code == 404
    assert f'Could not remove stored file for item {item["id"]}.' in caplog.text


@pytest.mark.parametrize(("filename", "image", "reason"), [
    ("example.gif", PNG, "PNG, JPG, or WebP"),
    ("empty.png", b"", "empty"),
    ("oversized.png", b"0" * (vision.MAX_IMAGE_BYTES + 1), "10 MB"),
])
def test_image_upload_rejects_invalid_input(client, tmp_path, filename, image, reason):
    response = client.post("/api/items/upload", files={"file": (filename, image)})
    assert response.status_code == 422
    assert reason in response.json()["detail"]
    assert client.get("/api/items").json() == []
    assert not (tmp_path / "uploads").exists()


@pytest.mark.parametrize("image", [b"not a valid image", JPEG])
def test_bad_image_content_stays_visible_and_is_not_served(client, image):
    response = client.post("/api/items/upload", files={"file": ("invalid.png", image)})
    assert response.status_code == 201
    item, = client.get("/api/items").json()
    assert item["status"] == "failed"
    assert "does not match its image extension" in item["error_reason"]
    path = f'/api/items/{item["id"]}'
    assert client.get(f"{path}/file").status_code == 404
    assert client.post(f"{path}/retry").status_code == 200
    assert client.get(path).json()["status"] == "failed"
    assert client.delete(path).status_code == 204


def test_image_file_endpoint_rejects_video_missing_file_and_paths_outside_storage(client, tmp_path):
    outside = tmp_path / "other.png"
    outside.write_bytes(PNG)
    video = db.create_item(URL)
    missing = db.create_uploaded_item("image", "missing.png", "missing.png")
    unsafe = db.create_uploaded_item("image", "other.png", "../other.png")
    for item in (video, missing, unsafe):
        path = f'/api/items/{item["id"]}'
        assert client.get(f"{path}/file").status_code == 404
        assert client.delete(path).status_code == 204
    assert outside.read_bytes() == PNG


def make_pdf(*pages, title=None, password=None):
    writer = PdfWriter()
    if title is not None:
        writer.add_metadata({"/Title": title})
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        if text:
            font = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
            })
            content = DecodedStreamObject()
            content.set_data(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii"))
            page.replace_contents(content)
    if password is not None:
        writer.encrypt(password)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_upload_extract_summarize_and_serve_pdf(client, monkeypatch, tmp_path):
    second_page = "Project steps. " * 600
    document = make_pdf("Project overview.", second_page, title="Project guide")
    expected_text = f"[Page 1]\nProject overview.\n\n[Page 2]\n{second_page.strip()}"
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("GROQ_TEXT_MODEL", raising=False)
    post_calls = []

    def post(url, *, headers, json, timeout):
        post_calls.append(url)
        assert url == vision.GROQ_VISION_URL
        assert headers["Authorization"] == "Bearer test-key"
        assert json["model"] == "openai/gpt-oss-20b"
        assert json["max_completion_tokens"] == 400
        assert json["reasoning_effort"] == "low"
        assert json["messages"][-1] == {"role": "user", "content": expected_text[:8000]}
        return httpx.Response(
            200, request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": " A guide to the project. "}}]},
        )

    monkeypatch.setattr(pdf.httpx, "post", post)
    response = client.post("/api/items/upload", files={"file": ("source.PDF", document, "application/octet-stream")})
    assert response.status_code == 201
    item = response.json()
    assert (item["item_type"], item["status"], item["original_filename"]) == ("pdf", "processing", "source.PDF")
    assert item["file_path"].endswith(".pdf") and item["file_path"] != "source.PDF"
    assert (tmp_path / "uploads" / item["file_path"]).read_bytes() == document

    path = f'/api/items/{item["id"]}'
    saved, = client.get("/api/items").json()
    assert client.get(path).json() == saved
    assert saved["status"] == "ready"
    assert saved["title"] == "Project guide"
    assert saved["extracted_text"] == expected_text
    assert saved["summary"] == "A guide to the project."
    assert saved["uncertain_notes"] is None
    assert len(post_calls) == 1
    assert client.post(f"{path}/retry").status_code == 409

    file_response = client.get(f"{path}/file")
    assert file_response.status_code == 200
    assert file_response.headers["content-type"] == "application/pdf"
    assert file_response.headers["content-disposition"] == 'inline; filename="source.PDF"'
    assert file_response.headers["x-content-type-options"] == "nosniff"
    assert file_response.content == document


@pytest.mark.parametrize("api_key", [None, "", "  "])
def test_pdf_without_key_uses_local_summary_and_notes_empty_pages(client, monkeypatch, api_key):
    if api_key is None:
        monkeypatch.delenv("GROQ_API_KEY", raising=False)
    else:
        monkeypatch.setenv("GROQ_API_KEY", api_key)

    def no_request(*args, **kwargs):
        pytest.fail("No Groq request should be made without a key")

    monkeypatch.setattr(pdf.httpx, "post", no_request)
    document = make_pdf(None, "The first readable page.", None, "The next readable page.")
    response = client.post("/api/items/upload", files={"file": ("source.pdf", document)})
    assert response.status_code == 201
    saved, = client.get("/api/items").json()
    assert saved["status"] == "ready"
    assert saved["title"] == "source.pdf"
    assert saved["summary"] == "The first readable page."
    assert saved["extracted_text"] == (
        "[Page 1]\n\n[Page 2]\nThe first readable page.\n\n[Page 3]\n\n[Page 4]\nThe next readable page."
    )
    assert saved["uncertain_notes"] == "No extractable text on page(s): 1, 3."


@pytest.mark.parametrize("response_kind", ["rate limit", "timeout", "bad json", "empty content"])
def test_pdf_groq_failure_uses_local_summary(monkeypatch, response_kind):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_TEXT_MODEL", "test-model")

    def post(url, *, headers, json, timeout):
        assert json["model"] == "test-model"
        assert "reasoning_effort" not in json
        request = httpx.Request("POST", url)
        if response_kind == "rate limit":
            return httpx.Response(429, request=request)
        if response_kind == "timeout":
            raise httpx.ReadTimeout("request timed out", request=request)
        if response_kind == "bad json":
            return httpx.Response(200, request=request, text="not JSON")
        return httpx.Response(200, request=request, json={"choices": [{"message": {"content": " "}}]})

    monkeypatch.setattr(pdf.httpx, "post", post)
    extracted = pdf.extract_pdf(make_pdf("Local excerpt."))
    assert extracted.summary == "Local excerpt."
    assert extracted.extracted_text == "[Page 1]\nLocal excerpt."


def test_pdf_with_empty_password_can_be_extracted():
    assert pdf.extract_pdf(make_pdf("Unlocked text.", password=""), api_key="").summary == "Unlocked text."


def test_pdf_with_unsupported_encryption_fails_cleanly(monkeypatch):
    def read_unavailable_encryption(*args):
        raise DependencyError

    monkeypatch.setattr(pdf, "PdfReader", read_unavailable_encryption)
    with pytest.raises(ExtractionError, match="unsupported encryption"):
        pdf.extract_pdf(make_pdf("Encrypted text.", password=""))


@pytest.mark.parametrize(("document", "reason"), [
    (PNG, "does not match its PDF extension"),
    (b"%PDF-1.7\nnot a PDF", "could not be read"),
    (make_pdf("Secret text.", password="password"), "password-protected"),
    (make_pdf(None), "No extractable text"),
])
def test_unreadable_pdf_stays_visible(client, document, reason):
    response = client.post("/api/items/upload", files={"file": ("unreadable.pdf", document)})
    assert response.status_code == 201
    saved, = client.get("/api/items").json()
    assert saved["status"] == "failed"
    assert saved["original_filename"] == "unreadable.pdf"
    assert reason in saved["error_reason"]
    assert saved["summary"] is None and saved["extracted_text"] is None
    if document == PNG:
        assert client.get(f'/api/items/{saved["id"]}/file').status_code == 404


@pytest.mark.parametrize(("document", "reason"), [
    (b"", "empty"),
    (b"0" * (pdf.MAX_PDF_BYTES + 1), "10 MB"),
])
def test_pdf_upload_rejects_empty_or_oversized_files(client, tmp_path, document, reason):
    response = client.post("/api/items/upload", files={"file": ("source.pdf", document)})
    assert response.status_code == 422
    assert reason in response.json()["detail"]
    assert client.get("/api/items").json() == []
    assert not (tmp_path / "uploads").exists()


def test_failed_pdf_can_be_retried_and_deleted(client, monkeypatch, tmp_path):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    response = client.post("/api/items/upload", files={"file": ("source.pdf", b"not a PDF")})
    assert response.status_code == 201
    item = response.json()
    disk_path = tmp_path / "uploads" / item["file_path"]
    path = f'/api/items/{item["id"]}'
    assert client.get(path).json()["status"] == "failed"

    disk_path.write_bytes(make_pdf("Recovered text."))
    retry = client.post(f"{path}/retry")
    assert retry.status_code == 200 and retry.json()["status"] == "processing"
    saved = client.get(path).json()
    assert saved["status"] == "ready" and saved["error_reason"] is None
    assert saved["extracted_text"] == "[Page 1]\nRecovered text."

    with db.connect() as connection:
        connection.execute("""
            CREATE TRIGGER prevent_pdf_delete BEFORE DELETE ON items
            BEGIN SELECT RAISE(ABORT, 'PDF delete rejected'); END;
        """)
    with pytest.raises(sqlite3.IntegrityError, match="PDF delete rejected"):
        client.delete(path)
    assert client.get(path).status_code == 200
    assert disk_path.is_file()

    with db.connect() as connection:
        connection.execute("DROP TRIGGER prevent_pdf_delete")
    assert client.delete(path).status_code == 204
    assert not disk_path.exists()
    assert client.get(f"{path}/file").status_code == 404
    assert client.get("/api/items").json() == []


def groq_response(result, *, fenced=False):
    content = json.dumps(result)
    if fenced:
        content = "```json\n" + content + "\n```"
    return httpx.Response(
        200, request=httpx.Request("POST", vision.GROQ_VISION_URL),
        json={"choices": [{"message": {"content": content}}]},
    )


@pytest.mark.parametrize("model", [None, "explicit-model"])
def test_vision_extracts_fenced_json_with_empty_optional_text(monkeypatch, model):
    monkeypatch.setenv("GROQ_VISION_MODEL", "configured-model")

    def post(url, *, headers, json, timeout):
        assert headers["Authorization"] == "Bearer explicit-key"
        assert json["model"] == (model or "configured-model")
        return groq_response({
            "title": "Photo", "summary": "A tree.", "extracted_text": None, "uncertain_notes": "  ",
        }, fenced=True)

    monkeypatch.setattr(vision.httpx, "post", post)
    assert vision.extract_image_with_groq(PNG, "image/png", api_key="explicit-key", model=model) == (
        vision.VisionExtraction("Photo", "A tree.")
    )


@pytest.mark.parametrize("result", [[], {}, {
    "title": "Photo", "summary": "A tree.", "extracted_text": ["not a string"], "uncertain_notes": None,
}])
def test_vision_rejects_unreadable_response(monkeypatch, result):
    monkeypatch.setattr(vision.httpx, "post", lambda *args, **kwargs: groq_response(result))
    with pytest.raises(ExtractionError, match="unreadable image extraction"):
        vision.extract_image_with_groq(PNG, "image/png", api_key="test-key")


@pytest.mark.parametrize(("status", "error"), [(401, "could not extract"), (413, "too large for Groq")])
def test_vision_http_error_has_safe_message(monkeypatch, status, error):
    response = httpx.Response(
        status, request=httpx.Request("POST", vision.GROQ_VISION_URL), text="Private request details",
    )
    monkeypatch.setattr(vision.httpx, "post", lambda *args, **kwargs: response)
    with pytest.raises(ExtractionError, match=error) as raised:
        vision.extract_image_with_groq(PNG, "image/png", api_key="test-key")
    assert "Private request details" not in str(raised.value)


def test_vision_timeout_has_clear_error(monkeypatch):
    def post(*args, **kwargs):
        raise httpx.ReadTimeout("Timed out")

    monkeypatch.setattr(vision.httpx, "post", post)
    with pytest.raises(ExtractionError, match="Could not reach Groq"):
        vision.extract_image_with_groq(PNG, "image/png", api_key="test-key")


@pytest.mark.parametrize(("extension", "content", "expected"), [
    ("vtt", VTT, "Welcome & hello\nto the inbox."),
    ("srt", "1\r\n00:01:00,010 --> 00:01:01,120\r\n<i>First.</i>\r\n\r\n"
     "2\r\n00:01:01,200 --> 00:01:02,000\r\nSecond.", "First.\nSecond."),
    ("json3", '{"events":[{"segs":[{"utf8":"Hello"},{"utf8":" world"}]},'
     '{"segs":[{"utf8":"Hello world again"}]},{"tStartMs":500}]}', "Hello world\nagain"),
    ("vtt", "WEBVTT\n\nNOTE there are no cues\n", ""),
])
def test_subtitle_parsing(extension, content, expected):
    assert extractor.parse_subtitles(content, extension) == expected


@pytest.mark.parametrize(("extension", "content"), [
    ("vtt", "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nGo again.\n\n"
     "00:00:02.000 --> 00:00:03.000\nGo again.\n\n"
     "00:00:05.000 --> 00:00:06.000\nGo again.\n"),
    ("json3", '{"events":[{"tStartMs":1000,"dDurationMs":1000,"segs":[{"utf8":"Go again."}]},'
     '{"tStartMs":2000,"dDurationMs":1000,"segs":[{"utf8":"Go again."}]},'
     '{"tStartMs":5000,"dDurationMs":1000,"segs":[{"utf8":"Go again."}]}]}'),
])
def test_subtitle_parsing_preserves_repeated_speech_in_independent_cues(extension, content):
    assert extractor.parse_subtitles(content, extension) == "Go again.\nGo again.\nGo again."


def test_overlapping_cues_collapse_rolling_prefix_only():
    content = (
        "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\nI know\n\n"
        "00:00:03.000 --> 00:00:05.000\nI know how to go\n\n"
        "00:00:06.000 --> 00:00:07.000\nI know how to go again\n"
    )
    assert extractor.parse_subtitles(content, "vtt") == "I know\nhow to go\nI know how to go again"


@pytest.fixture
def metadata(monkeypatch):
    monkeypatch.setattr(extractor, "require_public_host", lambda _: None)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    info = {"title": "A video", "description": "Description from source"}

    class Downloader:
        def __init__(self, options):
            assert options["skip_download"]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def extract_info(self, url, download):
            assert url == URL and not download
            if "error" in info:
                raise DownloadError(info["error"])
            return info

    client_class = httpx.Client
    monkeypatch.setattr(extractor, "YoutubeDL", Downloader)
    monkeypatch.setattr(extractor.httpx, "Client", lambda **kwargs: client_class(
        transport=httpx.MockTransport(lambda _: httpx.Response(503)), **kwargs,
    ))
    return info


def test_english_manual_then_auto_then_other_language(metadata):
    metadata["subtitles"] = {
        "es": [{"ext": "vtt", "data": VTT}],
        "en-US": [{"ext": "vtt", "data": VTT}],
    }
    metadata["automatic_captions"] = {"en": [{"ext": "vtt", "data": VTT}]}
    result = extractor.extract_video(URL)
    assert result == Extraction(
        "A video", "Description from source", "Welcome & hello\nto the inbox.", "subtitles",
        summary="Welcome & hello to the inbox.",
    )
    metadata["subtitles"]["en-US"] = [{"ext": "vtt", "url": "https://example.org/captions.vtt"}]
    assert extractor.extract_video(URL).transcript_source == "auto_captions"
    del metadata["automatic_captions"]
    assert extractor.extract_video(URL).transcript_source == "subtitles"


def test_missing_transcript_preserves_metadata(metadata):
    with pytest.raises(ExtractionError, match="No captions or transcript") as caught:
        extractor.extract_video(URL)
    assert "GROQ_API_KEY" in str(caught.value)
    assert caught.value.title == metadata["title"]
    assert caught.value.caption == metadata["description"]


def test_missing_transcript_enables_whisper_when_configured(metadata, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(extractor, "sample_video_frames", lambda *_: None)

    def transcribe(url, key):
        assert (url, key) == (URL, "test-key")
        return "Spoken text"

    monkeypatch.setattr(extractor, "transcribe_audio", transcribe)
    monkeypatch.setattr(extractor.httpx, "post", lambda *_args, **_kwargs: httpx.Response(
        429, request=httpx.Request("POST", extractor.GROQ_CHAT_URL),
    ))
    assert extractor.extract_video(URL) == Extraction(
        metadata["title"], metadata["description"], "Spoken text", "whisper", summary="Spoken text"
    )


@pytest.mark.parametrize(("url", "kind"), [
    ("https://www.instagram.com/reel/CDUMkliABpa/", None),
    ("https://www.instagram.com/p/BQ0eAlwhDrw/", "playlist"),
    ("https://x.com/CTVJLaidlaw/status/1600649710662213632", "multi_video"),
])
def test_social_video_extraction(monkeypatch, url, kind):
    info = {"title": "Video by a creator", "description": "Text from the post"}
    if kind:
        info.update(_type=kind, entries=[{}, {}])
    downloader = MagicMock()
    extract_info = downloader.return_value.__enter__.return_value.extract_info
    extract_info.return_value = info
    transcribe = MagicMock(return_value="Words spoken in the video.")
    monkeypatch.setattr(extractor, "require_public_host", lambda _: None)
    monkeypatch.setattr(extractor, "YoutubeDL", downloader)
    monkeypatch.setattr(extractor, "transcribe_audio", transcribe)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(extractor, "sample_video_frames", lambda *_: None)
    monkeypatch.setattr(extractor.httpx, "post", lambda *_args, **_kwargs: httpx.Response(
        429, request=httpx.Request("POST", extractor.GROQ_CHAT_URL),
    ))

    if kind:
        with pytest.raises(ExtractionError, match=r"^Enter a link to a single public video\.$"):
            extractor.extract_video(url)
        transcribe.assert_not_called()
    else:
        assert extractor.extract_video(url) == Extraction(
            info["title"], info["description"], "Words spoken in the video.", "whisper",
            summary="Words spoken in the video.",
        )
        transcribe.assert_called_once_with(url, "test-key")
    extract_info.assert_called_once_with(url, download=False)


@pytest.mark.parametrize("oversized", [False, True])
def test_sample_video_frames_builds_one_bounded_contact_sheet(monkeypatch, oversized):
    downloader = MagicMock()
    session = downloader.return_value.__enter__.return_value
    monkeypatch.setattr(extractor, "YoutubeDL", downloader)

    def download(url, *, download):
        assert url == URL and download is True
        options = downloader.call_args.args[0]
        assert options["max_filesize"] == extractor.MAX_FRAME_VIDEO_BYTES
        assert "[vcodec!=?none]" in options["format"]
        assert "[height<=480]" in options["format"]
        video = Path(options["outtmpl"] % {"ext": "mp4"})
        video.write_bytes(b"video")
        session.prepare_filename.return_value = str(video)
        downloaded_bytes = extractor.MAX_FRAME_VIDEO_BYTES + 1 if oversized else video.stat().st_size
        options["progress_hooks"][0]({"downloaded_bytes": downloaded_bytes})
        return {"id": "source"}

    session.extract_info.side_effect = download

    def render(args, **kwargs):
        assert args[0] == "/usr/bin/ffmpeg"
        assert args[args.index("-i") + 1] == session.prepare_filename.return_value
        assert "mpdecimate" in args[args.index("-vf") + 1]
        assert "gte(t-prev_selected_t,5.000000)" in args[args.index("-vf") + 1]
        filters = args[args.index("-vf") + 1]
        assert filters.index("select=") < filters.index("mpdecimate")
        assert "tile=2x2" in args[args.index("-vf") + 1]
        assert args[args.index("-frames:v") + 1] == "1"
        assert kwargs["check"] and kwargs["timeout"] == 30
        Path(args[-1]).write_bytes(b"one sheet")

    run = MagicMock(side_effect=render)
    monkeypatch.setattr(extractor.subprocess, "run", run)
    if oversized:
        with pytest.raises(DownloadError, match="download limit"):
            extractor.sample_video_frames(URL, "/usr/bin/ffmpeg", 20)
        run.assert_not_called()
    else:
        assert extractor.sample_video_frames(URL, "/usr/bin/ffmpeg", 20) == b"one sheet"
        run.assert_called_once()
    assert not Path(session.prepare_filename.return_value).parent.exists()


@pytest.mark.parametrize("live_info", [
    {"is_live": True}, {"live_status": "is_live"}, {"live_status": "is_upcoming"},
])
def test_live_video_skips_frame_sampling(monkeypatch, live_info):
    monkeypatch.setattr(extractor.shutil, "which", lambda _: "/usr/bin/ffmpeg")
    sample = MagicMock()
    monkeypatch.setattr(extractor, "sample_video_frames", sample)

    assert extractor.read_video_screen_text(URL, {"vcodec": "h264", **live_info}, "test-key") == (None, None)
    sample.assert_not_called()


@pytest.mark.parametrize("codec_info", [{}, {"vcodec": None}, {"vcodec": ""}])
def test_progressive_mp4_with_unknown_video_codec_samples_frames(monkeypatch, codec_info):
    monkeypatch.setattr(extractor.shutil, "which", lambda _: "/usr/bin/ffmpeg")
    sample = MagicMock(return_value=b"one sheet")
    monkeypatch.setattr(extractor, "sample_video_frames", sample)
    ocr = MagicMock(return_value=("git status", None))
    monkeypatch.setattr(vision, "extract_video_screen_text", ocr)
    info = {"formats": [{"vcodec": "none"}, {"ext": "mp4", "acodec": "aac", **codec_info}], "duration": 20}

    assert extractor.read_video_screen_text(URL, info, "test-key") == ("git status", None)
    sample.assert_called_once_with(URL, "/usr/bin/ffmpeg", 20)
    ocr.assert_called_once_with(b"one sheet", "test-key")


@pytest.mark.parametrize("overrides", [False, True])
def test_extract_video_calls_vision_once_then_summarizes_all_sources(metadata, monkeypatch, overrides):
    metadata.update(formats=[{"vcodec": "none"}, {"vcodec": "avc1"}], duration=18,
                    subtitles={"en": [{"ext": "vtt", "data": VTT}]})
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    for var, model in (("GROQ_VISION_MODEL", "custom-vision"), ("GROQ_TEXT_MODEL", "custom-text")):
        if overrides:
            monkeypatch.setenv(var, model)
        else:
            monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(extractor.shutil, "which", lambda _: "/usr/bin/ffmpeg")
    sample = MagicMock(return_value=b"one sheet")
    monkeypatch.setattr(extractor, "sample_video_frames", sample)
    screen_text = "DJRCX/simple-inbox\nhttps://example.org/repo\n  git status"

    def completion(content):
        return httpx.Response(200, request=httpx.Request("POST", extractor.GROQ_CHAT_URL),
                              json={"choices": [{"message": {"content": content}}]})

    post = MagicMock(side_effect=[
        completion(json.dumps({"screen_text": screen_text, "uncertain_notes": "One line is blurry."})),
        completion(" A video about the inbox. "),
    ])
    monkeypatch.setattr(extractor.httpx, "post", post)
    assert extractor.extract_video(URL) == Extraction(
        "A video", "Description from source", "Welcome & hello\nto the inbox.", "subtitles",
        "A video about the inbox.", screen_text, "One line is blurry.",
    )
    sample.assert_called_once_with(URL, "/usr/bin/ffmpeg", 18)
    assert post.call_count == 2
    vision_payload, summary_payload = (call.kwargs["json"] for call in post.call_args_list)
    assert vision_payload["model"] == ("custom-vision" if overrides else "qwen/qwen3.8-27b")
    assert vision_payload["max_completion_tokens"] <= 600
    prompt, image = vision_payload["messages"][0]["content"]
    assert "preserve line breaks and indentation" in prompt["text"]
    assert image["image_url"]["url"] == "data:image/jpeg;base64,b25lIHNoZWV0"
    assert summary_payload["model"] == ("custom-text" if overrides else "openai/gpt-oss-20b")
    assert summary_payload["max_completion_tokens"] <= 400
    if overrides:
        assert "reasoning_effort" not in summary_payload
    else:
        assert summary_payload["reasoning_effort"] == "low"
    source_text = summary_payload["messages"][1]["content"]
    for value in ("A video", "Description from source", "Welcome & hello\nto the inbox.", screen_text):
        assert value in source_text


@pytest.mark.parametrize("failure", [
    "no_key", "no_ffmpeg", "no_video", "download_error", "ffmpeg_error", "no_sheet",
    "rate_limit", "bad_ocr", "empty_ocr",
])
def test_optional_video_enrichment_keeps_transcript_on_failure(metadata, monkeypatch, failure):
    metadata.update(vcodec="none" if failure == "no_video" else "h264",
                    subtitles={"en": [{"ext": "vtt", "data": VTT}]})
    if failure != "no_key":
        monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(extractor.shutil, "which", lambda _: None if failure == "no_ffmpeg" else "/usr/bin/ffmpeg")
    sample = MagicMock(return_value=None if failure == "no_sheet" else b"one sheet")
    if failure == "download_error":
        sample.side_effect = DownloadError("Unavailable")
    if failure == "ffmpeg_error":
        sample.side_effect = subprocess.TimeoutExpired("ffmpeg", 30)
    monkeypatch.setattr(extractor, "sample_video_frames", sample)

    def post(url, *, json, **kwargs):
        request = httpx.Request("POST", url)
        if isinstance(json["messages"][0]["content"], list):
            if failure == "rate_limit":
                return httpx.Response(429, request=request)
            assert failure in {"bad_ocr", "empty_ocr"}
            content = "invalid" if failure == "bad_ocr" else '{"screen_text": null, "uncertain_notes": null}'
        else:
            content = " " if failure == "empty_ocr" else None
            if content is None:
                return httpx.Response(429, request=request)
        return httpx.Response(200, request=request, json={"choices": [{"message": {"content": content}}]})

    groq = MagicMock(side_effect=post)
    monkeypatch.setattr(extractor.httpx, "post", groq)
    result = extractor.extract_video(URL)
    assert result == Extraction(
        "A video", "Description from source", "Welcome & hello\nto the inbox.", "subtitles",
        summary="Welcome & hello to the inbox.",
    )
    assert sample.call_count == (0 if failure in {"no_key", "no_ffmpeg", "no_video"} else 1)
    assert groq.call_count == (0 if failure == "no_key" else 2 if failure in {
        "rate_limit", "bad_ocr", "empty_ocr",
    } else 1)


def test_local_video_summary_is_bounded_and_uses_available_text():
    assert extractor.summarize_video(Extraction(), None) is None
    assert extractor.summarize_video(Extraction(title="Title", caption="   "), None) == "Title"
    assert extractor.summarize_video(Extraction(screen_text="  git\n status"), None) == "git status"
    assert extractor.summarize_video(Extraction(caption="x" * 400), None) == "x" * 299 + "…"


@pytest.mark.parametrize(("model", "status"), [(None, 200), ("whisper-large-v3", 200), (None, 429)])
def test_whisper_upload_and_cleanup(monkeypatch, model, status):
    paths = []

    class Downloader:
        def __init__(self, options):
            self.path = extractor.Path(options["outtmpl"].replace("%(ext)s", "m4a"))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def extract_info(self, url, download):
            assert url == URL and download
            self.path.write_bytes(b"audio")
            paths.append(self.path)

    def post(url, *, headers, files, data, timeout):
        assert url == "https://api.groq.com/openai/v1/audio/transcriptions"
        assert headers == {"Authorization": "Bearer test-key"}
        assert data == {"model": model or "whisper-large-v3-turbo"}
        assert files["file"][1].read() == b"audio"
        return httpx.Response(status, json={"text": " Spoken text "}, request=httpx.Request("POST", url))

    if model is None:
        monkeypatch.delenv("GROQ_WHISPER_MODEL", raising=False)
    else:
        monkeypatch.setenv("GROQ_WHISPER_MODEL", model)
    monkeypatch.setattr(extractor, "YoutubeDL", Downloader)
    monkeypatch.setattr(extractor.httpx, "post", post)
    if status == 200:
        assert extractor.transcribe_audio(URL, "test-key") == "Spoken text"
    else:
        with pytest.raises(ExtractionError, match="Groq audio transcription failed"):
            extractor.transcribe_audio(URL, "test-key")
    assert not paths[0].parent.exists()


@pytest.mark.parametrize(("sizes", "picked"), [
    ([{"filesize": 15_000_000}, {"filesize": 40_000_000}], ["low"]),
    ([{"filesize_approx": 15_000_000}, {"filesize_approx": 40_000_000}], ["low"]),
    ([{}, {}], ["low"]),
    ([{"filesize": 30_000_000}, {"filesize": 40_000_000, "filesize_approx": 20_000_000}], []),
])
def test_whisper_format_selector_prefers_audio_that_fits(sizes, picked):
    formats = [
        {"format_id": quality, "vcodec": "none", "acodec": "aac", "ext": "m4a", **size}
        for quality, size in zip(("low", "high"), sizes)
    ]
    with extractor.YoutubeDL() as downloader:
        select = downloader.build_format_selector(extractor.whisper_format_selector())
        context = {"formats": formats, "incomplete_formats": True}
        assert [track["format_id"] for track in select(context)] == picked


@pytest.mark.parametrize(("tracks", "picked"), [
    ([("m4a", "aac", "none"), ("mp4", "aac", "h264")], [0]),
    ([("mp4", None, "none"), ("mp4", "aac", "h264")], [0]),
    ([("mp4", "aac", "h264"), ("mp4", "none", "av1"), ("mp4", None, None)], [0]),
    ([("mp4", None, None), ("mp4", "none", "av1")], [0]),
    ([("mp4", "none", "av1")], []),
    ([], []),
])
def test_whisper_selector_requires_audio_for_mp4_fallback(tracks, picked):
    formats = [
        {"format_id": idx, "ext": ext, "acodec": audio, "vcodec": video}
        for idx, (ext, audio, video) in enumerate(tracks)
    ]
    with extractor.YoutubeDL() as downloader:
        select = downloader.build_format_selector(extractor.whisper_format_selector())
        context = {"formats": formats, "incomplete_formats": False}
        assert [track["format_id"] for track in select(context)] == picked


@pytest.mark.parametrize(("message", "expected"), [
    ("Only available to registered users.", "The video is private or the site requires sign-in."),
    ("Login required.", "The video is private or the site requires sign-in."),
    ("Authentication is required.", "The video is private or the site requires sign-in."),
    ("Use --cookies to access this post.", "The video is private or the site requires sign-in."),
    ("No video found. See --cookies for authentication.", "No video was found at this link."),
    ("No video could be found in this tweet.", "No video was found at this link."),
    ("Your IP address is blocked.", "The site blocked access from this server. Try again later."),
    ("Blocked from accessing this post.", "The site blocked access from this server. Try again later."),
    ("Rate-limit exceeded.", "The site blocked access from this server. Try again later."),
    ("Too Many Requests.", "The site blocked access from this server. Try again later."),
])
def test_social_video_errors(metadata, message, expected):
    metadata["error"] = message
    with pytest.raises(ExtractionError) as caught:
        extractor.extract_video(URL)
    assert str(caught.value) == expected


def test_extractor_error_is_clear_and_does_not_expose_raw_details(metadata):
    metadata["error"] = "Video unavailable. Internal details."
    with pytest.raises(ExtractionError, match=r"^The video could not be found or is no longer available\.$"):
        extractor.extract_video(URL)


def test_rejects_nonpublic_host(monkeypatch):
    def resolve(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]

    monkeypatch.setattr(extractor.socket, "getaddrinfo", resolve)
    with pytest.raises(ExtractionError, match="Only public video links"):
        extractor.require_public_host("http://localhost")


@pytest.mark.parametrize("destination", ["https://cdn.example.org/captions", "http://127.0.0.1/captions"])
def test_subtitle_redirect_validates_destination_before_request(monkeypatch, destination):
    requested = []

    def resolve(host, *args, **kwargs):
        address = "127.0.0.1" if host == "127.0.0.1" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))]

    def send(request):
        requested.append(str(request.url))
        if str(request.url) == URL:
            return httpx.Response(302, headers={"Location": destination})
        assert "authorization" not in request.headers
        return httpx.Response(200, text=VTT)

    monkeypatch.setattr(extractor.socket, "getaddrinfo", resolve)
    with httpx.Client(transport=httpx.MockTransport(send), follow_redirects=True) as client:
        if "127.0.0.1" in destination:
            with pytest.raises(ExtractionError, match="Only public video links"):
                extractor.fetch_subtitle(client, URL)
            assert requested == [URL]
        else:
            data, final_url = extractor.fetch_subtitle(client, URL, {"Authorization": "example"})
            assert data.decode() == VTT
            assert str(final_url) == destination
            assert requested == [URL, destination]


def test_subtitle_redirect_has_a_hop_limit(monkeypatch):
    requested = []

    def send(request):
        requested.append(str(request.url))
        return httpx.Response(301, headers={"Location": "/redirect"})

    monkeypatch.setattr(extractor, "require_public_host", lambda _: None)
    with httpx.Client(transport=httpx.MockTransport(send)) as client:
        with pytest.raises(ValueError, match="too many times"):
            extractor.fetch_subtitle(client, URL)
    assert len(requested) == extractor.MAX_SUBTITLE_REDIRECTS + 1


def test_subtitle_tracks_prefers_standalone_over_hls_within_language_priority():
    hls = {"ext": "vtt", "protocol": "m3u8_native", "url": "https://example.org/subs"}
    direct = {"ext": "srt", "url": "https://example.org/subs.srt"}
    untranslated = {"ext": "vtt", "url": "https://example.org/es.vtt"}
    info = {"subtitles": {"en-US": [hls], "en": [direct], "es": [untranslated]}}
    assert [track for _, track in extractor.subtitle_tracks(info)] == [direct, hls, untranslated]


@pytest.mark.parametrize("private_segment", [False, True])
def test_hls_subtitle_segments_use_final_playlist_url_and_host_validation(monkeypatch, private_segment):
    requested = []
    playlist = "https://example.org/subtitles"
    final_playlist = "https://cdn.example.org/media/subs.m3u8"
    segment_url = "https://cdn.example.org/media/first.vtt"
    next_segment = "http://127.0.0.1/second.vtt" if private_segment else "second.vtt"
    final_segment = "https://cdn.example.org/media/second.vtt"

    def resolve(host, *args, **kwargs):
        address = "127.0.0.1" if host == "127.0.0.1" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))]

    def send(request):
        url = str(request.url)
        requested.append(url)
        if url == playlist:
            return httpx.Response(302, headers={"Location": final_playlist})
        assert "authorization" not in request.headers
        if url == final_playlist:
            return httpx.Response(200, text=(
                f"#EXTM3U\n#EXTINF:4.0,\nfirst.vtt\n#EXTINF:4.0,\n{next_segment}\n#EXT-X-ENDLIST"
            ))
        if url == segment_url:
            return httpx.Response(200, text=VTT)
        assert url == final_segment
        return httpx.Response(200, text="WEBVTT\n\n00:00:05.000 --> 00:00:06.000\nSecond segment.")

    monkeypatch.setattr(extractor.socket, "getaddrinfo", resolve)
    client_class = httpx.Client
    monkeypatch.setattr(extractor.httpx, "Client", lambda **kwargs: client_class(
        transport=httpx.MockTransport(send), **kwargs,
    ))
    track = {"ext": "vtt", "url": playlist, "http_headers": {"Authorization": "example"}}
    if private_segment:
        with pytest.raises(ExtractionError, match="Only public video links"):
            extractor.read_subtitle(track)
        assert requested == [playlist, final_playlist, segment_url]
    else:
        assert extractor.parse_subtitles(extractor.read_subtitle(track), "vtt") == (
            "Welcome & hello\nto the inbox.\nSecond segment."
        )
        assert requested == [playlist, final_playlist, segment_url, final_segment]


def test_empty_hls_subtitle_playlist_is_rejected():
    track = {"ext": "vtt", "url": URL, "data": "#EXTM3U\n#EXT-X-ENDLIST"}
    with pytest.raises(ValueError, match="Invalid subtitle playlist segment count"):
        extractor.read_subtitle(track)

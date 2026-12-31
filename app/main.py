import logging
import os
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid4

from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints

from . import ai_api, db, mcp_server, supabase_client
from .api_tokens import TOKEN_MARKER
from .extractor import ExtractionError, extract_video, validate_url
from .pdf import MAX_PDF_BYTES, PDF_MIME_TYPE, detect_pdf_mime, extract_pdf
from .vision import IMAGE_MIME_TYPES, MAX_IMAGE_BYTES, detect_image_mime, extract_image_with_groq


STATIC = Path(__file__).with_name("static")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    config = supabase_client.get_supabase_config()
    if config is None:
        db.initialize()
    else:
        supabase_client.initialize(config)
    yield


class ConfiguredCORS:
    def __init__(self, app):
        self.app = app

    @lru_cache(maxsize=1)
    def middleware(self, raw_origins):
        origins = [origin.strip() for origin in raw_origins.split(",") if origin.strip()]
        return CORSMiddleware(
            self.app,
            allow_origins=origins,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type"],
        ) if origins else self.app

    async def __call__(self, scope, receive, send):
        await self.middleware(os.environ.get("ALLOWED_ORIGINS", ""))(scope, receive, send)


app = FastAPI(title="Simple Inbox", lifespan=lifespan)
app.middleware("http")(ai_api.no_store_ai_responses)
app.add_middleware(ConfiguredCORS)
app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")


class Link(BaseModel):
    url: str = Field(max_length=4096)


class NewApiToken(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


@app.exception_handler(supabase_client.SupabaseUnavailable)
async def supabase_unavailable(request, exc):
    return JSONResponse(status_code=502, content={"detail": "Supabase is unavailable. Try again."})


def get_current_user(credentials=Depends(HTTPBearer(auto_error=False))):
    config = supabase_client.get_supabase_config()
    if config is None:
        return None
    token = credentials.credentials if credentials else ""
    if token and token.isascii() and all(33 <= ord(char) <= 126 for char in token):
        try:
            return supabase_client.verify_access_token(config, token)
        except supabase_client.InvalidAccessToken:
            pass
    raise HTTPException(status_code=401, detail="Sign in to continue.", headers={"WWW-Authenticate": "Bearer"})


def get_inbox(user=Depends(get_current_user)):
    if user is None:
        return db
    return supabase_client.SupabaseInbox(supabase_client.get_supabase_config(), user["id"])


Inbox = Annotated[object, Depends(get_inbox)]


def get_mcp_inbox(request: Request, credentials=Depends(HTTPBearer(auto_error=False, scheme_name="BearerAuth"))):
    config = supabase_client.get_supabase_config()
    origin = request.headers.get("origin")
    if origin is not None:
        valid_origin = origin == f"{request.url.scheme}://{request.url.netloc}"
        if config is None:
            valid_origin = valid_origin and urlsplit(origin).hostname in ("localhost", "127.0.0.1", "::1")
        if not valid_origin:
            raise HTTPException(status_code=403, detail="Origin not allowed.")
    if config is None and "authorization" not in request.headers:
        return db
    token = credentials.credentials if credentials else ""
    if token and token.isascii() and all(33 <= ord(char) <= 126 for char in token):
        if config is None:
            if db.verify_api_token(token):
                return db
        else:
            if token.startswith(TOKEN_MARKER):
                user_id = supabase_client.verify_api_token(config, token)
            else:
                try:
                    user_id = supabase_client.verify_access_token(config, token)["id"]
                except supabase_client.InvalidAccessToken:
                    user_id = None
            if user_id is not None:
                return supabase_client.SupabaseInbox(config, user_id)
    raise HTTPException(status_code=401, detail="Invalid or missing credentials.",
                        headers={"WWW-Authenticate": "Bearer"})


def process_item(item_id, url, inbox=db):
    try:
        extracted = extract_video(url)
    except ExtractionError as exc:
        inbox.finish_item(
            item_id, status="failed", title=exc.title, caption=exc.caption, error_reason=str(exc)
        )
    except Exception:
        inbox.finish_item(
            item_id, status="failed", title=None, caption=None,
            error_reason="An unexpected error occurred while processing the video. Try again.",
        )
    else:
        inbox.finish_item(
            item_id, status="ready", title=extracted.title, caption=extracted.caption,
            transcript=extracted.transcript, transcript_source=extracted.transcript_source,
            summary=extracted.summary, screen_text=extracted.screen_text,
            uncertain_notes=extracted.uncertain_notes,
        )


def upload_directory():
    return Path(os.environ.get("UPLOAD_DIR", "data/uploads")).resolve()


def stored_file_path(filename):
    if not filename:
        return None
    directory = upload_directory()
    path = (directory / filename).resolve()
    return path if directory in path.parents else None


def read_upload(inbox, stored_filename):
    if inbox is not db:
        return inbox.download_file(stored_filename)
    path = stored_file_path(stored_filename)
    if path is None:
        raise FileNotFoundError
    return path.read_bytes()


def process_image_item(item_id, stored_filename, inbox=db):
    item = inbox.get_item(item_id)
    if item is None:
        return
    try:
        image = read_upload(inbox, stored_filename)
        mime_type = detect_image_mime(image)
        if not mime_type or mime_type != IMAGE_MIME_TYPES.get(Path(stored_filename).suffix):
            raise ExtractionError(
                "The file does not match its image extension. Upload a valid PNG, JPG, or WebP image."
            )
        extracted = extract_image_with_groq(image, mime_type)
    except FileNotFoundError:
        reason = "The original image file is missing. Upload it again."
    except ExtractionError as exc:
        reason = str(exc)
    except Exception:
        reason = "An unexpected error occurred while processing the image. Try again."
    else:
        inbox.finish_item(
            item_id, status="ready", title=extracted.title or item["original_filename"],
            caption=None, summary=extracted.summary, extracted_text=extracted.extracted_text,
            uncertain_notes=extracted.uncertain_notes,
        )
        return
    inbox.finish_item(item_id, status="failed", title=None, caption=None, error_reason=reason)


def process_pdf_item(item_id, stored_filename, inbox=db):
    item = inbox.get_item(item_id)
    if item is None:
        return
    try:
        extracted = extract_pdf(read_upload(inbox, stored_filename), filename=item["original_filename"])
    except FileNotFoundError:
        reason = "The original PDF file is missing. Upload it again."
    except ExtractionError as exc:
        reason = str(exc)
    except Exception:
        reason = "An unexpected error occurred while processing the PDF. Try again."
    else:
        inbox.finish_item(
            item_id, status="ready", title=extracted.title or item["original_filename"],
            caption=None, summary=extracted.summary, extracted_text=extracted.extracted_text,
            uncertain_notes=extracted.uncertain_notes,
        )
        return
    inbox.finish_item(item_id, status="failed", title=None, caption=None, error_reason=reason)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/manifest.webmanifest", include_in_schema=False)
def web_manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/auth/config")
def auth_config():
    config = supabase_client.get_supabase_config()
    if config is None:
        return {"mode": "local"}
    return {"mode": "supabase", "supabase_url": config.url, "supabase_anon_key": config.anon_key}


@app.get("/api/me")
def me(user=Depends(get_current_user)):
    return {"mode": "local" if user is None else "supabase", "user": user}


@app.post("/api/tokens", status_code=201)
def create_api_token(body: NewApiToken, inbox: Inbox, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return inbox.create_api_token(body.name)


@app.get("/api/tokens")
def list_api_tokens(inbox: Inbox, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return inbox.list_api_tokens()


@app.delete("/api/tokens/{token_id}", status_code=204)
def delete_api_token(token_id: UUID, inbox: Inbox):
    if not inbox.delete_api_token(str(token_id)):
        raise HTTPException(status_code=404, detail="API token not found.")
    return Response(status_code=204)


@app.post("/mcp")
def remote_mcp(
    request: Request,
    inbox=Depends(get_mcp_inbox),
    message=Depends(mcp_server.read_message),
):
    version = request.headers.get("mcp-protocol-version")
    if version is not None and version not in mcp_server.PROTOCOL_VERSIONS:
        raise HTTPException(status_code=400, detail="Unsupported MCP protocol version.")
    response = mcp_server.handle_message(message, inbox, delete_item)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/items")
def list_items(inbox: Inbox, q: str | None = None, item_type: Literal["video", "image", "pdf"] | None = None):
    return inbox.list_items(q=q, item_type=item_type)


@app.post("/api/items", status_code=201)
def add_item(link: Link, background_tasks: BackgroundTasks, inbox: Inbox):
    try:
        url = validate_url(link.url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    item = inbox.create_item(url)
    background_tasks.add_task(process_item, item["id"], url, inbox)
    return item


@app.post("/api/items/upload", status_code=201)
def upload_file(background_tasks: BackgroundTasks, inbox: Inbox, file: UploadFile = File(...)):
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    extension = Path(filename).suffix.lower()
    if extension == ".pdf":
        item_type, label, limit, process_upload = "pdf", "PDF", MAX_PDF_BYTES, process_pdf_item
    elif extension in IMAGE_MIME_TYPES:
        item_type, label, limit, process_upload = "image", "image", MAX_IMAGE_BYTES, process_image_item
    else:
        raise HTTPException(status_code=422, detail="Upload a PNG, JPG, or WebP image, or a PDF file.")
    data = file.file.read(limit + 1)
    if not data:
        raise HTTPException(status_code=422, detail=f"The {label} file is empty.")
    if len(data) > limit:
        raise HTTPException(status_code=422, detail=f"The {label} must be 10 MB or smaller.")
    stored_filename = f"{uuid4().hex}{extension}"
    if inbox is db:
        directory = upload_directory()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / stored_filename
        try:
            path.write_bytes(data)
            item = inbox.create_uploaded_item(item_type, filename, stored_filename)
        except Exception:
            path.unlink(missing_ok=True)
            raise
    else:
        stored_filename = f"{inbox.user_id}/{stored_filename}"
        mime_type = PDF_MIME_TYPE if item_type == "pdf" else IMAGE_MIME_TYPES[extension]
        inbox.upload_file(stored_filename, data, mime_type)
        try:
            item = inbox.create_uploaded_item(item_type, filename, stored_filename)
        except Exception:
            inbox.delete_file(stored_filename)
            raise
    background_tasks.add_task(process_upload, item["id"], stored_filename, inbox)
    return item


@app.get("/api/items/{item_id}")
def get_item(item_id: int, inbox: Inbox):
    item = inbox.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return item


@app.get("/api/items/{item_id}/file")
def get_uploaded_file(item_id: int, inbox: Inbox):
    item = get_item(item_id, inbox)
    is_pdf = item["item_type"] == "pdf"
    filename = item["file_path"] if item["item_type"] in ("image", "pdf") else None
    headers = {"X-Content-Type-Options": "nosniff"}
    if filename and inbox is not db:
        try:
            data = inbox.download_file(filename)
        except FileNotFoundError:
            pass
        else:
            mime_type = upload_mime(data[:12], Path(filename).suffix, is_pdf)
            if mime_type:
                headers["Cache-Control"] = "private, no-store"
                if is_pdf and item["original_filename"]:
                    headers["Content-Disposition"] = "inline; filename*=UTF-8''" + quote(
                        item["original_filename"], safe="",
                    )
                return Response(content=data, media_type=mime_type, headers=headers)
    path = stored_file_path(filename) if inbox is db else None
    if path is not None and path.is_file():
        try:
            with path.open("rb") as source:
                header = source.read(12)
        except FileNotFoundError:
            pass
        else:
            mime_type = upload_mime(header, path.suffix, is_pdf)
            if mime_type and is_pdf:
                return FileResponse(
                    path, media_type=PDF_MIME_TYPE, headers=headers,
                    filename=item["original_filename"], content_disposition_type="inline",
                )
            if mime_type:
                return FileResponse(path, media_type=mime_type, headers=headers)
    label = "PDF" if is_pdf else "Image"
    raise HTTPException(status_code=404, detail=f"{label} file not found.")


def upload_mime(header, suffix, is_pdf):
    if is_pdf:
        return PDF_MIME_TYPE if suffix == ".pdf" and detect_pdf_mime(header) else None
    mime_type = detect_image_mime(header)
    return mime_type if mime_type == IMAGE_MIME_TYPES.get(suffix) else None


@app.post("/api/items/{item_id}/retry")
def retry_item(item_id: int, background_tasks: BackgroundTasks, inbox: Inbox):
    item = get_item(item_id, inbox)
    if item["item_type"] not in ("video", "image", "pdf"):
        raise HTTPException(status_code=409, detail="This item type cannot be retried.")
    if not inbox.retry_item(item_id):
        get_item(item_id, inbox)
        raise HTTPException(status_code=409, detail="Only failed items can be retried.")
    item = get_item(item_id, inbox)
    if item["item_type"] == "image":
        background_tasks.add_task(process_image_item, item_id, item["file_path"], inbox)
    elif item["item_type"] == "pdf":
        background_tasks.add_task(process_pdf_item, item_id, item["file_path"], inbox)
    else:
        background_tasks.add_task(process_item, item_id, item["url"], inbox)
    return item


@app.delete("/api/items/{item_id}", status_code=204)
def delete_item(item_id: int, inbox: Inbox):
    item = get_item(item_id, inbox)
    if not inbox.delete_item(item_id):
        raise HTTPException(status_code=404, detail="Item not found.")
    if inbox is not db:
        inbox.delete_file(item["file_path"])
        return Response(status_code=204)
    path = stored_file_path(item["file_path"])
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove stored file for item %s.", item_id)
    return Response(status_code=204)


app.include_router(ai_api.create_ai_router(get_mcp_inbox, delete_item))

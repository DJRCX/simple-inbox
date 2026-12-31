import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db
from .extractor import ExtractionError, extract_video, validate_url
from .pdf import MAX_PDF_BYTES, PDF_MIME_TYPE, detect_pdf_mime, extract_pdf
from .vision import IMAGE_MIME_TYPES, MAX_IMAGE_BYTES, detect_image_mime, extract_image_with_groq


STATIC = Path(__file__).with_name("static")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    db.initialize()
    yield


app = FastAPI(title="Simple Inbox", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")


class Link(BaseModel):
    url: str = Field(max_length=4096)


def process_item(item_id, url):
    try:
        extracted = extract_video(url)
    except ExtractionError as exc:
        db.finish_item(
            item_id, status="failed", title=exc.title, caption=exc.caption, error_reason=str(exc)
        )
    except Exception:
        db.finish_item(
            item_id, status="failed", title=None, caption=None,
            error_reason="An unexpected error occurred while processing the video. Try again.",
        )
    else:
        db.finish_item(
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


def process_image_item(item_id, stored_filename):
    item = db.get_item(item_id)
    if item is None:
        return
    try:
        path = stored_file_path(stored_filename)
        if path is None:
            raise FileNotFoundError
        image = path.read_bytes()
        mime_type = detect_image_mime(image)
        if not mime_type or mime_type != IMAGE_MIME_TYPES.get(path.suffix):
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
        db.finish_item(
            item_id, status="ready", title=extracted.title or item["original_filename"],
            caption=None, summary=extracted.summary, extracted_text=extracted.extracted_text,
            uncertain_notes=extracted.uncertain_notes,
        )
        return
    db.finish_item(item_id, status="failed", title=None, caption=None, error_reason=reason)


def process_pdf_item(item_id, stored_filename):
    item = db.get_item(item_id)
    if item is None:
        return
    try:
        path = stored_file_path(stored_filename)
        if path is None:
            raise FileNotFoundError
        extracted = extract_pdf(path.read_bytes(), filename=item["original_filename"])
    except FileNotFoundError:
        reason = "The original PDF file is missing. Upload it again."
    except ExtractionError as exc:
        reason = str(exc)
    except Exception:
        reason = "An unexpected error occurred while processing the PDF. Try again."
    else:
        db.finish_item(
            item_id, status="ready", title=extracted.title or item["original_filename"],
            caption=None, summary=extracted.summary, extracted_text=extracted.extracted_text,
            uncertain_notes=extracted.uncertain_notes,
        )
        return
    db.finish_item(item_id, status="failed", title=None, caption=None, error_reason=reason)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/items")
def list_items(q: str | None = None, item_type: Literal["video", "image", "pdf"] | None = None):
    return db.list_items(q=q, item_type=item_type)


@app.post("/api/items", status_code=201)
def add_item(link: Link, background_tasks: BackgroundTasks):
    try:
        url = validate_url(link.url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    item = db.create_item(url)
    background_tasks.add_task(process_item, item["id"], url)
    return item


@app.post("/api/items/upload", status_code=201)
def upload_file(background_tasks: BackgroundTasks, file: UploadFile = File(...)):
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
    directory = upload_directory()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{uuid4().hex}{extension}"
    try:
        path.write_bytes(data)
        item = db.create_uploaded_item(item_type, filename, path.name)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    background_tasks.add_task(process_upload, item["id"], path.name)
    return item


@app.get("/api/items/{item_id}")
def get_item(item_id: int):
    item = db.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return item


@app.get("/api/items/{item_id}/file")
def get_uploaded_file(item_id: int):
    item = get_item(item_id)
    is_pdf = item["item_type"] == "pdf"
    path = stored_file_path(item["file_path"]) if item["item_type"] in ("image", "pdf") else None
    if path is not None and path.is_file():
        try:
            with path.open("rb") as source:
                header = source.read(12)
        except FileNotFoundError:
            pass
        else:
            headers = {"X-Content-Type-Options": "nosniff"}
            if is_pdf and path.suffix == ".pdf" and detect_pdf_mime(header):
                return FileResponse(
                    path, media_type=PDF_MIME_TYPE, headers=headers,
                    filename=item["original_filename"], content_disposition_type="inline",
                )
            if not is_pdf:
                mime_type = detect_image_mime(header)
                if mime_type and mime_type == IMAGE_MIME_TYPES.get(path.suffix):
                    return FileResponse(path, media_type=mime_type, headers=headers)
    label = "PDF" if is_pdf else "Image"
    raise HTTPException(status_code=404, detail=f"{label} file not found.")


@app.post("/api/items/{item_id}/retry")
def retry_item(item_id: int, background_tasks: BackgroundTasks):
    item = get_item(item_id)
    if item["item_type"] not in ("video", "image", "pdf"):
        raise HTTPException(status_code=409, detail="This item type cannot be retried.")
    if not db.retry_item(item_id):
        get_item(item_id)
        raise HTTPException(status_code=409, detail="Only failed items can be retried.")
    item = get_item(item_id)
    if item["item_type"] == "image":
        background_tasks.add_task(process_image_item, item_id, item["file_path"])
    elif item["item_type"] == "pdf":
        background_tasks.add_task(process_pdf_item, item_id, item["file_path"])
    else:
        background_tasks.add_task(process_item, item_id, item["url"])
    return item


@app.delete("/api/items/{item_id}", status_code=204)
def delete_item(item_id: int):
    item = get_item(item_id)
    path = stored_file_path(item["file_path"])
    if not db.delete_item(item_id):
        raise HTTPException(status_code=404, detail="Item not found.")
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove stored file for item %s.", item_id)
    return Response(status_code=204)

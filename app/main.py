from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db
from .extractor import ExtractionError, extract_video, validate_url


STATIC = Path(__file__).with_name("static")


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
        )


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/items")
def list_items():
    return db.list_items()


@app.post("/api/items", status_code=201)
def add_item(link: Link, background_tasks: BackgroundTasks):
    try:
        url = validate_url(link.url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    item = db.create_item(url)
    background_tasks.add_task(process_item, item["id"], url)
    return item


@app.get("/api/items/{item_id}")
def get_item(item_id: int):
    item = db.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return item


@app.post("/api/items/{item_id}/retry")
def retry_item(item_id: int, background_tasks: BackgroundTasks):
    if not db.retry_item(item_id):
        get_item(item_id)
        raise HTTPException(status_code=409, detail="Only failed items can be retried.")
    item = get_item(item_id)
    background_tasks.add_task(process_item, item_id, item["url"])
    return item


@app.delete("/api/items/{item_id}", status_code=204)
def delete_item(item_id: int):
    if not db.delete_item(item_id):
        raise HTTPException(status_code=404, detail="Item not found.")
    return Response(status_code=204)

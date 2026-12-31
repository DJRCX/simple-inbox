from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.openapi.utils import get_openapi
from pydantic import BaseModel

from .mcp_server import item_payload


ItemType = Literal["video", "image", "pdf"]
ItemID = Annotated[int, Path(ge=1, le=2**63 - 1, description="ID of the saved item.")]


class AIItemSummary(BaseModel):
    id: int
    item_type: ItemType
    title: str | None
    status: Literal["processing", "ready", "failed"]
    url: str | None
    original_filename: str | None
    summary: str | None
    snippet: str | None
    error_reason: str | None
    created_at: str | None
    updated_at: str | None


class AIItem(AIItemSummary):
    caption: str | None
    transcript: str | None
    extracted_text: str | None
    screen_text: str | None
    uncertain_notes: str | None
    transcript_source: str | None


class AIItems(BaseModel):
    items: list[AIItemSummary]


class DeletedItem(BaseModel):
    deleted: Literal[True]
    item_id: int


class ErrorResponse(BaseModel):
    detail: str


def request_origin(request: Request):
    scheme = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
    if scheme not in ("http", "https"):
        scheme = request.url.scheme
    if host:
        try:
            parsed = urlsplit(f"{scheme}://{host}")
            if (parsed.netloc == host and parsed.hostname and parsed.username is None
                    and not any(char.isspace() or char in "/\\?#" for char in host)):
                return f"{scheme}://{host}"
        except ValueError:
            pass
    return f"{scheme}://{request.url.netloc}"


async def no_store_ai_responses(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/ai/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def create_ai_router(get_inbox, delete_item):
    router = APIRouter(
        prefix="/api/ai", responses={401: {"model": ErrorResponse, "description": "Invalid or missing credentials."}},
    )
    missing = {404: {"model": ErrorResponse, "description": "Item not found in your inbox."}}

    @router.get("/items", operation_id="listItems", response_model=AIItems)
    def list_items(
        inbox=Depends(get_inbox),
        q: Annotated[str | None, Query(description="Search saved sources and extracted text.")] = None,
        item_type: Annotated[ItemType | None, Query(description="Filter by item type.")] = None,
        limit: Annotated[int, Query(ge=1, le=100, description="Maximum results.")] = 10,
    ):
        """Search or list saved item summaries. Use getItem to read the full text."""
        rows = inbox.list_items(q=q, item_type=item_type, limit=limit)
        return {"items": [item_payload(row) for row in rows]}

    @router.get("/items/{item_id}", operation_id="getItem", response_model=AIItem, responses=missing)
    def get_item(item_id: ItemID, inbox=Depends(get_inbox)):
        """Read a saved item and its full extracted text."""
        row = inbox.get_item(item_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return item_payload(row)

    @router.delete(
        "/items/{item_id}", operation_id="deleteItem", response_model=DeletedItem,
        responses=missing, openapi_extra={"x-openai-isConsequential": True},
    )
    def remove_item(item_id: ItemID, inbox=Depends(get_inbox)):
        """Permanently delete a saved item and its stored upload."""
        delete_item(item_id, inbox)
        return {"deleted": True, "item_id": item_id}

    @router.get("/openapi.json", include_in_schema=False)
    def openapi_schema(request: Request):
        schema = get_openapi(
            title="Simple Inbox AI Actions", version="1.0.0", openapi_version="3.1.0",
            description="Search, read, or delete saved items in your Simple Inbox.",
            routes=router.routes, servers=[{"url": request_origin(request)}],
        )
        schema["security"] = [{"BearerAuth": []}]
        return schema

    return router

import json
from typing import Literal

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError


PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
ITEM_FIELDS = (
    "id", "item_type", "title", "status", "url", "original_filename", "summary", "caption",
    "transcript", "extracted_text", "screen_text", "uncertain_notes", "transcript_source",
    "error_reason", "created_at", "updated_at", "snippet",
)


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ListArguments(ToolArguments):
    item_type: Literal["video", "image", "pdf"] | None = None
    limit: int = Field(default=10, ge=1, le=100)


class SearchArguments(ListArguments):
    query: str = Field(min_length=1, max_length=4096)


class ItemArguments(ToolArguments):
    item_id: int = Field(ge=1, le=2**63 - 1)


TOOLS = {
    "search_inbox": ("Search saved sources and extracted text.", SearchArguments),
    "get_item": ("Get a saved item and its extracted text by ID.", ItemArguments),
    "list_recent_items": ("List the most recently saved items.", ListArguments),
    "delete_item": ("Permanently delete a saved item and its stored upload.", ItemArguments),
}


async def read_message(request: Request):
    try:
        return await request.json()
    except (ValueError, RecursionError):
        return JSONResponse(content=rpc_error(None, -32700, "Parse error"), status_code=400)


def rpc_error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def item_payload(item):
    return {field: item.get(field) for field in ITEM_FIELDS}


def call_tool(name, arguments, inbox, delete_item):
    if name == "search_inbox":
        rows = inbox.list_items(q=arguments.query, item_type=arguments.item_type, limit=arguments.limit)
        return {"items": [item_payload(row) for row in rows]}
    if name == "list_recent_items":
        rows = inbox.list_items(item_type=arguments.item_type, limit=arguments.limit)
        return {"items": [item_payload(row) for row in rows]}
    if name == "get_item":
        row = inbox.get_item(arguments.item_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return {"item": item_payload(row)}
    delete_item(arguments.item_id, inbox)
    return {"deleted": True, "item_id": arguments.item_id}


def validation_error_text(error):
    details = []
    for issue in error.errors(include_url=False, include_input=False, include_context=False):
        field = ".".join(map(str, issue["loc"])) or "arguments"
        details.append(f"{field}: {issue['msg']}")
    return "Invalid tool arguments:\n" + "\n".join(details)


def handle_message(message, inbox, delete_item):
    if isinstance(message, Response):
        return message
    if isinstance(message, list):
        if not message:
            return JSONResponse(content=rpc_error(None, -32600, "Invalid Request"), status_code=400)
        responses = []
        for entry in message:
            response = handle_request(entry, inbox, delete_item)
            if response is not None:
                responses.append(response)
        return JSONResponse(content=responses) if responses else Response(status_code=202)
    response = handle_request(message, inbox, delete_item)
    if response is None:
        return Response(status_code=202)
    return JSONResponse(content=response, status_code=400 if response["id"] is None else 200)


def handle_request(message, inbox, delete_item):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return rpc_error(None, -32600, "Invalid Request")
    request_id = message.get("id")
    method = message.get("method")
    if ("id" in message and type(request_id) not in (str, int)) or not isinstance(method, str):
        return rpc_error(None, -32600, "Invalid Request")
    if "id" not in message:
        return None
    params = message.get("params", {})
    if not isinstance(params, dict):
        return rpc_error(request_id, -32602, "Invalid params")

    if method == "initialize":
        version = params.get("protocolVersion")
        result = {
            "protocolVersion": version if version in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "serverInfo": {"name": "simple-inbox", "version": "1.0.0"},
            "capabilities": {"tools": {}},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [
            {"name": name, "description": description, "inputSchema": model.model_json_schema()}
            for name, (description, model) in TOOLS.items()
        ]}
    elif method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in TOOLS:
            return rpc_error(request_id, -32602, "Unknown tool")
        try:
            arguments = TOOLS[name][1].model_validate(params.get("arguments", {}))
        except ValidationError as exc:
            result = {"content": [{"type": "text", "text": validation_error_text(exc)}], "isError": True}
        else:
            try:
                payload = call_tool(name, arguments, inbox, delete_item)
            except HTTPException as exc:
                result = {"content": [{"type": "text", "text": exc.detail}], "isError": True}
            else:
                result = {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}
    else:
        return rpc_error(request_id, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}

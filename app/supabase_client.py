import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import quote
from uuid import UUID

import httpx

from .api_tokens import TOKEN_FIELDS, generate_token, hash_token


logger = logging.getLogger(__name__)
ITEMS = "/rest/v1/items"
API_TOKENS = "/rest/v1/api_tokens"
ITEM_COLUMNS = (
    "id,url,status,title,caption,transcript,transcript_source,error_reason,created_at,"
    "updated_at,item_type,original_filename,file_path,summary,extracted_text,screen_text,"
    "uncertain_notes"
)


class InvalidAccessToken(Exception):
    pass


class SupabaseUnavailable(Exception):
    pass


@dataclass(frozen=True)
class SupabaseConfig:
    url: str
    anon_key: str = field(repr=False)
    service_role_key: str = field(repr=False)
    bucket: str


def get_supabase_config():
    url = os.environ.get("SUPABASE_URL", "").strip()
    if not url:
        return None
    try:
        parsed_url = httpx.URL(url)
    except httpx.InvalidURL:
        parsed_url = None
    if (not parsed_url or parsed_url.scheme not in ("http", "https") or not parsed_url.host
            or parsed_url.userinfo or parsed_url.query or parsed_url.fragment):
        raise RuntimeError("SUPABASE_URL must be an HTTP(S) project URL.")
    if parsed_url.scheme == "http" and parsed_url.host not in ("localhost", "127.0.0.1", "::1"):
        raise RuntimeError("SUPABASE_URL must use HTTPS (or HTTP for localhost).")
    anon_key = (
        os.environ.get("SUPABASE_PUBLISHABLE_KEY", "").strip()
        or os.environ.get("SUPABASE_ANON_KEY", "").strip()
    )
    service_role_key = (
        os.environ.get("SUPABASE_SECRET_KEY", "").strip()
        or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    )
    if not anon_key or not service_role_key:
        raise RuntimeError(
            "SUPABASE_URL requires SUPABASE_PUBLISHABLE_KEY (or SUPABASE_ANON_KEY) "
            "and SUPABASE_SECRET_KEY (or SUPABASE_SERVICE_ROLE_KEY)."
        )
    bucket = os.environ.get("SUPABASE_STORAGE_BUCKET", "").strip() or "simple-inbox"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", bucket):
        raise RuntimeError("SUPABASE_STORAGE_BUCKET must be a valid bucket ID.")
    return SupabaseConfig(url.rstrip("/"), anon_key, service_role_key, bucket)


def _request(config, method, path, *, headers, missing=None, **kwargs):
    try:
        response = httpx.request(method, config.url + path, headers=headers, timeout=10, **kwargs)
        if missing and response.status_code in missing:
            raise missing[response.status_code]()
        response.raise_for_status()
    except httpx.HTTPError:
        raise SupabaseUnavailable from None
    return response


def verify_access_token(config, token):
    response = _request(
        config, "GET", "/auth/v1/user",
        headers={"apikey": config.anon_key, "Authorization": f"Bearer {token}"},
        missing=dict.fromkeys((400, 401, 403, 404, 422), InvalidAccessToken),
    )
    try:
        user = response.json()
        return {"id": str(UUID(user["id"])), "email": user.get("email")}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise InvalidAccessToken from None


def _service_request(config, method, path, *, headers=None, **kwargs):
    key = config.service_role_key
    auth_headers = {"apikey": key}
    if not key.startswith("sb_secret_"):
        auth_headers["Authorization"] = f"Bearer {key}"
    return _request(config, method, path, headers={**auth_headers, **(headers or {})}, **kwargs)


def verify_api_token(config, token):
    response = _service_request(
        config, "PATCH", API_TOKENS,
        params={"token_hash": f"eq.{hash_token(token)}", "select": "user_id"},
        headers={"Prefer": "return=representation"},
        json={"last_used_at": datetime.now(timezone.utc).isoformat()},
    )
    rows = response.json()
    return rows[0]["user_id"] if rows else None


def initialize(config):
    now = datetime.now(timezone.utc)
    try:
        _service_request(
            config, "PATCH", ITEMS,
            params={"status": "eq.processing"},
            json={"status": "failed", "error_reason": "Processing was interrupted. Retry to try again.",
                  "updated_at": now.isoformat()},
        )
    except SupabaseUnavailable:
        logger.warning("Could not recover interrupted Supabase items at startup.")


class SupabaseInbox:
    def __init__(self, config, user_id):
        self.config = config
        self.user_id = str(UUID(user_id))

    def _items(self, method, *, item_id=None, filters=None, data=None):
        params = {"select": ITEM_COLUMNS, "user_id": f"eq.{self.user_id}", **(filters or {})}
        if item_id is not None:
            params["id"] = f"eq.{item_id}"
        if method == "POST":
            params.pop("user_id")
            data = {**data, "user_id": self.user_id}
        response = _service_request(
            self.config, method, ITEMS, params=params,
            headers={"Prefer": "return=representation"}, json=data,
        )
        return response.json()

    def list_items(self, q=None, item_type=None, limit=None):
        filters = {"order": "id.desc"}
        if limit is not None:
            filters["limit"] = limit
        if item_type is not None:
            filters["item_type"] = f"eq.{item_type}"
        if q and q.strip():
            query = q.replace("\x00", " ").strip()
            if not query:
                return []
            filters["search_vector"] = f"plfts(english).{query}"
        return self._items("GET", filters=filters)

    def get_item(self, item_id):
        rows = self._items("GET", item_id=item_id)
        return rows[0] if rows else None

    def create_item(self, url):
        return self._items("POST", data={"url": url, "status": "processing"})[0]

    def create_uploaded_item(self, item_type, original_filename, file_path, title=None):
        return self._items("POST", data={
            "url": "", "status": "processing", "item_type": item_type, "file_path": file_path,
            "original_filename": original_filename, "title": title or original_filename,
        })[0]

    def retry_item(self, item_id):
        return self._items("PATCH", item_id=item_id, filters={"status": "eq.failed"}, data={
            "status": "processing", "error_reason": None, "updated_at": datetime.now(timezone.utc).isoformat(),
        })

    def finish_item(self, item_id, *, status, title, caption, transcript=None,
                    transcript_source=None, error_reason=None, summary=None,
                    extracted_text=None, screen_text=None, uncertain_notes=None):
        data = {
            "status": status, "title": title, "caption": caption, "transcript": transcript,
            "transcript_source": transcript_source, "error_reason": error_reason, "summary": summary,
            "extracted_text": extracted_text, "screen_text": screen_text, "uncertain_notes": uncertain_notes,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        if status == "failed":
            for key in ("title", "caption"):
                if data[key] is None:
                    del data[key]
        self._items("PATCH", item_id=item_id, filters={"status": "eq.processing"}, data=data)

    def delete_item(self, item_id):
        return self._items("DELETE", item_id=item_id)

    def create_api_token(self, name):
        token, row = generate_token(name)
        response = _service_request(
            self.config, "POST", API_TOKENS, params={"select": ",".join(TOKEN_FIELDS)},
            headers={"Prefer": "return=representation"}, json={**row, "user_id": self.user_id},
        )
        return {**response.json()[0], "token": token}

    def list_api_tokens(self):
        response = _service_request(self.config, "GET", API_TOKENS, params={
            "select": ",".join(TOKEN_FIELDS), "user_id": f"eq.{self.user_id}",
            "order": "created_at.desc,id.desc",
        })
        return response.json()

    def delete_api_token(self, token_id):
        response = _service_request(
            self.config, "DELETE", API_TOKENS,
            params={"select": "id", "id": f"eq.{token_id}", "user_id": f"eq.{self.user_id}"},
            headers={"Prefer": "return=representation"},
        )
        return bool(response.json())

    def _object_url(self, object_path):
        if not object_path or not re.fullmatch(
            rf"{self.user_id}/[0-9a-f]{{32}}\.(?:png|jpe?g|webp|pdf)", object_path
        ):
            raise FileNotFoundError
        return f"/storage/v1/object/{quote(self.config.bucket, safe='')}/{object_path}"

    def upload_file(self, object_path, data, content_type):
        _service_request(self.config, "POST", self._object_url(object_path),
                         headers={"Content-Type": content_type}, content=data)

    def download_file(self, object_path):
        return _service_request(
            self.config, "GET", self._object_url(object_path), missing={404: FileNotFoundError},
        ).content

    def delete_file(self, object_path):
        try:
            _service_request(self.config, "DELETE", self._object_url(object_path),
                             missing={404: FileNotFoundError})
        except FileNotFoundError:
            pass
        except SupabaseUnavailable:
            logger.warning("Could not remove a Supabase Storage object.")

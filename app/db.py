import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .api_tokens import TOKEN_FIELDS, generate_token, hash_token


UPLOAD_COLUMNS = {
    "item_type": "TEXT NOT NULL DEFAULT 'video' CHECK (item_type IN ('video', 'image', 'pdf'))",
    "original_filename": "TEXT",
    "file_path": "TEXT",
    "summary": "TEXT",
    "extracted_text": "TEXT",
    "screen_text": "TEXT",
    "uncertain_notes": "TEXT",
}
SEARCH_COLUMNS = (
    "title", "summary", "caption", "transcript", "extracted_text", "screen_text",
    "original_filename", "url",
)


@contextmanager
def connect():
    path = Path(os.environ.get("DATABASE_PATH", "data/simple_inbox.db"))
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize():
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        upload_columns = ", ".join(f"{name} {definition}" for name, definition in UPLOAD_COLUMNS.items())
        connection.execute(f"""
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('processing', 'ready', 'failed')),
                title TEXT,
                caption TEXT,
                transcript TEXT,
                transcript_source TEXT CHECK (
                    transcript_source IN ('subtitles', 'auto_captions', 'whisper')
                ),
                error_reason TEXT,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                {upload_columns}
            )
        """)
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(items)")}
        for name, definition in UPLOAD_COLUMNS.items():
            if name not in columns:
                connection.execute(f"ALTER TABLE items ADD COLUMN {name} {definition}")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS api_tokens (
                id TEXT PRIMARY KEY NOT NULL,
                name TEXT NOT NULL,
                prefix TEXT NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                last_used_at TEXT
            )
        """)
        create_search_index(connection)
        connection.execute("""
            UPDATE items SET status = 'failed',
                error_reason = 'Processing was interrupted. Retry to try again.',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE status = 'processing'
        """)


def create_search_index(connection):
    columns = ", ".join(SEARCH_COLUMNS)
    new_values = ", ".join(f"new.{name}" for name in SEARCH_COLUMNS)
    old_values = ", ".join(f"old.{name}" for name in SEARCH_COLUMNS)
    connection.execute(f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
            {columns}, content='items', content_rowid='id',
            tokenize='unicode61 remove_diacritics 2'
        )
    """)
    insert = f"INSERT INTO items_fts(rowid, {columns}) VALUES (new.id, {new_values});"
    delete = (
        f"INSERT INTO items_fts(items_fts, rowid, {columns}) "
        f"VALUES ('delete', old.id, {old_values});"
    )
    connection.execute(f"CREATE TRIGGER IF NOT EXISTS items_ai AFTER INSERT ON items BEGIN {insert} END")
    connection.execute(f"CREATE TRIGGER IF NOT EXISTS items_ad AFTER DELETE ON items BEGIN {delete} END")
    connection.execute(f"""
        CREATE TRIGGER IF NOT EXISTS items_au AFTER UPDATE OF id, {columns} ON items BEGIN
            {delete}
            {insert}
        END
    """)
    connection.execute("INSERT INTO items_fts(items_fts) VALUES ('rebuild')")


def create_item(url):
    with connect() as connection:
        cursor = connection.execute(
            "INSERT INTO items (url, status) VALUES (?, 'processing')", (url,)
        )
        return dict(connection.execute(
            "SELECT * FROM items WHERE id = ?", (cursor.lastrowid,)
        ).fetchone())


def create_uploaded_item(item_type, original_filename, file_path, title=None):
    with connect() as connection:
        cursor = connection.execute("""
            INSERT INTO items (url, status, item_type, original_filename, file_path, title)
            VALUES ('', 'processing', ?, ?, ?, ?)
        """, (item_type, original_filename, file_path, title or original_filename))
        return dict(connection.execute(
            "SELECT * FROM items WHERE id = ?", (cursor.lastrowid,)
        ).fetchone())


def _build_fts_query(q):
    if not q or not q.strip():
        return None
    terms = q.replace("\x00", " ").split()
    return " ".join('"' + term.replace('"', '""') + '"' for term in terms)


def list_items(q=None, item_type=None, limit=None):
    match = _build_fts_query(q)
    if match == "":
        return []
    params = []
    conditions = []
    if match is None:
        query = "SELECT items.* FROM items"
        order = "items.id DESC"
    else:
        query = """
            SELECT items.*, snippet(items_fts, -1, '', '', '…', 16) AS snippet
            FROM items JOIN items_fts ON items_fts.rowid = items.id
        """
        conditions.append("items_fts MATCH ?")
        params.append(match)
        order = "bm25(items_fts), items.id DESC"
    if item_type is not None:
        conditions.append("items.item_type = ?")
        params.append(item_type)
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += f" ORDER BY {order}"
    if limit is not None:
        query += " LIMIT ?"
        params.append(limit)
    with connect() as connection:
        return [dict(row) for row in connection.execute(query, params)]


def get_item(item_id):
    with connect() as connection:
        row = connection.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None


def retry_item(item_id):
    with connect() as connection:
        changed = connection.execute("""
            UPDATE items SET status = 'processing', error_reason = NULL,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ? AND status = 'failed'
        """, (item_id,)).rowcount
        return changed


def finish_item(item_id, *, status, title, caption, transcript=None,
                transcript_source=None, error_reason=None, summary=None,
                extracted_text=None, screen_text=None, uncertain_notes=None):
    with connect() as connection:
        connection.execute("""
            UPDATE items SET status = :status,
                title = CASE WHEN :status = 'failed' THEN COALESCE(:title, title) ELSE :title END,
                caption = CASE WHEN :status = 'failed' THEN COALESCE(:caption, caption) ELSE :caption END,
                transcript = :transcript, transcript_source = :transcript_source,
                summary = :summary, extracted_text = :extracted_text,
                screen_text = :screen_text, uncertain_notes = :uncertain_notes,
                error_reason = :error_reason,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = :item_id AND status = 'processing'
        """, {
            "status": status, "title": title, "caption": caption, "transcript": transcript,
            "transcript_source": transcript_source, "error_reason": error_reason, "item_id": item_id,
            "summary": summary, "extracted_text": extracted_text, "screen_text": screen_text,
            "uncertain_notes": uncertain_notes,
        })


def delete_item(item_id):
    with connect() as connection:
        return connection.execute("DELETE FROM items WHERE id = ?", (item_id,)).rowcount


def create_api_token(name):
    token, row = generate_token(name)
    with connect() as connection:
        connection.execute("""
            INSERT INTO api_tokens (id, name, prefix, token_hash)
            VALUES (:id, :name, :prefix, :token_hash)
        """, row)
        metadata = connection.execute(
            f"SELECT {', '.join(TOKEN_FIELDS)} FROM api_tokens WHERE id = ?", (row["id"],)
        ).fetchone()
    return {**dict(metadata), "token": token}


def list_api_tokens():
    with connect() as connection:
        return [dict(row) for row in connection.execute(
            f"SELECT {', '.join(TOKEN_FIELDS)} FROM api_tokens ORDER BY created_at DESC, id DESC"
        )]


def delete_api_token(token_id):
    with connect() as connection:
        return connection.execute("DELETE FROM api_tokens WHERE id = ?", (token_id,)).rowcount > 0


def verify_api_token(token):
    with connect() as connection:
        return connection.execute("""
            UPDATE api_tokens SET last_used_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE token_hash = ?
        """, (hash_token(token),)).rowcount > 0

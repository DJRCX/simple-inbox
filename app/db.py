import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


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
        connection.execute("""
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
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            )
        """)
        connection.execute("""
            UPDATE items SET status = 'failed',
                error_reason = 'Processing was interrupted. Retry to try again.',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE status = 'processing'
        """)


def create_item(url):
    with connect() as connection:
        cursor = connection.execute(
            "INSERT INTO items (url, status) VALUES (?, 'processing')", (url,)
        )
        return dict(connection.execute(
            "SELECT * FROM items WHERE id = ?", (cursor.lastrowid,)
        ).fetchone())


def list_items():
    with connect() as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM items ORDER BY id DESC")]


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
                transcript_source=None, error_reason=None):
    with connect() as connection:
        connection.execute("""
            UPDATE items SET status = :status,
                title = CASE WHEN :status = 'failed' THEN COALESCE(:title, title) ELSE :title END,
                caption = CASE WHEN :status = 'failed' THEN COALESCE(:caption, caption) ELSE :caption END,
                transcript = :transcript, transcript_source = :transcript_source,
                error_reason = :error_reason,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = :item_id AND status = 'processing'
        """, {
            "status": status, "title": title, "caption": caption, "transcript": transcript,
            "transcript_source": transcript_source, "error_reason": error_reason, "item_id": item_id,
        })


def delete_item(item_id):
    with connect() as connection:
        return connection.execute("DELETE FROM items WHERE id = ?", (item_id,)).rowcount

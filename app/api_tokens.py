import hashlib
import secrets
from uuid import uuid4


TOKEN_MARKER = "si_"
TOKEN_FIELDS = ("id", "name", "prefix", "created_at", "last_used_at")


def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_token(name):
    token = TOKEN_MARKER + secrets.token_urlsafe(32)
    return token, {
        "id": str(uuid4()), "name": name, "prefix": token[:11], "token_hash": hash_token(token),
    }

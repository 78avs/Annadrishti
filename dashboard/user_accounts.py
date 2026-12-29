"""Local dashboard sign-in with accounts kept on this computer."""
from __future__ import annotations

import hashlib
import hmac
import sqlite3
import secrets
from datetime import datetime, timedelta, timezone

import database as db

_ITERATIONS = 310_000


def ensure_tables() -> None:
    with db.connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS dashboard_users (
            username TEXT PRIMARY KEY,
            salt BLOB NOT NULL,
            password_hash BLOB NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS dashboard_sessions (
            token_hash TEXT PRIMARY KEY,
            username TEXT NOT NULL REFERENCES dashboard_users(username) ON DELETE CASCADE,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")


def verify(username: str, password: str) -> bool:
    user = db.one("SELECT salt,password_hash FROM dashboard_users WHERE username=?", (username.strip(),))
    if not user:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), user["salt"], _ITERATIONS)
    return hmac.compare_digest(candidate, user["password_hash"])


def register(username: str, password: str) -> tuple[bool, str]:
    clean_username = username.strip()
    if not 3 <= len(clean_username) <= 32:
        return False, "Username must be between 3 and 32 characters."
    if any(ord(char) < 32 for char in clean_username):
        return False, "Username cannot contain control characters."
    if len(password) < 8:
        return False, "Password must be at least 8 characters."
    salt = secrets.token_bytes(16)
    password_hash = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    try:
        with db.connect() as conn:
            conn.execute("INSERT INTO dashboard_users(username,salt,password_hash) VALUES(?,?,?)",
                         (clean_username, salt, password_hash))
    except sqlite3.IntegrityError:
        return False, "That username is already registered. Choose another username."
    return True, clean_username


def change_password(username: str, current: str, new: str, keep_token: str = "") -> tuple[bool, str]:
    """Set a new password and sign out every other browser."""
    if not verify(username, current):
        return False, "Your current password is incorrect."
    if len(new) < 8:
        return False, "Password must be at least 8 characters."
    if new == current:
        return False, "Choose a password different from the current one."
    salt = secrets.token_bytes(16)
    password_hash = hashlib.pbkdf2_hmac("sha256", new.encode("utf-8"), salt, _ITERATIONS)
    with db.connect() as conn:
        conn.execute("UPDATE dashboard_users SET salt=?,password_hash=? WHERE username=?",
                     (salt, password_hash, username.strip()))
        conn.execute("DELETE FROM dashboard_sessions WHERE username=? AND token_hash<>?",
                     (username.strip(), hashlib.sha256(keep_token.encode("utf-8")).hexdigest()))
    return True, "Password changed. Other browsers are signed out."


def create_session(username: str) -> str:
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    with db.connect() as conn:
        conn.execute("DELETE FROM dashboard_sessions WHERE expires_at < ?", (datetime.now(timezone.utc).isoformat(),))
        conn.execute("INSERT INTO dashboard_sessions(token_hash,username,expires_at) VALUES(?,?,?)",
                     (token_hash, username, expires))
    return token


def session_user(token: str) -> str | None:
    if not token:
        return None
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = db.one("SELECT username,expires_at FROM dashboard_sessions WHERE token_hash=?", (token_hash,))
    if not row:
        return None
    if row["expires_at"] < datetime.now(timezone.utc).isoformat():
        revoke_session(token)
        return None
    return row["username"]


def revoke_session(token: str) -> None:
    if token:
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with db.connect() as conn:
            conn.execute("DELETE FROM dashboard_sessions WHERE token_hash=?", (token_hash,))

"""Account store for public mode: users, worker tokens and OAuth state.

One SQLite file, statrails_home()/accounts.db (mode 600). Secrets (worker
tokens, auth codes, access and refresh tokens, login states) are stored only
as sha256 hashes: they are 32-byte random values, so a plain hash is enough.
Dynamically registered OAuth clients are stored as the SDK hands them over,
because the SDK's client authenticator compares the client secret in
plaintext.

Emails are lowercased on every write and lookup.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

from statrails.paths import statrails_home

STATUSES = ("invited", "active", "disabled")
RETENTIONS = ("full", "minimal")

ACCESS_TOKEN_TTL = 3600  # 1 h
REFRESH_TOKEN_TTL = 30 * 24 * 3600  # 30 d
AUTH_CODE_TTL = 300  # 5 min
PENDING_LOGIN_TTL = 600  # 10 min to finish the Google sign-in
TOKEN_PREFIX_MIN = 8  # `worker-token revoke PREFIX` needs at least this many hex chars

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    email TEXT PRIMARY KEY,
    google_sub TEXT,
    status TEXT NOT NULL CHECK (status IN ('invited', 'active', 'disabled')),
    retention TEXT NOT NULL DEFAULT 'full' CHECK (retention IN ('full', 'minimal')),
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_tokens (
    sha256 TEXT PRIMARY KEY,
    email TEXT NOT NULL REFERENCES users(email),
    label TEXT NOT NULL,
    created REAL NOT NULL,
    revoked REAL
);
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY,
    info TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_codes (
    sha256 TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    email TEXT NOT NULL,
    data TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS access_tokens (
    sha256 TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    email TEXT NOT NULL,
    scopes TEXT NOT NULL,
    resource TEXT,
    refresh_sha256 TEXT,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS refresh_tokens (
    sha256 TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    email TEXT NOT NULL,
    scopes TEXT NOT NULL,
    resource TEXT,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_logins (
    sha256 TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    data TEXT NOT NULL,
    expires_at REAL NOT NULL
);
"""


class AccountError(ValueError):
    """A refused account operation; the message is safe to show the operator."""


def normalize_email(email: str) -> str:
    return str(email or "").strip().lower()


def sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def default_accounts_path() -> Path:
    return statrails_home() / "accounts.db"


class Accounts:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or default_accounts_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            # Create the file 600 before SQLite opens it, so it is never world-readable.
            os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        with contextlib.suppress(OSError):
            os.chmod(self.path, 0o600)
        with self._db() as db:
            db.executescript(SCHEMA)

    @contextlib.contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:  # commit on success, roll back on error
                yield db
        finally:
            db.close()

    # --------------------------------------------------------------- users

    def invite(self, email: str, retention: str = "full") -> dict:
        """Invite a user. Re-inviting a disabled user lets them sign in again
        (their pinned Google account is kept)."""
        email = normalize_email(email)
        if "@" not in email:
            raise AccountError(f"Not an email address: {email!r}")
        if retention not in RETENTIONS:
            raise AccountError(f"retention must be one of {RETENTIONS}")
        with self._db() as db:
            row = db.execute("SELECT status FROM users WHERE email = ?", (email,)).fetchone()
            if row is None:
                db.execute("INSERT INTO users (email, status, retention, created) VALUES (?, 'invited', ?, ?)",
                           (email, retention, time.time()))
            else:
                status = "invited" if row["status"] == "disabled" else row["status"]
                db.execute("UPDATE users SET status = ?, retention = ? WHERE email = ?", (status, retention, email))
        return self.user(email)

    def disable(self, email: str) -> dict:
        email = normalize_email(email)
        with self._db() as db:
            if db.execute("UPDATE users SET status = 'disabled' WHERE email = ?", (email,)).rowcount == 0:
                raise AccountError(f"No user {email}")
        return self.user(email)

    def user(self, email: str) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM users WHERE email = ?", (normalize_email(email),)).fetchone()
        return dict(row) if row else None

    def users(self) -> list[dict]:
        with self._db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM users ORDER BY email")]

    def is_enabled(self, email: str) -> bool:
        u = self.user(email)
        return u is not None and u["status"] in ("invited", "active")

    def retention(self, email: str) -> str:
        u = self.user(email)
        return u["retention"] if u else "full"

    def set_retention(self, email: str, retention: str) -> dict:
        if retention not in RETENTIONS:
            raise AccountError(f"retention must be one of {RETENTIONS}")
        email = normalize_email(email)
        with self._db() as db:
            if db.execute("UPDATE users SET retention = ? WHERE email = ?", (retention, email)).rowcount == 0:
                raise AccountError(f"No user {email}")
        return self.user(email)

    def sign_in(self, email: str, google_sub: str) -> str | None:
        """Check a Google sign-in. Returns the lowercased email if allowed,
        else None. The first successful sign-in pins Google's `sub`; later
        sign-ins must carry the same one."""
        email = normalize_email(email)
        google_sub = str(google_sub or "")
        if not google_sub:
            return None
        with self._db() as db:
            row = db.execute("SELECT status, google_sub FROM users WHERE email = ?", (email,)).fetchone()
            if row is None or row["status"] not in ("invited", "active"):
                return None
            if row["google_sub"] is not None and not secrets.compare_digest(row["google_sub"], google_sub):
                return None
            db.execute("UPDATE users SET google_sub = ?, status = 'active' WHERE email = ?", (google_sub, email))
        return email

    # -------------------------------------------------------- worker tokens

    def issue_worker_token(self, email: str, label: str) -> str:
        """A new worker token for the user; returned once, stored hashed."""
        email = normalize_email(email)
        if not self.is_enabled(email):
            raise AccountError(f"No enabled user {email}; invite them first.")
        token = new_secret()
        with self._db() as db:
            db.execute("INSERT INTO worker_tokens (sha256, email, label, created) VALUES (?, ?, ?, ?)",
                       (sha256(token), email, str(label), time.time()))
        return token

    def revoke_worker_token(self, prefix: str) -> dict:
        """Revoke the one token whose sha256 starts with `prefix`."""
        prefix = str(prefix or "").strip().lower()
        if len(prefix) < TOKEN_PREFIX_MIN:
            raise AccountError(f"Give at least {TOKEN_PREFIX_MIN} characters of the token id (see `worker-token list`).")
        with self._db() as db:
            rows = db.execute("SELECT * FROM worker_tokens WHERE sha256 LIKE ? || '%'", (prefix,)).fetchall()
            if len(rows) != 1:
                raise AccountError(f"{len(rows)} tokens match '{prefix}'; need exactly one.")
            db.execute("UPDATE worker_tokens SET revoked = ? WHERE sha256 = ? AND revoked IS NULL",
                       (time.time(), rows[0]["sha256"]))
            return dict(db.execute("SELECT * FROM worker_tokens WHERE sha256 = ?", (rows[0]["sha256"],)).fetchone())

    def worker_tokens(self) -> list[dict]:
        with self._db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM worker_tokens ORDER BY created")]

    def worker_token_owner(self, token: str) -> tuple[str, str] | None:
        """(email, token sha256) for a live token of an enabled user, else None."""
        h = sha256(str(token or ""))
        return (self._token_email(h), h) if self.worker_token_active(h) else None

    def _token_email(self, token_sha256: str) -> str:
        with self._db() as db:
            return db.execute("SELECT email FROM worker_tokens WHERE sha256 = ?", (token_sha256,)).fetchone()["email"]

    def worker_token_active(self, token_sha256: str) -> bool:
        """The token is not revoked and its user is not disabled (rechecked before each dispatch)."""
        with self._db() as db:
            row = db.execute(
                "SELECT t.revoked, u.status FROM worker_tokens t JOIN users u ON u.email = t.email WHERE t.sha256 = ?",
                (token_sha256,),
            ).fetchone()
        return row is not None and row["revoked"] is None and row["status"] in ("invited", "active")

    # ---------------------------------------------------------- OAuth state

    def put_client(self, client_id: str, info: dict) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO oauth_clients (client_id, info, created) VALUES (?, ?, ?)",
                       (client_id, json.dumps(info), time.time()))

    def get_client(self, client_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT info FROM oauth_clients WHERE client_id = ?", (client_id,)).fetchone()
        return json.loads(row["info"]) if row else None

    def put_pending_login(self, state: str, client_id: str, data: dict) -> None:
        with self._db() as db:
            db.execute("INSERT INTO pending_logins (sha256, client_id, data, expires_at) VALUES (?, ?, ?, ?)",
                       (sha256(state), client_id, json.dumps(data), time.time() + PENDING_LOGIN_TTL))

    def pop_pending_login(self, state: str) -> tuple[str, dict] | None:
        """(client_id, data) for an unexpired login state; single use."""
        h = sha256(str(state or ""))
        with self._db() as db:
            row = db.execute("SELECT * FROM pending_logins WHERE sha256 = ?", (h,)).fetchone()
            db.execute("DELETE FROM pending_logins WHERE sha256 = ?", (h,))
        if row is None or row["expires_at"] < time.time():
            return None
        return row["client_id"], json.loads(row["data"])

    def put_auth_code(self, code: str, client_id: str, email: str, data: dict) -> float:
        expires_at = time.time() + AUTH_CODE_TTL
        with self._db() as db:
            db.execute("INSERT INTO auth_codes (sha256, client_id, email, data, expires_at) VALUES (?, ?, ?, ?, ?)",
                       (sha256(code), client_id, normalize_email(email), json.dumps(data), expires_at))
        return expires_at

    def get_auth_code(self, code: str, client_id: str) -> dict | None:
        """{email, data, expires_at} for an unexpired code issued to client_id."""
        with self._db() as db:
            row = db.execute("SELECT * FROM auth_codes WHERE sha256 = ? AND client_id = ?",
                             (sha256(str(code or "")), client_id)).fetchone()
        if row is None or row["expires_at"] < time.time():
            return None
        return {"email": row["email"], "data": json.loads(row["data"]), "expires_at": row["expires_at"]}

    def delete_auth_code(self, code: str) -> bool:
        with self._db() as db:
            return db.execute("DELETE FROM auth_codes WHERE sha256 = ?", (sha256(code),)).rowcount == 1

    def issue_tokens(self, client_id: str, email: str, scopes: list[str], resource: str | None) -> dict:
        """A new access + refresh token pair. Returns {access_token, refresh_token, expires_in}."""
        access, refresh, now = new_secret(), new_secret(), time.time()
        with self._db() as db:
            db.execute(
                "INSERT INTO refresh_tokens (sha256, client_id, email, scopes, resource, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                (sha256(refresh), client_id, normalize_email(email), json.dumps(scopes), resource, now + REFRESH_TOKEN_TTL),
            )
            db.execute(
                "INSERT INTO access_tokens (sha256, client_id, email, scopes, resource, refresh_sha256, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (sha256(access), client_id, normalize_email(email), json.dumps(scopes), resource, sha256(refresh),
                 now + ACCESS_TOKEN_TTL),
            )
        return {"access_token": access, "refresh_token": refresh, "expires_in": ACCESS_TOKEN_TTL}

    def _token_row(self, table: str, token: str) -> dict | None:
        with self._db() as db:
            row = db.execute(
                f"SELECT t.*, u.status FROM {table} t JOIN users u ON u.email = t.email WHERE t.sha256 = ?",
                (sha256(str(token or "")),),
            ).fetchone()
        if row is None or row["expires_at"] < time.time() or row["status"] not in ("invited", "active"):
            return None
        out = dict(row)
        out["scopes"] = json.loads(out["scopes"])
        return out

    def access_token(self, token: str) -> dict | None:
        """The live access token's row, or None (expired, revoked, or user disabled)."""
        return self._token_row("access_tokens", token)

    def refresh_token(self, token: str) -> dict | None:
        return self._token_row("refresh_tokens", token)

    def revoke_refresh(self, refresh_sha256: str) -> None:
        """Delete a refresh token and the access tokens issued with it."""
        with self._db() as db:
            db.execute("DELETE FROM refresh_tokens WHERE sha256 = ?", (refresh_sha256,))
            db.execute("DELETE FROM access_tokens WHERE refresh_sha256 = ?", (refresh_sha256,))

    def revoke_token(self, token: str) -> None:
        """Revoke an access or refresh token together with its pair."""
        h = sha256(str(token or ""))
        with self._db() as db:
            row = db.execute("SELECT refresh_sha256 FROM access_tokens WHERE sha256 = ?", (h,)).fetchone()
        self.revoke_refresh(row["refresh_sha256"] if row and row["refresh_sha256"] else h)
        with self._db() as db:
            db.execute("DELETE FROM access_tokens WHERE sha256 = ?", (h,))

    def sweep_expired(self) -> None:
        now = time.time()
        with self._db() as db:
            for table in ("auth_codes", "access_tokens", "refresh_tokens", "pending_logins"):
                db.execute(f"DELETE FROM {table} WHERE expires_at < ?", (now,))

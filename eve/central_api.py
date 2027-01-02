"""ONE central brain, hosted by the desktop; the phone is a thin client.

Architecture (v0.28 workstream C):

* The desktop owns the single brain (``ColonyRuntime`` today, the
  ``ConversationEngine`` tomorrow — the chat handler is injectable so the
  coordinator can swap it without touching this module).
* The Android app holds NO brain and NO template replies. It pairs once,
  then sends chat to this API with a per-device token. Offline messages
  queue on the phone and sync here later; this module dedupes them by
  ``client_msg_id`` so a retried sync never executes twice.
* A paired phone gets the ``chat`` scope ONLY. There is deliberately no
  endpoint that runs PC tools/commands for a phone token: asking for one
  is a 403, not a feature flag.

Security posture (zero budget, stdlib only):

* Binds to 127.0.0.1 by default. A LAN bind needs the explicit
  ``allow_lan=True`` flag; anything else raises instead of silently
  exposing the brain to the network.
* Pairing codes are short-lived (5 min), single-use, stored hashed, and
  issuing a new code invalidates older unused ones. Pair attempts are
  rate-limited per source IP.
* Device tokens are ``secrets.token_urlsafe(32)`` and stored only as
  SHA-256 hashes in SQLite, so a leaked database does not leak usable
  tokens. Tokens can be revoked per device.
* Auth is a Bearer header only — no cookies, so there is no ambient
  credential for CSRF to ride on. CORS is ``*`` *without* credentials
  because the Android WebView (file:// origin) must be able to call the
  LAN address; a web page still cannot call chat without the token,
  which it does not have.
* Rate limits per device (and per IP for pairing), a hard request-size
  cap, strict input validation, and JSON errors everywhere.
* Replay protection: ``client_msg_id`` dedupe (same id -> same stored
  reply, no re-execution) plus the device token. An optional
  ``X-EVE-Timestamp`` header, when sent, must be inside a 5-minute
  window. Offline-queued messages are exempt by design — they are old
  on purpose; dedupe is what makes their replay harmless.
* TLS: pass ``certfile``/``keyfile`` and the socket is wrapped
  (TLS >= 1.2). Honest limit: on a home LAN with zero budget there is
  no public CA for ``192.168.x.x``, so a self-signed certificate will
  not be trusted by Android's WebView out of the box. Plain HTTP on the
  owner's own Wi-Fi is the realistic default; see
  docs/central-api-security.md for exactly what that does/does not
  protect against. Never port-forward this to the internet.

Threading: ``ThreadingHTTPServer`` + one lock around
check-dedupe -> execute -> store, so two concurrent retries of the same
``client_msg_id`` cannot both run the brain. The store connection is
guarded by its own lock (``check_same_thread=False``).
"""

from __future__ import annotations

import hashlib
import hmac
import inspect
import ipaddress
import json
import math
import re
import secrets
import sqlite3
import ssl
import threading
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from eve import __version__
from eve.build_info import build_info

DEFAULT_PORT = 8767
MAX_BODY_BYTES = 64 * 1024
MAX_MESSAGE_CHARS = 8_000
MAX_SYNC_MESSAGES = 50
MAX_REPLY_CHARS = 20_000
# A claimed-but-never-completed message (desktop crashed mid-turn)
# may be reclaimed after this long; before that a retry gets 409
# in-progress instead of executing twice.
PENDING_STALE_SECONDS = 600
PAIRING_TTL_SECONDS = 300
TIMESTAMP_WINDOW_SECONDS = 300
CHAT_SCOPE = "chat"

_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_CLIENT_MSG_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
# Unambiguous alphabet (no 0/O, 1/I/L) for a code read off a PC screen.
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS central_devices (
    device_id  TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    name       TEXT NOT NULL DEFAULT '',
    scopes     TEXT NOT NULL DEFAULT 'chat',
    created_at REAL NOT NULL,
    last_seen  REAL,
    revoked    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS central_pairing_codes (
    code_hash  TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_at    REAL
);
CREATE TABLE IF NOT EXISTS central_messages (
    device_id       TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    client_msg_id   TEXT NOT NULL,
    message         TEXT NOT NULL,
    reply           TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'done',
    created_at      REAL NOT NULL,
    PRIMARY KEY (device_id, client_msg_id)
);
CREATE INDEX IF NOT EXISTS central_messages_history
    ON central_messages (device_id, conversation_id, created_at);
"""


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _clean_text(value: object, *, max_chars: int) -> str | None:
    """Return a stripped string with control chars removed, or None."""
    if not isinstance(value, str):
        return None
    cleaned = "".join(
        ch for ch in value.strip() if ch == "\n" or ord(ch) >= 32
    )
    if not cleaned or len(cleaned) > max_chars:
        return None
    return cleaned


def _redact_secrets(message: str) -> str:
    """What gets stored for dedupe/history: a password the owner asks
    EVE to measure is executed on, never persisted at rest.  Uses the
    shared redactor (labels ar/en, Bearer, key shapes, JWTs, URL
    credentials) instead of the old password-only pattern."""
    from eve.security import redact_secrets
    return redact_secrets(message)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class CentralStore:
    """SQLite store for devices, pairing codes, and deduped messages."""

    def __init__(self, db_path: str | Path = "data/eve-central.db") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(_SCHEMA)
            columns = {row[1] for row in self._conn.execute(
                "PRAGMA table_info(central_messages)")}
            if "status" not in columns:
                self._conn.execute(
                    "ALTER TABLE central_messages ADD COLUMN status "
                    "TEXT NOT NULL DEFAULT 'done'")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- pairing ------------------------------------------------------
    def create_pairing_code(self, ttl_seconds: int = PAIRING_TTL_SECONDS) -> str:
        raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
        code = f"{raw[:4]}-{raw[4:]}"
        now = time.time()
        with self._lock:
            # One live code at a time: a fresh code kills older unused ones.
            self._conn.execute(
                "UPDATE central_pairing_codes SET used_at = ? "
                "WHERE used_at IS NULL", (now,))
            self._conn.execute(
                "INSERT INTO central_pairing_codes "
                "(code_hash, created_at, expires_at) VALUES (?, ?, ?)",
                (_sha256(raw), now, now + ttl_seconds))
            self._conn.commit()
        return code

    def redeem_pairing_code(self, code: str, device_name: str) -> dict | None:
        """Single-use redemption -> new device dict (with raw token) or None."""
        normalized = re.sub(r"[^A-Za-z0-9]", "", code or "").upper()
        if len(normalized) != 8:
            return None
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT code_hash, expires_at, used_at "
                "FROM central_pairing_codes WHERE code_hash = ?",
                (_sha256(normalized),)).fetchone()
            if (row is None or row["used_at"] is not None
                    or row["expires_at"] < now
                    or not hmac.compare_digest(row["code_hash"],
                                               _sha256(normalized))):
                return None
            self._conn.execute(
                "UPDATE central_pairing_codes SET used_at = ? "
                "WHERE code_hash = ?", (now, row["code_hash"]))
            device = self._insert_device_locked(device_name, (CHAT_SCOPE,), now)
            self._conn.commit()
            return device

    def _insert_device_locked(self, name: str, scopes: tuple[str, ...],
                              now: float) -> dict:
        token = secrets.token_urlsafe(32)
        device_id = secrets.token_hex(8)
        self._conn.execute(
            "INSERT INTO central_devices "
            "(device_id, token_hash, name, scopes, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (device_id, _sha256(token), name, ",".join(scopes), now))
        return {"device_id": device_id, "device_token": token,
                "scopes": list(scopes), "name": name}

    def create_device(self, name: str = "",
                      scopes: tuple[str, ...] = (CHAT_SCOPE,)) -> dict:
        """Direct device creation for the desktop owner / tests.

        Not reachable over HTTP: the only HTTP path to a token is a
        pairing code, and it always grants ``chat`` only.
        """
        with self._lock:
            device = self._insert_device_locked(name, scopes, time.time())
            self._conn.commit()
            return device

    def authenticate(self, token: str | None) -> dict | None:
        if not token or len(token) > 256:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT device_id, name, scopes, revoked, last_seen "
                "FROM central_devices WHERE token_hash = ?",
                (_sha256(token),)).fetchone()
            if row is None or row["revoked"]:
                return None
            now = time.time()
            if not row["last_seen"] or now - row["last_seen"] > 60:
                # Throttled: a write+commit on every request is lock
                # contention the phone feels as latency.
                self._conn.execute(
                    "UPDATE central_devices SET last_seen = ? "
                    "WHERE device_id = ?", (now, row["device_id"]))
                self._conn.commit()
            return {"device_id": row["device_id"], "name": row["name"],
                    "scopes": [s for s in row["scopes"].split(",") if s]}

    def revoke_device(self, device_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE central_devices SET revoked = 1 WHERE device_id = ?",
                (device_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def list_devices(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT device_id, name, scopes, created_at, last_seen, "
                "revoked FROM central_devices ORDER BY created_at").fetchall()
            return [dict(row) for row in rows]

    # -- messages -----------------------------------------------------
    def get_message(self, device_id: str, client_msg_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT conversation_id, message, reply, status, created_at "
                "FROM central_messages "
                "WHERE device_id = ? AND client_msg_id = ?",
                (device_id, client_msg_id)).fetchone()
            return dict(row) if row else None

    def claim_message(self, device_id: str, conversation_id: str,
                      client_msg_id: str, message: str,
                      now: float | None = None) -> tuple[bool, dict | None]:
        """Atomically claim a client_msg_id BEFORE executing it.

        Returns (True, None) for the claimer — the only caller allowed
        to run the brain — or (False, existing_row) for a duplicate.
        The INSERT is the lock, so this holds across CentralBrain
        instances/processes sharing one DB file, not just threads in
        one process. A pending claim older than PENDING_STALE_SECONDS
        (crashed mid-turn) is reclaimed atomically."""
        now = time.time() if now is None else now
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO central_messages (device_id, "
                    "conversation_id, client_msg_id, message, reply, "
                    "status, created_at) VALUES (?, ?, ?, ?, '', "
                    "'pending', ?)",
                    (device_id, conversation_id, client_msg_id, message,
                     now))
                self._conn.commit()
                return True, None
            except sqlite3.IntegrityError:
                self._conn.rollback()
            existing = self.get_message(device_id, client_msg_id)
            if (existing is not None
                    and existing["status"] == "pending"
                    and existing["message"] == message
                    and existing["conversation_id"] == conversation_id
                    and now - existing["created_at"]
                    > PENDING_STALE_SECONDS):
                cursor = self._conn.execute(
                    "UPDATE central_messages SET created_at = ? "
                    "WHERE device_id = ? AND client_msg_id = ? "
                    "AND status = 'pending' AND created_at = ?",
                    (now, device_id, client_msg_id,
                     existing["created_at"]))
                self._conn.commit()
                if cursor.rowcount == 1:
                    return True, None
                existing = self.get_message(device_id, client_msg_id)
            return False, existing

    def complete_message(self, device_id: str, client_msg_id: str,
                         reply: str, status: str = "done") -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE central_messages SET reply = ?, status = ? "
                "WHERE device_id = ? AND client_msg_id = ?",
                (reply, status, device_id, client_msg_id))
            self._conn.commit()

    def save_message(self, device_id: str, conversation_id: str,
                     client_msg_id: str, message: str, reply: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO central_messages (device_id, conversation_id, "
                "client_msg_id, message, reply, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (device_id, conversation_id, client_msg_id, message, reply,
                 time.time()))
            self._conn.commit()

    def history(self, device_id: str, conversation_id: str,
                limit: int = 100) -> list[dict]:
        """History is isolated per device: another phone's token cannot
        read this device's conversations, even with the same id."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT client_msg_id, message, reply, created_at "
                "FROM central_messages "
                "WHERE device_id = ? AND conversation_id = ? "
                "AND status != 'pending' "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (device_id, conversation_id, limit)).fetchall()
            return [dict(row) for row in reversed(rows)]


class _RateLimiter:
    """Sliding-window limiter; keys are device ids or source IPs."""

    def __init__(self, limit_per_minute: int) -> None:
        self.limit = max(1, limit_per_minute)
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 1000:
                # Bound memory: drop keys with no hit in the window
                # (a LAN scanner rotating IPs must not grow this dict
                # forever).
                stale = [k for k, v in self._hits.items()
                         if not v or v[-1] <= now - 60]
                for k in stale:
                    del self._hits[k]
            hits = self._hits[key]
            while hits and hits[0] <= now - 60:
                hits.popleft()
            if len(hits) >= self.limit:
                return False, max(1, int(60 - (now - hits[0])) + 1)
            hits.append(now)
            return True, 0


def _normalize_chat_handler(handler):
    """Accept the shapes the coordinator may wire in:

    * ``handler(conversation_id, message) -> str``  (ConversationEngine)
    * ``handler(message) -> str``                   (plain callable)
    * object with ``.chat(conversation_id, message)``
    * object with ``.handle(text)``                 (ColonyRuntime)
    """
    if handler is None:
        from eve.runtime import ColonyRuntime
        handler = ColonyRuntime()
    chat = getattr(handler, "chat", None)
    if callable(chat):
        return lambda conv, msg: str(chat(conv, msg))
    handle = getattr(handler, "handle", None)
    if callable(handle):
        return lambda conv, msg: str(handle(msg))
    if callable(handler):
        try:
            params = [p for p in inspect.signature(handler).parameters.values()
                      if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
            takes_two = len(params) >= 2 or any(
                p.kind == p.VAR_POSITIONAL
                for p in inspect.signature(handler).parameters.values())
        except (TypeError, ValueError):
            takes_two = False
        if takes_two:
            return lambda conv, msg: str(handler(conv, msg))
        return lambda conv, msg: str(handler(msg))
    raise TypeError("chat handler must be callable or expose chat()/handle()")


class CentralBrain:
    """Transport-independent core: pairing, chat, sync, history.

    Kept separate from the HTTP handler so it can be unit-tested and so
    the coordinator can reuse it behind another transport if needed.
    """

    def __init__(self, chat_handler=None, store: CentralStore | None = None,
                 db_path: str | Path = "data/eve-central.db",
                 rate_limit_per_minute: int = 60,
                 pair_rate_limit_per_minute: int = 5) -> None:
        self.store = store or CentralStore(db_path)
        self._chat = _normalize_chat_handler(chat_handler)
        self._execute_lock = threading.RLock()
        self._device_limiter = _RateLimiter(rate_limit_per_minute)
        self._pair_limiter = _RateLimiter(pair_rate_limit_per_minute)

    # -- pairing / auth ------------------------------------------------
    def create_pairing_code(self) -> str:
        return self.store.create_pairing_code()

    def pair(self, code: object, device_name: object, source_ip: str) -> dict:
        allowed, retry = self._pair_limiter.allow(f"pair:{source_ip}")
        if not allowed:
            raise ApiError(429, "rate_limited",
                           f"محاولات ربط كتير، استنى {retry} ثانية.")
        if not isinstance(code, str) or len(code) > 32:
            raise ApiError(400, "invalid_code", "كود الربط مش مفهوم.")
        name = _clean_text(device_name, max_chars=64) or "موبايل حسين"
        device = self.store.redeem_pairing_code(code, name)
        if device is None:
            raise ApiError(401, "pairing_failed",
                           "كود الربط غلط أو منتهي أو اتستخدم قبل كده. "
                           "اطلب كود جديد من الكمبيوتر.")
        return device

    def authenticate(self, token: str | None) -> dict:
        device = self.store.authenticate(token)
        if device is None:
            raise ApiError(401, "unauthorized",
                           "الموبايل ده مش مربوط بـEVE. اعمل ربط الأول.")
        return device

    @staticmethod
    def require_scope(device: dict, scope: str = CHAT_SCOPE) -> None:
        if scope not in device["scopes"]:
            raise ApiError(403, "scope_denied",
                           "الموبايل مسموح له بالمحادثة بس، "
                           "مش تنفيذ أوامر على الكمبيوتر.")

    def check_rate(self, device: dict) -> None:
        allowed, retry = self._device_limiter.allow(device["device_id"])
        if not allowed:
            raise ApiError(429, "rate_limited",
                           f"رسايل كتير بسرعة، استنى {retry} ثانية.")

    # -- chat ----------------------------------------------------------
    @staticmethod
    def _validate_item(item: object) -> tuple[str, str, str]:
        if not isinstance(item, dict):
            raise ApiError(400, "invalid_message", "الرسالة مش مفهومة.")
        conversation_id = item.get("conversation_id", "main")
        client_msg_id = item.get("client_msg_id")
        message = _clean_text(item.get("message"),
                              max_chars=MAX_MESSAGE_CHARS)
        if not isinstance(conversation_id, str) \
                or not _ID_RE.fullmatch(conversation_id):
            raise ApiError(400, "invalid_conversation",
                           "معرّف المحادثة مش صالح.")
        if not isinstance(client_msg_id, str) \
                or not _CLIENT_MSG_RE.fullmatch(client_msg_id):
            raise ApiError(400, "invalid_client_msg_id",
                           "كل رسالة لازم يكون لها معرّف من الموبايل.")
        if message is None:
            raise ApiError(400, "invalid_message",
                           "الرسالة فاضية أو أطول من اللازم.")
        return conversation_id, client_msg_id, message

    def chat_one(self, device: dict, item: object) -> dict:
        """Idempotent single message: a known client_msg_id returns the
        stored reply and never re-runs the brain.

        Claim-first: the id is inserted as 'pending' before execution,
        so a concurrent retry — even through another CentralBrain
        instance on the same DB file — cannot execute twice; it gets
        409 message_in_progress and retries later. If the brain raises,
        the failure reply is stored under the same id (status
        'failed'): a retry returns that same failure instead of
        re-running a turn that may have half-executed; the phone uses
        a NEW id for a deliberate retry."""
        conversation_id, client_msg_id, message = self._validate_item(item)
        stored_message = _redact_secrets(message)
        with self._execute_lock:
            claimed, existing = self.store.claim_message(
                device["device_id"], conversation_id, client_msg_id,
                stored_message)
            if not claimed:
                if existing is None or \
                        existing["message"] != stored_message or \
                        existing["conversation_id"] != conversation_id:
                    raise ApiError(
                        409, "idempotency_conflict",
                        "معرّف الرسالة ده اتستخدم قبل كده برسالة مختلفة.")
                if existing["status"] == "pending":
                    raise ApiError(
                        409, "message_in_progress",
                        "الرسالة دي لسه بتتنفذ، استنى وحاول تاني "
                        "بنفس المعرّف.")
                return {"client_msg_id": client_msg_id,
                        "conversation_id": conversation_id,
                        "reply": existing["reply"], "duplicate": True,
                        "failed": existing["status"] == "failed"}
            try:
                reply = self._chat(conversation_id, message)
                status = "done"
            except Exception:
                reply = ("حصل عطل وأنا بنفذ رسالتك، ومش هعيد تنفيذها "
                         "تلقائيًا عشان ما تتكررش. ابعتها تاني "
                         "كرسالة جديدة لو عايز أحاول من الأول.")
                status = "failed"
            if len(reply) > MAX_REPLY_CHARS:
                reply = reply[:MAX_REPLY_CHARS] + "\n…(الرد اتقص لطوله)"
            self.store.complete_message(device["device_id"],
                                        client_msg_id, reply, status)
            return {"client_msg_id": client_msg_id,
                    "conversation_id": conversation_id,
                    "reply": reply, "duplicate": False,
                    "failed": status == "failed"}

    def sync(self, device: dict, items: object) -> dict:
        if not isinstance(items, list) or not items:
            raise ApiError(400, "invalid_sync", "مفيش رسايل للمزامنة.")
        if len(items) > MAX_SYNC_MESSAGES:
            raise ApiError(400, "sync_too_large",
                           f"المزامنة آخرها {MAX_SYNC_MESSAGES} رسالة في المرة.")
        results = []
        for item in items:  # in order: the brain sees them as queued
            try:
                result = self.chat_one(device, item)
                # A stored brain failure is reported, not counted as
                # synced; the reply rides along so the phone can show
                # it and drop the item instead of retrying forever.
                result["ok"] = not result.get("failed")
                if result.get("failed"):
                    result["error"] = "brain_failed"
            except ApiError as error:
                result = {"ok": False, "error": error.code,
                          "message": error.message,
                          "client_msg_id": item.get("client_msg_id")
                          if isinstance(item, dict) else None}
            except Exception:
                # One poisoned item must not lose the rest of the
                # queue or hide which items already landed.
                result = {"ok": False, "error": "internal",
                          "message": "عطل داخلي في EVE.",
                          "client_msg_id": item.get("client_msg_id")
                          if isinstance(item, dict) else None}
            results.append(result)
        return {"results": results,
                "synced": sum(1 for r in results if r["ok"])}

    def history(self, device: dict, conversation_id: str,
                limit: int = 100) -> dict:
        if not _ID_RE.fullmatch(conversation_id or ""):
            raise ApiError(400, "invalid_conversation",
                           "معرّف المحادثة مش صالح.")
        limit = max(1, min(int(limit), 200))
        return {"conversation_id": conversation_id,
                "messages": self.store.history(device["device_id"],
                                               conversation_id, limit)}


def _is_loopback(host: str) -> bool:
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def make_server(chat_handler=None, *, host: str = "127.0.0.1",
                port: int = DEFAULT_PORT, allow_lan: bool = False,
                store: CentralStore | None = None,
                db_path: str | Path = "data/eve-central.db",
                certfile: str | None = None, keyfile: str | None = None,
                max_body_bytes: int = MAX_BODY_BYTES,
                rate_limit_per_minute: int = 60,
                pair_rate_limit_per_minute: int = 5) -> ThreadingHTTPServer:
    """Build (but do not start) the central-brain HTTP server.

    LAN exposure is opt-in twice over: a non-loopback ``host`` AND
    ``allow_lan=True``. The returned server exposes ``.brain`` so the
    desktop UI can show a pairing code via
    ``server.brain.create_pairing_code()``.
    """
    if not _is_loopback(host) and not allow_lan:
        raise ValueError(
            "رفضت أفتح عقل EVE على الشبكة من غير allow_lan=True صراحة.")
    if bool(certfile) != bool(keyfile):
        raise ValueError("TLS محتاج certfile و keyfile مع بعض.")

    brain = CentralBrain(chat_handler, store=store, db_path=db_path,
                         rate_limit_per_minute=rate_limit_per_minute,
                         pair_rate_limit_per_minute=pair_rate_limit_per_minute)

    class Handler(BaseHTTPRequestHandler):
        timeout = 15  # a stalled phone must not pin a thread forever
        server_version = "EVE-Central"
        sys_version = ""

        def log_message(self, *args):  # quiet; never log tokens/bodies
            pass

        # -- plumbing --------------------------------------------------
        def _send_json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'none'")
            self.send_header("Cache-Control", "no-store")
            # Bearer-only auth, no cookies: credential-less CORS is what
            # lets the Android WebView (file://) reach the LAN address,
            # and it grants nothing to a page that lacks the token.
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers",
                             "Authorization, Content-Type, X-EVE-Timestamp")
            self.send_header("Access-Control-Allow-Methods",
                             "GET, POST, OPTIONS")
            self.end_headers()
            self.wfile.write(body)

        def _fail(self, error: ApiError) -> None:
            self._send_json({"ok": False, "error": error.code,
                             "message": error.message}, error.status)

        def _read_json(self) -> dict:
            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length) if raw_length is not None else -1
            except ValueError:
                length = -1
            if length < 0:
                raise ApiError(411, "length_required", "الطلب ناقص.")
            if length > max_body_bytes:
                raise ApiError(413, "too_large",
                               "الطلب أكبر من اللازم، ابعت رسالة أقصر.")
            content_type = (self.headers.get("Content-Type") or "").lower()
            if "application/json" not in content_type:
                raise ApiError(415, "json_required",
                               "الطلب لازم يكون JSON.")
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError, OSError):
                raise ApiError(400, "invalid_json", "الطلب وصل مش مفهوم.")
            if not isinstance(data, dict):
                raise ApiError(400, "invalid_json", "الطلب وصل مش مفهوم.")
            return data

        def _device(self) -> dict:
            header = self.headers.get("Authorization") or ""
            token = header[7:].strip() if header.lower().startswith("bearer ") \
                else None
            device = brain.authenticate(token)
            brain.require_scope(device)
            self._check_timestamp()
            return device

        def _check_timestamp(self) -> None:
            raw = self.headers.get("X-EVE-Timestamp")
            if raw is None:
                return  # dedupe+token carry replay protection
            try:
                sent_at = float(raw)
            except ValueError:
                raise ApiError(400, "invalid_timestamp", "وقت الطلب غلط.")
            if not math.isfinite(sent_at):
                # float('nan') compares False against every window
                # check — it must not slip through as "fresh".
                raise ApiError(400, "invalid_timestamp", "وقت الطلب غلط.")
            if abs(time.time() - sent_at) > TIMESTAMP_WINDOW_SECONDS:
                raise ApiError(400, "stale_request",
                               "الطلب قديم أو ساعة الموبايل مش مظبوطة.")

        # -- routes ------------------------------------------------------
        def do_OPTIONS(self) -> None:
            self._send_json({"ok": True})

        def do_GET(self) -> None:
            try:
                parsed = urlparse(self.path)
                if parsed.path == "/api/status":
                    _bi = build_info()
                    payload = {"ok": True, "version": __version__,
                               "build_sha": _bi["build_sha"],
                               "build": _bi["build"],
                               "brain": "central", "scope": CHAT_SCOPE}
                    header = self.headers.get("Authorization") or ""
                    if header.lower().startswith("bearer "):
                        device = brain.store.authenticate(header[7:].strip())
                        payload["paired"] = device is not None
                        if device:
                            payload["device_name"] = device["name"]
                    self._send_json(payload)
                elif parsed.path == "/api/history":
                    device = self._device()
                    brain.check_rate(device)
                    query = parse_qs(parsed.query)
                    conversation_id = query.get("conversation_id",
                                                ["main"])[0]
                    try:
                        limit = int(query.get("limit", ["100"])[0])
                    except ValueError:
                        limit = 100
                    self._send_json({"ok": True, **brain.history(
                        device, conversation_id, limit)})
                else:
                    raise ApiError(404, "not_found", "العنوان ده مش موجود.")
            except ApiError as error:
                self._fail(error)
            except Exception:  # never leak a stack trace to the phone
                self._fail(ApiError(500, "internal", "عطل داخلي في EVE."))

        def do_POST(self) -> None:
            try:
                path = urlparse(self.path).path
                if path == "/api/pair":
                    data = self._read_json()
                    if data.get("scopes") not in (None, [CHAT_SCOPE]):
                        raise ApiError(
                            403, "scope_denied",
                            "الموبايل بياخد صلاحية المحادثة بس.")
                    device = brain.pair(data.get("code"),
                                        data.get("device_name"),
                                        self.client_address[0])
                    self._send_json({"ok": True, **device})
                elif path == "/api/chat":
                    device = self._device()
                    brain.check_rate(device)
                    self._send_json({"ok": True,
                                     **brain.chat_one(device,
                                                      self._read_json())})
                elif path == "/api/sync":
                    device = self._device()
                    brain.check_rate(device)
                    data = self._read_json()
                    self._send_json({"ok": True,
                                     **brain.sync(device,
                                                  data.get("messages"))})
                elif path.startswith("/api/"):
                    # /api/tool, /api/exec, ... : a phone token must never
                    # reach PC command execution. Say so, don't 404-hide it.
                    self._device()
                    raise ApiError(403, "scope_denied",
                                   "الموبايل للمحادثة بس، "
                                   "مش تنفيذ أوامر على الكمبيوتر.")
                else:
                    raise ApiError(404, "not_found", "العنوان ده مش موجود.")
            except ApiError as error:
                self._fail(error)
            except Exception:
                self._fail(ApiError(500, "internal", "عطل داخلي في EVE."))

        # No other verbs exist; answer JSON instead of BaseHTTPRequestHandler HTML.
        def _method_not_allowed(self) -> None:
            self._fail(ApiError(405, "method_not_allowed",
                                "الطريقة دي مش مسموحة."))

        do_PUT = do_DELETE = do_PATCH = _method_not_allowed

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    if certfile and keyfile:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certfile, keyfile)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    server.brain = brain  # type: ignore[attr-defined]
    return server


def serve_forever(server: ThreadingHTTPServer) -> None:  # pragma: no cover
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()

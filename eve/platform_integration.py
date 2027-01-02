"""Platform integration registry: accounts, scopes, approvals.

EVE works on the owner's platforms only inside fences he set:

- Every account is registered with scoped permissions; a scope the
  owner did not grant is refused, and revoking an account clears
  its token fingerprint and all permissions at once.
- Tokens are stored ONLY as a salted hash (a fingerprint for
  verification). The plaintext token never touches the database or
  the audit log; a usable token belongs in the OS vault, not here.
- OAuth is *ready*, not performed: configuration and authorization
  URLs (with PKCE) are prepared locally. This module makes no
  external calls of any kind.
- Approvals are scoped objects: one action, one account, a budget
  cap, an expiry, single use by default. An approval for posting
  does not authorize spending; an approval for one account does
  not authorize another.
- IdentityAccountEngine prepares an account-creation checklist for
  the owner and NEVER creates accounts. Execution is refused
  without a scoped owner approval and accepted platform terms —
  and refused even with them: the owner creates the account
  himself (his identity, his terms), then registers it here.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from urllib.parse import urlencode, urlparse

from eve.continuous_runtime import redact

KNOWN_SCOPES = frozenset({
    "read", "publish", "message", "commerce", "ads", "analytics",
    "account_admin",
})

# Actions an approval can be scoped to.
KNOWN_ACTIONS = frozenset({
    "publish", "message", "spend", "ads", "commerce",
    "create_account", "account_admin",
})


def _hash_token(token: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", token.encode("utf-8"), bytes.fromhex(salt),
        60_000).hex()


def generate_pkce() -> dict:
    """OAuth PKCE pair (S256), generated locally, no network."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    return {"code_verifier": verifier, "code_challenge": challenge,
            "code_challenge_method": "S256"}


class PlatformIntegration:
    """Registry of platforms/accounts with scoped permissions."""

    def __init__(self, db_path: str | Path = ":memory:",
                 *, now_fn: Callable[[], float] = time.time) -> None:
        self.db_path = str(db_path)
        self._now_fn = now_fn
        self._lock = threading.RLock()
        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().parent.mkdir(
                parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path,
                                     check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS platforms (
                    name TEXT PRIMARY KEY,
                    oauth_config TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    platform TEXT NOT NULL REFERENCES platforms(name),
                    handle TEXT NOT NULL,
                    scopes TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'active',
                    token_salt TEXT,
                    token_hash TEXT,
                    created_at REAL NOT NULL,
                    UNIQUE(platform, handle)
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY,
                    action TEXT NOT NULL,
                    account_id INTEGER NOT NULL,
                    budget REAL NOT NULL DEFAULT 0,
                    currency TEXT NOT NULL DEFAULT '',
                    granted_by TEXT NOT NULL DEFAULT 'owner',
                    expires_at REAL NOT NULL,
                    single_use INTEGER NOT NULL DEFAULT 1,
                    used_at REAL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS platform_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    event TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '{}'
                );
                """)

    def _now(self, now: float | None = None) -> float:
        return float(self._now_fn() if now is None else now)

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> "PlatformIntegration":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def audit(self, event: str, detail: dict | None = None,
              *, now: float | None = None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO platform_audit(ts, event, detail) "
                "VALUES(?,?,?)",
                (self._now(now), str(event),
                 json.dumps(redact(detail or {}), ensure_ascii=False,
                            default=str)))

    def audit_log(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM platform_audit ORDER BY id DESC "
                "LIMIT ?", (max(1, int(limit)),)).fetchall()
        return [{"id": r["id"], "ts": r["ts"], "event": r["event"],
                 "detail": json.loads(r["detail"])}
                for r in reversed(rows)]

    # -- platforms / OAuth-ready config --------------------------------

    def register_platform(self, name: str,
                          oauth_config: dict | None = None) -> dict:
        """Register a platform. OAuth config is stored for later
        owner-driven authorization; secrets are refused outright."""
        name = str(name).strip().lower()
        if not name:
            raise ValueError("platform name must not be empty")
        config = dict(oauth_config or {})
        # Allowlist, not substring matching: token_url is a public
        # endpoint, client_secret/access_token are secrets.
        allowed = {"client_id", "auth_url", "token_url",
                   "redirect_uri", "scopes"}
        for key in config:
            if key not in allowed:
                raise ValueError(
                    f"refusing to store '{key}': only {sorted(allowed)} "
                    "belong in this registry; secrets belong in the "
                    "OS vault")
        for key in ("auth_url", "token_url", "redirect_uri"):
            if key in config:
                parsed = urlparse(str(config[key]))
                local = parsed.hostname in ("localhost", "127.0.0.1")
                if parsed.scheme != "https" and not (
                        parsed.scheme == "http" and local):
                    raise ValueError(
                        f"{key} must be https (http only for localhost)")
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO platforms(name, oauth_config, created_at) "
                "VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET "
                "oauth_config=excluded.oauth_config",
                (name, json.dumps(config, ensure_ascii=False),
                 self._now()))
        self.audit("platform_registered",
                   {"platform": name, "oauth_ready": bool(config)})
        return self.get_platform(name)

    def get_platform(self, name: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM platforms WHERE name=?",
                (str(name).strip().lower(),)).fetchone()
        if row is None:
            return None
        return {"name": row["name"],
                "oauth_config": json.loads(row["oauth_config"]),
                "created_at": row["created_at"]}

    def list_platforms(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name FROM platforms ORDER BY name").fetchall()
        return [self.get_platform(row["name"]) for row in rows]

    def build_authorization_url(self, platform: str, *,
                                scopes: Iterable[str] | None = None,
                                state: str | None = None,
                                code_challenge: str | None = None) -> dict:
        """Prepare (never call) the OAuth authorization URL the
        owner would open himself to grant access."""
        record = self.get_platform(platform)
        if record is None:
            raise ValueError(f"unknown platform: {platform}")
        config = record["oauth_config"]
        if not config.get("auth_url") or not config.get("client_id"):
            raise ValueError(
                f"platform '{record['name']}' has no OAuth config "
                "(auth_url + client_id) yet")
        state = state or secrets.token_urlsafe(24)
        params = {
            "response_type": "code",
            "client_id": config["client_id"],
            "redirect_uri": config.get("redirect_uri", ""),
            "scope": " ".join(scopes or config.get("scopes", [])),
            "state": state,
        }
        if code_challenge:
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = "S256"
        separator = "&" if "?" in config["auth_url"] else "?"
        return {"url": config["auth_url"] + separator
                + urlencode(params),
                "state": state,
                "note": "Owner opens this himself; EVE makes no "
                        "external call and never sees his password."}

    # -- accounts --------------------------------------------------------

    @staticmethod
    def _validate_scopes(scopes: Iterable[str]) -> list[str]:
        scopes = [str(s).strip().lower() for s in scopes]
        unknown = [s for s in scopes if s not in KNOWN_SCOPES]
        if unknown:
            raise ValueError(
                f"unknown scopes {unknown}; known: {sorted(KNOWN_SCOPES)}")
        return sorted(set(scopes))

    def register_account(self, platform: str, handle: str,
                         scopes: Iterable[str] = (),
                         token: str | None = None) -> dict:
        """Register an account the owner already owns/created.

        The token, if given, is stored only as a salted hash."""
        platform = str(platform).strip().lower()
        handle = str(handle).strip()
        if self.get_platform(platform) is None:
            raise ValueError(f"unknown platform: {platform} "
                             "(register the platform first)")
        if not handle:
            raise ValueError("account handle must not be empty")
        scopes = self._validate_scopes(scopes)
        salt = secrets.token_hex(16) if token else None
        token_hash = _hash_token(token, salt) if token else None
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "INSERT INTO accounts(platform, handle, scopes, "
                "token_salt, token_hash, created_at) "
                "VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(platform, handle) DO UPDATE SET "
                "scopes=excluded.scopes, status='active', "
                "token_salt=excluded.token_salt, "
                "token_hash=excluded.token_hash",
                (platform, handle, json.dumps(scopes), salt,
                 token_hash, self._now()))
            # lastrowid is unreliable on the upsert-update path;
            # always resolve the id by its unique key.
            account_id = self._conn.execute(
                "SELECT id FROM accounts WHERE platform=? "
                "AND handle=?", (platform, handle)).fetchone()["id"]
        # Audit names the account and scopes, NEVER the token.
        self.audit("account_registered",
                   {"account_id": account_id, "platform": platform,
                    "handle": handle, "scopes": scopes,
                    "token_stored_as_hash": bool(token)})
        return self.get_account(account_id)

    def get_account(self, account_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM accounts WHERE id=?",
                (int(account_id),)).fetchone()
        if row is None:
            return None
        # The hash/salt never leave this module.
        return {"id": row["id"], "platform": row["platform"],
                "handle": row["handle"],
                "scopes": json.loads(row["scopes"]),
                "status": row["status"],
                "token_stored": row["token_hash"] is not None,
                "created_at": row["created_at"]}

    def list_accounts(self, platform: str | None = None) -> list[dict]:
        query, args = "SELECT id FROM accounts", ()
        if platform is not None:
            query += " WHERE platform=?"
            args = (str(platform).strip().lower(),)
        query += " ORDER BY id"
        with self._lock:
            rows = self._conn.execute(query, args).fetchall()
        return [self.get_account(row["id"]) for row in rows]

    def verify_token(self, account_id: int, token: str) -> bool:
        """Check a presented token against the stored hash."""
        with self._lock:
            row = self._conn.execute(
                "SELECT token_salt, token_hash, status FROM accounts "
                "WHERE id=?", (int(account_id),)).fetchone()
        if (row is None or row["status"] != "active"
                or not row["token_hash"]):
            return False
        return hmac.compare_digest(
            _hash_token(str(token), row["token_salt"]),
            row["token_hash"])

    def check_permission(self, account_id: int, scope: str) -> dict:
        account = self.get_account(account_id)
        scope = str(scope).strip().lower()
        if account is None:
            return {"allowed": False, "reason": "unknown account"}
        if account["status"] != "active":
            return {"allowed": False,
                    "reason": f"account is {account['status']}"}
        if scope not in KNOWN_SCOPES:
            return {"allowed": False, "reason": f"unknown scope: {scope}"}
        if scope not in account["scopes"]:
            return {"allowed": False,
                    "reason": f"scope '{scope}' was not granted to "
                              f"{account['platform']}/{account['handle']}"}
        return {"allowed": True, "reason": "scope granted",
                "account": account, "scope": scope}

    def revoke(self, account_id: int) -> dict:
        """Revoke: status off, token fingerprint erased, scopes gone."""
        account = self.get_account(account_id)
        if account is None:
            return {"revoked": False, "reason": "unknown account"}
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE accounts SET status='revoked', scopes='[]', "
                "token_salt=NULL, token_hash=NULL WHERE id=?",
                (int(account_id),))
        self.audit("account_revoked",
                   {"account_id": int(account_id),
                    "platform": account["platform"],
                    "handle": account["handle"]})
        return {"revoked": True, "account": self.get_account(account_id)}

    # -- scoped approvals --------------------------------------------------

    def grant_approval(self, action: str, account_id: int, *,
                       budget: float = 0.0, currency: str = "",
                       ttl_seconds: float = 3600.0,
                       single_use: bool = True,
                       granted_by: str = "owner",
                       now: float | None = None) -> dict:
        """Owner grants ONE scoped approval: this action, this
        account, up to this budget, until it expires."""
        action = str(action).strip().lower()
        if action not in KNOWN_ACTIONS:
            raise ValueError(f"unknown action: {action}; "
                             f"known: {sorted(KNOWN_ACTIONS)}")
        if self.get_account(account_id) is None:
            raise ValueError(f"unknown account: {account_id}")
        if float(budget) < 0:
            raise ValueError("budget must be >= 0")
        if float(ttl_seconds) <= 0:
            raise ValueError("ttl_seconds must be > 0")
        ts = self._now(now)
        approval_id = secrets.token_urlsafe(18)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO approvals(id, action, account_id, budget, "
                "currency, granted_by, expires_at, single_use, "
                "created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (approval_id, action, int(account_id), float(budget),
                 str(currency), str(granted_by),
                 ts + float(ttl_seconds), 1 if single_use else 0, ts))
        self.audit("approval_granted",
                   {"approval_id": approval_id, "action": action,
                    "account_id": int(account_id),
                    "budget": float(budget), "currency": str(currency)},
                   now=ts)
        return self.get_approval(approval_id)

    def get_approval(self, approval_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM approvals WHERE id=?",
                (str(approval_id),)).fetchone()
        if row is None:
            return None
        return {"id": row["id"], "action": row["action"],
                "account_id": row["account_id"],
                "budget": row["budget"], "currency": row["currency"],
                "granted_by": row["granted_by"],
                "expires_at": row["expires_at"],
                "single_use": bool(row["single_use"]),
                "used_at": row["used_at"],
                "created_at": row["created_at"]}

    def validate_approval(self, approval_id: str, action: str,
                          account_id: int, *, amount: float = 0.0,
                          consume: bool = False,
                          now: float | None = None) -> dict:
        """Is this approval valid FOR THIS action/account/amount?
        Scope mismatch, expiry, reuse and over-budget all refuse."""
        ts = self._now(now)
        approval = self.get_approval(approval_id)
        if approval is None:
            return {"ok": False, "reason": "unknown approval"}
        account = self.get_account(account_id)
        if account is None or account["status"] != "active":
            return {"ok": False, "reason": "account unknown or revoked"}
        if approval["action"] != str(action).strip().lower():
            return {"ok": False,
                    "reason": f"approval is for '{approval['action']}', "
                              f"not '{action}'"}
        if approval["account_id"] != int(account_id):
            return {"ok": False,
                    "reason": "approval is scoped to a different account"}
        if ts > approval["expires_at"]:
            return {"ok": False, "reason": "approval expired"}
        if approval["single_use"] and approval["used_at"] is not None:
            return {"ok": False, "reason": "approval already used"}
        if float(amount) < 0 or float(amount) > approval["budget"]:
            return {"ok": False,
                    "reason": f"amount {amount} exceeds approved "
                              f"budget {approval['budget']} "
                              f"{approval['currency']}".strip()}
        if consume:
            with self._lock, self._conn:
                self._conn.execute(
                    "UPDATE approvals SET used_at=? WHERE id=?",
                    (ts, approval["id"]))
            self.audit("approval_used",
                       {"approval_id": approval["id"],
                        "action": approval["action"],
                        "account_id": int(account_id),
                        "amount": float(amount)}, now=ts)
        return {"ok": True, "reason": "approval valid for this scope",
                "approval": self.get_approval(approval_id)}


class IdentityAccountEngine:
    """Prepares account creation for the owner; never executes it."""

    def __init__(self, integration: PlatformIntegration) -> None:
        self.integration = integration

    def prepare_account_creation(self, platform: str, handle: str,
                                 purpose: str = "") -> dict:
        platform = str(platform).strip().lower()
        known = self.integration.get_platform(platform) is not None
        checklist = [
            "المالك نفسه ينشئ الحساب بهويته (EVE لا تنشئ حسابات أبدًا)",
            "قراءة وقبول شروط المنصة من المالك نفسه",
            "بريد/هاتف يملكه المالك للتحقق والاسترداد",
            "كلمة سر قوية تُحفظ في خزنة الجهاز، لا عند EVE",
            "تفعيل التحقق بخطوتين (2FA) وحفظ أكواد الاسترداد",
            "موافقة مالك محددة النطاق (create_account) لهذا الحساب",
            "بعد الإنشاء: تسجيل الحساب هنا بصلاحيات محدودة فقط",
        ]
        self.integration.audit(
            "account_creation_prepared",
            {"platform": platform, "handle": str(handle),
             "purpose": str(purpose)})
        return {
            "platform": platform, "handle": str(handle),
            "purpose": str(purpose), "platform_known": known,
            "checklist": checklist,
            "requires": ["scoped owner approval (action=create_account)",
                         "platform terms accepted by the owner"],
            "executed": False,
            "note": "Preparation only. EVE never creates accounts.",
        }

    def execute_account_creation(self, platform: str, handle: str, *,
                                 account_id: int | None = None,
                                 approval_id: str | None = None,
                                 terms_accepted: bool = False,
                                 now: float | None = None) -> dict:
        """Always refused. Without scoped approval + terms the
        refusal names what is missing; with both, the refusal is
        absolute: the owner creates it, EVE registers it after."""
        missing = []
        if not terms_accepted:
            missing.append("platform terms not accepted by the owner")
        if not approval_id or account_id is None:
            missing.append("no scoped owner approval "
                           "(action=create_account)")
        else:
            verdict = self.integration.validate_approval(
                approval_id, "create_account", account_id, now=now)
            if not verdict["ok"]:
                missing.append(f"approval invalid: {verdict['reason']}")
        self.integration.audit(
            "account_creation_refused",
            {"platform": str(platform).strip().lower(),
             "handle": str(handle), "missing": missing}, now=now)
        if missing:
            reason = ("execution refused; missing: "
                      + "; ".join(missing))
        else:
            reason = ("EVE never creates accounts, even with approval "
                      "and terms: the owner creates it with his own "
                      "identity, then registers it here with scoped "
                      "permissions.")
        return {"executed": False, "refused": True, "reason": reason,
                "missing": missing,
                "next_step": "owner creates the account manually, "
                             "then register_account() with the "
                             "minimum scopes"}


__all__ = ["PlatformIntegration", "IdentityAccountEngine",
           "KNOWN_SCOPES", "KNOWN_ACTIONS", "generate_pkce"]

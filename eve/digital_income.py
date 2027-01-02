"""Digital income operator: content, affiliate, remote services.

Housein delegates; EVE operates. She plans channels and content,
tracks affiliate offers and service clients, and keeps every
money/identity/contract step behind the owner's approval.
Lawful routes only, platform terms and ad disclosure included.
No income is promised; simulation shows probabilities, not dreams.
"""

from __future__ import annotations

import math
import random
import re
import sqlite3
from urllib.parse import urlparse
import threading
import time
from pathlib import Path


def channel_plan(niche: str, platform: str = "youtube") -> dict:
    return {
        "niche": niche, "platform": platform,
        "pillars": [
            f"تعليم مبسط في {niche}",
            f"حل مشاكل حقيقية في {niche}",
            f"مراجعات صادقة لمنتجات وخدمات {niche}",
        ],
        "cadence": "3 منشورات أسبوعيًا بانتظام، أهم من الكمية",
        "monetization": [
            "عمولات تسويق بالروابط مع الإفصاح",
            "خدمات عن بعد للمتابعين",
            "منتجات رقمية لاحقًا بعد بناء الجمهور",
        ],
        "note": "الدخل بيتبني بجمهور وثقة ووقت، مش بييجي فوري.",
    }


def content_calendar(niche: str, days: int = 7) -> list[dict]:
    days = max(0, min(366, int(days)))  # hostile sizes stay bounded
    niche = niche[:200]
    hooks = [
        "أكبر غلطة بيقع فيها المبتدئ",
        "ازاي تبدأ من الصفر خطوة خطوة",
        "أداة مجانية هتوفر عليك وقت",
        "سؤال متكرر وإجابته الصريحة",
        "تجربة حقيقية ونتيجتها بالأرقام",
        "مقارنة صادقة بين اختيارين",
        "ملخص الأسبوع وخطة اللي جاي",
    ]
    days = max(0, min(int(days), 366))
    return [{"day": day + 1, "topic": f"{hooks[day % len(hooks)]} في {niche}",
             "disclosure": "لو فيه رابط عمولة، اكتب إنه إعلان/عمولة بوضوح"}
            for day in range(days)]


def simulate_channel(months: int = 6, posts_per_week: int = 3,
                     seed: int = 42) -> dict:
    """Honest probability picture for a new content channel."""
    months = max(0, min(120, int(months)))
    posts_per_week = max(0, min(21, int(posts_per_week)))
    months = max(0, min(int(months), 120))
    posts_per_week = max(0, min(int(posts_per_week), 50))
    rng = random.Random(seed)
    outcomes = []
    for _ in range(4000):
        audience = 0.0
        income = 0.0
        growth = rng.gauss(0.08, 0.12)  # most channels grow slowly
        for _month in range(months):
            audience = max(0.0, audience * (1 + growth)
                           + posts_per_week * 4 * rng.gauss(15, 25))
            income += max(0.0, audience * rng.gauss(0.002, 0.004))
        outcomes.append(income)
    outcomes.sort()
    median = outcomes[len(outcomes) // 2]
    good = outcomes[int(len(outcomes) * 0.9)]
    return {
        "months": months, "median_income": round(median, 2),
        "good_case_income": round(good, 2),
        "verdict": "بصراحة: أغلب القنوات الجديدة دخلها قليل في أول "
                   "شهور. الاستمرارية والمجال الصح هما اللي بيفرقوا، "
                   "ومفيش ضمان.",
    }


class IncomeOperator:
    """Affiliate offers + service clients + delegation registry."""

    def __init__(self, db_path: str = ":memory:"):
        self._lock = threading.Lock()
        try:
            self._conn = self._connect(db_path)
        except sqlite3.DatabaseError:
            if db_path == ":memory:" or not Path(db_path).exists():
                raise
            # Corrupted file: set it aside (never delete), start fresh.
            Path(db_path).rename(
                Path(f"{db_path}.corrupt-{int(time.time())}"))
            self._conn = self._connect(db_path)

    @staticmethod
    def _connect(db_path: str) -> sqlite3.Connection:
        conn = sqlite3.connect(db_path, check_same_thread=False,
                               timeout=10)
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS offers (
                id INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT,
                product TEXT, commission_rate REAL, link TEXT,
                status TEXT DEFAULT 'active');
            CREATE TABLE IF NOT EXISTS clients (
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT,
                service TEXT, price REAL, status TEXT DEFAULT 'lead');
            CREATE TABLE IF NOT EXISTS delegation (
                scope TEXT PRIMARY KEY, granted INTEGER, note TEXT);
            """)
        conn.commit()
        return conn

    def add_offer(self, company: str, product: str,
                  commission_rate: float, link: str) -> int:
        with self._lock:
            return self._add_offer(company, product, commission_rate, link)

    def close(self) -> None:
        self._conn.close()

    def _add_offer(self, company, product, commission_rate, link) -> int:
        if not str(company).strip() or not str(product).strip():
            raise ValueError("an offer needs a company and a product")
        if not math.isfinite(commission_rate) or not 0 <= commission_rate <= 1:
            raise ValueError("commission_rate must be between 0 and 1")
        scheme = urlparse(str(link).strip()).scheme.lower() if link else ""
        if scheme and scheme not in ("http", "https"):
            # Stored links get opened later; javascript:/data:/file:
            # must never enter the pipeline. Bare text stays allowed.
            raise ValueError("offer link scheme must be http/https")
        cursor = self._conn.execute(
            "INSERT INTO offers (company, product, commission_rate, link) "
            "VALUES (?, ?, ?, ?)", (company, product, commission_rate, link))
        self._conn.commit()
        return int(cursor.lastrowid)

    def add_client(self, name: str, service: str, price: float) -> int:
        with self._lock:
            return self._add_client(name, service, price)

    def _add_client(self, name, service, price) -> int:
        if not str(name).strip() or not str(service).strip():
            raise ValueError("a client needs a name and a service")
        if not math.isfinite(price) or price < 0:
            raise ValueError("client price must be a finite number >= 0")
        cursor = self._conn.execute(
            "INSERT INTO clients (name, service, price) VALUES (?, ?, ?)",
            (name, service, price))
        self._conn.commit()
        return int(cursor.lastrowid)

    def grant(self, scope: str, note: str = "") -> dict:
        """Owner delegation; money/identity/contracts never delegable
        past approval, whatever is granted here."""
        # Normalize so " SPEND-MONEY " cannot slip past the gate.
        normalized = re.sub(r"[\s\-]+", "_", scope.strip().lower())
        if normalized in ("spend_money", "sign_contracts", "identity",
                          "money", "contracts", "publish_as_owner"):
            return {"error": f"'{scope}' ما يتفوضش تنفيذًا؛ "
                             "موافقتك مطلوبة في كل مرة."}
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO delegation VALUES (?, 1, ?)",
                (normalized, note))
            self._conn.commit()
        return {"granted": normalized}

    def pipeline(self) -> dict:
        with self._lock:
            return self._pipeline()

    def _pipeline(self) -> dict:
        offers = self._conn.execute(
            "SELECT COUNT(*) AS n FROM offers WHERE status='active'"
        ).fetchone()["n"]
        clients = self._conn.execute(
            "SELECT status, COUNT(*) AS n, SUM(price) AS total "
            "FROM clients GROUP BY status").fetchall()
        return {"active_offers": offers,
                "clients": [dict(row) for row in clients]}


def compliance_checklist() -> list[str]:
    return [
        "حسابات المنصات باسمك وبهويتك الحقيقية",
        "الإفصاح الواضح عن أي إعلان أو رابط عمولة",
        "احترام شروط كل منصة، من غير سبام أو حسابات وهمية",
        "بيانات ضريبية وحساب استلام أرباح باسمك",
        "موافقتك قبل أي صرف أو عقد أو التزام مالي",
        "محتوى أصلي، من غير نسخ أو انتهاك حقوق",
    ]

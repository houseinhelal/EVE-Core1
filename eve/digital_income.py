"""Digital income operator: content, affiliate, remote services.

Housein delegates; EVE operates. She plans channels and content,
tracks affiliate offers and service clients, and keeps every
money/identity/contract step behind the owner's approval.
Lawful routes only, platform terms and ad disclosure included.
No income is promised; simulation shows probabilities, not dreams.
"""

from __future__ import annotations

import random
import sqlite3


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
    hooks = [
        "أكبر غلطة بيقع فيها المبتدئ",
        "ازاي تبدأ من الصفر خطوة خطوة",
        "أداة مجانية هتوفر عليك وقت",
        "سؤال متكرر وإجابته الصريحة",
        "تجربة حقيقية ونتيجتها بالأرقام",
        "مقارنة صادقة بين اختيارين",
        "ملخص الأسبوع وخطة اللي جاي",
    ]
    return [{"day": day + 1, "topic": f"{hooks[day % len(hooks)]} في {niche}",
             "disclosure": "لو فيه رابط عمولة، اكتب إنه إعلان/عمولة بوضوح"}
            for day in range(days)]


def simulate_channel(months: int = 6, posts_per_week: int = 3,
                     seed: int = 42) -> dict:
    """Honest probability picture for a new content channel."""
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
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(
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
        self._conn.commit()

    def add_offer(self, company: str, product: str,
                  commission_rate: float, link: str) -> int:
        cursor = self._conn.execute(
            "INSERT INTO offers (company, product, commission_rate, link) "
            "VALUES (?, ?, ?, ?)", (company, product, commission_rate, link))
        self._conn.commit()
        return int(cursor.lastrowid)

    def add_client(self, name: str, service: str, price: float) -> int:
        cursor = self._conn.execute(
            "INSERT INTO clients (name, service, price) VALUES (?, ?, ?)",
            (name, service, price))
        self._conn.commit()
        return int(cursor.lastrowid)

    def grant(self, scope: str, note: str = "") -> dict:
        """Owner delegation; money/identity/contracts never delegable
        past approval, whatever is granted here."""
        if scope in ("spend_money", "sign_contracts", "identity"):
            return {"error": f"'{scope}' ما يتفوضش تنفيذًا؛ "
                             "موافقتك مطلوبة في كل مرة."}
        self._conn.execute(
            "INSERT OR REPLACE INTO delegation VALUES (?, 1, ?)",
            (scope, note))
        self._conn.commit()
        return {"granted": scope}

    def pipeline(self) -> dict:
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

"""Tool Creation Engine: detect a missing capability, build the tool.

The full loop, each stage recorded and none taken on trust::

    detect missing capability   (skill_factory.analyze_need +
                                 Arabic token overlap + SelfModel)
      -> design                 (validated spec, no permissions)
      -> generate code          (deterministic EVE templates, or an
                                 injected code generator / caller code)
      -> sandbox test           (AST safety scan first, then an
                                 isolated subprocess in a temp dir)
      -> measure                (benchmark cases in a subprocess;
                                 accuracy dominates the score)
      -> repair loop            (bounded; deterministic fixes, then
                                 the generator again with the failure
                                 as feedback — never unbounded)
      -> register in library    (SkillFactory versioned files +
                                 SQLite registry + JSON mirror, all
                                 under the data directory)
      -> auto-use dispatch      (active tools run in an isolated
                                 subprocess, JSON in/out, timeout)
      -> version / replace      (a new version replaces the active
                                 one only when measurably better,
                                 via SkillFactory.compare)

Governance, inherited from the Skill Factory and not weakened here:
generated code is never imported into EVE's own process; it is
safety-scanned before anything is written and only ever runs in an
isolated subprocess (``python -I``, minimal environment, timeout).
That is process isolation, not an OS security sandbox — which is why
activation still needs approval: ``approved=True`` means the owner
explicitly asked for this tool (the conversation wiring passes it
only for an explicit "اصنع أداة…" request, for a pure-computation
tool with no permissions).  Without it the tool is registered and
tested but *not* active, and dispatch refuses it honestly.

Honest limit on generation: offline, EVE can generate the
deterministic pure-computation templates below (counting, averages,
conversions, text transforms…).  For anything else she needs an
injected ``code_generator`` (e.g. a local model) or caller-supplied
code; without one the loop stops at a recorded design + gap and says
so — it never fabricates a tool it cannot write and test.

Links: ``eve.skill_factory`` (need analysis, safety scan, versioned
library, benchmark, compare/replace, rollback), ``eve.self_model``
(capability registration/lookup), ``eve.research`` (provenance
records can be attached at registration), ``eve.self_dev`` (a
registered tool can be proposed as a governed ``eve/<name>.py``
draft — proposal only, never applied here).

Standard library only; no network in this module.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from eve.commands import normalize_arabic
from eve.skill_factory import SkillFactory, analyze_need, safety_scan

MAX_REPAIRS_DEFAULT = 3
_SANDBOX_TIMEOUT = 10.0
_DISPATCH_TIMEOUT = 10.0
_MAX_OUTPUT_CHARS = 65_536
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slug(capability: str) -> str:
    ascii_words = re.findall(r"[a-z0-9]+", str(capability).lower())
    slug = "_".join(ascii_words)[:48].strip("_")
    if slug and slug[0].isalpha():
        return slug
    digest = hashlib.sha256(
        str(capability).encode("utf-8")).hexdigest()[:8]
    return f"tool_{digest}"


def _tokens(text: object) -> set[str]:
    """Arabic+Latin word tokens for capability matching."""
    norm = normalize_arabic(str(text or ""))
    return {w for w in re.findall(r"[^\W_]+", norm, re.UNICODE)
            if len(w) > 1}


# ---------------------------------------------------------------------------
# Deterministic templates: pure computation EVE can really generate
# offline.  Convention: every tool defines run(*args, **kwargs) with a
# JSON-serializable result, plus a named function for readability.
# ---------------------------------------------------------------------------

def _template(name, capability_en, keywords, description, code,
              test_code, cases, inputs, outputs):
    return {"name": name, "capability_en": capability_en,
            "keywords": keywords, "description": description,
            "code": code, "test_code": test_code, "cases": cases,
            "inputs": inputs, "outputs": outputs}


_TEMPLATES = [
    _template(
        "word_count", "count words in text",
        ("عد الكلمات", "عدد الكلمات", "word count", "count words"),
        "Count the words in a text.",
        '"""Count words in text (EVE-generated)."""\n\n\n'
        "def word_count(text):\n"
        "    return len(str(text).split())\n\n\n"
        "def run(text=\"\"):\n"
        "    return word_count(text)\n",
        "import unittest\nfrom skill import run, word_count\n\n\n"
        "class TestWordCount(unittest.TestCase):\n"
        "    def test_counts(self):\n"
        "        self.assertEqual(word_count('one two three'), 3)\n"
        "        self.assertEqual(run(''), 0)\n"
        "        self.assertEqual(run('كلمة واحدة'), 2)\n",
        [{"name": "three", "function": "run", "args": ["one two three"],
          "expected": 3},
         {"name": "empty", "function": "run", "args": [""], "expected": 0}],
        [{"name": "text", "type": "string"}],
        [{"name": "count", "type": "integer"}]),
    _template(
        "char_count", "count characters in text",
        ("عد الحروف", "عدد الحروف", "char count", "count characters",
         "character count"),
        "Count the characters in a text.",
        '"""Count characters in text (EVE-generated)."""\n\n\n'
        "def char_count(text):\n"
        "    return len(str(text))\n\n\n"
        "def run(text=\"\"):\n"
        "    return char_count(text)\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestCharCount(unittest.TestCase):\n"
        "    def test_counts(self):\n"
        "        self.assertEqual(run('abc'), 3)\n"
        "        self.assertEqual(run(''), 0)\n",
        [{"name": "abc", "function": "run", "args": ["abc"],
          "expected": 3}],
        [{"name": "text", "type": "string"}],
        [{"name": "count", "type": "integer"}]),
    _template(
        "average_numbers", "average of numbers",
        ("متوسط الارقام", "متوسط الأرقام", "احسب المتوسط", "المتوسط",
         "average", "mean of"),
        "Arithmetic mean of a list of numbers.",
        '"""Average of numbers (EVE-generated)."""\n\n\n'
        "def average_numbers(numbers):\n"
        "    values = [float(n) for n in numbers]\n"
        "    if not values:\n"
        "        raise ValueError('no numbers given')\n"
        "    return sum(values) / len(values)\n\n\n"
        "def run(numbers=None, *rest):\n"
        "    if rest:\n"
        "        numbers = [numbers, *rest]\n"
        "    return average_numbers(numbers or [])\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestAverage(unittest.TestCase):\n"
        "    def test_average(self):\n"
        "        self.assertEqual(run([2, 4, 6]), 4.0)\n"
        "        self.assertEqual(run(1, 3), 2.0)\n"
        "    def test_empty_refused(self):\n"
        "        with self.assertRaises(ValueError):\n"
        "            run([])\n",
        [{"name": "even", "function": "run", "args": [[2, 4, 6]],
          "expected": 4.0},
         {"name": "pair", "function": "run", "args": [[1, 3]],
          "expected": 2.0}],
        [{"name": "numbers", "type": "array"}],
        [{"name": "average", "type": "number"}]),
    _template(
        "sum_numbers", "sum of numbers",
        ("مجموع الارقام", "مجموع الأرقام", "اجمع الارقام", "sum numbers",
         "sum of numbers"),
        "Sum of a list of numbers.",
        '"""Sum of numbers (EVE-generated)."""\n\n\n'
        "def sum_numbers(numbers):\n"
        "    return sum(float(n) for n in numbers)\n\n\n"
        "def run(numbers=None, *rest):\n"
        "    if rest:\n"
        "        numbers = [numbers, *rest]\n"
        "    return sum_numbers(numbers or [])\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestSum(unittest.TestCase):\n"
        "    def test_sum(self):\n"
        "        self.assertEqual(run([1, 2, 3]), 6.0)\n"
        "        self.assertEqual(run([]), 0.0)\n",
        [{"name": "basic", "function": "run", "args": [[1, 2, 3]],
          "expected": 6.0}],
        [{"name": "numbers", "type": "array"}],
        [{"name": "total", "type": "number"}]),
    _template(
        "percentage", "percentage of a whole",
        ("نسبه مئويه", "نسبة مئوية", "احسب النسبه", "percentage",
         "percent of"),
        "What percentage one number is of another.",
        '"""Percentage (EVE-generated)."""\n\n\n'
        "def percentage(part, whole):\n"
        "    if float(whole) == 0:\n"
        "        raise ValueError('whole must not be zero')\n"
        "    return float(part) / float(whole) * 100.0\n\n\n"
        "def run(part=0, whole=0):\n"
        "    return percentage(part, whole)\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestPercentage(unittest.TestCase):\n"
        "    def test_percentage(self):\n"
        "        self.assertEqual(run(25, 200), 12.5)\n"
        "    def test_zero_refused(self):\n"
        "        with self.assertRaises(ValueError):\n"
        "            run(1, 0)\n",
        [{"name": "quarter", "function": "run", "args": [25, 200],
          "expected": 12.5}],
        [{"name": "part", "type": "number"},
         {"name": "whole", "type": "number"}],
        [{"name": "percent", "type": "number"}]),
    _template(
        "celsius_to_fahrenheit", "convert celsius to fahrenheit",
        ("تحويل الحراره", "تحويل الحرارة", "celsius", "fahrenheit",
         "درجه الحراره لفهرنهايت"),
        "Convert a temperature from Celsius to Fahrenheit.",
        '"""Celsius to Fahrenheit (EVE-generated)."""\n\n\n'
        "def celsius_to_fahrenheit(celsius):\n"
        "    return float(celsius) * 9.0 / 5.0 + 32.0\n\n\n"
        "def run(celsius=0):\n"
        "    return celsius_to_fahrenheit(celsius)\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestCelsius(unittest.TestCase):\n"
        "    def test_convert(self):\n"
        "        self.assertEqual(run(0), 32.0)\n"
        "        self.assertEqual(run(100), 212.0)\n",
        [{"name": "freezing", "function": "run", "args": [0],
          "expected": 32.0},
         {"name": "boiling", "function": "run", "args": [100],
          "expected": 212.0}],
        [{"name": "celsius", "type": "number"}],
        [{"name": "fahrenheit", "type": "number"}]),
    _template(
        "km_to_miles", "convert kilometres to miles",
        ("كيلومتر لميل", "كيلومتر الى ميل", "km to miles",
         "kilometres to miles", "kilometers to miles"),
        "Convert kilometres to miles.",
        '"""Kilometres to miles (EVE-generated)."""\n\n\n'
        "def km_to_miles(km):\n"
        "    return float(km) * 0.621371192237334\n\n\n"
        "def run(km=0):\n"
        "    return km_to_miles(km)\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestKmToMiles(unittest.TestCase):\n"
        "    def test_convert(self):\n"
        "        self.assertAlmostEqual(run(1), 0.621371192237334)\n"
        "        self.assertEqual(run(0), 0.0)\n",
        [{"name": "one", "function": "run", "args": [0], "expected": 0.0}],
        [{"name": "km", "type": "number"}],
        [{"name": "miles", "type": "number"}]),
    _template(
        "slugify", "make a url slug from text",
        ("رابط نصي", "slug", "slugify"),
        "Turn text into a URL slug.",
        '"""Slugify text (EVE-generated)."""\n'
        "import re\n\n\n"
        "def slugify(text):\n"
        "    slug = re.sub(r'[^a-z0-9]+', '-', str(text).lower())\n"
        "    return slug.strip('-')\n\n\n"
        "def run(text=\"\"):\n"
        "    return slugify(text)\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestSlugify(unittest.TestCase):\n"
        "    def test_slug(self):\n"
        "        self.assertEqual(run('Hello World!'), 'hello-world')\n",
        [{"name": "basic", "function": "run", "args": ["Hello World!"],
          "expected": "hello-world"}],
        [{"name": "text", "type": "string"}],
        [{"name": "slug", "type": "string"}]),
    _template(
        "reverse_text", "reverse text",
        ("عكس النص", "اعكس النص", "reverse text", "reverse a string"),
        "Reverse a text string.",
        '"""Reverse text (EVE-generated)."""\n\n\n'
        "def reverse_text(text):\n"
        "    return str(text)[::-1]\n\n\n"
        "def run(text=\"\"):\n"
        "    return reverse_text(text)\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestReverse(unittest.TestCase):\n"
        "    def test_reverse(self):\n"
        "        self.assertEqual(run('abc'), 'cba')\n",
        [{"name": "abc", "function": "run", "args": ["abc"],
          "expected": "cba"}],
        [{"name": "text", "type": "string"}],
        [{"name": "reversed", "type": "string"}]),
    _template(
        "remove_duplicates", "remove duplicates from a list",
        ("ازاله التكرار", "إزالة التكرار", "شيل المكرر",
         "remove duplicates", "deduplicate"),
        "Remove duplicate items, keeping first occurrence order.",
        '"""Remove duplicates (EVE-generated)."""\n\n\n'
        "def remove_duplicates(items):\n"
        "    seen, out = set(), []\n"
        "    for item in items:\n"
        "        key = repr(item)\n"
        "        if key not in seen:\n"
        "            seen.add(key)\n"
        "            out.append(item)\n"
        "    return out\n\n\n"
        "def run(items=None):\n"
        "    return remove_duplicates(items or [])\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestDedup(unittest.TestCase):\n"
        "    def test_dedup(self):\n"
        "        self.assertEqual(run([1, 2, 2, 3, 1]), [1, 2, 3])\n",
        [{"name": "basic", "function": "run", "args": [[1, 2, 2, 3, 1]],
          "expected": [1, 2, 3]}],
        [{"name": "items", "type": "array"}],
        [{"name": "unique_items", "type": "array"}]),
    _template(
        "sort_numbers", "sort numbers",
        ("ترتيب الارقام", "رتب الارقام", "sort numbers"),
        "Sort numbers ascending.",
        '"""Sort numbers (EVE-generated)."""\n\n\n'
        "def sort_numbers(numbers):\n"
        "    return sorted(float(n) for n in numbers)\n\n\n"
        "def run(numbers=None):\n"
        "    return sort_numbers(numbers or [])\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestSort(unittest.TestCase):\n"
        "    def test_sort(self):\n"
        "        self.assertEqual(run([3, 1, 2]), [1.0, 2.0, 3.0])\n",
        [{"name": "basic", "function": "run", "args": [[3, 1, 2]],
          "expected": [1.0, 2.0, 3.0]}],
        [{"name": "numbers", "type": "array"}],
        [{"name": "sorted", "type": "array"}]),
    _template(
        "bmi", "body mass index bmi",
        ("مؤشر كتله الجسم", "مؤشر كتلة الجسم", "bmi",
         "body mass index"),
        "Body mass index from weight (kg) and height (m).",
        '"""BMI (EVE-generated)."""\n\n\n'
        "def bmi(weight_kg, height_m):\n"
        "    if float(height_m) <= 0:\n"
        "        raise ValueError('height must be positive')\n"
        "    return float(weight_kg) / (float(height_m) ** 2)\n\n\n"
        "def run(weight_kg=0, height_m=0):\n"
        "    return bmi(weight_kg, height_m)\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestBmi(unittest.TestCase):\n"
        "    def test_bmi(self):\n"
        "        self.assertAlmostEqual(run(70, 1.75), 22.857142857)\n",
        [{"name": "basic", "function": "run", "args": [50, 1],
          "expected": 50.0}],
        [{"name": "weight_kg", "type": "number"},
         {"name": "height_m", "type": "number"}],
        [{"name": "bmi", "type": "number"}]),
    _template(
        "days_between", "days between two dates",
        ("فرق الايام", "الفرق بين تاريخين", "days between"),
        "Whole days between two ISO dates (YYYY-MM-DD).",
        '"""Days between dates (EVE-generated)."""\n'
        "from datetime import date\n\n\n"
        "def days_between(start, end):\n"
        "    first = date.fromisoformat(str(start))\n"
        "    last = date.fromisoformat(str(end))\n"
        "    return abs((last - first).days)\n\n\n"
        "def run(start='', end=''):\n"
        "    return days_between(start, end)\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestDaysBetween(unittest.TestCase):\n"
        "    def test_days(self):\n"
        "        self.assertEqual(run('2027-01-01', '2027-01-11'), 10)\n",
        [{"name": "ten", "function": "run",
          "args": ["2027-01-01", "2027-01-11"], "expected": 10}],
        [{"name": "start", "type": "string"},
         {"name": "end", "type": "string"}],
        [{"name": "days", "type": "integer"}]),
    _template(
        "extract_emails", "extract email addresses from text",
        ("استخراج الايميلات", "استخرج الايميلات", "extract emails",
         "extract email"),
        "Extract email addresses from text.",
        '"""Extract emails (EVE-generated)."""\n'
        "import re\n\n"
        "_EMAIL = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+"
        "\\.[A-Za-z]{2,}')\n\n\n"
        "def extract_emails(text):\n"
        "    return _EMAIL.findall(str(text))\n\n\n"
        "def run(text=\"\"):\n"
        "    return extract_emails(text)\n",
        "import unittest\nfrom skill import run\n\n\n"
        "class TestExtractEmails(unittest.TestCase):\n"
        "    def test_extract(self):\n"
        "        self.assertEqual(run('mail a@b.com now'), ['a@b.com'])\n"
        "        self.assertEqual(run('none'), [])\n",
        [{"name": "one", "function": "run", "args": ["mail a@b.com now"],
          "expected": ["a@b.com"]}],
        [{"name": "text", "type": "string"}],
        [{"name": "emails", "type": "array"}]),
]


def match_template(capability: str) -> dict | None:
    norm = normalize_arabic(str(capability or ""))
    for template in _TEMPLATES:
        for keyword in template["keywords"]:
            if normalize_arabic(keyword) in norm:
                return template
    return None


def template_capabilities() -> list[str]:
    return [t["capability_en"] for t in _TEMPLATES]


# Trusted runner snippets executed inside the isolated subprocess.
_BENCH_RUNNER = '''\
import json, sys, time
sys.path.insert(0, ".")
import skill
payload = json.loads(open("cases.json", encoding="utf-8").read())
results = []
for case in payload["cases"]:
    fn = getattr(skill, case.get("function") or "run")
    start = time.monotonic()
    try:
        actual = fn(*case.get("args", []), **case.get("kwargs", {}))
        passed = ("expected" not in case) or actual == case["expected"]
        error = None
    except Exception as exc:
        actual, passed, error = None, False, f"{type(exc).__name__}: {exc}"
    results.append({"name": case.get("name"), "passed": passed,
                    "actual": actual, "error": error,
                    "duration_seconds": time.monotonic() - start})
print("EVE_TOOL_BENCH:" + json.dumps(results))
'''

_DISPATCH_RUNNER = '''\
import json, sys
sys.path.insert(0, ".")
import skill
payload = json.loads(open("payload.json", encoding="utf-8").read())
try:
    result = skill.run(*payload.get("args", []),
                       **payload.get("kwargs", {}))
    print("EVE_TOOL_JSON:" + json.dumps({"ok": True, "result": result}))
except Exception as exc:
    print("EVE_TOOL_JSON:" + json.dumps(
        {"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
'''


def _minimal_env() -> dict:
    env = {"PATH": os.environ.get("PATH", ""),
           "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    if sys.platform.startswith("win"):
        for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
            if key in os.environ:
                env[key] = os.environ[key]
    return env


def _run_isolated(argv: list[str], cwd: Path, timeout: float) -> dict:
    start = time.monotonic()
    try:
        proc = subprocess.run(argv, cwd=str(cwd), env=_minimal_env(),
                              capture_output=True, text=True,
                              timeout=timeout)
        return {"returncode": proc.returncode, "timed_out": False,
                "stdout": proc.stdout[-_MAX_OUTPUT_CHARS:],
                "stderr": proc.stderr[-_MAX_OUTPUT_CHARS:],
                "duration_seconds": time.monotonic() - start}
    except subprocess.TimeoutExpired as exc:
        def _text(value):
            if isinstance(value, bytes):
                return value.decode("utf-8", "replace")
            return value or ""
        return {"returncode": None, "timed_out": True,
                "stdout": _text(exc.stdout)[-_MAX_OUTPUT_CHARS:],
                "stderr": _text(exc.stderr)[-_MAX_OUTPUT_CHARS:],
                "duration_seconds": time.monotonic() - start}


class ToolLibrary:
    """SQLite registry (+ JSON mirror) of created tools in data dir."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "tools.db"
        self.json_path = self.data_dir / "library.json"
        with closing(self._connect()) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tools (
                    name TEXT PRIMARY KEY, capability TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    active_version TEXT, created_at TEXT, updated_at TEXT);
                CREATE TABLE IF NOT EXISTS versions (
                    name TEXT NOT NULL, version TEXT NOT NULL,
                    score REAL, status TEXT DEFAULT 'registered',
                    sha256 TEXT, origin TEXT, design_json TEXT,
                    created_at TEXT, PRIMARY KEY (name, version));
                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT, version TEXT, kind TEXT, passed INTEGER,
                    detail TEXT, at TEXT);
                CREATE TABLE IF NOT EXISTS gaps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    capability TEXT, design_json TEXT, reason TEXT,
                    at TEXT);
                """)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def record_version(self, name, capability, description, version,
                       score, status, sha256, origin, design) -> None:
        now = _now_iso()
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO tools(name, capability, description,"
                " active_version, created_at, updated_at)"
                " VALUES(?,?,?,NULL,?,?)"
                " ON CONFLICT(name) DO UPDATE SET capability=excluded."
                "capability, description=excluded.description,"
                " updated_at=excluded.updated_at",
                (name, capability, description, now, now))
            conn.execute(
                "INSERT OR REPLACE INTO versions(name, version, score,"
                " status, sha256, origin, design_json, created_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (name, version, score, status, sha256, origin,
                 json.dumps(design, ensure_ascii=False), now))
            conn.commit()
        self._export_json()

    def set_active(self, name, version) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                "UPDATE tools SET active_version=?, updated_at=?"
                " WHERE name=?", (version, _now_iso(), name))
            conn.execute(
                "UPDATE versions SET status='superseded' WHERE name=?"
                " AND status='active'", (name,))
            if version:
                conn.execute(
                    "UPDATE versions SET status='active' WHERE name=?"
                    " AND version=?", (name, version))
            conn.commit()
        self._export_json()

    def record_run(self, name, version, kind, passed, detail="") -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO runs(name, version, kind, passed, detail,"
                " at) VALUES(?,?,?,?,?,?)",
                (name, version, kind, 1 if passed else 0,
                 str(detail)[:2000], _now_iso()))
            conn.commit()

    def record_gap(self, capability, design, reason) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO gaps(capability, design_json, reason, at)"
                " VALUES(?,?,?,?)",
                (capability, json.dumps(design, ensure_ascii=False),
                 str(reason)[:2000], _now_iso()))
            conn.commit()

    def get(self, name: str) -> dict | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM tools WHERE name=?",
                               (name,)).fetchone()
            if row is None:
                return None
            tool = dict(row)
            tool["versions"] = [dict(r) for r in conn.execute(
                "SELECT name, version, score, status, sha256, origin,"
                " created_at FROM versions WHERE name=?"
                " ORDER BY created_at, version", (name,))]
            return tool

    def list_tools(self) -> list[dict]:
        with closing(self._connect()) as conn:
            names = [r["name"] for r in conn.execute(
                "SELECT name FROM tools ORDER BY name")]
        return [self.get(name) for name in names]

    def _export_json(self) -> None:
        payload = {"tools": self.list_tools(), "exported_at": _now_iso()}
        tmp = self.json_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, self.json_path)


class ToolCreationEngine:
    """The detect -> design -> generate -> test -> measure -> repair
    -> register -> dispatch loop.  See module docstring."""

    def __init__(self, data_dir: str | Path | None = None,
                 skill_factory: SkillFactory | None = None,
                 self_model=None,
                 code_generator: Callable | None = None,
                 max_repairs: int = MAX_REPAIRS_DEFAULT,
                 timeout: float = _SANDBOX_TIMEOUT) -> None:
        if data_dir is None:
            override = os.environ.get("EVE_DATA_DIR")
            data_dir = (Path(override) / "tool_creation" if override
                        else Path.home() / ".eve" / "tool_creation")
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.library = ToolLibrary(self.data_dir)
        self.factory = skill_factory or SkillFactory(
            self.data_dir / "skill_factory")
        self.self_model = self_model
        self.code_generator = code_generator
        self.max_repairs = max(0, int(max_repairs))
        self.timeout = float(timeout)
        if self.self_model is not None:
            for tool in self.library.list_tools():
                if tool.get("active_version"):
                    self._register_capability(tool)

    # -- stage 1: detect ---------------------------------------------------
    def _existing_tools(self, include_builtins: bool = True) -> list[dict]:
        existing = []
        for tool in self.library.list_tools():
            existing.append({
                "name": tool["name"],
                "capabilities": [tool["capability"]],
                "description": tool.get("description", ""),
                "active": bool(tool.get("active_version")),
                "source": "library"})
        for name in self.factory.list_skills():
            if any(t["name"] == name for t in existing):
                continue
            try:
                manifest = self.factory.get_manifest(name)
            except (KeyError, ValueError, OSError):
                continue
            existing.append({
                "name": name,
                "capabilities": manifest.get("capabilities") or [name],
                "description": manifest.get("description", ""),
                "active": self.factory.active_version(name) is not None,
                "source": "skill_factory"})
        if include_builtins:
            try:  # lazy: orchestrator imports every tool module
                from eve.orchestrator import TOOLS
                for name, label in TOOLS.items():
                    existing.append({
                        "name": name, "capabilities": [name, label],
                        "description": label, "active": True,
                        "source": "builtin"})
            except Exception:
                pass  # detection still works over the library
        return existing

    def detect_missing(self, capability: str,
                       existing_tools: list | None = None) -> dict:
        """Gap report: is ``capability`` already covered, and by what?"""
        capability = str(capability or "").strip()
        if not capability:
            return {"capability": capability, "covered": False,
                    "missing": True, "covering_tools": [],
                    "reason": "capability is empty",
                    "method": "input validation"}
        if self.self_model is not None:
            can, why = self.self_model.can_do(capability)
            if can:
                return {"capability": capability, "covered": True,
                        "missing": False,
                        "covering_tools": [{"tool": capability,
                                            "score": 1.0,
                                            "source": "self_model"}],
                        "reason": why, "method": "self_model.can_do"}
        existing = (existing_tools if existing_tools is not None
                    else self._existing_tools())
        template = match_template(capability)
        # An active library tool for this exact capability/template
        # covers it even when wording differs.
        for tool in existing:
            if not isinstance(tool, dict):
                continue
            if template and tool.get("name") == template["name"] \
                    and tool.get("active"):
                return {"capability": capability, "covered": True,
                        "missing": False,
                        "covering_tools": [{"tool": tool["name"],
                                            "score": 1.0,
                                            "source": tool.get(
                                                "source", "library")}],
                        "reason": f"active tool {tool['name']!r} "
                                  "already covers it",
                        "method": "template/library match"}
        # English analysable text -> SkillFactory token analysis.
        probe = template["capability_en"] if template else capability
        if re.search(r"[A-Za-z]{2,}", probe):
            try:
                report = analyze_need(probe, existing)
                report["capability"] = capability
                report["missing"] = not report["covered"]
                sources = {t.get("name"): t.get("source")
                           for t in existing if isinstance(t, dict)}
                for record in report["covering_tools"]:
                    record["source"] = sources.get(record["tool"])
                return report
            except Exception:
                pass  # fall through to Arabic overlap below
        # Arabic (or mixed) capability: normalized token overlap.
        wanted = _tokens(capability)
        covering, partial = [], []
        for tool in existing:
            if isinstance(tool, str):
                tool = {"name": tool, "capabilities": [tool]}
            haystack = _tokens(tool.get("name")) | _tokens(
                tool.get("description")) | set().union(
                    *[_tokens(c) for c in tool.get("capabilities") or []]
                    or [set()])
            matched = wanted & haystack
            score = len(matched) / len(wanted) if wanted else 0.0
            record = {"tool": tool.get("name"), "score": round(score, 3),
                      "matched_terms": sorted(matched),
                      "source": tool.get("source")}
            if score >= 0.8:
                covering.append(record)
            elif score > 0:
                partial.append(record)
        partial.sort(key=lambda r: -r["score"])
        covered = bool(covering)
        return {"capability": capability, "covered": covered,
                "missing": not covered, "covering_tools": covering,
                "partial_matches": partial,
                "severity": "none" if covered else "medium",
                "recommendation": ("reuse_existing" if covered
                                   else "build_new"),
                "reason": (f"covered by {covering[0]['tool']!r}"
                           if covered else
                           "no existing tool covers it"),
                "method": "Arabic/Latin normalized token overlap; "
                          "not semantic understanding"}

    # -- stage 2: design -----------------------------------------------------
    def design(self, capability: str, name: str | None = None) -> dict:
        template = match_template(capability)
        tool_name = name or (template["name"] if template
                             else _slug(capability))
        if not _NAME_RE.match(tool_name):
            raise ValueError(f"invalid tool name: {tool_name!r}")
        return {
            "name": tool_name,
            "capability": str(capability).strip(),
            "description": (template["description"] if template else
                            f"Tool for: {capability}"),
            "inputs": (template["inputs"] if template else
                       [{"name": "input", "type": "any"}]),
            "outputs": (template["outputs"] if template else
                        [{"name": "result", "type": "any"}]),
            "dependencies": [],
            "permissions": [],  # pure computation; never expanded here
            "origin": "eve-built" if template else "external-wrapper",
            "template": template["name"] if template else None,
            "entry_point": "run(*args, **kwargs) -> JSON-serializable",
            "summary": (f"Pure-computation tool {tool_name!r} for "
                        f"{capability!r}; no network, no files, "
                        "no permissions."),
        }

    # -- stage 3: generate ---------------------------------------------------
    def _generate(self, design: dict, feedback: str | None,
                  supplied: dict | None) -> dict | None:
        if supplied is not None and feedback is None:
            return supplied
        template = match_template(design["capability"]) \
            if design.get("template") else None
        if template is not None and feedback is None:
            return {"code": template["code"],
                    "test_code": template["test_code"],
                    "benchmark_cases": list(template["cases"]),
                    "origin": "eve-built", "source": "template"}
        if self.code_generator is not None:
            produced = self.code_generator(design, feedback)
            if isinstance(produced, str):
                produced = {"code": produced}
            if isinstance(produced, dict) and produced.get("code"):
                base = supplied or {}
                return {
                    "code": produced["code"],
                    "test_code": produced.get("test_code")
                    or base.get("test_code") or "",
                    "benchmark_cases": produced.get("benchmark_cases")
                    or base.get("benchmark_cases") or [],
                    "origin": produced.get("origin",
                                           "external-wrapper"),
                    "source": "code_generator"}
            return None
        return None

    # -- stages 4/5: sandbox test + measure (pre-registration) -------------
    def _sandbox_evaluate(self, candidate: dict) -> dict:
        code = candidate.get("code") or ""
        test_code = candidate.get("test_code") or ""
        if not code.strip():
            return {"ok": False, "stage": "generate",
                    "error": "generated code is empty"}
        if not test_code.strip():
            return {"ok": False, "stage": "generate",
                    "error": "no test code: an untested tool is "
                             "never registered"}
        for label, text in (("code", code), ("test code", test_code)):
            scan = safety_scan(text)
            if not scan["ok"]:
                details = "; ".join(
                    f"line {v['line']}: {v['message']}"
                    for v in scan["violations"])
                return {"ok": False, "stage": "safety_scan",
                        "error": f"{label} rejected by safety scan: "
                                 f"{details}",
                        "safety_scan": scan}
        if "def run" not in code:
            return {"ok": False, "stage": "generate",
                    "error": "code must define run(*args, **kwargs) "
                             "as the dispatch entry point"}
        sandbox = Path(tempfile.mkdtemp(prefix="eve-tool-sandbox-"))
        try:
            (sandbox / "skill.py").write_text(code, encoding="utf-8")
            (sandbox / "test_skill.py").write_text(
                test_code, encoding="utf-8")
            run = _run_isolated(
                [sys.executable, "-I", "-m", "unittest", "discover",
                 "-s", ".", "-t", ".", "-p", "test_skill.py"],
                sandbox, self.timeout)
            tests = {"passed": run["returncode"] == 0
                     and not run["timed_out"],
                     "returncode": run["returncode"],
                     "timed_out": run["timed_out"],
                     "duration_seconds": round(
                         run["duration_seconds"], 3),
                     "stderr": run["stderr"][-2000:]}
            if not tests["passed"]:
                return {"ok": False, "stage": "sandbox_test",
                        "tests": tests,
                        "error": "sandbox tests failed: "
                                 + (tests["stderr"][-500:]
                                    or "timeout")}
            measure = self._measure(sandbox, candidate)
            if measure["cases"] and measure["accuracy"] < 1.0:
                failed = [c["name"] for c in measure["cases"]
                          if not c["passed"]]
                return {"ok": False, "stage": "measure",
                        "tests": tests, "measure": measure,
                        "error": f"benchmark cases failed: {failed}"}
            return {"ok": True, "stage": "measured", "tests": tests,
                    "measure": measure}
        finally:
            shutil.rmtree(sandbox, ignore_errors=True)

    def _measure(self, sandbox: Path, candidate: dict) -> dict:
        cases = candidate.get("benchmark_cases") or []
        if not cases:
            return {"cases": [], "accuracy": None, "score": None,
                    "score_formula": "no benchmark cases supplied; "
                                     "score unknown, not assumed"}
        clean = []
        for case in cases:
            clean.append({
                "name": str(case.get("name") or "case"),
                "function": str(case.get("function") or "run"),
                "args": list(case.get("args") or []),
                "kwargs": dict(case.get("kwargs") or {}),
                **({"expected": case["expected"]}
                   if "expected" in case else {})})
        (sandbox / "cases.json").write_text(
            json.dumps({"cases": clean}), encoding="utf-8")
        (sandbox / "bench_runner.py").write_text(
            _BENCH_RUNNER, encoding="utf-8")
        run = _run_isolated([sys.executable, "-I", "bench_runner.py"],
                            sandbox, self.timeout)
        results = []
        for line in run["stdout"].splitlines():
            if line.startswith("EVE_TOOL_BENCH:"):
                try:
                    results = json.loads(line[len("EVE_TOOL_BENCH:"):])
                except ValueError:
                    results = []
        accuracy = (sum(1 for r in results if r.get("passed"))
                    / len(clean)) if clean else 0.0
        mean_ms = (sum(float(r.get("duration_seconds") or 0)
                       for r in results) / len(results) * 1000
                   if results else 0.0)
        score = round(accuracy * 100 - min(mean_ms / 10, 10), 4)
        return {"cases": results, "accuracy": round(accuracy, 4),
                "mean_duration_ms": round(mean_ms, 3), "score": score,
                "score_formula": "accuracy*100 - min(mean_ms/10, 10)",
                "timed_out": run["timed_out"]}

    # -- repair ---------------------------------------------------------------
    @staticmethod
    def _deterministic_repair(candidate: dict, error: str) -> dict | None:
        """Small, safe, mechanical fixes only.  Anything semantic
        goes back to the generator with feedback, or fails honestly."""
        code = candidate.get("code") or ""
        fixed = code.strip()
        if fixed.startswith("```"):
            fixed = re.sub(r"^```[a-zA-Z]*\n?", "", fixed)
            fixed = re.sub(r"\n?```$", "", fixed)
        fixed = fixed.expandtabs(4)
        if fixed and not fixed.endswith("\n"):
            fixed += "\n"
        if fixed != code:
            return {**candidate, "code": fixed}
        return None

    # -- full loop --------------------------------------------------------------
    def create_tool(self, capability: str, name: str | None = None,
                    code: str | None = None,
                    test_code: str | None = None,
                    benchmark_cases: list | None = None,
                    approved: bool = False,
                    force_new_version: bool = False,
                    research_records: list | None = None,
                    research_result: dict | None = None,
                    use_args: list | None = None,
                    use_kwargs: dict | None = None) -> dict:
        """Run the whole loop for ``capability``; returns a report.

        Statuses: ``exists`` (already covered; dispatched too when
        ``use_args`` given), ``created_active``,
        ``created_pending_approval``, ``replaced_incumbent``,
        ``kept_incumbent`` (new version registered, not better),
        ``needs_code`` (no template/generator/code — design + gap
        recorded, nothing fabricated), ``failed`` (repair budget
        exhausted; nothing registered).
        """
        capability = str(capability or "").strip()
        gap = self.detect_missing(capability)
        design = self.design(capability, name=name)
        supplied = None
        if code is not None:
            supplied = {"code": code, "test_code": test_code or "",
                        "benchmark_cases": benchmark_cases or [],
                        "origin": "external-wrapper",
                        "source": "caller"}
        if gap["covered"] and not force_new_version and code is None:
            covering = gap["covering_tools"][0]
            report = {"status": "exists", "capability": capability,
                      "gap": gap, "design": design,
                      "tool": covering.get("tool"),
                      "source": covering.get("source")}
            if use_args is not None and \
                    covering.get("source") in ("library",
                                               "skill_factory"):
                report["dispatch"] = self.dispatch(
                    covering["tool"], *(use_args or []),
                    **(use_kwargs or {}))
            return report

        candidate = self._generate(design, None, supplied)
        if candidate is None:
            reason = ("no offline template for this capability and no "
                      "code generator/code supplied; design recorded, "
                      "tool not fabricated")
            self.library.record_gap(capability, design, reason)
            return {"status": "needs_code", "capability": capability,
                    "gap": gap, "design": design, "reason": reason,
                    "known_templates": template_capabilities()}

        attempts, evaluation = [], None
        for attempt in range(self.max_repairs + 1):
            evaluation = self._sandbox_evaluate(candidate)
            attempts.append({
                "attempt": attempt, "source": candidate.get("source"),
                "ok": evaluation["ok"], "stage": evaluation["stage"],
                "error": evaluation.get("error")})
            if evaluation["ok"]:
                break
            if attempt >= self.max_repairs:
                break
            repaired = self._deterministic_repair(
                candidate, evaluation.get("error") or "")
            if repaired is None or repaired["code"] == candidate["code"]:
                repaired = self._generate(
                    design, evaluation.get("error") or "", supplied)
            if repaired is None or repaired.get("code") == \
                    candidate.get("code"):
                break  # no new idea: stop, do not spin
            candidate = repaired

        if not evaluation or not evaluation["ok"]:
            self.library.record_gap(
                capability, design,
                (evaluation or {}).get("error", "generation failed"))
            return {"status": "failed", "capability": capability,
                    "gap": gap, "design": design, "attempts": attempts,
                    "evaluation": evaluation,
                    "reason": "repair budget exhausted or no repair "
                              "available; nothing was registered"}

        # Register: SkillFactory versioned files + SQLite/JSON library.
        if research_result is not None and research_records is None:
            from eve.research import sources_to_research_records
            research_records = sources_to_research_records(
                research_result) or None
        tool_name = design["name"]
        incumbent = self.factory.active_version(tool_name) \
            if self.factory.list_versions(tool_name) else None
        manifest = self.factory.build_skill(
            tool_name, candidate["code"], candidate["test_code"],
            description=design["description"],
            capabilities=[capability, design["capability"]],
            origin=candidate.get("origin", "external-wrapper"),
            research=research_records, design=design)
        version = manifest["version"]
        test_result = self.factory.run_tests(tool_name, version,
                                             timeout=self.timeout)
        cases = candidate.get("benchmark_cases") or []
        benchmark = None
        if cases:
            benchmark = self.factory.benchmark_skill(
                tool_name, cases, version=version,
                timeout=self.timeout)
            if incumbent and incumbent != version:
                incumbent_manifest = self.factory.get_manifest(
                    tool_name, incumbent)
                if not incumbent_manifest.get("benchmark"):
                    self.factory.benchmark_skill(
                        tool_name, cases, version=incumbent,
                        timeout=self.timeout)
        score = (benchmark or {}).get("score")
        if score is None:
            score = evaluation["measure"].get("score")
        self.library.record_version(
            tool_name, capability, design["description"], version,
            score, "registered", manifest.get("sha256"),
            manifest.get("origin"), design)
        self.library.record_run(tool_name, version, "sandbox_test",
                                bool(test_result.passed),
                                f"attempts={len(attempts)}")

        decision = None
        if incumbent and incumbent != version:
            decision = self.factory.compare(
                (tool_name, version), (tool_name, incumbent),
                approved=approved)
            active = self.factory.active_version(tool_name)
            status = ("replaced_incumbent" if decision["replaced"]
                      else "kept_incumbent")
        elif approved:
            self.factory.activate(tool_name, version, approved=True)
            active = version
            status = "created_active"
        else:
            active = self.factory.active_version(tool_name)
            status = "created_pending_approval"
        self.library.set_active(tool_name, active)
        tool = self.library.get(tool_name)
        if active and self.self_model is not None:
            self._register_capability(tool)

        report = {"status": status, "capability": capability,
                  "gap": gap, "design": design, "tool": tool_name,
                  "version": version, "active_version": active,
                  "incumbent": incumbent, "decision": decision,
                  "attempts": attempts,
                  "tests": evaluation["tests"],
                  "measure": evaluation["measure"],
                  "benchmark": benchmark, "score": score,
                  "library": tool,
                  "pending_approval": status
                  == "created_pending_approval"
                  or bool(decision and decision.get(
                      "pending_approval"))}
        if use_args is not None and active:
            report["dispatch"] = self.dispatch(
                tool_name, *(use_args or []), **(use_kwargs or {}))
        return report

    # Friendly aliases for the loop's intent.
    ensure_tool = create_tool

    def improve_tool(self, capability: str, **kwargs) -> dict:
        """Create a new version even though one exists; it replaces
        the incumbent only if measurably better (and approved)."""
        kwargs["force_new_version"] = True
        return self.create_tool(capability, **kwargs)

    # -- auto-use dispatch -----------------------------------------------------
    def _find_tool(self, name_or_capability: str) -> dict | None:
        tools = self.library.list_tools()
        for tool in tools:
            if tool["name"] == name_or_capability:
                return tool
        wanted = _tokens(name_or_capability)
        scored = []
        for tool in tools:
            haystack = _tokens(tool["name"]) | _tokens(
                tool["capability"]) | _tokens(tool.get("description"))
            score = (len(wanted & haystack) / len(wanted)
                     if wanted else 0.0)
            if score >= 0.5:
                scored.append((score, tool))
        if not scored:
            return None
        scored.sort(key=lambda pair: -pair[0])
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            return None  # ambiguous: caller must name the tool
        return scored[0][1]

    def dispatch(self, name_or_capability: str, *args,
                 timeout: float = _DISPATCH_TIMEOUT, **kwargs) -> dict:
        """Run an active library tool in an isolated subprocess.

        Never imports generated code into this process.  A registered
        but unapproved tool is refused, with the reason stated.
        """
        tool = self._find_tool(str(name_or_capability))
        if tool is None:
            return {"ok": False, "tool": name_or_capability,
                    "error": "مفيش أداة مسجلة بالاسم/القدرة دي عندي، "
                             "أو الاسم غامض بين أكتر من أداة."}
        name, active = tool["name"], tool.get("active_version")
        if not active:
            return {"ok": False, "tool": name,
                    "error": "الأداة دي مسجلة ومختبرة بس لسه مش "
                             "مفعّلة: التفعيل محتاج موافقتك."}
        try:
            json.dumps({"args": list(args), "kwargs": kwargs})
        except (TypeError, ValueError) as exc:
            return {"ok": False, "tool": name,
                    "error": f"مدخلات الأداة لازم تبقى JSON: {exc}"}
        version_dir = self.factory._version_dir(name, active)
        code_path = version_dir / "skill.py"
        if not code_path.is_file():
            return {"ok": False, "tool": name, "version": active,
                    "error": "ملف الأداة مش موجود في المكتبة."}
        scan = safety_scan(code_path.read_text(encoding="utf-8"))
        if not scan["ok"]:
            return {"ok": False, "tool": name, "version": active,
                    "error": "الأداة ما عدتش فحص الأمان، فمش هشغلها."}
        sandbox = Path(tempfile.mkdtemp(prefix="eve-tool-run-"))
        try:
            shutil.copy2(code_path, sandbox / "skill.py")
            (sandbox / "payload.json").write_text(
                json.dumps({"args": list(args), "kwargs": kwargs},
                           ensure_ascii=False), encoding="utf-8")
            (sandbox / "runner.py").write_text(
                _DISPATCH_RUNNER, encoding="utf-8")
            run = _run_isolated([sys.executable, "-I", "runner.py"],
                                sandbox, float(timeout))
        finally:
            shutil.rmtree(sandbox, ignore_errors=True)
        payload = None
        for line in run["stdout"].splitlines():
            if line.startswith("EVE_TOOL_JSON:"):
                try:
                    payload = json.loads(line[len("EVE_TOOL_JSON:"):])
                except ValueError:
                    payload = None
        if payload is None:
            result = {"ok": False, "tool": name, "version": active,
                      "error": "الأداة ما رجعتش نتيجة صالحة"
                               + (" (خلص وقتها)" if run["timed_out"]
                                  else f": {run['stderr'][-300:]}")}
        elif payload.get("ok"):
            result = {"ok": True, "tool": name, "version": active,
                      "result": payload.get("result"),
                      "duration_seconds": round(
                          run["duration_seconds"], 3)}
        else:
            result = {"ok": False, "tool": name, "version": active,
                      "error": payload.get("error") or "tool failed"}
        self.library.record_run(name, active, "dispatch",
                                bool(result["ok"]),
                                result.get("error", ""))
        return result

    def list_tools(self) -> list[dict]:
        return self.library.list_tools()

    # -- links ------------------------------------------------------------------
    def _register_capability(self, tool: dict) -> None:
        from eve.self_model import Capability
        self.self_model.register(Capability(
            tool["name"], "limited",
            evidence=(f"created tool v{tool.get('active_version')} "
                      f"for {tool['capability']!r}; sandbox-tested, "
                      "runs isolated"),
            limits=("pure computation only; no network/files/"
                    "permissions",)))

    def propose_to_self_dev(self, name: str, pipeline,
                            research_refs: list | None = None) -> dict:
        """Propose a registered tool as a governed eve/<name>.py draft.

        Proposal only: SelfDevPipeline still requires its sandbox and
        the owner's approval of the exact digest before anything is
        applied to EVE herself.
        """
        tool = self.library.get(name)
        if tool is None:
            raise KeyError(f"no such library tool: {name}")
        version = tool.get("active_version") or \
            tool["versions"][-1]["version"]
        version_dir = self.factory._version_dir(name, version)
        code = (version_dir / "skill.py").read_text(encoding="utf-8")
        test_code = (version_dir / "test_skill.py").read_text(
            encoding="utf-8")
        test_code = re.sub(r"from skill import",
                           f"from eve.{name} import", test_code)
        proposal = pipeline.prepare_tool_proposal(
            name, code, test_code,
            reason=f"أداة اتبنت واتختبرت في مكتبة الأدوات "
                   f"(v{version}) لقدرة: {tool['capability']}",
            research_refs=research_refs)
        return proposal.to_dict()

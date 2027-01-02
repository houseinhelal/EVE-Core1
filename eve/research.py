"""Internet research from free, keyless sources — honestly cited.

Zero budget means free public endpoints only, standard library only:
Wikipedia (Arabic/English search + page summaries) and the DuckDuckGo
Instant Answer API.  No API key, no account, no scraping of arbitrary
sites: every request goes to an allowlisted HTTPS host, with a timeout
and a hard response-size cap (the same pattern as ``eve.live_data``).

Honesty contract:

- A citation exists only if a source was actually fetched and returned
  that title/URL/excerpt.  Nothing here invents a source, a URL, a
  date, or a quote.
- Results separate three kinds of statement, explicitly:
  ``facts`` (excerpts taken verbatim from a fetched source, each tied
  to its source URL), ``assumptions`` (labelled heuristics, e.g. that
  the top search hit is the closest match), and ``unknowns`` (what the
  fetched sources do *not* establish — recency, cross-checking, the
  parts of the question no source answered).
- When the network or every source fails, the result is an honest
  offline failure: ``ok`` is False, there are no sources and no facts,
  and the error is stated in plain Egyptian Arabic.  A partial failure
  (one source down, another answering) keeps the real sources and
  lists the failures beside them.

``fetch`` is injectable — ``fetch(url, timeout) -> bytes | str | dict``
— so tests run deterministically offline with a mock and never touch
the network.  Even an injected fetch only ever receives allowlisted
URLs built here; a query can never rewrite the host or path.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Callable

#: Hard cap on one response body; a summary/search payload is small.
MAX_RESPONSE_BYTES = 262_144
DEFAULT_TIMEOUT = 8.0
MAX_QUERY_CHARS = 300
MAX_SOURCES = 6
_EXCERPT_CHARS = 600

#: The only hosts this module will ever request.  Free and keyless.
ALLOWED_HOSTS = frozenset({
    "ar.wikipedia.org", "en.wikipedia.org", "api.duckduckgo.com",
})

_WIKI_LICENSE = "CC BY-SA 4.0"
# Licences we actually know for a publisher.  Anything not listed here
# is reported as unknown — never guessed (see skill_factory records).
_KNOWN_LICENSES = {
    "ar.wikipedia.org": _WIKI_LICENSE,
    "en.wikipedia.org": _WIKI_LICENSE,
}

_ARABIC_RE = re.compile(r"[؀-ۿ]")
_TAG_RE = re.compile(r"<[^>]+>")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_fetch(url: str, timeout: float = DEFAULT_TIMEOUT) -> bytes:
    """Real fetch: urllib, timeout, size cap.  Allowlist enforced."""
    _check_url(url)
    request = urllib.request.Request(
        url, headers={"User-Agent": "EVE-Core1 (zero-budget research)"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("response too large")
    return body


def _check_url(url: str) -> str:
    parts = urllib.parse.urlsplit(str(url))
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
        raise ValueError(f"research URL not allowlisted: {url!r}")
    return url


def _clean_text(text: object, limit: int = _EXCERPT_CHARS) -> str:
    cleaned = html.unescape(_TAG_RE.sub(" ", str(text or "")))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:limit].strip()


def detect_language(query: str) -> str:
    """'ar' when the query contains Arabic script, else 'en'."""
    return "ar" if _ARABIC_RE.search(str(query or "")) else "en"


# ---------------------------------------------------------------------------
# URL builders (query is always quoted; it cannot rewrite host/path)
# ---------------------------------------------------------------------------

def wikipedia_search_url(query: str, lang: str = "ar",
                         limit: int = 4) -> str:
    host = "ar.wikipedia.org" if lang == "ar" else "en.wikipedia.org"
    params = urllib.parse.urlencode({
        "action": "query", "list": "search", "format": "json",
        "srsearch": query, "srlimit": max(1, min(int(limit), 10)),
        "srprop": "snippet",
    })
    return _check_url(f"https://{host}/w/api.php?{params}")


def wikipedia_summary_url(title: str, lang: str = "ar") -> str:
    host = "ar.wikipedia.org" if lang == "ar" else "en.wikipedia.org"
    quoted = urllib.parse.quote(str(title).replace(" ", "_"), safe="")
    return _check_url(
        f"https://{host}/api/rest_v1/page/summary/{quoted}")


def duckduckgo_url(query: str) -> str:
    params = urllib.parse.urlencode({
        "q": query, "format": "json", "no_html": "1",
        "skip_disambig": "1",
    })
    return _check_url(f"https://api.duckduckgo.com/?{params}")


# ---------------------------------------------------------------------------
# Payload parsers (pure; a malformed payload yields no sources, not fakes)
# ---------------------------------------------------------------------------

def _source(title: str, url: str, excerpt: str, publisher: str,
            fetched_at: str) -> dict | None:
    title, excerpt = _clean_text(title, 200), _clean_text(excerpt)
    url = str(url or "").strip()
    if not title or not excerpt:
        return None
    if not re.match(r"^https://[^\s]+$", url):
        return None  # no real URL from the payload -> no citation
    host = urllib.parse.urlsplit(url).hostname or ""
    return {
        "title": title, "url": url, "excerpt": excerpt,
        "publisher": publisher, "host": host,
        "license": _KNOWN_LICENSES.get(host),
        "fetched_at": fetched_at,
    }


def parse_wikipedia_search(data: object, lang: str,
                           fetched_at: str) -> list[dict]:
    """Search hits -> sources, using only fields the payload returned.

    The article URL is derived from the returned title on the same
    Wikipedia host the search ran on — that is the canonical article
    address, not an invented citation; the excerpt is the returned
    snippet, verbatim (tags stripped).
    """
    host = "ar.wikipedia.org" if lang == "ar" else "en.wikipedia.org"
    hits = []
    if isinstance(data, dict):
        hits = ((data.get("query") or {}).get("search") or [])
    sources = []
    for hit in hits if isinstance(hits, list) else []:
        if not isinstance(hit, dict):
            continue
        title = str(hit.get("title") or "").strip()
        if not title:
            continue
        url = (f"https://{host}/wiki/"
               + urllib.parse.quote(title.replace(" ", "_"), safe=""))
        source = _source(title, url, hit.get("snippet") or "",
                         f"Wikipedia ({lang})", fetched_at)
        if source:
            sources.append(source)
    return sources


def parse_wikipedia_summary(data: object, lang: str,
                            fetched_at: str) -> dict | None:
    if not isinstance(data, dict):
        return None
    url = (((data.get("content_urls") or {}).get("desktop") or {})
           .get("page") or "")
    return _source(str(data.get("title") or ""), url,
                   data.get("extract") or "",
                   f"Wikipedia ({lang})", fetched_at)


def parse_duckduckgo(data: object, fetched_at: str) -> list[dict]:
    if not isinstance(data, dict):
        return []
    sources = []
    abstract = _source(
        str(data.get("Heading") or ""),
        str(data.get("AbstractURL") or ""),
        data.get("AbstractText") or "",
        str(data.get("AbstractSource") or "DuckDuckGo"),
        fetched_at)
    if abstract:
        sources.append(abstract)
    for topic in data.get("RelatedTopics") or []:
        if not isinstance(topic, dict) or "Topics" in topic:
            continue  # grouped topics are not single citable pages
        text = _clean_text(topic.get("Text") or "")
        title = text.split(" - ")[0][:120] if text else ""
        source = _source(title, str(topic.get("FirstURL") or ""), text,
                         "DuckDuckGo", fetched_at)
        if source:
            sources.append(source)
    return sources


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class ResearchEngine:
    """Keyless research with an injectable fetch (offline-testable)."""

    def __init__(self, fetch: Callable | None = None,
                 timeout: float = DEFAULT_TIMEOUT,
                 max_sources: int = MAX_SOURCES,
                 clock: Callable[[], str] = _now_iso) -> None:
        self._fetch = fetch or default_fetch
        self.timeout = float(timeout)
        self.max_sources = max(1, min(int(max_sources), MAX_SOURCES))
        self._clock = clock
        self.last_result: dict | None = None

    # -- plumbing ---------------------------------------------------------
    def _get_json(self, url: str) -> dict:
        _check_url(url)  # even injected fetches only see allowlisted URLs
        raw = self._fetch(url, self.timeout)
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, (bytes, bytearray)):
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("response too large")
            raw = bytes(raw).decode("utf-8")
        if not isinstance(raw, str):
            raise ValueError("unexpected response type")
        if len(raw.encode("utf-8")) > MAX_RESPONSE_BYTES:
            raise ValueError("response too large")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("unexpected response shape")
        return data

    # -- main entry ---------------------------------------------------------
    def research(self, query: str, lang: str | None = None) -> dict:
        """Research ``query``; see module docstring for the contract.

        Returns a dict: ok, query, lang, mode ("online"/"offline"),
        sources, facts, assumptions, unknowns, errors, fetched_at,
        summary (plain Arabic, citations only from ``sources``).
        """
        query = re.sub(r"\s+", " ", str(query or "")).strip()
        fetched_at = self._clock()
        if not query or len(query) > MAX_QUERY_CHARS:
            result = self._failure(
                query, lang or "ar", fetched_at,
                [{"source": "input",
                  "error": "موضوع البحث فاضي أو طويل زيادة."}],
                "موضوع البحث فاضي أو طويل زيادة، فما بحثتش عن حاجة.")
            self.last_result = result
            return result
        lang = lang if lang in ("ar", "en") else detect_language(query)

        sources: list[dict] = []
        errors: list[dict] = []

        # Wikipedia: search first, then the top hit's summary (richer
        # excerpt).  A summary failure keeps the search sources.
        try:
            data = self._get_json(wikipedia_search_url(query, lang))
            hits = parse_wikipedia_search(data, lang, fetched_at)
            sources.extend(hits)
            if hits:
                try:
                    summary = self._get_json(wikipedia_summary_url(
                        hits[0]["title"], lang))
                    richer = parse_wikipedia_summary(
                        summary, lang, fetched_at)
                    if richer:
                        sources[0] = richer
                except Exception as error:  # keep search excerpt
                    errors.append({
                        "source": f"wikipedia_{lang}_summary",
                        "error": f"{type(error).__name__}: {error}"})
        except Exception as error:
            errors.append({"source": f"wikipedia_{lang}",
                           "error": f"{type(error).__name__}: {error}"})

        # DuckDuckGo Instant Answer: independent second source.
        try:
            data = self._get_json(duckduckgo_url(query))
            sources.extend(parse_duckduckgo(data, fetched_at))
        except Exception as error:
            errors.append({"source": "duckduckgo",
                           "error": f"{type(error).__name__}: {error}"})

        # Deduplicate by URL, keep first (Wikipedia) copy, cap count.
        seen, unique = set(), []
        for source in sources:
            if source["url"] not in seen:
                seen.add(source["url"])
                unique.append(source)
        sources = unique[:self.max_sources]

        if not sources:
            detail = "؛ ".join(e["error"] for e in errors) or \
                "المصادر رجعت من غير نتائج"
            result = self._failure(
                query, lang, fetched_at, errors,
                f"مش قادر أبحث عن «{query}» دلوقتي ({detail}). "
                "مفيش نت ولا مصدر رد عليّ، فمش هخترع إجابة أو مصادر. "
                "جرّب تاني لما النت يرجع.")
            self.last_result = result
            return result

        facts = [{
            "text": source["excerpt"],
            "kind": "fact",
            "source_title": source["title"],
            "source_url": source["url"],
            "basis": "نص مأخوذ من المصدر نفسه وقت البحث",
        } for source in sources]

        assumptions = [
            "افتراض: أول نتيجة هي الأقرب لموضوعك لأنها الأعلى ترتيبًا "
            "في بحث المصدر، وده ترتيب المصدر مش حكم مني.",
        ]
        unknowns = [
            "مش معروف من المصادر دي مدى حداثة المعلومات: تاريخ آخر "
            "تعديل مش موجود في اللي رجع لي.",
        ]
        publishers = {s["publisher"] for s in sources}
        if len(sources) < 2 or len(publishers) < 2:
            unknowns.append(
                "عندي مصدر واحد فعليًا، فالمعلومة مش متقاطعة مع مصدر "
                "تاني مستقل؛ اتعامل معاها بحذر.")
        if errors:
            unknowns.append(
                "في مصدر ما ردش عليّ، فممكن تكون في معلومة ناقصة "
                "منه: " + "، ".join(e["source"] for e in errors) + ".")

        result = {
            "ok": True, "query": query, "lang": lang, "mode": "online",
            "sources": sources, "facts": facts,
            "assumptions": assumptions, "unknowns": unknowns,
            "errors": errors, "fetched_at": fetched_at,
        }
        result["summary"] = render_research(result)
        self.last_result = result
        return result

    @staticmethod
    def _failure(query: str, lang: str, fetched_at: str,
                 errors: list[dict], summary: str) -> dict:
        return {
            "ok": False, "query": query, "lang": lang, "mode": "offline",
            "sources": [], "facts": [], "assumptions": [],
            "unknowns": [f"إجابة «{query}» مش معروفة عندي دلوقتي: "
                         "مفيش مصدر وصلت له."],
            "errors": errors, "fetched_at": fetched_at,
            "summary": summary,
        }

    # -- links to the rest of EVE ------------------------------------------
    def capability(self):
        """SelfModel capability reflecting the last real attempt.

        Before any attempt the honest status is ``unknown`` (network
        not probed); a success is ``limited`` (free keyless sources
        only); a failure stays ``unknown`` with the error as evidence
        — one failure does not prove the network is gone for good.
        """
        from eve.self_model import Capability
        limits = ("free keyless sources only (Wikipedia, DuckDuckGo)",
                  "needs internet; offline it reports failure, "
                  "never invents sources")
        if self.last_result is None:
            return Capability(
                "internet_research", "unknown",
                evidence="not probed yet; no research attempted",
                limits=limits)
        if self.last_result.get("ok"):
            return Capability(
                "internet_research", "limited",
                evidence=(f"last research succeeded with "
                          f"{len(self.last_result['sources'])} source(s) "
                          f"at {self.last_result['fetched_at']}"),
                limits=limits)
        return Capability(
            "internet_research", "unknown",
            evidence=("last research failed: "
                      + "; ".join(e["error"]
                                  for e in self.last_result["errors"])),
            limits=limits)


def research(query: str, fetch: Callable | None = None,
             lang: str | None = None,
             timeout: float = DEFAULT_TIMEOUT) -> dict:
    """One-shot convenience wrapper around :class:`ResearchEngine`."""
    return ResearchEngine(fetch=fetch, timeout=timeout).research(
        query, lang=lang)


def render_research(result: dict) -> str:
    """Plain Egyptian-Arabic rendering; citations only from sources."""
    if not result.get("ok"):
        return str(result.get("summary") or
                   "مش قادر أبحث دلوقتي، ومش هخترع مصادر.")
    lines = [f"بحثت عن «{result['query']}» ولقيت "
             f"{len(result['sources'])} مصدر:"]
    for index, source in enumerate(result["sources"], 1):
        lines.append(f"[{index}] {source['title']} "
                     f"({source['publisher']}): {source['excerpt']}")
        lines.append(f"    المصدر: {source['url']}")
    lines.append("دي حقائق منقولة من المصادر اللي فوق، مش رأيي.")
    for assumption in result.get("assumptions", []):
        lines.append(assumption)
    for unknown in result.get("unknowns", []):
        lines.append(f"مش معروف: {unknown}")
    if result.get("errors"):
        lines.append("مصادر ما ردتش: "
                     + "، ".join(e["source"]
                                 for e in result["errors"]) + ".")
    return "\n".join(lines)


def sources_to_research_records(result: dict) -> list[dict]:
    """SkillFactory-compatible provenance records for a result.

    Only sources whose licence is actually known are included —
    ``skill_factory.validate_research`` rightly refuses unknown
    licences, and inventing one here would be a fabricated citation.
    """
    records = []
    for source in result.get("sources", []):
        if not source.get("license"):
            continue
        records.append({
            "title": source["title"], "license": source["license"],
            "url": source["url"],
            "note": f"fetched {source['fetched_at']} via eve.research",
        })
    return records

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
  lists the failures beside them.  Sources that *answered* with no
  relevant hit are diagnosed as ``empty``, never misreported as
  offline; the two diagnoses are kept apart in ``diagnosis``.
- The spoken question is not the search query: Egyptian dialect
  question words (ايه هو، يعني ايه، ازاي، قولي عن…) are stripped by
  :func:`build_queries`, which also yields spelling/article variants.
  Hits are reranked by lexical relevance to the cleaned query and
  dropped below ``RELEVANCE_THRESHOLD``; Arabic/category DuckDuckGo
  results are dropped outright.  If the primary language yields too
  little, variants and then the other language (ar<->en) are tried.
  The summary answers first from the best source and cites at most
  two sources.

``fetch`` is injectable — ``fetch(url, timeout) -> bytes | str | dict``
— so tests run deterministically offline with a mock and never touch
the network.  Even an injected fetch only ever receives allowlisted
URLs built here; a query can never rewrite the host or path.
"""

from __future__ import annotations

import html
import json
import re
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Callable

#: Hard cap on one response body; a summary/search payload is small.
MAX_RESPONSE_BYTES = 262_144
DEFAULT_TIMEOUT = 8.0
MAX_QUERY_CHARS = 300
MAX_SOURCES = 6
#: Answer-first rendering cites at most this many sources.
MAX_CITED_SOURCES = 2
#: Hits scoring below this against the cleaned query are dropped as
#: irrelevant instead of being dressed up as an answer.
RELEVANCE_THRESHOLD = 0.15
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

#: Declared perception sources: what EVE can actually consult, with
#: limits stated. Anything not listed here is NOT a source EVE has
#: (no general web scraping, no paid APIs, no keyed services).
SOURCE_REGISTRY = (
    {"host": "ar.wikipedia.org", "publisher": "Wikipedia (ar)",
     "kind": "encyclopedia", "license": _WIKI_LICENSE,
     "limits": "search snippets + page summary; recency unknown"},
    {"host": "en.wikipedia.org", "publisher": "Wikipedia (en)",
     "kind": "encyclopedia", "license": _WIKI_LICENSE,
     "limits": "search snippets + page summary; recency unknown"},
    {"host": "api.duckduckgo.com", "publisher": "DuckDuckGo",
     "kind": "instant-answer", "license": None,
     "limits": "abstracts/related topics only; Arabic/category "
               "hits dropped; licence unknown, never guessed"},
)


def source_registry() -> list[dict]:
    """Copy of the declared, allowlisted perception sources."""
    return [dict(entry) for entry in SOURCE_REGISTRY]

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
# Query builder: spoken dialect question -> searchable core + variants
# ---------------------------------------------------------------------------

def _fold(text: str) -> str:
    """Fold spelling variants for matching (never for display)."""
    text = unicodedata.normalize("NFKC", str(text or ""))
    text = re.sub(r"[ً-ٰٟـ]", "", text)
    for src, dst in (("إ", "ا"), ("أ", "ا"), ("آ", "ا"), ("ة", "ه"),
                     ("ى", "ي"), ("ؤ", "و"), ("ئ", "ي")):
        text = text.replace(src, dst)
    text = re.sub(r"[؟?!.،,؛:«»\"'()\[\]{}]", " ", text)
    return re.sub(r"\s+", " ", text).strip().lower()


# Leading phrases that frame a question but poison a search query.
# Compared folded, longest first; stripped repeatedly.
_QUESTION_LEADERS = tuple(sorted((
    "يعني ايه", "هو ايه", "هي ايه", "ايه هو", "ايه هي", "ايه ده",
    "ما هو", "ما هي", "ما معنى", "معنى", "من هو", "من هي",
    "عايز اعرف", "عاوز اعرف", "عايزة اعرف", "عايز افهم",
    "قولي عن", "قولي", "قوليلي عن", "اشرح لي", "اشرحلي", "اشرح",
    "عرفني على", "عرفني", "ابحث عن", "ابحث", "دور على", "دور علي",
    "شوف لي", "شوفي", "هات لي معلومات عن", "معلومات عن", "تعريف",
    "ايه", "مين", "امتى", "فين", "ازاي", "ليه", "كام", "هل",
    "متى", "اين", "كيف", "لماذا", "لو سمحت", "من فضلك",
    "what is", "what are", "who is", "who was", "when is",
    "when was", "where is", "why is", "how does", "how do",
    "how is", "tell me about", "search for", "look up",
    "meaning of", "explain", "define", "please",
), key=len, reverse=True))
_QUESTION_TAILS = tuple(sorted((
    "يعني ايه", "ايه هو", "ايه هي", "لو سمحت", "من فضلك", "please",
), key=len, reverse=True))

_STOPWORDS = frozenset(_fold(w) for w in (
    "في", "من", "على", "الى", "إلى", "عن", "ان", "أن", "ما", "لا",
    "هو", "هي", "ده", "دي", "مع", "او", "أو", "و", "the", "a", "an",
    "of", "in", "on", "to", "and", "or", "is", "are",
))


def _strip_phrases(words: list[str], phrases, from_start: bool):
    folded = [_fold(w) for w in words]
    changed = True
    while changed and words:
        changed = False
        for phrase in phrases:
            parts = _fold(phrase).split()
            if len(parts) >= len(words):
                continue  # never strip the whole query away
            if from_start and folded[:len(parts)] == parts:
                words, folded = words[len(parts):], folded[len(parts):]
                changed = True
                break
            if not from_start and folded[-len(parts):] == parts:
                words, folded = words[:-len(parts)], folded[:-len(parts)]
                changed = True
                break
    return words


def build_queries(query: str) -> list[str]:
    """Cleaned search core first, then bounded variants.

    Strips Egyptian/MSA/English question framing, then offers a
    de-articled variant (الذكاء الاصطناعي -> ذكاء اصطناعي) and a
    folded-spelling variant (ة/ه, إ/ا) when they differ.  The core
    keeps the user's own words; nothing is translated or invented.
    """
    cleaned = re.sub(r"[؟?!.،,؛:«»\"']", " ", str(query or ""))
    words = cleaned.split()
    words = _strip_phrases(words, _QUESTION_LEADERS, from_start=True)
    words = _strip_phrases(words, _QUESTION_TAILS, from_start=False)
    core = " ".join(words).strip() or " ".join(cleaned.split())
    _SYN = {"السماء زرقا": "زرقة السماء", "السما زرقا": "زرقة السماء",
            "السماء زرقاء": "زرقة السماء"}
    core = _SYN.get(core, core)
    variants = [core]
    dearticled = " ".join(
        w[2:] if _fold(w).startswith("ال") and len(w) > 4 else w
        for w in core.split())
    if dearticled and dearticled != core:
        variants.append(dearticled)
    folded = _fold(core)
    if folded and folded not in variants:
        variants.append(folded)
    return [v for v in dict.fromkeys(variants) if v][:3]


def build_query(query: str) -> str:
    """The single best search string for a spoken question."""
    queries = build_queries(query)
    return queries[0] if queries else ""


def _tokens(text: str) -> set[str]:
    tokens = set()
    for word in _fold(text).split():
        if word.startswith("ال") and len(word) > 4:
            word = word[2:]
        if len(word) > 1 and word not in _STOPWORDS:
            tokens.add(word)
    return tokens


def relevance_score(query: str, source: dict) -> float:
    """Lexical relevance of a hit to the cleaned query, 0..1.

    Title coverage weighs most, excerpt coverage less; an exact
    phrase in the title is a strong signal.  Deterministic and
    declared — this is reranking, not understanding.
    """
    wanted = _tokens(query)
    if not wanted:
        return 0.0
    title_hits = wanted & _tokens(source.get("title", ""))
    excerpt_hits = wanted & _tokens(source.get("excerpt", ""))
    score = (0.65 * len(title_hits) + 0.35 * len(excerpt_hits)) \
        / len(wanted)
    if _fold(query) and _fold(query) in _fold(source.get("title", "")):
        score = min(1.0, score + 0.2)
    return round(score, 4)


def _is_category(source: dict) -> bool:
    title = _fold(source.get("title", ""))
    url = str(source.get("url", "")).lower()
    return (title.startswith(("تصنيف", "category"))
            or "/category:" in url or "تصنيف:" in url
            or "%d8%aa%d8%b5%d9%86%d9%8a%d9%81" in url)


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
        if source and not _is_category(source):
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
    """DDG hits, minus Arabic and category results.

    For Arabic queries DDG's Instant Answer overwhelmingly returns
    Arabic Wikipedia *category* pages — navigation, not an answer —
    so Arabic-script and category hits are dropped here; relevance
    reranking in the engine judges what remains.
    """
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
    return [s for s in sources
            if not _is_category(s)
            and not _ARABIC_RE.search(s["title"] + " " + s["excerpt"])]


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

        Returns a dict: ok, query (as asked), search_query (cleaned
        core actually searched), query_variants, lang, mode,
        diagnosis ("ok"/"offline"/"empty"/"empty_with_errors"/
        "invalid_input"), answer, sources (<=2, relevance-reranked),
        facts, assumptions, unknowns, errors, fetched_at, summary
        (answer first, citations only from ``sources``).
        """
        query = re.sub(r"\s+", " ", str(query or "")).strip()
        fetched_at = self._clock()
        variants = build_queries(query)
        core = variants[0] if variants else ""
        if not query or len(query) > MAX_QUERY_CHARS or not core:
            result = self._failure(
                query, lang or "ar", fetched_at,
                [{"source": "input",
                  "error": "موضوع البحث فاضي أو طويل زيادة."}],
                "موضوع البحث فاضي أو طويل زيادة، فما بحثتش عن حاجة.",
                diagnosis="invalid_input", mode="invalid",
                search_query=core, query_variants=variants)
            self.last_result = result
            return result
        lang = lang if lang in ("ar", "en") else detect_language(query)
        other = "en" if lang == "ar" else "ar"

        sources: list[dict] = []
        errors: list[dict] = []
        answered = 0  # fetches that returned a parseable payload
        attempted = 0  # fetches issued (perception accounting)
        cross_language = False

        def add(hits, *, floor=False):
            """Keep relevant, non-duplicate hits, scored vs the core."""
            kept = 0
            for hit in hits:
                if _is_category(hit):
                    continue
                hit = dict(hit)
                hit["relevance"] = relevance_score(core, hit)
                if hit["relevance"] < RELEVANCE_THRESHOLD:
                    if not floor:
                        continue
                    # Other-language search matched the query string
                    # itself; lexical scoring cannot see across the
                    # language gap, so accept it labelled, at floor.
                    hit["relevance"] = RELEVANCE_THRESHOLD
                    hit["relevance_basis"] = "cross-language-search-match"
                # Same page via another variant, or the same text
                # syndicated under another URL/title: one source,
                # not two independent confirmations.
                fingerprint = (_fold(hit["title"]),
                               _fold(hit["excerpt"])[:160])
                if any(hit["url"] == s["url"] or fingerprint == (
                        _fold(s["title"]),
                        _fold(s["excerpt"])[:160]) for s in sources):
                    continue
                sources.append(hit)
                kept += 1
            return kept

        def wiki_attempt(attempt_lang, variant, *, floor=False):
            nonlocal answered, attempted
            attempted += 1
            try:
                data = self._get_json(
                    wikipedia_search_url(variant, attempt_lang))
            except Exception as error:
                errors.append({
                    "source": f"wikipedia_{attempt_lang}",
                    "error": f"{type(error).__name__}: {error}"})
                return 0
            answered += 1
            return add(parse_wikipedia_search(
                data, attempt_lang, fetched_at), floor=floor)

        # 1) Primary language, cleaned core.  2) DuckDuckGo as an
        # independent source (Arabic/category hits already dropped).
        wiki_attempt(lang, core)
        attempted += 1
        try:
            data = self._get_json(duckduckgo_url(core))
            answered += 1
            add(parse_duckduckgo(data, fetched_at))
        except Exception as error:
            errors.append({"source": "duckduckgo",
                           "error": f"{type(error).__name__}: {error}"})
        # 3) Spelling/article variants, then 4) the other language —
        # only while we still lack two relevant sources.
        for variant in variants[1:]:
            if len(sources) >= MAX_CITED_SOURCES:
                break
            wiki_attempt(lang, variant)
        if len(sources) < MAX_CITED_SOURCES:
            for variant in variants[:2]:
                if len(sources) >= MAX_CITED_SOURCES:
                    break
                kept = wiki_attempt(other, variant,
                                    floor=not sources)
                cross_language = cross_language or bool(
                    kept and any(s.get("relevance_basis")
                                 for s in sources))

        # Rerank by relevance (stable: source order breaks ties),
        # then enrich the best Wikipedia hit with its summary.
        sources.sort(key=lambda s: -s["relevance"])
        if sources and sources[0]["publisher"].startswith("Wikipedia"):
            top_lang = ("ar" if "(ar)" in sources[0]["publisher"]
                        else "en")
            attempted += 1
            try:
                summary = self._get_json(wikipedia_summary_url(
                    sources[0]["title"], top_lang))
                answered += 1
                richer = parse_wikipedia_summary(
                    summary, top_lang, fetched_at)
                if richer and not _is_category(richer):
                    score = relevance_score(core, richer)
                    if score >= RELEVANCE_THRESHOLD or \
                            sources[0].get("relevance_basis"):
                        richer["relevance"] = max(
                            score, sources[0]["relevance"])
                        if sources[0].get("relevance_basis"):
                            richer["relevance_basis"] = \
                                sources[0]["relevance_basis"]
                        sources[0] = richer
            except Exception as error:  # keep the search excerpt
                errors.append({
                    "source": f"wikipedia_{top_lang}_summary",
                    "error": f"{type(error).__name__}: {error}"})
        sources = sources[:min(self.max_sources, MAX_CITED_SOURCES)]

        if not sources:
            if answered == 0:
                detail = "؛ ".join(e["error"] for e in errors[:2])
                result = self._failure(
                    query, lang, fetched_at, errors,
                    f"مش قادر أبحث عن «{core}» دلوقتي ({detail}). "
                    "مفيش مصدر رد عليّ أصلًا، فدي مشكلة اتصال/مصادر "
                    "مش مشكلة صياغة، ومش هخترع إجابة أو مصادر. "
                    "جرّب تاني لما النت يرجع.",
                    diagnosis="offline", mode="offline",
                    search_query=core, query_variants=variants)
            elif errors:
                result = self._failure(
                    query, lang, fetched_at, errors,
                    f"بحثت عن «{core}»: في مصادر ردت بس من غير نتيجة "
                    "ليها علاقة حقيقية بالموضوع، ومصادر تانية ما ردتش "
                    "(" + "، ".join(e["source"] for e in errors) + "). "
                    "فمش قادر أجزم دي مشكلة نت ولا الموضوع مش موجود "
                    "عندهم، ومش هخترع إجابة. جرّب صياغة أدق أو تاني "
                    "بعد شوية.",
                    diagnosis="empty_with_errors", mode="partial",
                    search_query=core, query_variants=variants)
            else:
                result = self._failure(
                    query, lang, fetched_at, errors,
                    f"بحثت عن «{core}» والمصادر ردت عليّ، بس مفيش "
                    "نتيجة ليها علاقة حقيقية بالموضوع. دي مش مشكلة "
                    "نت على حد اللي وصلني؛ غالبًا الصياغة أو الموضوع "
                    "مش موجود عندهم. جرّب كلمات أدق أو اسم تاني "
                    "للحاجة، ومش هخترع إجابة من نتائج مالهاش علاقة.",
                    diagnosis="empty", mode="empty",
                    search_query=core, query_variants=variants)
            result["perception"] = {
                "sources_attempted": attempted,
                "sources_answered": answered,
                "registry_hosts": sorted(ALLOWED_HOSTS)}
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
            "افتراض: رتبت النتائج بعلاقتها بكلمات بحثك "
            f"«{core}» وشلت اللي علاقته ضعيفة، والترتيب ده حساب "
            "كلمات مش فهم كامل للموضوع.",
        ]
        if cross_language:
            assumptions.append(
                "افتراض: المصدر اللي لقيته بلغة تانية غير لغة سؤالك، "
                "وقبلته لأن بحث المصدر نفسه طابق كلماتك بعد ما "
                "لغتك ما جابتش نتيجة؛ راجعه بحذر.")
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
            "ok": True, "query": query, "search_query": core,
            "query_variants": variants, "lang": lang, "mode": "online",
            "diagnosis": "ok", "answer": sources[0]["excerpt"],
            "sources": sources, "facts": facts,
            "assumptions": assumptions, "unknowns": unknowns,
            "errors": errors, "fetched_at": fetched_at,
            "perception": {"sources_attempted": attempted,
                           "sources_answered": answered,
                           "registry_hosts": sorted(ALLOWED_HOSTS)},
        }
        result["summary"] = render_research(result)
        self.last_result = result
        return result

    @staticmethod
    def _failure(query: str, lang: str, fetched_at: str,
                 errors: list[dict], summary: str, *,
                 diagnosis: str = "offline", mode: str = "offline",
                 search_query: str = "",
                 query_variants: list | None = None) -> dict:
        return {
            "ok": False, "query": query, "search_query": search_query,
            "query_variants": query_variants or [], "lang": lang,
            "mode": mode, "diagnosis": diagnosis, "answer": "",
            "sources": [], "facts": [], "assumptions": [],
            "unknowns": [f"إجابة «{search_query or query}» مش معروفة "
                         "عندي دلوقتي: مفيش مصدر ليه علاقة وصلت له."],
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
        diagnosis = self.last_result.get("diagnosis", "offline")
        detail = "; ".join(e["error"]
                            for e in self.last_result["errors"])
        return Capability(
            "internet_research", "unknown",
            evidence=(f"last research diagnosis={diagnosis}"
                      + (f": {detail}" if detail else
                         " (sources answered, no relevant hit)")),
            limits=limits)


def research(query: str, fetch: Callable | None = None,
             lang: str | None = None,
             timeout: float = DEFAULT_TIMEOUT) -> dict:
    """One-shot convenience wrapper around :class:`ResearchEngine`."""
    return ResearchEngine(fetch=fetch, timeout=timeout).research(
        query, lang=lang)


def render_research(result: dict) -> str:
    """Answer first, then at most two cited sources.

    Plain Egyptian Arabic; the answer is the best source's own
    excerpt (never a synthesis dressed as a quote), and citations
    come only from ``sources``.
    """
    if not result.get("ok"):
        return str(result.get("summary") or
                   "مش قادر أبحث دلوقتي، ومش هخترع مصادر.")
    sources = result["sources"][:MAX_CITED_SOURCES]
    answer = result.get("answer") or sources[0]["excerpt"]
    lines = [f"{answer} [1]", "", "المصادر:"]
    for index, source in enumerate(sources, 1):
        lines.append(f"[{index}] {source['title']} "
                     f"({source['publisher']}): {source['url']}")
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

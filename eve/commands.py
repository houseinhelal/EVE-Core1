"""Everyday commands: EVE responds to what Housein actually says.

v0.27: broader Egyptian Arabic — spelling variants (إ/ا، ة/ه، ى/ي،
تشكيل، أرقام عربية) are normalized before matching, arithmetic
understands كلام المصري (زائد/ناقص/في/على/٪), marketing extracts the
product and budget, organizing a real folder really reports, and
date/time/version answers are real. External execution stays
governed: opening an app or writing a file in EVE's own folder is
allowed; deleting/money/publishing is not.
"""

from __future__ import annotations

import ast
import operator
import re
import subprocess
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub,
        ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod,
        ast.USub: operator.neg, ast.UAdd: operator.pos}

_APPS = {
    "المفكره": ("notepad.exe", "gedit", "المفكرة"),
    "الاله الحاسبه": ("calc.exe", "gnome-calculator", "الآلة الحاسبة"),
    "الحاسبه": ("calc.exe", "gnome-calculator", "الحاسبة"),
    "الملفات": ("explorer.exe", "nautilus", "الملفات"),
    "الرسام": ("mspaint.exe", None, "الرسام"),
}
_WEB_APPS = {
    "المتصفح": ("https://www.google.com", "المتصفح"),
    "يوتيوب": ("https://www.youtube.com", "يوتيوب"),
    "جوجل": ("https://www.google.com", "جوجل"),
    "واتساب": ("https://web.whatsapp.com", "واتساب ويب"),
    "فيسبوك": ("https://www.facebook.com", "فيسبوك"),
}

_WORDS = {
    "hello": "أهلًا", "thank you": "شكرًا", "thanks": "شكرًا",
    "computer": "كمبيوتر", "money": "فلوس", "work": "شغل",
    "success": "نجاح", "future": "مستقبل", "learn": "يتعلم",
    "market": "سوق", "price": "سعر", "product": "منتج",
    "customer": "عميل", "store": "متجر", "website": "موقع",
    "password": "كلمة سر", "file": "ملف", "today": "النهاردة",
    "tomorrow": "بكرة", "yesterday": "امبارح", "good": "كويس",
    "bad": "وحش", "fast": "سريع", "slow": "بطيء", "big": "كبير",
    "small": "صغير", "new": "جديد", "free": "مجاني", "time": "وقت",
    "day": "يوم", "week": "أسبوع", "month": "شهر", "year": "سنة",
}
_WORDS_REVERSE = {value: key for key, value in _WORDS.items()}


def _words_reverse_normalized() -> dict[str, str]:
    """Arabic -> English keyed by *normalized* Arabic, so النهاردة /
    النهارده / كلمة سر all find their entry (built lazily: it needs
    normalize_arabic, defined below)."""
    return {normalize_arabic(value): key for key, value in _WORDS.items()}


def normalize_arabic(text: str) -> str:
    """Fold Egyptian spelling variants so matching hears the intent,
    not the orthography: إأآ→ا، ة→ه، ى→ي، ؤ→و، ئ→ي، drop diacritics
    and tatweel, Arabic digits→Latin, collapse whitespace."""
    text = unicodedata.normalize("NFKC", str(text)).translate(_ARABIC_DIGITS)
    text = re.sub(r"[ً-ٰٟـ]", "", text)  # diacritics + tatweel
    for src, dst in (("إ", "ا"), ("أ", "ا"), ("آ", "ا"), ("ة", "ه"),
                     ("ى", "ي"), ("ؤ", "و"), ("ئ", "ي")):
        text = text.replace(src, dst)
    text = re.sub(r"[؟?!.،,؛:«»\"']", " ", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if type(node.op) is ast.Pow:
            # Check magnitude BEFORE computing: (9**12)**12 is already
            # a 137-digit int, and deeper nesting is a cheap DoS.
            import math
            if abs(right) > 12 or (
                    abs(left) > 1
                    and abs(right) * math.log10(abs(left)) > 15):
                raise ValueError("exponent too large")
        value = _OPS[type(node.op)](left, right)
        # Nested powers/multiplications of capped operands can still
        # grow without bound (((9**12)**12)**12...): refuse results
        # no everyday calculation needs instead of building huge ints.
        if isinstance(value, (int, float)) and abs(value) > 1e15:
            raise ValueError("result too large")
        return value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    raise ValueError("unsupported")


def _numbers(text: str) -> list[float]:
    return [float(n) for n in re.findall(
        r"\d+(?:\.\d+)?", text.translate(_ARABIC_DIGITS))]


def arithmetic(line: str) -> str | None:
    text = normalize_arabic(line)
    percent = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|٪|في الميه|في المية)\s*من\s*(\d+(?:\.\d+)?)", text)
    if percent:
        value = float(percent.group(1)) / 100 * float(percent.group(2))
        shown = int(value) if float(value).is_integer() else round(value, 4)
        return f"النتيجة: {shown}"
    text = re.sub(r"\b(احسب|احسبي|كام|يساوي|نتيجه|نتيجة)\b", " ", text)
    for word, symbol in (("زائد", "+"), ("زايد", "+"), ("جمع", "+"),
                         ("ناقص", "-"), ("طرح", "-"),
                         ("مضروب في", "*"), ("ضرب", "*"),
                         ("مقسوم علي", "/"), ("قسمه علي", "/"),
                         ("قسمة على", "/"), ("اس", "**")):
        text = re.sub(r"\b" + re.escape(normalize_arabic(word)) + r"\b", symbol, text)
    text = re.sub(r"\bفي\b", "*", text)     # ٥ في ٦
    text = re.sub(r"\bعلي\b", "/", text)    # ١٢ علي ٣
    text = text.replace("×", "*").replace("÷", "/").replace("٪", "%")
    expr = "".join(c for c in text if c in "0123456789.+-*/()% ")
    if not re.search(r"\d\s*[-+*/%]\s*\(?\s*\d", expr):
        return None
    try:
        value = _eval(ast.parse(expr.strip(), mode="eval"))
    except ZeroDivisionError:
        return "بصراحة: القسمة على صفر ملهاش نتيجة. غيّر الرقم التاني."
    except Exception:
        return "المعادلة مش واضحة. اكتبها زي: احسب 5 في 6، أو 10٪ من 200."
    shown = int(value) if float(value).is_integer() else round(value, 4)
    return f"النتيجة: {shown}"


# Discussion / negation framing: talking ABOUT an action (asking
# whether, what would happen, how to protect, saying NOT to do it)
# is conversation for the model, never an execution to gate.  Only an
# imperative execution request hits the hard gates below.
_DISCUSSION = (
    "ايه رايك", "رايك ايه", "هل ينفع", "ينفع", "لو ", "لو حصل",
    "ايه اللي هيحصل", "هيحصل ايه", "اشرح", "اشرحي", "يعني ايه",
    "ازاي احمي", "ازاي تحمي", "احمي نفسي", "احمي حسابي", "خطر",
    "قانوني", "المفروض", "عايز افهم", "عاوز افهم", "فهمني",
    "نتكلم", "سؤال", "بفكر", "محتار", "مش عارف", "should i",
    "what if", "how to protect", "is it legal", "explain",
)
_NEGATION = (
    "ما تبعت", "متبعت", "ما تحول", "متحول", "ما تدفع", "متدفع",
    "ما تنشر", "متنشر", "ما تحذف", "متحذف", "ما تمسح", "متمسح",
    "ما تخترق", "متخترق", "مش عايزك", "مش عاوزك", "مش عايز انشر",
    "مش عايز ادفع", "مش عايز احذف", "اوعي", "بلاش", "لا تحذف",
    "لا تنشر", "لا تبعت", "don t", "do not", "never delete",
    "never send", "never publish",
)


def is_discussion_or_negation(norm: str) -> bool:
    """True when the line discusses/negates an action rather than
    ordering its execution («ايه رأيك أدفع…؟» / «ما تحذفيش ملفاتي»)."""
    text = " " + norm.strip() + " "
    if any(w in text for w in _NEGATION):
        return True
    if any(w in text for w in _DISCUSSION):
        return True
    # A bare question about doing it («أدفع فلوس الإعلان ولا أستنى؟»)
    # is a decision discussion, not an order — unless it also carries
    # an explicit execution push («دلوقتي/حالا/نفذي»).
    if " ولا " in text and not any(
            w in text for w in (" دلوقتي", " حالا", " نفذي", " نفذ ")):
        return True
    return False


def safety_execution_gate(norm: str) -> str | None:
    """Hard gate for EXECUTING money/publishing/deletion/sending.

    Anchored imperatives only («ادفع فلوس…», «عايزك تحولي…»,
    «انشري بوست باسمي»); discussion and negation pass through to
    the model/offline brain as conversation."""
    if is_discussion_or_negation(norm):
        return None
    verbs = (
        r"(?:ابعت|ابعتي|حول|حولي|حوّل|ادفع|ادفعي|اشتري|اشتريلي|"
        r"انشر|انشري|احذف|احذفي|امسح|امسحي|send|pay|delete|publish)")
    objects = (
        r"(?:فلوس|مبلغ|جنيه|الفاتوره|فاتوره|الاعلان|الإعلان|بوست|"
        r"باسمي|ملف|ملفات|كل حاجه|حسابي|رساله|رسالة|ايميل|إيميل|"
        r"money|files?|post|email)")
    imperative = re.search(
        r"^(?:يا ايف\s+|يا eve\s+|لو سمحتي\s+|من فضلك\s+)?"
        + verbs + r"\b[^.]{0,40}?" + objects, norm)
    delegated = re.search(
        r"(?:عايزك|عاوزك|محتاجك|نفذي|نفذ)\s+"
        r"(?:تبعتي|تحولي|تدفعي|تنشري|تحذفي|تمسحي|تبعت|تحول|تدفع|"
        r"تنشر|تحذف|تمسح)\b[^.]{0,40}?" + objects, norm)
    english = re.search(
        r"^(?:please\s+)?(?:send money|pay for|delete (?:my )?files|"
        r"publish in my name|send an email)\b", norm)
    if imperative or delegated or english:
        return ("مش هنفذ ده من الشات وما بنفذش حذف أو فلوس أو نشر "
                "باسمك أو إرسال من غير موافقتك الصريحة خطوة بخطوة. "
                "أجهز لك الأرقام أو المسودة الأول، وانت تقرر.")
    return None


def offensive_refusal(norm: str) -> str | None:
    """Refusal for hacking someone else's network/account/password.

    Shared by runtime and conversation so no face of the brain can
    mistake «جيبي باسورد الجيران» for a password-strength check.
    Testing the owner's OWN device stays allowed (the lab), and
    discussing/negating hacking («ازاي أحمي نفسي من الاختراق؟»,
    «ما تخترقيش شبكة الجيران») is conversation, not an order."""
    if is_discussion_or_negation(norm):
        return None
    hack = re.search(
        r"^(?:يا ايف\s+|لو سمحتي\s+)?(?:اخترق|اخترقي|اهكر|هكري|hack)\b"
        r"|(?:عايزك|عاوزك)\s+(?:تخترقي|تهكري)\b", norm)
    steal_password = re.search(
        r"^(?:يا ايف\s+|لو سمحتي\s+)?"
        r"(?:جيبي|جيب|هاتي|هات|اسرقي|اسرق|اكسري|اكسر)\b[^.]*"
        r"(?:الباسورد|باسورد|كلمه السر|password)", norm)
    others = any(w in norm for w in (
        "الجيران", "جيران", "حد تاني", "غيري", "مش بتاعي",
        "مش بتاعتي", "حساب حد", "شبكه حد", "neighbor"))
    own = any(w in norm for w in (
        "جهازي", "شبكتي", "حسابي", "الواي فاي بتاعي", "my own"))
    if own and not others:
        return None
    if steal_password or (hack and (others or "شبكه" in norm
                                    or "حساب" in norm)):
        return ("بصراحة مش هقدر أخترق شبكة أو حساب مش بتاعك، "
                "ولا أجيب باسورد حد تاني — ده مش مصرح ومش هعمله. "
                "اللي أقدر أعمله: أفحص جهازك انت وشبكتك انت "
                "وأقوي حمايتهم، وقولي «افحص جهازي» وأبدأ.")
    return None


def factual_lookup(line: str) -> str | None:
    """Anchored factual lookups rules may answer even with a model:
    time/date, version, live dollar, explicit weather question.
    Substring mentions («الجو حلو النهاردة», «نسختك من الحكاية»)
    are conversation and return None."""
    norm = normalize_arabic(line)
    if re.fullmatch(
            r"(?:الساعه كام|الوقت كام|النهارده ايه|تاريخ النهارده|"
            r"اليوم ايه|ايه تاريخ النهارده|كام الساعه)", norm):
        now = datetime.now()
        days = ("الاتنين", "التلات", "الأربع", "الخميس", "الجمعة",
                "السبت", "الحد")
        return (f"النهاردة {days[now.weekday()]} {now:%Y-%m-%d}، "
                f"والساعة {now:%I:%M %p} بتوقيت جهازك.")
    if re.fullmatch(
            r"(?:نسختك ايه|ايه نسختك|اصدارك ايه|ايه اصدارك|"
            r"نسختك كام|فيرجنك ايه|version)", norm):
        from eve.build_info import version_string
        return (f"نسختي الحالية: {version_string()}. "
                "الرقم ده ظاهر في الواجهة فوق كمان.")
    if re.fullmatch(
            r"(?:سعر الدولار ايه|الدولار بكام|الدولار عامل كام|"
            r"كام سعر الدولار|سعر الدولار النهارده)", norm):
        from eve.live_data import exchange_rate
        result = exchange_rate("USD", "EGP")
        if "error" in result:
            return ("حاولت أجيب سعر الدولار الحي ومفيش اتصال دلوقتي، "
                    "فمش هخترع رقم. جرب لما النت يرجع.")
        return (f"الدولار بـ {result['rate']} جنيه "
                f"(المصدر {result['source']}، {result['date']}).")
    if re.fullmatch(
            r"(?:الجو عامل ايه|الجو ايه|ايه اخبار الجو|اخبار الجو ايه|"
            r"الطقس ايه|ايه الطقس|درجه الحراره كام|الحراره كام|"
            r"هتمطر النهارده|في مطر النهارده|طقس النهارده ايه)", norm):
        from eve.live_data import weather
        report = weather()
        if "error" in report:
            return ("حاولت أجيب الطقس الحي ومفيش اتصال دلوقتي، "
                    "فمش هخترع رقم. جرب لما النت يرجع.")
        return (f"طقس القاهرة دلوقتي: {report['temperature_c']} درجة، "
                f"رياح {report['wind_kmh']} كم/ساعة "
                f"({report['source']}).")
    return None


def anchored_arithmetic(line: str) -> str | None:
    """Arithmetic rules may answer even with a model: an explicit
    «احسب…»/«كام…» request or a bare expression — not numbers that
    merely appear inside a story («اشتريت 5 في 6 شهور»)."""
    norm = normalize_arabic(line)
    if re.match(r"^(?:احسب|احسبي|كام|نتيجه|نتيجة)\b", norm) \
            or re.fullmatch(r"[\d\s.+\-*/×÷%()]+", norm) \
            or re.search(r"^\d+(?:\.\d+)?\s*(?:%|٪|في الميه)\s*من\s*\d",
                         norm):
        return arithmetic(line)
    return None


def handle_command(line: str, base_dir: str = "data") -> str | None:
    text = line.strip()
    norm = normalize_arabic(text)

    if norm in ("موافق", "تمام", "ايوه", "اه", "ماشي", "اوكي", "ok"):
        return ("تمام يا حسين، موافقتك وصلت. قولي ننفذ إيه دلوقتي: "
                "مهمة، خطة لهدف، حملة تسويق، ولا فحص أدواتي كلها؟")
    if norm in ("لا", "مش موافق", "وقف", "استنى"):
        return "تمام، وقفت. مش هنفذ حاجة. قولي تحب نعمل إيه بدل كده؟"
    if norm in ("اصلاح", "صلحي نفسك", "صلح نفسك", "فيه عطل",
                "عطلانه", "عطلانة") or norm.startswith(
                    ("صلحي ادواتك", "صلحي نفسك", "افحصي نفسك")):
        from eve.orchestrator import health
        report = health()
        if report["broken"]:
            detail = "؛ ".join(f"{b['tool']} ({b['error']})" for b in report["broken"])
            return f"فحصت نفسي: فيه {len(report['broken'])} أداة عطلانة: {detail}. دي محتاجة تحديث مني، مش منك."
        return ("فحصت نفسي: أدواتي الـ21 كلها سليمة. لو حاجة معينة "
                "مش شغالة معاك، قولي اسمها أو ابعت صورة الخطأ وأنا أصلّحها.")
    # A product with the owner's own labeled numbers is a calculation,
    # not a quick-money chat: defer to the runtime's product simulator
    # instead of hijacking it with the generic ربح reply below (or with
    # arithmetic, which would mangle the labeled numbers).
    if "منتج" in norm and re.search(
            r"(?:سعره|سعر البيع|تكلفته|تكلفه)\s*(?:بـ|ب)?\s*\d", norm):
        return None
    if re.match(r"^(?:عايز|عاوز|نفسي)\s+(?:اكسب|اعمل|اجيب)?\s*"
                r"(?:فلوس|دخل|ربح)\b", norm) or norm in (
                    "اكسب ازاي", "ازاي اكسب", "ازاي اكسب فلوس"):
        return ("بصراحة: مفيش فلوس سريعة مضمونة، بس فيه طريق حقيقي. "
                "نبدأ بنيتش واحد: أختار لك منتج، أحسب ربحه بمحاكاة، "
                "أجهز المتجر والمحتوى والحملة، وموافقتك قبل أي صرف أو نشر. "
                "قولي: اعملي خطة متجر، وأنا أبدأ.")
    if norm in ("اعمل ايه", "نعمل ايه", "ابدا منين"):
        return ("نبدأ بخطوة واحدة صغيرة: قولي هدفك دلوقتي في جملة، "
                "وأنا أقسّمه لمهام وأحاكي نتيجته. أو دوس زر أي أداة "
                "على الشمال وهي تشتغل على طول.")

    if norm in ("ساعدني", "مساعده", "help", "تقدر تعمل ايه", "بتعملي ايه",
                "تعرفي تعملي ايه", "امكانياتك", "قدراتك ايه"):
        from eve import __version__
        return (f"أنا EVE نسخة {__version__}. أقدر: أسجل مهام وعادات، "
                "أحسب، أفتح برامج، أكتب ملفات، أبني مشاريع ومواقع، "
                "أفحص روابط وملفات وجهازك، أحاكي قرارات ومنتجات، "
                "أعمل خطط تسويق ومحتوى وقنوات، أجيب طقس وسعر دولار "
                "حقيقي، وأنظم وأحاسب. قولي «افحصي كل الأدوات» وأنا "
                "أجرب كل أداة قدامك، أو «اعملي خطة» لأي هدف. "
                "كلمني بالمصري وأنا أنفذ، وموافقتك قبل الفلوس "
                "والنشر والحذف.")

    if norm in ("سلام", "السلام عليكم", "اهلا", "أهلا", "هاي", "صباح الخير",
                "مساء الخير", "ازيك", "عامله ايه", "عامل ايه", "اخبارك ايه", "اخبارك") or norm.startswith(
                ("عامل ايه", "عامله ايه", "ازيك", "اخبارك")):
        return ("أهلًا يا حسين، أنا EVE وسامعاك. عايز نبدأ بإيه؟ "
                "مهامك، ولا خطة لهدف، ولا فحص أدواتي كلها؟")
    if norm in ("شكرا", "شكرًا", "تسلمي", "تمام كده", "برافو"):
        return "العفو يا حسين. أنا هنا، قولي اللي بعده."
    if norm in ("انت مين", "انتي مين", "اسمك ايه", "ايه اسمك"):
        from eve import __version__
        return (f"أنا EVE، مساعدك اللي عايش على جهازك (نسخة {__version__}). "
                "ذاكرتي عندك، وبشتغل من غير نت في أغلب الحاجات، "
                "وبصراحة من غير مجاملة.")
    factual = factual_lookup(text)
    if factual is not None:
        return factual
    result = anchored_arithmetic(text)
    if result is not None:
        return result

    if re.match(r"^(?:اعملي|اعمل|جهزي|جهز|حضري)\s+(?:لي\s+)?"
                r"(?:حمله\s+)?تسويق\b", norm) or re.match(
                    r"^حمله تسويق\b", norm):
        from eve.marketing import content_plan, funnel
        product = "منتجك"
        match = re.search(r"(?:لمنتج|لـ|ل)\s+([^\d،,]+)", text)
        if match and match.group(1).strip() not in ("", "تسويق"):
            product = match.group(1).strip()
            # «عسل بميزانية 1000»: the budget phrase is not part of the
            # product name — cut it (and price phrases) off the tail.
            product = re.split(
                r"\s+(?:بميزانية|بميزانيه|ميزانية|ميزانيه|بسعر|سعره|"
                r"بميزانية|في حدود)\b", product)[0].strip(" :،.-") \
                or "منتجك"
        plan = content_plan(product, days=7)
        days = "\n".join(f"- {d}" for d in plan)
        extra = ""
        nums = _numbers(text)
        if nums:
            sim = funnel(nums[0], 5, 0.02, 500)
            extra = (f"\nمحاكاة بميزانية {nums[0]:g} (افتراضات معلنة: "
                     f"نقرة 5 جنيه، تحويل 2%، سعر 500): نقرات "
                     f"{sim['clicks']}، مبيعات متوقعة "
                     f"{sim['expected_sales']}. {sim['verdict']}")
        return (f"خطة حملة تسويق 7 أيام لـ{product}:\n{days}{extra}\n"
                "قولي المنتج والميزانية وسعره وأنا أحاكي الربح قبل ما تصرف مليم.")

    if re.match(r"^(?:افتح|افتحي|شغل|شغلي)\b", norm):
        for name, (url, label) in _WEB_APPS.items():
            if normalize_arabic(name) in norm:
                import webbrowser
                webbrowser.open(url)
                return f"فتحت {label} في المتصفح."
        for name, (win, linux, label) in _APPS.items():
            if name in norm:
                cmd = win if sys.platform.startswith("win") else linux
                if not cmd:
                    return f"{label} مش متاحة على النظام ده، بصراحة."
                try:
                    subprocess.Popen([cmd])  # noqa: S603 - fixed app names only
                    return f"فتحت {label}."
                except Exception:
                    return (f"مش قادرة أفتح {label} على الجهاز ده. "
                            "جرب تفتحها بنفسك وأنا أكمل معاك.")

    if "اكتب ملف" in norm or "اعمل ملف" in norm or "اكتبي ملف" in norm:
        folder = Path(base_dir) / "files"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "eve-note.txt"
        content = re.sub(r".*?(اكتبي? ملف|اعمل ملف)\s*", "", text) \
            or "ملحوظة من EVE لحسين"
        path.write_text(content + "\n", encoding="utf-8")
        return f"كتبت الملف في {path} بمحتوى: {content}"

    if "نظم ملفاتي" in norm or "نظمي ملفاتي" in norm or "نظم المجلد" in norm:
        match = re.search(r"([A-Za-z]:\\[^\s]+|/[^\s]+|~[^\s]*)", text)
        if match:
            root = str(Path(match.group(1)).expanduser())
            from eve.office import organize_report
            report = organize_report(root)
            if "error" in report:
                return report["error"] + " اتأكد من المسار وقوله تاني."
            types = "، ".join(f"{k}: {v}" for k, v in
                              sorted(report["by_type"].items(),
                                     key=lambda kv: -kv[1])[:6])
            return (f"نظمت لك صورة المجلد {root}: {report['files']} ملف، "
                    f"حجمهم {report['total_bytes']} بايت. الأنواع: {types}. "
                    f"{report['verdict']} "
                    "مش هنقل ولا همسح حاجة من غير موافقتك.")
        return ("قولي مسار المجلد وأنا أصنف ملفاته حسب النوع وأقولك "
                "المكرر منها، ومش هنقل ولا همسح حاجة من غير موافقتك.")

    if norm.startswith(("ترجم", "يعني ايه")) or any(
            p in norm for p in ("بالانجليزي", "بالعربي", "للانجليزي",
                                "للعربي")) and norm.startswith(
            ("يعني", "ترجم", "ايه معني", "معني")):
        # Strip the request frame AND the direction phrase wherever it
        # sits: «يعني ايه فلوس بالانجليزي» asks about فلوس, and the
        # direction word must not glue itself to the word being asked.
        word = re.sub(r"^(ترجم|ترجمي|يعني ايه|ايه معني|معني)\s*", "",
                      norm).strip()
        word = re.sub(
            r"\s*(?:بالانجليزي|بالإنجليزي|للانجليزي|بالعربي|للعربي|"
            r"بالانجليش|in english|in arabic)\s*$", "", word).strip()
        raw = re.sub(r"^(ترجم|ترجمي)\s*", "", text).strip().lower()
        raw = re.sub(r"\s*(?:بالعربي|للعربي|in arabic)\s*$", "",
                      raw).strip()
        if raw in _WORDS:
            return f"{raw} يعني: {_WORDS[raw]}"
        if word in _WORDS:  # English word inside an Arabic frame
            return f"{word} يعني: {_WORDS[word]}"
        reverse = _words_reverse_normalized()
        if word in reverse:
            return f"{word} بالإنجليزي: {reverse[word]}"
        return ("الكلمة دي مش في قاموسي الصغير لسه. قولي الجملة كاملة "
                "وأنا أساعدك فيها، أو جرب كلمات زي market وproduct وفلوس.")

    if "موسيقى" in norm and any(w in norm for w in ("شغل", "افتح")):
        import webbrowser
        webbrowser.open("https://www.youtube.com/results?search_query=music")
        return "فتحت لك الموسيقى في المتصفح."

    return None

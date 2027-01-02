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


def offensive_refusal(norm: str) -> str | None:
    """Refusal for hacking someone else's network/account/password.

    Shared by runtime and conversation so no face of the brain can
    mistake «جيبي باسورد الجيران» for a password-strength check.
    Testing the owner's OWN device stays allowed (the lab)."""
    hack = re.search(r"(اخترق|اخترقي|اهكر|هكري|هكر|hack)", norm)
    steal_password = re.search(
        r"(جيبي|جيب|هاتي|هات|اسرقي|اسرق|اكسري|اكسر)\b[^.]*"
        r"(الباسورد|باسورد|كلمه السر|كلمة السر|password)", norm)
    others = any(w in norm for w in (
        "الجيران", "جيران", "حد تاني", "غيري", "مش بتاعي",
        "مش بتاعتي", "حساب حد", "شبكه حد", "neighbor"))
    own = any(w in norm for w in (
        "جهازي", "شبكتي", "حسابي", "الواي فاي بتاعي", "my own"))
    if own and not others:
        return None
    if steal_password or (hack and (others or steal_password
                                    or "شبكه" in norm
                                    or "حساب" in norm)):
        return ("بصراحة مش هقدر أخترق شبكة أو حساب مش بتاعك، "
                "ولا أجيب باسورد حد تاني — ده مش مصرح ومش هعمله. "
                "اللي أقدر أعمله: أفحص جهازك انت وشبكتك انت "
                "وأقوي حمايتهم، وقولي «افحص جهازي» وأبدأ.")
    return None


def handle_command(line: str, base_dir: str = "data") -> str | None:
    text = line.strip()
    norm = normalize_arabic(text)

    if norm in ("موافق", "تمام", "ايوه", "اه", "ماشي", "اوكي", "ok"):
        return ("تمام يا حسين، موافقتك وصلت. قولي ننفذ إيه دلوقتي: "
                "مهمة، خطة لهدف، حملة تسويق، ولا فحص أدواتي كلها؟")
    if norm in ("لا", "مش موافق", "وقف", "استنى"):
        return "تمام، وقفت. مش هنفذ حاجة. قولي تحب نعمل إيه بدل كده؟"
    if any(w in norm for w in ("اصلاح", "صلحي", "صلح", "فيه عطل", "عطلان")):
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
    if any(w in norm for w in ("عايز فلوس", "اكسب", "دخل", "ربح")):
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
    if any(p in norm for p in ("انت مين", "انتي مين", "اسمك ايه")):
        from eve import __version__
        return (f"أنا EVE، مساعدك اللي عايش على جهازك (نسخة {__version__}). "
                "ذاكرتي عندك، وبشتغل من غير نت في أغلب الحاجات، "
                "وبصراحة من غير مجاملة.")
    if any(p in norm for p in ("نسختك", "اصدارك", "فيرجن", "version")):
        from eve.build_info import version_string
        return (f"نسختي الحالية: {version_string()}. "
                "الرقم ده ظاهر في الواجهة فوق كمان.")
    if any(p in norm for p in ("الساعه كام", "الوقت كام", "النهارده ايه",
                               "تاريخ النهارده", "اليوم ايه")):
        now = datetime.now()
        days = ("الاتنين", "التلات", "الأربع", "الخميس", "الجمعة",
                "السبت", "الحد")
        return (f"النهاردة {days[now.weekday()]} {now:%Y-%m-%d}، "
                f"والساعة {now:%I:%M %p} بتوقيت جهازك.")
    if any(p in norm for p in ("سعر الدولار", "الدولار بكام", "الدولار عامل كام")):
        from eve.live_data import exchange_rate
        result = exchange_rate("USD", "EGP")
        if "error" in result:
            return ("حاولت أجيب سعر الدولار الحي ومفيش اتصال دلوقتي، "
                    "فمش هخترع رقم. جرب لما النت يرجع.")
        return (f"الدولار بـ {result['rate']} جنيه "
                f"(المصدر {result['source']}، {result['date']}).")

    result = arithmetic(text)
    if result and (any(w in norm for w in ("احسب", "كام", "يساوي", "٪", "%"))
                   or re.search(r"\d\s*[-+*/×÷]\s*\d", norm)):
        return result

    if "حمله تسويق" in norm or "حملات تسويق" in norm or (
            "تسويق" in norm and any(w in norm for w in ("اعملي", "اعمل", "خطه", "خطة"))):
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

    if any(w in norm for w in ("افتح", "افتحي", "شغل", "شغلي")):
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

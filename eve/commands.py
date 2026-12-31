"""Everyday commands: EVE responds to what Housein actually says.

Arithmetic in Arabic digits, opening apps, writing files, marketing
campaigns, organizing, translating common words, and a frank help.
External execution stays governed: opening an app or writing a file
in EVE's own folder is allowed; deleting/money/publishing is not.
"""

from __future__ import annotations

import ast
import operator
import os
import re
import subprocess
import sys
from pathlib import Path

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub,
        ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod,
        ast.USub: operator.neg}

_APPS = {
    "المفكرة": ("notepad.exe", "gedit"),
    "الآلة الحاسبة": ("calc.exe", "gnome-calculator"),
    "الحاسبة": ("calc.exe", "gnome-calculator"),
    "المتصفح": (None, None),
    "الملفات": ("explorer.exe", "nautilus"),
}

_WORDS = {
    "hello": "أهلًا", "thank you": "شكرًا", "thanks": "شكرًا",
    "computer": "كمبيوتر", "money": "فلوس", "work": "شغل",
    "success": "نجاح", "future": "مستقبل", "learn": "يتعلم",
}


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.left), _eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    raise ValueError("unsupported")


def arithmetic(line: str) -> str | None:
    text = line.translate(_ARABIC_DIGITS)
    text = re.sub(r"احسب|كام|يساوي|في|×", lambda m: "*" if m.group() in ("في", "×") else " ", text)
    text = text.replace("زائد", "+").replace("ناقص", "-").replace("على", "/")
    expr = "".join(c for c in text if c in "0123456789.+-*/()% ")
    if not re.search(r"\d\s*[-+*/%]\s*\d", expr):
        return None
    try:
        value = _eval(ast.parse(expr.strip(), mode="eval"))
    except Exception:
        return "المعادلة مش واضحة. اكتبها زي: احسب 5 في 6."
    shown = int(value) if float(value).is_integer() else round(value, 4)
    return f"النتيجة: {shown}"


def handle_command(line: str, base_dir: str = "data") -> str | None:
    text = line.strip()

    if text in ("ساعدني", "مساعدة", "help", "تقدر تعمل ايه", "بتعملي ايه"):
        return ("أقدر: أسجل مهام وعادات، أحسب، أفتح برامج، أكتب ملفات، "
                "أبني مشاريع ومواقع، أفحص روابط وملفات، أحاكي قرارات "
                "ومشاريع تجارية، أعمل خطط تسويق ومحتوى، أجيب طقس "
                "وسعر دولار حقيقي، وأنظم وأحاسب. قولي طلبك بالمصري "
                "وأنا أنفذ، وموافقتك قبل الفلوس والنشر والحذف.")

    result = arithmetic(text)
    if result and ("احسب" in text or re.search(r"\d\s*[-+*/×]\s*\d", text.translate(_ARABIC_DIGITS))):
        return result

    if "حملة تسويق" in text or "حملات" in text and "تسويق" in text:
        from eve.marketing import content_plan
        plan = content_plan("منتجك")
        days = "\n".join(f"- {d}" for d in plan[:7]) if isinstance(plan, list) else str(plan)
        return ("خطة حملة تسويق 7 أيام:\n" + days +
                "\nقولي المنتج والميزانية وأنا أحاكي الربح قبل ما تصرف مليم.")

    for name, (win, linux) in _APPS.items():
        if name in text and any(w in text for w in ("افتح", "شغل", "افتحي")):
            if name == "المتصفح":
                import webbrowser
                webbrowser.open("https://www.google.com")
                return "فتحت المتصفح."
            cmd = win if sys.platform.startswith("win") else linux
            try:
                subprocess.Popen([cmd])  # noqa: S603 - fixed app names only
                return f"فتحت {name}."
            except Exception:
                return f"مش قادرة أفتح {name} على الجهاز ده. جرب تفتحها بنفسك وأنا أكمل معاك."

    if "اكتب ملف" in text or "اعمل ملف" in text:
        folder = Path(base_dir) / "files"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "eve-note.txt"
        content = re.sub(r".*?(اكتب ملف|اعمل ملف)\s*", "", text) or "ملحوظة من EVE لحسين"
        path.write_text(content + "\n", encoding="utf-8")
        return f"كتبت الملف في {path} بمحتوى: {content}"

    if "نظم ملفاتي" in text or "نظمي ملفاتي" in text:
        return ("قولي مسار المجلد وأنا أصنف ملفاته حسب النوع وأقولك "
                "المكرر منها، ومش هنقل ولا همسح حاجة من غير موافقتك.")

    if text.startswith("ترجم"):
        word = text.replace("ترجم", "").strip().lower()
        if word in _WORDS:
            return f"{word} يعني: {_WORDS[word]}"
        return ("الكلمة دي مش في قاموسي الصغير. النسخة الكاملة على "
                "الكمبيوتر هتترجم أكتر مع الوقت، وقولي الجملة وأنا أساعدك فيها.")

    if "موسيقى" in text and any(w in text for w in ("شغل", "افتح")):
        import webbrowser
        webbrowser.open("https://www.youtube.com/results?search_query=music")
        return "فتحت لك الموسيقى في المتصفح."

    return None

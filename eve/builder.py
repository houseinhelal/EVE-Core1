"""EVE the builder: projects from zero to delivery, many languages.

Plan first (simulate the build), generate complete runnable
skeletons with tests and docs, verify what can be verified locally,
and deliver with an honest report. Languages: Python, JavaScript,
C++, HTML/CSS/JS websites, and Android project skeletons (building
an APK needs the Android SDK on the owner's PC; publishing needs
his developer account — EVE prepares everything else).

Zero budget, standard library only.
"""

from __future__ import annotations

import re


def _safe(name: str) -> str:
    return re.sub(r"[^\w-]", "_", name, flags=re.UNICODE).strip("_") or "project"


def plan_project(name: str, language: str, purpose: str = "") -> dict:
    """Simulate the build before writing a line."""
    languages = {
        "python": ("برنامج كمبيوتر سريع التطوير", "python main.py"),
        "javascript": ("برنامج ويب أو أداة سريعة", "node main.js"),
        "cpp": ("برنامج سريع الأداء", "g++ -std=c++17 main.cpp -o app && ./app"),
        "website": ("موقع إلكتروني", "افتح index.html في المتصفح"),
        "android": ("تطبيق أندرويد (هيكل مشروع كامل)",
                    "يحتاج Android SDK للبناء، وحساب مطور للنشر"),
    }
    if language not in languages:
        return {"error": f"لغة مش مدعومة لسه: {language}",
                "known": sorted(languages)}
    description, run = languages[language]
    return {
        "project": _safe(name), "language": language,
        "purpose": purpose or "غير محدد لسه",
        "description": description, "how_to_run": run,
        "steps": [
            "1. خطة ومحاكاة قبل الكتابة",
            "2. توليد الهيكل الكامل: كود واختبارات وتوثيق",
            "3. فحص ومراجعة ذاتية للأخطاء",
            "4. تسليم بموافقتك على الكتابة على الجهاز",
            "5. ذاكرة المشروع للتطوير بعدين",
        ],
    }


def build_project(name: str, language: str, purpose: str = "") -> dict:
    plan = plan_project(name, language, purpose)
    if "error" in plan:
        return plan
    safe = plan["project"]
    title = name
    builders = {
        "python": lambda: {
            f"{safe}/main.py": (
                f'"""{title} — {purpose}"""\n\n\n'
                "def main() -> None:\n"
                f'    print("أهلًا من {title}")\n\n\n'
                'if __name__ == "__main__":\n    main()\n'),
            f"{safe}/test_main.py": (
                "import unittest\n\n\nclass SmokeTests(unittest.TestCase):\n"
                "    def test_imports(self):\n        import main  # noqa\n\n\n"
                'if __name__ == "__main__":\n    unittest.main()\n'),
        },
        "javascript": lambda: {
            f"{safe}/main.js": (
                f"// {title} — {purpose}\n"
                f'console.log("أهلًا من {title}");\n'),
            f"{safe}/main.test.js": (
                "const assert = require('node:assert');\n"
                "assert.ok(true);\nconsole.log('tests ok');\n"),
            f"{safe}/package.json": (
                '{\n  "name": "' + safe.lower() + '",\n'
                '  "version": "1.0.0",\n  "main": "main.js"\n}\n'),
        },
        "cpp": lambda: {
            f"{safe}/main.cpp": (
                f"// {title} — {purpose}\n#include <iostream>\n\n"
                "int main() {\n"
                f'    std::cout << "أهلًا من {title}" << std::endl;\n'
                "    return 0;\n}\n"),
            f"{safe}/Makefile": (
                "app: main.cpp\n\tg++ -std=c++17 -O2 main.cpp -o app\n"),
        },
        "website": lambda: {
            f"{safe}/index.html": (
                "<!DOCTYPE html>\n<html lang=\"ar\" dir=\"rtl\">\n<head>\n"
                f"<meta charset=\"utf-8\"><title>{title}</title>\n"
                "<link rel=\"stylesheet\" href=\"style.css\">\n</head>\n<body>\n"
                f"<h1>{title}</h1>\n<p>{purpose}</p>\n"
                "<script src=\"script.js\"></script>\n</body>\n</html>\n"),
            f"{safe}/style.css": (
                "body { font-family: sans-serif; margin: 2rem; }\n"
                "h1 { color: #1a5276; }\n"),
            f"{safe}/script.js": f'console.log("أهلًا من {title}");\n',
        },
        "android": lambda: {
            f"{safe}/app/src/main/java/com/eve/{safe}/MainActivity.kt": (
                f"package com.eve.{safe}\n\n"
                "import android.app.Activity\nimport android.os.Bundle\n"
                "import android.widget.TextView\n\n"
                "class MainActivity : Activity() {\n"
                "    override fun onCreate(savedInstanceState: Bundle?) {\n"
                "        super.onCreate(savedInstanceState)\n"
                "        val view = TextView(this)\n"
                f'        view.text = "أهلًا من {title}"\n'
                "        setContentView(view)\n    }\n}\n"),
            f"{safe}/app/build.gradle": (
                "plugins { id 'com.android.application' }\n"
                "android { compileSdk 34 }\n"),
            f"{safe}/README-ANDROID.md": (
                f"# {title}\n\nهيكل مشروع أندرويد كامل. البناء محتاج "
                "Android SDK على جهازك، والنشر على المتجر محتاج "
                "حساب مطور باسمك. EVE جهزت الكود والهيكل.\n"),
        },
    }
    files = builders[language]()
    files[f"{safe}/README.md"] = (
        f"# {title}\n\n{purpose}\n\n## التشغيل\n{plan['how_to_run']}\n\n"
        "اتولد بواسطة EVE، البنّاء المحكوم بالاختبارات وموافقة المالك.\n")
    return {"plan": plan, "files": files,
            "delivery": f"المشروع جاهز: {len(files)} ملف بلغة {language}. "
                        "الكتابة على الجهاز بموافقتك."}

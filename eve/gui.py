"""EVE's PC interface: a simple chat window, no commands needed.

Built on tkinter (Python standard library, zero budget) so it runs
on any PC with Python. The window is a thin face over ColonyRuntime:
type in plain Arabic, EVE answers. The logic is separable and
testable headlessly; the window itself only opens on a real PC.
"""

from __future__ import annotations

import math

from eve.orchestrator import TOOLS
from eve.runtime import ColonyRuntime


class ColonyView:
    """The living colony: EVE's core with tool-cells orbiting it.

    Headless-testable geometry; the tkinter canvas draws it.
    The active cell lights up, so Housein sees who is working.
    """

    CELLS = ["brain", "missions", "builder", "fields",
             "digital_income", "commerce", "office", "evolve"]

    def __init__(self, width: int = 720, height: int = 300):
        self.width = width
        self.height = height
        self.active: str | None = None
        self.angle = 0.0

    def tick(self, step: float = 0.02) -> None:
        self.angle += step

    def positions(self) -> dict[str, tuple[float, float]]:
        cx, cy = self.width / 2, self.height / 2
        radius = min(self.width, self.height) * 0.38
        result = {}
        for index, name in enumerate(self.CELLS):
            theta = self.angle + index * 2 * math.pi / len(self.CELLS)
            result[name] = (cx + radius * math.cos(theta) * 1.6,
                            cy + radius * math.sin(theta))
        return result

    def activate_for(self, text: str) -> str | None:
        routes = {
            "brain": ("اختار", "قرار", "حاكي"),
            "missions": ("فكرني", "مهامي", "عادة"),
            "builder": ("ابني", "موقع", "برنامج"),
            "fields": ("رابط", "فيروس", "حماية", "احسب"),
            "digital_income": ("قناة", "محتوى", "عمولة"),
            "commerce": ("متجر", "منتج", "تجارة"),
            "office": ("بحث", "ملفات", "حسابات"),
            "evolve": ("افحصي نفسك", "طوري نفسك"),
        }
        for name, words in routes.items():
            if any(word in text for word in words):
                self.active = name
                return name
        self.active = None
        return None

    def label(self, name: str) -> str:
        return TOOLS.get(name, name)


class ChatController:
    """Headless-testable brain behind the window."""

    def __init__(self, db_path: str = "data/eve.db"):
        self.runtime = ColonyRuntime(db_path=db_path)
        self.history: list[tuple[str, str]] = []

    def send(self, text: str) -> str:
        line = text.strip()
        if not line:
            return ""
        reply = self.runtime.handle(line)
        self.history.append((line, reply))
        del self.history[:-200]  # bounded: always-on window, small RAM
        return reply

    def greeting(self) -> str:
        profile = self.runtime.missions.profile()
        name = profile.get("name")
        return (
            f"أهلًا {name}، أنا EVE. كلمني بالمصري العادي وأنا أنفذ."
            if name else
            "أهلًا، أنا EVE. كلمني بالمصري العادي وأنا أنفذ. "
            "قولي اسمك عشان أعرفك."
        )


def launch_gui(db_path: str = "data/eve.db") -> None:  # pragma: no cover
    """Open the PC window. Requires a display; logic lives above."""
    import tkinter as tk
    from tkinter import scrolledtext

    controller = ChatController(db_path=db_path)
    colony = ColonyView()
    window = tk.Tk()
    window.title(THEME["title"])
    window.geometry("720x760")
    window.configure(bg=THEME["bg"])

    canvas = tk.Canvas(window, width=720, height=300,
                       bg=THEME["bg"], highlightthickness=0)
    canvas.pack(fill="x")

    def draw_colony():
        canvas.delete("all")
        cx, cy = 360, 150
        canvas.create_oval(cx - 45, cy - 45, cx + 45, cy + 45,
                           fill=THEME["accent"], outline="")
        canvas.create_text(cx, cy, text="EVE",
                           font=("Segoe UI", 18, "bold"),
                           fill=THEME["bg"])
        for name, (x, y) in colony.positions().items():
            active = name == colony.active
            color = THEME["accent"] if active else "#173d57"
            canvas.create_line(cx, cy, x, y, fill="#2c5a7c")
            canvas.create_oval(x - 34, y - 18, x + 34, y + 18,
                               fill=color, outline="")
            canvas.create_text(x, y, text=colony.label(name)[:14],
                               font=("Segoe UI", 9),
                               fill=THEME["bg"] if active else THEME["fg"])
        colony.tick()
        window.after(60, draw_colony)

    draw_colony()

    transcript = scrolledtext.ScrolledText(window, wrap="word",
                                           font=("Segoe UI", 12))
    transcript.pack(fill="both", expand=True, padx=8, pady=8)
    transcript.insert("end", f"EVE: {controller.greeting()}\n\n")
    transcript.configure(state="disabled")

    entry = tk.Entry(window, font=("Segoe UI", 12))
    entry.pack(fill="x", padx=8, pady=(0, 8))
    entry.focus_set()

    def on_send(_event=None):
        text = entry.get()
        if not text.strip():
            return
        entry.delete(0, "end")
        colony.activate_for(text)
        reply = controller.send(text)
        transcript.configure(state="normal")
        transcript.insert("end", f"انت: {text}\nEVE: {reply}\n\n")
        transcript.configure(state="disabled")
        transcript.see("end")

    entry.bind("<Return>", on_send)
    tk.Button(window, text="ابعت", command=on_send).pack(pady=(0, 8))
    window.mainloop()


THEME = {
    "bg": "#0f2a3d", "fg": "#f4f1ea", "accent": "#e0a458",
    "font": ("Segoe UI", 12), "title": "EVE — مساعد حسين",
}
QUICK_ACTIONS = ["ايه مهامي", "طقس القاهرة", "افحصي نفسك",
                 "تقرير أسبوعي", "ايه أدواتك؟"]

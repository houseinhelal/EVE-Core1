"""EVE's PC interface: a simple chat window, no commands needed.

Built on tkinter (Python standard library, zero budget) so it runs
on any PC with Python. The window is a thin face over ColonyRuntime:
type in plain Arabic, EVE answers. The logic is separable and
testable headlessly; the window itself only opens on a real PC.
"""

from __future__ import annotations

from eve.runtime import ColonyRuntime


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
    window = tk.Tk()
    window.title("EVE — مساعدك المتكامل")
    window.geometry("720x560")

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

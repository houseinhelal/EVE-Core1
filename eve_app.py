"""EVE.exe entry point: a real native window on the PC, not a web page.

Packaging notes (verified 2027-01-02, see EVE-packaging-verification.md):
- Memory lives in a per-user writable folder, never relative to the
  current working directory. A shortcut, Program Files install, or a
  different launch folder must not scatter or lose EVE's memory, and a
  non-admin user cannot write under Program Files.
- The local server binds a free port (port=0) so a second launch or
  another program on the old fixed port cannot make EVE fail to open.
- If the native window (pywebview) is unavailable, fall back to the
  default browser and record why in eve.log next to the memory, instead
  of failing silently.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def data_dir() -> Path:
    """Per-user writable folder for EVE's memory and log."""
    override = os.environ.get("EVE_DATA_DIR")
    if override:
        path = Path(override)
    elif sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(base) / "EVE"
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        path = Path(base) / "EVE"
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    """Memory DB path, migrating a legacy ./data/eve.db once if present."""
    target = data_dir() / "eve.db"
    if not target.exists():
        legacy_candidates = [Path.cwd() / "data" / "eve.db"]
        if getattr(sys, "frozen", False):  # PyInstaller one-file exe
            legacy_candidates.append(Path(sys.executable).parent / "data" / "eve.db")
        for legacy in legacy_candidates:
            try:
                if legacy.is_file() and legacy.resolve() != target.resolve():
                    shutil.copy2(legacy, target)
                    break
            except OSError:
                continue
    return target


def _log(message: str) -> None:
    try:
        with open(data_dir() / "eve.log", "a", encoding="utf-8") as handle:
            handle.write(message + "\n")
    except OSError:
        pass


def main() -> None:
    from eve.webui import launch_webui

    server = launch_webui(db_path=str(db_path()), port=0, open_browser=False)
    # ONE central brain for Android too: same runtime/DB, pairing-code
    # auth, chat scope only. LAN only when owner opts in explicitly
    # (EVE_CENTRAL_LAN=1); pairing code written next to the memory.
    central = None
    try:
        import threading

        from eve.central_api import make_server
        from eve.runtime import ColonyRuntime
        lan = os.environ.get("EVE_CENTRAL_LAN") == "1"
        phone_runtime = ColonyRuntime(db_path=str(db_path()))
        phone_runtime.conversation_id = "android"
        central = make_server(
            chat_handler=phone_runtime,
            host="0.0.0.0" if lan else "127.0.0.1",
            port=8767, allow_lan=lan,
            db_path=str(data_dir() / "eve-central.db"))
        threading.Thread(target=central.serve_forever, daemon=True).start()
        code = central.brain.create_pairing_code()
        (data_dir() / "pairing-code.txt").write_text(
            f"EVE central brain port 8767\n"
            f"LAN enabled: {lan} (set EVE_CENTRAL_LAN=1 to pair phone)\n"
            f"Pairing code (5 minutes, single use): {code}\n",
            encoding="utf-8")
    except Exception as error:
        _log(f"central API unavailable ({error!r})")
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    try:
        import webview

        webview.create_window(
            "EVE — مساعد حسين", url, width=1280, height=820)
        webview.start()
    except Exception as error:  # no pywebview / no WebView2 runtime
        _log(f"native window unavailable ({error!r}); opened browser at {url}")
        import time
        import webbrowser

        webbrowser.open(url)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
    finally:
        if central is not None:
            central.shutdown()
        server.shutdown()


if __name__ == "__main__":
    main()

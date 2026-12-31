"""EVE.exe entry point: double-click opens the living colony."""

from eve.gui import launch_gui

if __name__ == "__main__":
    launch_gui(db_path="data/eve.db")

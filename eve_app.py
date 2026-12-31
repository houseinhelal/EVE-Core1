"""EVE.exe entry point: double-click opens the world-class UI."""

import time

from eve.webui import launch_webui

if __name__ == "__main__":
    launch_webui(db_path="data/eve.db")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass

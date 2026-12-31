"""EVE.exe: a real native window on the PC, not a web page."""

from eve.webui import launch_webui

if __name__ == "__main__":
    server = launch_webui(db_path="data/eve.db", open_browser=False)
    port = server.server_address[1]
    try:
        import webview

        webview.create_window(
            "EVE — مساعد حسين", f"http://127.0.0.1:{port}/",
            width=1280, height=820)
        webview.start()
    except Exception:
        import time
        import webbrowser

        webbrowser.open(f"http://127.0.0.1:{port}/")
        while True:
            time.sleep(3600)

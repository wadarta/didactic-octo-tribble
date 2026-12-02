"""WhatsApp Web in its own window (embedded browser engine). The login (QR scan) is remembered between runs."""
import os
import sys

URL = "https://web.whatsapp.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")


def data_dir():
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    d = os.path.join(base, "HotspotMonitor", "whatsapp")
    os.makedirs(d, exist_ok=True)
    return d


def main():
    try:
        import webview
    except Exception:  # noqa: BLE001
        import webbrowser
        webbrowser.open(URL)
        return
    webview.create_window("WhatsApp Web", URL, width=1150, height=760, min_size=(700, 500))
    webview.start(private_mode=False, storage_path=data_dir(), user_agent=UA)


if __name__ == "__main__":
    main()

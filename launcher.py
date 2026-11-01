import os
import threading
import time
import webbrowser
from pathlib import Path

from run import app
from waitress import serve


BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)


def open_browser():
    time.sleep(2)
    webbrowser.open("http://127.0.0.1:5000")


if __name__ == "__main__":
    threading.Thread(target=open_browser, daemon=True).start()
    serve(app, host="127.0.0.1", port=5000)
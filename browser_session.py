"""Launch a normal Chrome or Edge window with a persistent profile and attach over CDP.

Profiles live under ``profiles_dir()`` from config.py. The browser is started
with ``--remote-debugging-port`` and a private ``--user-data-dir`` so the session
survives between runs and does not touch the everyday browser profile.

Playwright connects to the live browser. Cookies and credentials stay in the
browser and are never logged.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from config import profiles_dir

CHROME_CANDIDATES = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
    Path("/usr/bin/google-chrome"),
    Path("/usr/bin/chromium"),
    Path("/usr/bin/chromium-browser"),
]


def profile_dir(label: str) -> Path:
    path = profiles_dir() / label
    path.mkdir(parents=True, exist_ok=True)
    return path


def _ports_file() -> Path:
    root = profiles_dir()
    root.mkdir(parents=True, exist_ok=True)
    return root / "__ports.json"


def port_for(label: str) -> int:
    path = _ports_file()
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if label not in data:
        data[label] = 9340 + len(data)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return int(data[label])


def _cdp_alive(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as resp:
            return resp.status == 200
    except Exception:
        return False


def browser_exe() -> Path:
    for candidate in CHROME_CANDIDATES:
        if candidate.exists():
            return candidate
    raise FileNotFoundError("No Chrome or Edge installation found")


def _kill_port_chrome(port: int) -> None:
    if not _cdp_alive(port):
        return
    if os.name == "nt":
        script = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "
                  "'*--remote-debugging-port=" + str(port) + "*' } | ForEach-Object { "
                  "Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", script],
                           capture_output=True, timeout=30)
        except Exception:
            pass
    else:
        try:
            subprocess.run(["pkill", "-f", f"--remote-debugging-port={port}"],
                           capture_output=True, timeout=30)
        except Exception:
            pass
    deadline = time.time() + 10
    while time.time() < deadline and _cdp_alive(port):
        time.sleep(0.5)


def launch(label: str) -> tuple[int, subprocess.Popen]:
    port = port_for(label)
    _kill_port_chrome(port)
    exe = browser_exe()
    args = [
        str(exe),
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir(label)}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-session-crashed-bubble",
        "--hide-crash-restore-bubble",
        "--window-size=1400,900",
        "--window-position=80,60",
        "--disable-backgrounding-occluded-windows",
        "--disable-features=CalculateNativeWinOcclusion",
        "about:blank",
    ]
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 40
    while time.time() < deadline:
        if _cdp_alive(port):
            return port, proc
        time.sleep(0.5)
    raise TimeoutError(f"CDP endpoint did not come up on port {port}")


@contextmanager
def session(label: str):
    from playwright.sync_api import sync_playwright

    port, proc = launch(label)
    pw = sync_playwright().start()
    browser = None
    try:
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.pages[0] if context.pages else context.new_page()
        try:
            for existing in context.pages:
                existing.on("dialog", lambda dialog: dialog.accept())
            page.on("dialog", lambda dialog: dialog.accept())
            context.on("page", lambda p: p.on("dialog", lambda dialog: dialog.accept()))
        except Exception:
            pass
        yield page
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        grace = float(os.environ.get("SESSION_CLEANUP_GRACE", "20"))
        if grace > 0:
            timer = threading.Timer(grace, lambda: os._exit(0))
            timer.daemon = True
            timer.start()
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass

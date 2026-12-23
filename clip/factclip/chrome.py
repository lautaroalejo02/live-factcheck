"""Headless Google Chrome over the DevTools protocol, for frame capture.

No Puppeteer or Playwright: Chrome is started with `--remote-debugging-port=0`,
the port is read from `DevToolsActivePort` in a throwaway profile, and commands
go over one WebSocket with the `websockets` package the backend already uses.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

from websockets.sync.client import connect

MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


class ChromeError(RuntimeError):
    pass


def find_chrome() -> str:
    candidates = [
        os.environ.get("FACTCLIP_CHROME", ""),
        MAC_CHROME,
        str(Path.home() / MAC_CHROME.lstrip("/")),
        shutil.which("google-chrome") or "",
        shutil.which("chromium") or "",
        shutil.which("chrome") or "",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise ChromeError("Google Chrome not found. Install it, or set FACTCLIP_CHROME to the browser binary.")


class Chrome:
    def __init__(self, width: int, height: int, *, binary: str | None = None) -> None:
        self.width = width
        self.height = height
        self.binary = binary or find_chrome()
        self._profile = tempfile.TemporaryDirectory(prefix="factclip-chrome-")
        self._process: subprocess.Popen[bytes] | None = None
        self._ws = None
        self._next_id = 0

    def __enter__(self) -> "Chrome":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def start(self) -> None:
        args = [
            self.binary,
            "--headless=new",
            "--remote-debugging-port=0",
            f"--user-data-dir={self._profile.name}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--mute-audio",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            "--force-color-profile=srgb",
            "--font-render-hinting=none",
            f"--window-size={self.width},{self.height}",
            "about:blank",
        ]
        self._process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = Path(self._profile.name) / "DevToolsActivePort"
        deadline = time.monotonic() + 20
        # The port file can exist before it is complete, and the endpoint can refuse a
        # connection for a moment after it is written: poll both until the deadline.
        page = None
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                raise ChromeError("Chrome exited during startup")
            lines = port_file.read_text().splitlines() if port_file.is_file() else []
            if len(lines) >= 2 and lines[0].strip().isdigit():
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{lines[0].strip()}/json/list", timeout=5) as response:
                        targets = json.load(response)
                except (OSError, ValueError) as exc:
                    last_error = exc
                else:
                    page = next((target for target in targets if target.get("type") == "page"), None)
                    if page is not None:
                        break
            time.sleep(0.05)
        if page is None:
            detail = f": {last_error}" if last_error else ""
            raise ChromeError(f"Chrome did not open a DevTools page in time{detail}")
        self._ws = connect(page["webSocketDebuggerUrl"], max_size=None, open_timeout=10)
        self.send("Page.enable")
        self.send("Runtime.enable")
        self.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": self.width, "height": self.height, "deviceScaleFactor": 1, "mobile": False},
        )
        self.send("Emulation.setDefaultBackgroundColorOverride", {"color": {"r": 0, "g": 0, "b": 0, "a": 0}})

    def send(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 60) -> dict[str, Any]:
        if self._ws is None:
            raise ChromeError("Chrome is not started")
        self._next_id += 1
        message_id = self._next_id
        self._ws.send(json.dumps({"id": message_id, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ChromeError(f"{method} timed out")
            reply = json.loads(self._ws.recv(timeout=remaining))
            if reply.get("id") != message_id:
                continue
            if "error" in reply:
                raise ChromeError(f"{method}: {reply['error'].get('message')}")
            return reply.get("result", {})

    def open(self, path: Path) -> None:
        self.send("Page.navigate", {"url": path.resolve().as_uri()})
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            state = self.evaluate("document.readyState")
            if state == "complete" and self.evaluate("typeof window.__scene") == "object":
                return
            time.sleep(0.05)
        raise ChromeError(f"page did not load: {path}")

    def evaluate(self, expression: str) -> Any:
        result = self.send("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            description = details.get("exception", {}).get("description") or details.get("text")
            raise ChromeError(f"script error: {description}")
        return result.get("result", {}).get("value")

    def screenshot(self, out: Path) -> None:
        result = self.send(
            "Page.captureScreenshot",
            {
                "format": "png",
                "fromSurface": True,
                "captureBeyondViewport": False,
                "optimizeForSpeed": True,
                "clip": {"x": 0, "y": 0, "width": self.width, "height": self.height, "scale": 1},
            },
        )
        out.write_bytes(base64.b64decode(result["data"]))

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._process is not None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
            self._process = None
        # Chrome's helper processes can still be writing to the profile for a moment
        # after the browser exits; retry, then leave a stray temp folder rather than fail.
        for attempt in range(5):
            try:
                self._profile.cleanup()
                return
            except OSError:
                time.sleep(0.1 * (attempt + 1))
        shutil.rmtree(self._profile.name, ignore_errors=True)

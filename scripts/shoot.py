#!/usr/bin/env python3
"""Screenshot console pages over the Chrome DevTools Protocol.

Headless Chrome cannot be handed a localStorage value on the command line, and
the API key must never travel in a URL, so we open the origin, set the key via
CDP, then navigate to each page.
"""
import base64
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from websocket import create_connection  # websocket-client

CHROME = "google-chrome-stable"
PORT = 9222


def cdp_targets():
    with urllib.request.urlopen(f"http://localhost:{PORT}/json", timeout=10) as r:
        return json.load(r)


class Tab:
    def __init__(self, ws_url):
        self.ws = create_connection(ws_url, timeout=40)
        self.n = 0

    def send(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    def goto(self, url, settle=3.0):
        self.send("Page.navigate", url=url)
        time.sleep(settle)

    def eval(self, expr):
        return self.send(
            "Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True
        )

    def shot(self, path):
        res = self.send("Page.captureScreenshot", format="png")
        Path(path).write_bytes(base64.b64decode(res["data"]))


def main():
    base = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:5174"
    key = Path(sys.argv[2]).read_text().strip()
    outdir = Path(sys.argv[3] if len(sys.argv) > 3 else ".demo/shots")
    outdir.mkdir(parents=True, exist_ok=True)

    proc = subprocess.Popen(
        [
            CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
            "--hide-scrollbars", "--window-size=1440,1000",
            f"--remote-debugging-port={PORT}",
            # Chrome rejects CDP websockets whose Origin it does not know.
            "--remote-allow-origins=*",
            "--user-data-dir=/tmp/vastre-chrome", base,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ws_url = None
        for _ in range(40):
            time.sleep(0.5)
            try:
                pages = [t for t in cdp_targets() if t["type"] == "page"]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                continue
        if not ws_url:
            sys.exit("could not attach to Chrome")

        tab = Tab(ws_url)
        tab.send("Page.enable")
        tab.send("Runtime.enable")
        tab.goto(base, settle=2.5)
        tab.eval(f"localStorage.setItem('vastre_key', {json.dumps(key)})")

        pages = dict(
            p.split("=", 1) for p in (
                os.environ.get("SHOOT_PAGES")
                or "search=/create,instances=/instances,billing=/billing,machines=/machines"
            ).split(",")
        )
        for name, path in pages.items():
            tab.goto(f"{base}{path}", settle=4.0)
            out = outdir / f"{name}.png"
            tab.shot(out)
            print(f"  {name:<10} -> {out}")
    finally:
        proc.terminate()


if __name__ == "__main__":
    main()

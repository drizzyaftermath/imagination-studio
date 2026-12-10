#!/usr/bin/env python3
"""Ours (Choppers): a small page on port 7870 while Imagination Studio installs on the first start (about 100 GB of
models and a few CUDA engines to build: 30 to 60 minutes), so "Open" shows how it's going instead of an error.
It shows only the install's current step (its "==> " lines), never the log itself, and reloads itself every 20 s
with the same address, so the ?key= sign-in in the link still works once the studio has taken the port over.

  status_page.py LOG [--failed]
"""
from __future__ import annotations

import html
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOG = Path(sys.argv[1] if len(sys.argv) > 1 else "/workspace/imagination/install.log")
FAILED = "--failed" in sys.argv
STARTED = time.time()


def errors() -> list[str]:
    """The install's own failure lines (✗, "error:"), the last few, shortened: what went wrong, without the log."""
    try:
        lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    bad = [l.strip() for l in lines if "\u2717" in l or "error:" in l.lower() or l.startswith("Traceback")]
    return [l[:300] for l in bad[-5:]]


def steps() -> list[str]:
    try:
        lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [l[4:].strip() for l in lines if l.startswith("==> ")][-6:]


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        done = steps()
        mins = int((time.time() - STARTED) // 60)
        head = ("The install stopped before the studio was ready. Open the Terminal (user imagination, your passcode) "
                "and read /workspace/imagination/install.log." if FAILED else
                f"Imagination Studio is installing on this Pod ({mins} min so far). The first start downloads about "
                "100 GB of models to your volume and builds its engines for this GPU: 30 to 60 minutes. Later starts "
                "take a minute or two. This page reloads by itself and becomes the studio when it's ready.")
        body = (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                f"{'' if FAILED else '<meta http-equiv=refresh content=20>'}<title>Imagination Studio: installing</title>"
                "<body style='font:16px system-ui;max-width:640px;margin:40px auto;padding:0 16px;color:#ddd;background:#111'>"
                f"<h2>Imagination Studio</h2><p>{html.escape(head)}</p>"
                + ("<p>Steps so far:</p><ul>" + "".join(f"<li>{html.escape(s)}</li>" for s in done) + "</ul>" if done else "")
                + ("<p>What went wrong:</p><pre style='white-space:pre-wrap;color:#f99'>"
                   + html.escape("\n".join(errors())) + "</pre>" if FAILED and errors() else "")
                + "<p style='color:#888;font-size:13px'>Imagination Studio by keys+Wasserman (Keys (drowzeys) and Sam "
                  "Wasserman / Wasserman Productions), powered by TensorFold. Apache-2.0.</p></body>")
        data = body.encode()
        self.send_response(200)   # RunPod's proxy may swap an error status for its own page
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer(("0.0.0.0", 7870), Page).serve_forever()

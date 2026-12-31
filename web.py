"""The local website: serves static/ and a small JSON API. Only this computer can reach it."""
import json
import os
import re
import shutil
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import analyze
import scan
import store

STATIC = Path(__file__).resolve().parent / "static"
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}
MAX_BODY = 25_000_000


def ai_ready():
    """Whether the claude command is installed and has a login."""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return bool(shutil.which("claude")) and bool(
        os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
        or (home / ".credentials.json").exists())


class Job:
    """The one scan that may run at a time."""

    def __init__(self):
        self.lock, self.running = threading.Lock(), False
        self.log, self.error, self.done, self.title = [], "", None, ""

    def start(self, title, work):
        with self.lock:
            if self.running:
                return False
            self.running, self.title, self.log, self.error, self.done = True, title, [], "", None
        threading.Thread(target=self._run, args=(work,), daemon=True).start()
        return True

    def _run(self, work):
        try:
            self.done = work(self.log.append)["id"]
        except scan.ScanError as e:
            self.error = str(e)
        except Exception as e:      # the page must hear about any failure, or it would wait forever
            self.error = f"Unexpected problem: {type(e).__name__}: {e}"
        finally:
            self.running = False

    def state(self):
        return {"running": self.running, "title": self.title, "log": self.log[-60:],
                "error": self.error, "done": self.done}


def save_uploads(files):
    """Keep uploaded text in data/uploads and return the paths. Never overwrites a different file."""
    folder, paths = store.DATA / "uploads", []
    for f in files:
        name = re.sub(r"[^\w. -]", "_", Path(str(f["name"])).name).lstrip(". ")[:100]
        if Path(name).suffix.lower() not in (".txt", ".md", ".html", ".htm", ".csv"):
            raise scan.ScanError("Only .txt, .md, .html and .csv files can be read.")
        folder.mkdir(parents=True, exist_ok=True)
        path, n = folder / name, 2
        while path.exists() and path.read_text(encoding="utf-8") != str(f["text"]):
            path, n = folder / f"{Path(name).stem}-{n}{Path(name).suffix}", n + 1
        path.write_text(str(f["text"]), encoding="utf-8")
        paths.append(path)
    return paths


def handler(config, port, job):
    hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "whine-tasting", ""

        def log_message(self, *args):
            pass

        def send(self, status, body, kind="application/json"):
            if kind == "application/json":
                body = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                             "connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; "
                             "frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def known_host(self):
            # Another website can point its own name at this computer; its name gives it away.
            if self.headers.get("Host") in hosts:
                return True
            self.send(403, {"error": "Open this site as localhost."})
            return False

        def do_GET(self):
            if not self.known_host():
                return
            path = self.path.split("?")[0]
            if path.startswith("/api/"):
                return self.api(path[5:])
            file = STATIC / (path.strip("/") or "index.html")
            if file.parent != STATIC or file.suffix not in TYPES or not file.is_file():
                return self.send(404, {"error": "Not found."})
            self.send(200, file.read_bytes(), TYPES[file.suffix])

        def api(self, path):
            db = store.open_db()
            try:
                found = None
                if path == "state":
                    found = {"scans": store.scans(db), "job": job.state(), "ai": ai_ready(),
                             "industries": [i["name"] for i in config["industries"]]}
                elif path == "job":
                    found = job.state()
                elif path == "decisions":
                    found = store.decided(db)
                elif m := re.fullmatch(r"(scan|problem)/(\d{1,15})", path):
                    found = getattr(store, m[1])(db, int(m[2]))
                self.send(404 if found is None else 200, {"error": "Not found."} if found is None else found)
            finally:
                db.close()

        def do_POST(self):
            if not self.known_host():
                return
            if (self.headers.get("Origin") not in {f"http://{h}" for h in hosts}
                    or self.headers.get("Content-Type") != "application/json"):
                return self.send(403, {"error": "Requests must come from this site."})
            try:
                size = int(self.headers.get("Content-Length", ""))
                if not 0 <= size <= MAX_BODY:
                    self.close_connection = True
                    return self.send(413, {"error": "That is too large (25 MB at most)."})
                body = json.loads(self.rfile.read(size))
                if self.path == "/api/scan":
                    return self.start_scan(body)
                if self.path == "/api/decision":
                    db = store.open_db()
                    try:
                        store.decide(db, body["problem"], body["status"], body["reach"], body["know"],
                                     body["test"], body["notes"])
                    finally:
                        db.close()
                    return self.send(200, {"ok": True})
                self.send(404, {"error": "Not found."})
            except scan.ScanError as e:
                self.send(400, {"error": str(e)})
            except (ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as e:
                self.send(400, {"error": f"That request could not be read: {e}"})

        def start_scan(self, body):
            if body["kind"] == "broad":
                started = job.start("All industries", lambda say: scan.broad(config, say=say))
            else:
                field = re.sub(r"\s+", " ", str(body["field"])).strip()[:100]
                if not field:
                    raise scan.ScanError("Type a field first.")
                terms = [t.strip()[:80] for t in str(body.get("terms", "")).split(",") if t.strip()][:20]
                use_ai = body.get("ai") is True
                if use_ai and not ai_ready():
                    raise scan.ScanError("AI is not set up. Turn it off, or add a Claude token (see README).")
                if job.running:
                    return self.send(409, {"error": "A scan is already running."})
                uploads = save_uploads(body.get("files", []))
                ai = analyze.AI(config["ai"]) if use_ai else None
                started = job.start(field, lambda say: scan.deep(
                    field, config, ai, terms, body.get("new_terms") is True, imports=uploads, say=say))
            self.send(202 if started else 409, {"ok": True} if started else {"error": "A scan is already running."})

    return Handler


def serve(config, port):
    db = store.open_db()
    scan.adopt_earlier(db, config)
    db.close()
    # Inside Docker this must listen to the container's network; compose.yaml keeps it on this computer.
    server = ThreadingHTTPServer((os.environ.get("WHINE_HOST", "127.0.0.1"), port), handler(config, port, Job()))
    print(f"Open http://localhost:{port}  (Ctrl+C stops it)", flush=True)
    server.serve_forever()

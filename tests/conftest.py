"""Test fixtures: a stateful fake of the DreamHost /v1 API on a local HTTP port."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import pytest

API_KEY = "test-key-not-real"


class FakeDreamHost:
    """Behaves like the DNS parts of DreamHost's /v1 API; never leaves the machine."""

    def __init__(self):
        self.zones = {"example.com": [], "example.co.uk": []}
        self.tasks = {}
        self.requests = []          # (method, path, headers, json_body)
        self.faults = []            # [(method, path_prefix, status, headers, body)]
        self.task_polls_needed = 1  # GET /tasks/x returns "scheduled" this many times first
        self.final_task_status = "success"
        self.page_size = None       # set to emulate offset pagination on GET /dns/{zone}
        self.next_id = 1000
        self.lock = threading.Lock()
        self.seed_value = 0

    # -- helpers for tests
    def add_record(self, zone, name, rtype, value, protected=False):
        self.zones[zone].append({"name": name, "type": rtype, "value": value,
                                 "fields": {"content": value}, "isProtected": protected})

    def txt_values(self, zone, name):
        return [r["value"] for r in self.zones[zone] if r["type"] == "TXT" and r["name"] == name]

    def calls(self, method):
        return [r for r in self.requests if r[0] == method and not r[1].startswith("/v1/tasks")]

    def fail_next(self, method, path_prefix, status, body=None, headers=None, times=1):
        for _ in range(times):
            self.faults.append((method, path_prefix, status, headers or {}, body))

    # -- request handling
    def handle(self, method, path, headers, body):
        """Return (status, headers, json_or_none)."""
        with self.lock:
            self.requests.append((method, path, dict(headers), body))
            for i, (m, p, status, h, b) in enumerate(self.faults):
                if m == method and path.startswith(p):
                    del self.faults[i]
                    return status, h, b
            if headers.get("Authorization") != f"Bearer {API_KEY}":
                return 401, {}, {"code": "unauthorized", "message": "Bad key.",
                                 "correlationId": "c-401"}
            url = urlparse(path)
            parts = [unquote(p) for p in url.path.split("/") if p]
            if parts[:2] == ["v1", "dns"] and len(parts) == 3:
                return self._dns(method, parts[2], parse_qs(url.query), body)
            if parts[:2] == ["v1", "tasks"] and len(parts) == 3 and method == "GET":
                return self._task(parts[2])
            return 404, {}, {"code": "not_found", "message": "No such route."}

    def _dns(self, method, zone, query, body):
        if zone not in self.zones:
            return 404, {}, {"code": "domain_not_found", "message": "Unknown domain.",
                             "correlationId": "c-404"}
        records = self.zones[zone]
        if method == "GET":
            if self.page_size:
                offset = int(query.get("offset", ["0"])[0])
                limit = int(query.get("limit", [str(self.page_size)])[0])
                limit = min(limit, self.page_size)
                return 200, {}, {"data": records[offset:offset + limit],
                                 "meta": {"limit": limit, "offset": offset,
                                          "total": len(records)}}
            return 200, {}, {"data": list(records)}
        if method == "POST":
            for rec in body["records"]:
                content = rec["fields"]["content"]
                self.zones[zone].append({"name": rec["name"], "type": rec["type"],
                                         "value": content, "fields": {"content": content},
                                         "isProtected": False})
            return 202, {}, self._new_task()
        if method == "DELETE":
            crit = body["record"]
            before = len(records)
            self.zones[zone] = [r for r in records
                                if not (r["name"] == crit["name"] and r["type"] == crit["type"]
                                        and r["value"] == crit["value"])]
            if len(self.zones[zone]) == before:
                return 404, {}, {"code": "record_not_found", "message": "No such record."}
            return 202, {}, self._new_task()
        return 405, {}, {"code": "method_not_allowed", "message": "no"}

    def _new_task(self):
        self.next_id += 1
        tid = str(self.next_id)
        self.tasks[tid] = {"polls": 0}
        return {"status": "scheduled", "taskId": tid, "createdAt": "2026-12-06T00:00:00.000Z",
                "completedAt": None}

    def _task(self, tid):
        task = self.tasks.get(tid)
        if task is None:
            return 404, {}, {"code": "task_not_found", "message": "No such task."}
        task["polls"] += 1
        status = ("scheduled" if task["polls"] <= self.task_polls_needed
                  else self.final_task_status)
        return 200, {}, {"status": status, "taskId": tid}


@pytest.fixture
def fake():
    state = FakeDreamHost()

    class Handler(BaseHTTPRequestHandler):
        def _serve(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            body = json.loads(raw) if raw else None
            status, headers, payload = state.handle(self.command, self.path, self.headers, body)
            data = json.dumps(payload).encode() if payload is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_DELETE = do_PUT = _serve

        def log_message(self, *args):  # keep test output quiet
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def no_sleep():
    """A sleep replacement that records requested delays instead of waiting."""
    delays = []
    return delays, delays.append

"""Test fixtures: a stateful fake of the DreamHost /v1 API on a local HTTP port.

The fake follows DreamHost's published API reference for the DNS and Tasks endpoints
(https://developers.dreamhost.com/): Bearer auth, ``GET /v1/dns/{domain}`` with ``name``/``type``
filters (not paginated, 404 for an unknown domain), ``POST``/``DELETE`` returning ``202`` with a
task, ``GET /v1/tasks/{taskId}``, ``Idempotency-Key`` replay/conflict semantics, per-permission
``403`` with ``requiredPermissions``, and the common JSON error body + ``Correlation-ID`` header.
"""

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import pytest

API_KEY = "test-key-not-real"


class FakeDreamHost:
    """Behaves like the DNS parts of DreamHost's /v1 API; never leaves the machine."""

    def __init__(self):
        self.zones = {"example.com": [], "example.co.uk": []}
        self.permissions = {"dns:read", "dns:write"}   # what the test API key may do
        self.tasks = {}
        self.requests = []          # (method, path-with-query, headers, json_body)
        self.faults = []            # [(method, path_prefix, status, headers, body)]
        self.task_polls_needed = 1  # GET /tasks/x returns "scheduled" this many times first
        self.final_task_status = "success"
        self.canonical_txt_quotes = False  # list/store TXT values as '"value"' (canonical form)
        self.idempotency = {}       # key -> (request fingerprint, response)
        self.next_id = 928000
        self.lock = threading.Lock()

    # -- helpers for tests
    def add_record(self, zone, name, rtype, value, protected=False):
        self.zones[zone].append(self._record(zone, name, rtype, value, protected))

    def txt_values(self, zone, name):
        return [self._plain(r["value"]) for r in self.zones[zone]
                if r["type"] == "TXT" and r["name"] == name]

    def calls(self, method):
        """Requests of this method, excluding task polling."""
        return [r for r in self.requests if r[0] == method and not r[1].startswith("/v1/tasks")]

    def fail_next(self, method, path_prefix, status, body=None, headers=None, times=1):
        for _ in range(times):
            self.faults.append((method, path_prefix, status, headers or {}, body))

    @staticmethod
    def _plain(value):
        return value[1:-1] if len(value) > 1 and value[0] == value[-1] == '"' else value

    def _record(self, zone, name, rtype, value, protected=False):
        stored = f'"{self._plain(value)}"' if (rtype == "TXT" and self.canonical_txt_quotes) \
            else value
        fields = {"ip": value} if rtype in ("A", "AAAA") else {"content": self._plain(value)}
        return {"name": name, "domain": name if name == "@" else f"{name}.{zone}",
                "type": rtype, "value": stored, "fields": fields,
                "isProtected": protected, "managedBy": None}

    # -- request handling
    def handle(self, method, path, headers, body):
        """Return (status, headers, json_or_none)."""
        with self.lock:
            self.requests.append((method, path, dict(headers), body))
            correlation = str(uuid.uuid4())
            status, hdrs, payload = self._route(method, path, headers, body)
            hdrs = dict(hdrs)
            hdrs.setdefault("Correlation-ID", correlation)
            if status >= 400 and isinstance(payload, dict):
                payload = dict(payload)
                payload.setdefault("correlationId", hdrs["Correlation-ID"])
            return status, hdrs, payload

    def _route(self, method, path, headers, body):
        for i, (m, p, status, h, b) in enumerate(self.faults):
            if m == method and path.startswith(p):
                del self.faults[i]
                return status, h, b
        if headers.get("Authorization") != f"Bearer {API_KEY}":
            return 401, {"WWW-Authenticate": "Bearer"}, {
                "code": "unauthorized", "message": "Authentication is required or the API key is invalid."}
        url = urlparse(path)
        parts = [unquote(p) for p in url.path.split("/") if p]
        if parts[:2] == ["v1", "dns"] and len(parts) == 3:
            return self._dns(method, parts[2], parse_qs(url.query), headers, body)
        if parts[:2] == ["v1", "tasks"] and len(parts) == 3 and method == "GET":
            return self._task(parts[2])
        return 404, {}, {"code": "not_found", "message": "No such route."}

    @staticmethod
    def _forbidden(permission):
        return 403, {}, {"code": "forbidden",
                         "message": "You do not have permission to perform this operation.",
                         "requiredPermissions": [permission]}

    def _dns(self, method, zone, query, headers, body):
        zone = zone.lower().rstrip(".")
        if method == "GET":
            if "dns:read" not in self.permissions:
                return self._forbidden("dns:read")
        elif "dns:write" not in self.permissions:
            return self._forbidden("dns:write")
        if zone not in self.zones:
            return 404, {}, {"code": "domain_not_found", "message": "The domain was not found."}
        records = self.zones[zone]

        if method == "GET":
            unknown = set(query) - {"name", "type"}
            if unknown:
                return 400, {}, {"code": "invalid_parameter",
                                 "message": "Invalid request parameters.", "details": [
                                     {"field": sorted(unknown)[0], "code": "invalid_value",
                                      "message": "Unknown parameter."}]}
            names = query["name"][0].split(",") if "name" in query else None
            types = query["type"][0].split(",") if "type" in query else None
            data = [r for r in records
                    if (names is None or r["name"] in names)
                    and (types is None or r["type"] in types)]
            return 200, {}, {"data": data}

        replay = self._idempotency(method, zone, headers, body)
        if replay is not None:
            return replay
        if method == "POST":
            err = self._validate_create(body)
            if err:
                return err
            for rec in body["records"]:
                self.zones[zone].append(self._record(zone, rec["name"], rec["type"],
                                                     rec["fields"]["content"]))
            return self._remember(headers, method, zone, body, 202, self._new_task())
        if method == "DELETE":
            crit = (body or {}).get("record") or {}
            for rec in records:
                if (rec["name"], rec["type"], rec["value"]) == (
                        crit.get("name"), crit.get("type"), crit.get("value")):
                    if rec["isProtected"]:
                        return 403, {}, {"code": "dns_record_protected",
                                         "message": "This record is protected."}
                    records.remove(rec)
                    return self._remember(headers, method, zone, body, 202, self._new_task())
            return 404, {}, {"code": "dns_record_not_found",
                             "message": "The DNS record was not found."}
        return 405, {}, {"code": "method_not_allowed", "message": "Method not allowed."}

    @staticmethod
    def _validate_create(body):
        def bad(field, code, msg):
            return 400, {}, {"code": "invalid_parameter", "message": "Invalid request parameters.",
                             "details": [{"field": field, "code": code, "message": msg}]}
        recs = (body or {}).get("records")
        if not isinstance(recs, list) or not 1 <= len(recs) <= 38:
            return bad("records", "out_of_range", "Provide between 1 and 38 records.")
        for i, rec in enumerate(recs):
            name = rec.get("name")
            if not isinstance(name, str) or not 1 <= len(name) <= 255:
                return bad(f"records[{i}].name", "invalid_format", "Name is required.")
            if name.endswith("."):
                return bad(f"records[{i}].name", "invalid_format",
                           "Supply a relative name, not a fully qualified name.")
            if rec.get("type") == "TXT":
                content = (rec.get("fields") or {}).get("content")
                if not isinstance(content, str) or not content or len(content) > 512:
                    return bad(f"records[{i}].fields.content", "invalid_format", "Bad TXT content.")
            if set(rec) - {"name", "type", "fields"}:
                return bad(f"records[{i}]", "invalid_value", "Unknown property.")
        return None

    # -- idempotency (header is an optional UUID; same key + same request replays)
    def _fingerprint(self, method, zone, body):
        return json.dumps([method, zone, body], sort_keys=True)

    def _idempotency(self, method, zone, headers, body):
        key = headers.get("Idempotency-Key")
        if key is None:
            return None
        try:
            uuid.UUID(key)
        except ValueError:
            return 400, {}, {"code": "invalid_parameter", "message": "Invalid request parameters.",
                             "details": [{"field": "Idempotency-Key", "code": "invalid_format",
                                          "message": "Must be a UUID."}]}
        seen = self.idempotency.get(key)
        if seen is None:
            return None
        if seen[0] != self._fingerprint(method, zone, body):
            return 409, {}, {"code": "idempotency_key_conflict",
                             "message": "The idempotency key was used with a different request."}
        return seen[1]

    def _remember(self, headers, method, zone, body, status, payload):
        result = (status, {}, payload)
        key = headers.get("Idempotency-Key")
        if key:
            self.idempotency[key] = (self._fingerprint(method, zone, body), result)
        return result

    # -- tasks
    def _new_task(self):
        self.next_id += 1
        tid = str(self.next_id)           # decimal string, per the API conventions
        self.tasks[tid] = {"polls": 0}
        return {"status": "scheduled", "taskId": tid, "createdAt": "2026-12-06T00:00:00.000Z",
                "completedAt": None}

    def _task(self, tid):
        task = self.tasks.get(tid)
        if task is None:
            return 404, {}, {"code": "task_not_found",
                             "message": "The task does not exist or does not belong to the "
                                        "authenticated account."}
        task["polls"] += 1
        status = ("scheduled" if task["polls"] <= self.task_polls_needed
                  else self.final_task_status)
        return 200, {}, {"status": status, "taskId": tid, "createdAt": "2026-12-06T00:00:00.000Z",
                         "completedAt": None if status == "scheduled" else "2026-12-06T00:00:05.000Z"}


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
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01},
                              daemon=True)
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

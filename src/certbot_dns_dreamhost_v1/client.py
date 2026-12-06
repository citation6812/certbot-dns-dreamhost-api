"""A small client for the parts of the DreamHost ``/v1`` API that DNS-01 needs.

API facts this module relies on (see README, "API notes"):

* Base URL ``https://api.dreamhost.com/v1``; auth is ``Authorization: Bearer <key>``.
* ``GET    /dns/{zone}``  lists records -> ``{"data": [...], "meta": {...}?}``
* ``POST   /dns/{zone}``  ``{"records": [{"name", "type", "fields": {"content"}}]}``
* ``DELETE /dns/{zone}``  ``{"record": {"name", "type", "value"}}``
* ``GET    /tasks/{taskId}`` -> ``{"status": "scheduled" | "success" | "failure" | ...}``
* Writes are asynchronous (``taskId``) and accept an ``Idempotency-Key`` header.
* Errors are JSON: ``{"code", "message", "correlationId", "details"?, "requiredPermissions"?}``.
"""

import logging
import random
import re
import time
import uuid
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote, urlparse, urlunparse

import requests
from certbot import errors

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.dreamhost.com/v1"

#: Task statuses after which nothing more will happen.
TASK_SUCCESS = "success"
TASK_FAILED = frozenset({"failure", "died", "killed", "canceled", "cancelled"})

#: HTTP statuses worth retrying (rate limit, transient server trouble).
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
#: 409 application codes that DreamHost says to retry later.
RETRY_409_CODES = frozenset({"operation_in_progress", "idempotency_key_in_progress"})

#: Longest Retry-After we are willing to sleep for, in seconds.
MAX_RETRY_DELAY = 120.0

_ZONE_RE = re.compile(r"^[a-z0-9_]([a-z0-9_.-]*[a-z0-9_])?$")


class DreamHostError(errors.PluginError):
    """The DreamHost API (or the network path to it) reported a problem."""

    def __init__(self, message: str, *, status: Optional[int] = None, code: Optional[str] = None,
                 correlation_id: Optional[str] = None,
                 required_permissions: Optional[List[str]] = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.correlation_id = correlation_id
        self.required_permissions = required_permissions or []


def normalize_base_url(value: Optional[str]) -> str:
    """Turn the (optional) ``dns_dreamhost_baseurl`` setting into the ``/v1`` base URL.

    The old plugin's credentials file used ``https://api.dreamhost.com/`` (the legacy
    endpoint). That value is accepted and upgraded to ``https://api.dreamhost.com/v1`` so
    existing ini files keep working. Plain ``http`` is only allowed for loopback hosts
    (used by tests and local fakes) so the API key is never sent in the clear.
    """
    raw = (value or "").strip().strip("\"'")
    if not raw:
        return DEFAULT_BASE_URL
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise errors.PluginError(
            f"dns_dreamhost_baseurl {raw!r} is not a valid http(s) URL; "
            f"leave it out to use {DEFAULT_BASE_URL}.")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host not in ("localhost", "127.0.0.1", "::1"):
        raise errors.PluginError(
            "dns_dreamhost_baseurl must use https (the API key would be sent unencrypted).")
    path = parsed.path.rstrip("/")
    if path == "":
        path = "/v1"  # legacy-style value such as https://api.dreamhost.com/
    return urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))


def _norm_name(name: Optional[str]) -> str:
    return (name or "").strip().rstrip(".").lower()


def _norm_value(value: Optional[str]) -> str:
    value = (value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    return value


def _record_value(record: Dict[str, Any]) -> str:
    value = record.get("value")
    if value is None and isinstance(record.get("fields"), dict):
        value = record["fields"].get("content")
    return _norm_value(value if isinstance(value, str) else None)


class DreamHostClient:
    """Minimal DreamHost ``/v1`` DNS client with retries and task polling."""

    def __init__(self, api_key: str, base_url: Optional[str] = None, *,
                 session: Optional[requests.Session] = None, timeout: float = 30.0,
                 max_attempts: int = 5, task_timeout: float = 300.0,
                 task_poll_interval: float = 2.0,
                 sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        if not api_key:
            raise errors.PluginError("A DreamHost API key is required.")
        self._api_key = api_key
        self.base_url = normalize_base_url(base_url)
        self.session = session or requests.Session()
        self.timeout = timeout
        self.max_attempts = max(1, max_attempts)
        self.task_timeout = task_timeout
        self.task_poll_interval = task_poll_interval
        self._sleep = sleep
        self._monotonic = monotonic

    def __repr__(self) -> str:  # never leak the key
        return f"DreamHostClient(base_url={self.base_url!r})"

    # ------------------------------------------------------------------ HTTP

    def _request(self, method: str, path: str, *, json_body: Optional[dict] = None,
                 params: Optional[dict] = None) -> Dict[str, Any]:
        url = self.base_url + path
        headers = {"Authorization": f"Bearer {self._api_key}", "Accept": "application/json"}
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            # One key per intended operation, reused on retries so a request that timed
            # out is never executed twice.
            headers["Idempotency-Key"] = str(uuid.uuid4())

        last_error: Optional[DreamHostError] = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                resp = self.session.request(method, url, headers=headers, json=json_body,
                                            params=params, timeout=self.timeout,
                                            allow_redirects=False)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_error = DreamHostError(
                    f"Could not reach the DreamHost API ({type(exc).__name__}).")
                if attempt < self.max_attempts:
                    delay = self._backoff(attempt)
                    logger.debug("%s %s failed (%s); retrying in %.1fs",
                                 method, path, type(exc).__name__, delay)
                    self._sleep(delay)
                    continue
                raise last_error from exc
            except requests.RequestException as exc:
                raise DreamHostError(
                    f"Request to the DreamHost API failed ({type(exc).__name__}).") from exc

            if 200 <= resp.status_code < 300:
                return self._parse_success(resp)

            error = self._parse_error(resp)
            if attempt < self.max_attempts and self._should_retry(resp.status_code, error.code):
                delay = self._retry_delay(resp, attempt)
                logger.debug("%s %s -> HTTP %s (%s); retrying in %.1fs",
                             method, path, resp.status_code, error.code, delay)
                self._sleep(delay)
                last_error = error
                continue
            raise error

        raise last_error or DreamHostError("DreamHost API request failed.")  # pragma: no cover

    @staticmethod
    def _should_retry(status: int, code: Optional[str]) -> bool:
        if status in RETRY_STATUSES:
            return True
        return status == 409 and code in RETRY_409_CODES

    @staticmethod
    def _backoff(attempt: int) -> float:
        return min(2 ** (attempt - 1), 30) + random.uniform(0, 0.5)

    def _retry_delay(self, resp: requests.Response, attempt: int) -> float:
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            try:
                return min(max(float(retry_after), 0.0), MAX_RETRY_DELAY)
            except ValueError:
                pass
        return self._backoff(attempt)

    @staticmethod
    def _parse_success(resp: requests.Response) -> Dict[str, Any]:
        if resp.status_code == 204 or not resp.content:
            return {}
        try:
            body = resp.json()
        except ValueError as exc:
            raise DreamHostError("DreamHost API returned a non-JSON response.",
                                 status=resp.status_code) from exc
        if not isinstance(body, dict):
            raise DreamHostError("DreamHost API returned an unexpected JSON document.",
                                 status=resp.status_code)
        return body

    @staticmethod
    def _parse_error(resp: requests.Response) -> DreamHostError:
        status = resp.status_code
        correlation = resp.headers.get("Correlation-ID")
        try:
            body = resp.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or "code" not in body:
            snippet = (resp.text or "").strip().replace("\n", " ")[:200]
            return DreamHostError(
                f"DreamHost API error (HTTP {status})" + (f": {snippet}" if snippet else ""),
                status=status, correlation_id=correlation)

        code = str(body.get("code"))
        parts = [f"DreamHost API error (HTTP {status} {code}): {body.get('message', '')}".rstrip(": ")]
        required = [str(p) for p in (body.get("requiredPermissions") or [])]
        if required:
            parts.append("required permissions: " + ", ".join(required))
        for detail in body.get("details") or []:
            if isinstance(detail, dict):
                text = f"{detail.get('code', '')}: {detail.get('field', '')}"
                if detail.get("message"):
                    text += f": {detail['message']}"
                parts.append(text)
        correlation = body.get("correlationId") or correlation
        if correlation:
            parts.append(f"correlationId: {correlation}")
        return DreamHostError("; ".join(parts), status=status, code=code,
                              correlation_id=correlation, required_permissions=required)

    # ------------------------------------------------------------------ DNS

    @staticmethod
    def _zone_path(zone: str) -> str:
        zone = _norm_name(zone)
        if not _ZONE_RE.match(zone):
            raise errors.PluginError(f"{zone!r} is not a valid DNS zone name.")
        return "/dns/" + quote(zone, safe="")

    def list_records(self, zone: str) -> List[Dict[str, Any]]:
        """Return every DNS record in ``zone`` (raises DreamHostError, 404 if not a zone).

        The first request carries no query parameters (the DNS list endpoint is not
        documented as paginated). If the response nevertheless carries a ``meta`` block
        saying there are more items, the remaining pages are fetched with limit/offset.
        """
        path = self._zone_path(zone)
        body = self._request("GET", path)
        records = [r for r in (body.get("data") or []) if isinstance(r, dict)]
        meta = body.get("meta") if isinstance(body.get("meta"), dict) else {}
        total, limit = meta.get("total"), meta.get("limit")
        if isinstance(total, int) and isinstance(limit, int) and limit > 0:
            offset = len(records)
            while offset < total:
                page = self._request("GET", path, params={"limit": limit, "offset": offset})
                chunk = [r for r in (page.get("data") or []) if isinstance(r, dict)]
                if not chunk:
                    break
                records.extend(chunk)
                offset += len(chunk)
        return records

    def find_zone(self, candidates: List[str]) -> str:
        """Return the first candidate name DreamHost serves as a zone for this account.

        ``candidates`` runs from most to least specific. A 404 (not a zone / not ours) or
        400 (not a valid zone name) moves on to the next one; any other error is raised.
        """
        for candidate in candidates:
            try:
                self.list_records(candidate)
            except DreamHostError as exc:
                if exc.status in (400, 404):
                    logger.debug("%s is not a DreamHost DNS zone (HTTP %s)", candidate, exc.status)
                    continue
                raise
            return _norm_name(candidate)
        raise errors.PluginError(
            "Unable to find a DreamHost DNS zone for this domain. Tried: "
            + ", ".join(candidates)
            + ". Check that the domain's DNS is hosted at DreamHost and that the API key "
              "belongs to the same account (or set dns_dreamhost_zone).")

    def _matching(self, records: List[Dict[str, Any]], zone: str, name: str,
                  value: str) -> List[Dict[str, Any]]:
        wanted_names = {_norm_name(name), _norm_name(f"{name}.{zone}")}
        wanted_value = _norm_value(value)
        return [r for r in records
                if str(r.get("type", "")).upper() == "TXT"
                and _norm_name(r.get("name")) in wanted_names
                and _record_value(r) == wanted_value]

    def add_txt_record(self, zone: str, name: str, value: str) -> bool:
        """Create ``name`` TXT ``value`` in ``zone`` and wait for the task. Idempotent.

        ``name`` is relative to the zone (e.g. ``_acme-challenge.www``). Returns False when
        an identical record was already there (nothing was changed).
        """
        if self._matching(self.list_records(zone), zone, name, value):
            logger.info("TXT record %s.%s already exists; reusing it.", name, zone)
            return False
        body = {"records": [{"name": name, "type": "TXT", "fields": {"content": value}}]}
        result = self._request("POST", self._zone_path(zone), json_body=body)
        self._wait_for_task(result, f"creating TXT record {name}.{zone}")
        return True

    def delete_txt_record(self, zone: str, name: str, value: str) -> bool:
        """Delete exactly the TXT record ``name``/``value``; other TXT values are untouched.

        Returns False if there was nothing to delete.
        """
        matches = self._matching(self.list_records(zone), zone, name, value)
        if not matches:
            logger.info("TXT record %s.%s not found; nothing to clean up.", name, zone)
            return False
        if all(r.get("isProtected") for r in matches):
            raise DreamHostError(
                f"TXT record {name}.{zone} is protected by DreamHost and cannot be deleted.")
        body = {"record": {"name": name, "type": "TXT", "value": value}}
        try:
            result = self._request("DELETE", self._zone_path(zone), json_body=body)
        except DreamHostError as exc:
            if exc.status == 404:  # raced with something else that removed it
                logger.info("TXT record %s.%s was already gone.", name, zone)
                return False
            raise
        self._wait_for_task(result, f"deleting TXT record {name}.{zone}")
        return True

    # ---------------------------------------------------------------- tasks

    def _wait_for_task(self, result: Dict[str, Any], what: str) -> None:
        status = str(result.get("status") or "").lower()
        task_id = result.get("taskId")
        if status == TASK_SUCCESS or (not task_id and status not in TASK_FAILED):
            return
        if status in TASK_FAILED:
            raise DreamHostError(f"DreamHost task failed while {what} (status: {status}).")
        deadline = self._monotonic() + self.task_timeout
        path = "/tasks/" + quote(str(task_id), safe="")
        while True:
            task = self._request("GET", path)
            status = str(task.get("status") or "").lower()
            if status == TASK_SUCCESS:
                return
            if status in TASK_FAILED:
                raise DreamHostError(
                    f"DreamHost task {task_id} failed while {what} (status: {status}).")
            if self._monotonic() >= deadline:
                raise DreamHostError(
                    f"Timed out after {self.task_timeout:.0f}s waiting for DreamHost task "
                    f"{task_id} ({what}); last status: {status or 'unknown'}.")
            self._sleep(self.task_poll_interval)

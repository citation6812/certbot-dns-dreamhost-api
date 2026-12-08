"""A small client for the parts of the DreamHost ``/v1`` API that DNS-01 needs.

API facts this module relies on (DreamHost API reference, see README "API notes"):

* Base URL ``https://api.dreamhost.com/v1``; auth is ``Authorization: Bearer <key>``.
* ``GET    /dns/{zone}?name=a,b&type=TXT``  (needs ``dns:read``) -> ``{"data": [{"name",
  "domain", "type", "value", "fields", "isProtected", "managedBy"}]}``; 404 = not a zone.
  ``name`` is relative to the zone, ``@`` is the apex. The listing is not paginated.
* ``POST   /dns/{zone}``  (needs ``dns:write``) ``{"records": [{"name", "type", "fields"}]}`` -> 202 + task
* ``DELETE /dns/{zone}``  (needs ``dns:write``) ``{"record": {"name", "type", "value"}}`` -> 202 + task.
  ``name``/``value`` must be exactly what the list returned ("do not reconstruct the value").
* ``GET    /tasks/{taskId}`` (no extra permission) -> ``{"status", "taskId", "createdAt", "completedAt"}``;
  ``taskId`` is a decimal string.
* Writes accept an ``Idempotency-Key`` (UUID) header; retries must reuse it.
* Errors are JSON: ``{"code", "message", "correlationId", "details"?, "requiredPermissions"?}`` plus a
  ``Correlation-ID`` header. 429 carries ``Retry-After`` (seconds) and ``RateLimit-*`` headers.
* Retryable: 429, 500, 503 (with backoff + jitter, honouring ``Retry-After``); 409 only for
  ``idempotency_key_in_progress`` and ``operation_in_progress``. 400/401/403/404 are not retried.
"""

import logging
import random
import re
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, urlparse, urlunparse

import requests
from certbot import errors

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.dreamhost.com/v1"

#: Task statuses after which nothing more will happen.
TASK_SUCCESS = "success"
TASK_FAILED = frozenset({"failure", "died", "killed", "canceled", "cancelled"})

#: HTTP statuses worth retrying. 429/500/503 are the documented ones; 502/504 (gateway errors)
#: are an extra, safe for writes because the same Idempotency-Key is reused.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
#: 409 application codes that DreamHost says to retry later (same key / after the other operation).
RETRY_409_CODES = frozenset({"operation_in_progress", "idempotency_key_in_progress"})

#: Longest Retry-After we are willing to sleep for, in seconds. A longer wait (e.g. the hourly
#: POST/DELETE quota) fails fast with a clear message instead of stalling Certbot.
MAX_RETRY_DELAY = 120.0

_TASK_ID_RE = re.compile(r"^[1-9][0-9]*$")  # "positive decimal string without leading zeros"

_ZONE_RE = re.compile(r"^[a-z0-9_]([a-z0-9_.-]*[a-z0-9_])?$")

#: The create POST takes 1-38 records, with at most 30 of the same type. Every record this
#: plugin creates is a TXT record, so 30 is the per-request limit here.
MAX_TXT_PER_CREATE = 30

#: ``(zone, relative name, TXT value)`` for one challenge record.
TxtRecord = Tuple[str, str, str]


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
    """Turn the (optional) ``dns_dreamhost_api_baseurl`` setting into the ``/v1`` base URL.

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
            f"dns_dreamhost_api_baseurl {raw!r} is not a valid http(s) URL; "
            f"leave it out to use {DEFAULT_BASE_URL}.")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host not in ("localhost", "127.0.0.1", "::1"):
        raise errors.PluginError(
            "dns_dreamhost_api_baseurl must use https (the API key would be sent unencrypted).")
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
                 max_attempts: int = 5, task_timeout: float = 900.0,
                 task_first_poll_delay: float = 30.0,
                 task_poll_interval: float = 60.0,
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
        self.task_first_poll_delay = task_first_poll_delay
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

            logger.debug("DreamHost API call: %s %s -> HTTP %s (attempt %d)",
                         method, path, resp.status_code, attempt)
            if 200 <= resp.status_code < 300:
                return self._parse_success(resp)

            error = self._parse_error(resp)
            self._log_rate_limit(resp)
            if attempt < self.max_attempts and self._should_retry(resp.status_code, error.code):
                delay = self._retry_delay(resp, attempt)
                if delay > MAX_RETRY_DELAY:
                    # e.g. the hourly POST/DELETE quota is used up: don't sleep for ages.
                    raise DreamHostError(
                        f"{error} -- DreamHost asks to wait {delay:.0f}s before retrying "
                        "(longer than this plugin will wait); try again later.",
                        status=error.status, code=error.code,
                        correlation_id=error.correlation_id) from None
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
        """Seconds to wait: ``Retry-After`` (a number of seconds) if sent, else backoff + jitter."""
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            try:
                return max(float(retry_after), 0.0)
            except ValueError:
                pass
        return self._backoff(attempt)

    @staticmethod
    def _log_rate_limit(resp: requests.Response) -> None:
        remaining = resp.headers.get("RateLimit-Remaining")
        if remaining is not None:
            logger.debug("DreamHost rate limit: %s remaining of %s, window resets in %ss",
                         remaining, resp.headers.get("RateLimit-Limit"),
                         resp.headers.get("RateLimit-Reset"))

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

    def list_records(self, zone: str, *, name: Optional[str] = None,
                     rtype: Optional[str] = None) -> List[Dict[str, Any]]:
        """``GET /dns/{zone}`` (``dns:read``), optionally filtered by record name and type.

        Raises DreamHostError with status 404 when ``zone`` is not a zone on the account.
        The endpoint is not paginated. Filtering is also repeated client-side by the callers
        (``_matching``), so a server that ignored the filters would still give correct results.
        """
        params: Dict[str, str] = {}
        if name is not None:
            params["name"] = name
        if rtype is not None:
            params["type"] = rtype
        body = self._request("GET", self._zone_path(zone), params=params or None)
        return [r for r in (body.get("data") or []) if isinstance(r, dict)]

    def find_zone(self, candidates: List[str], *, fqdn: str) -> str:
        """Return the first candidate that DreamHost serves as a zone for this account.

        ``candidates`` runs from most to least specific; ``fqdn`` is the record to be
        created. Each probe is a filtered list (``name`` = the record's name relative to that
        candidate, ``type=TXT``), so the answer stays small. 404 ("domain not found") and 400
        (invalid domain) move on to the next candidate; any other error is raised.
        """
        fqdn = _norm_name(fqdn)
        for candidate in candidates:
            candidate = _norm_name(candidate)
            if fqdn != candidate and not fqdn.endswith("." + candidate):
                continue
            rel = "@" if fqdn == candidate else fqdn[: -(len(candidate) + 1)]
            try:
                self.list_records(candidate, name=rel, rtype="TXT")
            except DreamHostError as exc:
                if exc.status in (400, 404):
                    logger.debug("%s is not a DreamHost DNS zone (HTTP %s)", candidate, exc.status)
                    continue
                raise
            return candidate
        raise errors.PluginError(
            "Unable to find a DreamHost DNS zone for this domain. Tried: "
            + ", ".join(candidates)
            + ". Check that the domain's DNS is hosted at DreamHost and that the API key "
              "belongs to the same account (or set dns_dreamhost_api_zone).")

    @staticmethod
    def _matching(records: List[Dict[str, Any]], zone: str, name: str,
                  value: str) -> List[Dict[str, Any]]:
        """TXT records called ``name`` (relative to ``zone``) whose content is ``value``."""
        fqdn = _norm_name(f"{name}.{zone}")
        wanted_value = _norm_value(value)
        return [r for r in records
                if str(r.get("type", "")).upper() == "TXT"
                and (_norm_name(r.get("name")) == _norm_name(name)
                     or _norm_name(r.get("domain")) == fqdn)
                and _record_value(r) == wanted_value]

    def _existing(self, zone: str, name: str, value: str) -> List[Dict[str, Any]]:
        records = self.list_records(zone, name=name, rtype="TXT")
        return self._matching(records, zone, name, value)

    def add_txt_record(self, zone: str, name: str, value: str) -> bool:
        """Create ``name`` TXT ``value`` in ``zone`` and wait for the task. Idempotent.

        ``name`` is relative to the zone (e.g. ``_acme-challenge.www``). Returns False when
        an identical record was already there (nothing was changed). This is the one-record
        case of :meth:`add_txt_records`.
        """
        created, _existing = self.add_txt_records([(zone, name, value)])
        return bool(created)

    # ------------------------------------------------------------- batched create

    def add_txt_records(self, records: Sequence[TxtRecord]
                        ) -> "tuple[List[TxtRecord], List[TxtRecord]]":
        """Create several TXT records with one POST per zone (chunked at 30 per request).

        ``records`` is a sequence of ``(zone, relative name, value)``. Identical triples are
        sent once. Per zone: one filtered listing (all the names, comma separated) finds which
        records already exist; those are reused and not sent. The rest go into as few POSTs as
        possible, each with its own ``Idempotency-Key``, and each POST's task is polled once.

        Returns ``(created, existing)``: the records this call created, and those that were
        already there.

        If a batched POST (more than one record) is rejected, or its task fails, the error is a
        :class:`DreamHostError` that lists the FQDNs of the records in that request. DreamHost
        validates a create all-or-nothing, so a rejected POST created nothing.
        """
        unique: List[TxtRecord] = []
        seen = set()
        for zone, name, value in records:
            key = (_norm_name(zone), _norm_name(name), _norm_value(value))
            if key not in seen:
                seen.add(key)
                unique.append((zone, name, value))  # sent exactly as given

        by_zone: "Dict[str, List[TxtRecord]]" = {}
        for rec in unique:
            by_zone.setdefault(_norm_name(rec[0]), []).append(rec)

        created: List[TxtRecord] = []
        existing: List[TxtRecord] = []
        for recs in by_zone.values():
            zone = recs[0][0]
            names = list(dict.fromkeys(r[1] for r in recs))
            listed = self.list_records(zone, name=",".join(names), rtype="TXT")
            todo = []
            for rec in recs:
                if self._matching(listed, zone, rec[1], rec[2]):
                    logger.info("TXT record %s.%s already exists; reusing it.", rec[1], zone)
                    existing.append(rec)
                else:
                    todo.append(rec)
            for start in range(0, len(todo), MAX_TXT_PER_CREATE):
                chunk = todo[start:start + MAX_TXT_PER_CREATE]
                if self._create_chunk(zone, chunk):
                    created.extend(chunk)
                else:
                    existing.extend(chunk)
        return created, existing

    def _create_chunk(self, zone: str, chunk: List[TxtRecord]) -> bool:
        """POST one chunk and wait for its task. Returns False if the records were already there."""
        batched = len(chunk) > 1
        what = self._describe_chunk(zone, chunk)
        body = {"records": [{"name": name, "type": "TXT", "fields": {"content": value}}
                            for _, name, value in chunk]}
        try:
            result = self._request("POST", self._zone_path(zone), json_body=body)
        except DreamHostError as exc:
            if exc.code == "dns_record_already_exists" and not batched:
                logger.info("TXT record %s already exists; reusing it.", what)
                return False
            if batched and exc.code in ("dns_record_already_exists",
                                        "idempotency_key_result_unavailable"):
                # All-or-nothing: either everything is there now or nothing was created.
                listed = self.list_records(zone, name=",".join(dict.fromkeys(r[1] for r in chunk)),
                                           rtype="TXT")
                if all(self._matching(listed, zone, name, value) for _, name, value in chunk):
                    logger.info("TXT records %s already exist; reusing them.", what)
                    return False
            if exc.code == "idempotency_key_result_unavailable" and not batched:
                # "Verify the outcome of the original operation before submitting another."
                if self._existing(zone, chunk[0][1], chunk[0][2]):
                    return False
            if exc.code == "dns_record_coexistence_not_allowed":
                raise DreamHostError(
                    f"{exc} -- a record of another type (e.g. a CNAME) already exists at "
                    f"{what if not batched else 'one of ' + what}, which DreamHost does not "
                    f"allow next to a TXT record.",
                    status=exc.status, code=exc.code,
                    correlation_id=exc.correlation_id) from exc
            if batched:
                raise DreamHostError(
                    f"DreamHost rejected the batched request to create the TXT records "
                    f"{what}: {exc}", status=exc.status, code=exc.code,
                    correlation_id=exc.correlation_id,
                    required_permissions=exc.required_permissions) from exc
            raise
        try:
            self._wait_for_task(result, f"creating TXT record {what}" if not batched
                                else f"creating TXT records {what}")
        except DreamHostError as exc:
            if not batched:
                raise
            raise DreamHostError(
                f"DreamHost did not finish creating the TXT records {what}: {exc}",
                status=exc.status, code=exc.code, correlation_id=exc.correlation_id) from exc
        return True

    @staticmethod
    def _describe_chunk(zone: str, chunk: List[TxtRecord]) -> str:
        # Several TXT values can share a name (apex + wildcard), so count them per name.
        counts: "Dict[str, int]" = {}
        for _, name, _ in chunk:
            fqdn = zone if name == "@" else f"{name}.{zone}"
            counts[fqdn] = counts.get(fqdn, 0) + 1
        return ", ".join(fqdn if n == 1 else f"{fqdn} ({n} TXT values)"
                         for fqdn, n in counts.items())

    def delete_txt_record(self, zone: str, name: str, value: str) -> bool:
        """Delete exactly the TXT record ``name``/``value``; other TXT values are untouched.

        The delete request carries the ``name`` and ``value`` exactly as the list returned
        them (DreamHost: "do not reconstruct the value"). Returns False if there was nothing
        to delete.
        """
        matches = self._existing(zone, name, value)
        if not matches:
            logger.info("TXT record %s.%s not found; nothing to clean up.", name, zone)
            return False
        deleted = False
        for record in matches:
            if record.get("isProtected"):
                raise DreamHostError(
                    f"TXT record {name}.{zone} is protected by DreamHost and cannot be deleted.")
            body = {"record": {"name": record.get("name", name), "type": "TXT",
                               "value": record.get("value", value)}}
            try:
                result = self._request("DELETE", self._zone_path(zone), json_body=body)
            except DreamHostError as exc:
                if exc.status == 404:  # "DNS record was not found": already gone
                    logger.info("TXT record %s.%s was already gone.", name, zone)
                    continue
                if exc.code == "idempotency_key_result_unavailable" \
                        and not self._existing(zone, name, value):
                    deleted = True
                    continue
                raise
            self._wait_for_task(result, f"deleting TXT record {name}.{zone}")
            deleted = True
        return deleted

    # ---------------------------------------------------------------- tasks

    def _wait_for_task(self, result: Dict[str, Any], what: str) -> None:
        status = str(result.get("status") or "").lower()
        raw_id = result.get("taskId")
        task_id = str(raw_id) if raw_id is not None else ""
        if status == TASK_SUCCESS or (not task_id and status not in TASK_FAILED):
            return
        if status in TASK_FAILED:
            raise DreamHostError(f"DreamHost task failed while {what} (status: {status}).")
        if not _TASK_ID_RE.match(task_id):
            raise DreamHostError(f"DreamHost returned an invalid task id {task_id!r} while {what}.")
        deadline = self._monotonic() + self.task_timeout
        path = "/tasks/" + task_id
        # DreamHost DNS tasks are queued and can take minutes, so an immediate poll is always
        # "scheduled". Wait 30 s before the first status check, then check every 60 s.
        interval = self.task_first_poll_delay
        while True:
            self._sleep(interval)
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
            interval = self.task_poll_interval

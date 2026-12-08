import json
import uuid

import pytest
import requests
from certbot import errors

from certbot_dns_dreamhost_api.client import (
    DEFAULT_BASE_URL, DreamHostClient, DreamHostError, normalize_base_url)

from conftest import API_KEY


def make_client(fake, no_sleep, **kw):
    delays, sleep = no_sleep
    kw.setdefault("task_poll_interval", 0.0)
    kw.setdefault("task_first_poll_delay", 0.0)
    return DreamHostClient(API_KEY, fake.url, sleep=sleep, **kw)


# ---------------------------------------------------------------- base URL

@pytest.mark.parametrize("raw,expected", [
    (None, DEFAULT_BASE_URL),
    ("", DEFAULT_BASE_URL),
    ('"https://api.dreamhost.com/"', "https://api.dreamhost.com/v1"),   # old plugin's value
    ("https://api.dreamhost.com", "https://api.dreamhost.com/v1"),
    ("https://api.dreamhost.com/v1/", "https://api.dreamhost.com/v1"),
    ("https://api.dreamhost.com/?x=1", "https://api.dreamhost.com/v1"),
])
def test_normalize_base_url(raw, expected):
    assert normalize_base_url(raw) == expected


def test_normalize_base_url_rejects_plain_http_and_junk():
    with pytest.raises(errors.PluginError):
        normalize_base_url("http://api.dreamhost.com/v1")
    with pytest.raises(errors.PluginError):
        normalize_base_url("ftp://example.com")
    assert normalize_base_url("http://127.0.0.1:8080/v1") == "http://127.0.0.1:8080/v1"


def test_repr_does_not_leak_key(fake, no_sleep):
    assert API_KEY not in repr(make_client(fake, no_sleep))


# ---------------------------------------------------------------- request shape

def test_requests_carry_bearer_auth_and_json_headers(fake, no_sleep):
    client = make_client(fake, no_sleep)
    client.add_txt_record("example.com", "_acme-challenge", "tok1")
    for method, path, headers, body in fake.requests:
        assert headers["Authorization"] == f"Bearer {API_KEY}"
        assert headers["Accept"] == "application/json"
        if body is not None:
            assert headers["Content-Type"] == "application/json"
        if method in ("POST", "DELETE"):
            uuid.UUID(headers["Idempotency-Key"])        # a valid UUID
        else:
            assert "Idempotency-Key" not in headers


def test_list_uses_name_and_type_filters(fake, no_sleep):
    fake.add_record("example.com", "www", "A", "192.0.2.1")
    fake.add_record("example.com", "_acme-challenge", "TXT", "t")
    client = make_client(fake, no_sleep)
    records = client.list_records("example.com", name="_acme-challenge", rtype="TXT")
    assert [r["name"] for r in records] == ["_acme-challenge"]
    assert fake.calls("GET")[0][1] == "/v1/dns/example.com?name=_acme-challenge&type=TXT"


def test_zone_name_is_normalised_in_the_path(fake, no_sleep):
    client = make_client(fake, no_sleep)
    client.list_records("Example.COM.")
    assert fake.calls("GET")[0][1] == "/v1/dns/example.com"


def test_invalid_zone_name_is_rejected_before_any_request(fake, no_sleep):
    client = make_client(fake, no_sleep)
    with pytest.raises(errors.PluginError):
        client.list_records("example.com/../../me")
    assert fake.requests == []


# ---------------------------------------------------------------- add

def test_add_txt_record_posts_documented_payload_and_waits_for_task(fake, no_sleep):
    client = make_client(fake, no_sleep)
    assert client.add_txt_record("example.com", "_acme-challenge", "tok1") is True

    assert fake.txt_values("example.com", "_acme-challenge") == ["tok1"]
    method, path, headers, body = fake.calls("POST")[0]
    assert path == "/v1/dns/example.com"
    assert body == {"records": [{"name": "_acme-challenge", "type": "TXT",
                                 "fields": {"content": "tok1"}}]}
    # list, post, then polled the task until success (1 scheduled + 1 success)
    polls = [r for r in fake.requests if r[1].startswith("/v1/tasks/")]
    assert [r[1] for r in polls] == ["/v1/tasks/928001"] * 2


def test_add_is_idempotent_when_record_already_exists(fake, no_sleep):
    fake.add_record("example.com", "_acme-challenge", "TXT", "tok1")
    client = make_client(fake, no_sleep)
    assert client.add_txt_record("example.com", "_acme-challenge", "tok1") is False
    assert fake.calls("POST") == []


def test_existing_record_with_quoted_canonical_value_is_recognised(fake, no_sleep):
    fake.canonical_txt_quotes = True
    fake.add_record("example.com", "_acme-challenge", "TXT", "tok1")
    client = make_client(fake, no_sleep)
    assert client.add_txt_record("example.com", "_acme-challenge", "tok1") is False


def test_add_keeps_other_txt_values_at_same_name(fake, no_sleep):
    """Wildcard + apex certs need two TXT values at the same name."""
    fake.add_record("example.com", "_acme-challenge", "TXT", "old-other-value")
    client = make_client(fake, no_sleep)
    assert client.add_txt_record("example.com", "_acme-challenge", "tok2") is True
    assert sorted(fake.txt_values("example.com", "_acme-challenge")) == ["old-other-value", "tok2"]


def test_add_ignores_same_value_with_other_type_or_name(fake, no_sleep):
    fake.add_record("example.com", "_acme-challenge", "A", "tok1")
    fake.add_record("example.com", "_acme-challenge.other", "TXT", "tok1")
    client = make_client(fake, no_sleep)
    assert client.add_txt_record("example.com", "_acme-challenge", "tok1") is True


def test_multi_label_relative_name(fake, no_sleep):
    client = make_client(fake, no_sleep)
    client.add_txt_record("example.com", "_acme-challenge.a.b", "tok3")
    assert fake.txt_values("example.com", "_acme-challenge.a.b") == ["tok3"]


def test_add_survives_a_server_that_ignores_the_filters(fake, no_sleep):
    """Matching is repeated client-side; unrelated records in the answer are harmless."""
    fake.add_record("example.com", "_acme-challenge.other", "TXT", "tok1")
    original = fake._dns

    def unfiltered(method, zone, query, headers, body):
        if method == "GET":
            query = {}
        return original(method, zone, query, headers, body)

    fake._dns = unfiltered
    client = make_client(fake, no_sleep)
    assert client.add_txt_record("example.com", "_acme-challenge", "tok1") is True


def test_post_409_already_exists_counts_as_success(fake, no_sleep):
    fake.fail_next("POST", "/v1/dns/example.com", 409,
                   {"code": "dns_record_already_exists", "message": "exists"})
    client = make_client(fake, no_sleep)
    assert client.add_txt_record("example.com", "_acme-challenge", "tok1") is False


def test_post_409_coexistence_gets_a_hint(fake, no_sleep):
    fake.fail_next("POST", "/v1/dns/example.com", 409,
                   {"code": "dns_record_coexistence_not_allowed", "message": "CNAME exists"})
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError, match="CNAME"):
        client.add_txt_record("example.com", "_acme-challenge", "tok1")
    assert len(fake.calls("POST")) == 1        # not retried


def test_result_unavailable_verifies_outcome_instead_of_blindly_retrying(fake, no_sleep):
    original = fake._dns

    def create_then_lose_result(method, zone, query, headers, body):
        status, hdrs, payload = original(method, zone, query, headers, body)
        if method == "POST":
            return 409, {}, {"code": "idempotency_key_result_unavailable", "message": "gone"}
        return status, hdrs, payload

    fake._dns = create_then_lose_result
    client = make_client(fake, no_sleep)
    assert client.add_txt_record("example.com", "_acme-challenge", "tok1") is False  # exists now
    assert len(fake.calls("POST")) == 1


# ---------------------------------------------------------------- delete

def test_delete_removes_only_our_value(fake, no_sleep):
    fake.add_record("example.com", "_acme-challenge", "TXT", "mine")
    fake.add_record("example.com", "_acme-challenge", "TXT", "theirs")
    client = make_client(fake, no_sleep)
    assert client.delete_txt_record("example.com", "_acme-challenge", "mine") is True
    assert fake.txt_values("example.com", "_acme-challenge") == ["theirs"]
    _, path, _, body = fake.calls("DELETE")[0]
    assert path == "/v1/dns/example.com"
    assert body == {"record": {"name": "_acme-challenge", "type": "TXT", "value": "mine"}}


def test_delete_sends_name_and_value_exactly_as_listed(fake, no_sleep):
    fake.canonical_txt_quotes = True
    fake.add_record("example.com", "_acme-challenge", "TXT", "mine")
    client = make_client(fake, no_sleep)
    assert client.delete_txt_record("example.com", "_acme-challenge", "mine") is True
    assert fake.zones["example.com"] == []
    assert fake.calls("DELETE")[0][3] == {
        "record": {"name": "_acme-challenge", "type": "TXT", "value": '"mine"'}}


def test_delete_missing_record_is_a_noop(fake, no_sleep):
    client = make_client(fake, no_sleep)
    assert client.delete_txt_record("example.com", "_acme-challenge", "nope") is False
    assert fake.calls("DELETE") == []


def test_delete_tolerates_record_vanishing_between_list_and_delete(fake, no_sleep):
    fake.add_record("example.com", "_acme-challenge", "TXT", "mine")
    fake.fail_next("DELETE", "/v1/dns/example.com", 404,
                   {"code": "dns_record_not_found", "message": "The DNS record was not found."})
    client = make_client(fake, no_sleep)
    assert client.delete_txt_record("example.com", "_acme-challenge", "mine") is False


def test_delete_refuses_protected_record(fake, no_sleep):
    fake.add_record("example.com", "_acme-challenge", "TXT", "mine", protected=True)
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError, match="protected"):
        client.delete_txt_record("example.com", "_acme-challenge", "mine")
    assert fake.calls("DELETE") == []


def test_delete_403_dns_record_protected_is_reported(fake, no_sleep):
    fake.add_record("example.com", "_acme-challenge", "TXT", "mine")
    fake.zones["example.com"][0]["isProtected"] = False
    original = fake._dns

    def protect_on_delete(method, zone, query, headers, body):
        if method == "DELETE":
            return 403, {}, {"code": "dns_record_protected", "message": "Protected."}
        return original(method, zone, query, headers, body)

    fake._dns = protect_on_delete
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError) as exc:
        client.delete_txt_record("example.com", "_acme-challenge", "mine")
    assert exc.value.code == "dns_record_protected" and exc.value.status == 403


# ---------------------------------------------------------------- zones

def test_find_zone_skips_unknown_zones_most_specific_first(fake, no_sleep):
    client = make_client(fake, no_sleep)
    fqdn = "_acme-challenge.a.b.c.example.com"
    zone = client.find_zone(["a.b.c.example.com", "b.c.example.com", "c.example.com",
                             "example.com"], fqdn=fqdn)
    assert zone == "example.com"
    listed = [r[1] for r in fake.calls("GET")]
    assert listed[0] == "/v1/dns/a.b.c.example.com?name=_acme-challenge&type=TXT"
    assert listed[-1] == "/v1/dns/example.com?name=_acme-challenge.a.b.c&type=TXT"


def test_find_zone_not_found(fake, no_sleep):
    client = make_client(fake, no_sleep)
    with pytest.raises(errors.PluginError, match="Unable to find a DreamHost DNS zone"):
        client.find_zone(["a.nowhere.test", "nowhere.test"], fqdn="_acme-challenge.a.nowhere.test")


def test_find_zone_treats_400_as_not_a_zone(fake, no_sleep):
    fake.fail_next("GET", "/v1/dns/", 400, {"code": "invalid_parameter", "message": "bad"})
    client = make_client(fake, no_sleep)
    assert client.find_zone(["bad.example.com", "example.com"],
                            fqdn="_acme-challenge.bad.example.com") == "example.com"


def test_find_zone_surfaces_permission_error(fake, no_sleep):
    fake.permissions = {"dns:write"}
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError) as exc:
        client.find_zone(["example.com"], fqdn="_acme-challenge.example.com")
    assert exc.value.status == 403
    assert exc.value.required_permissions == ["dns:read"]
    assert "dns:read" in str(exc.value)


# ---------------------------------------------------------------- errors & retries

def test_api_error_message_has_code_details_and_correlation(fake, no_sleep):
    fake.fail_next("POST", "/v1/dns/example.com", 400, {
        "code": "invalid_parameter", "message": "Invalid request parameters.",
        "correlationId": "abc-123",
        "details": [{"field": "records[0].name", "code": "invalid_format", "message": "Bad."}]})
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError) as exc:
        client.add_txt_record("example.com", "_acme-challenge", "tok")
    msg = str(exc.value)
    assert "invalid_parameter" in msg and "records[0].name" in msg and "abc-123" in msg
    assert exc.value.status == 400 and exc.value.code == "invalid_parameter"
    assert API_KEY not in msg


def test_correlation_id_falls_back_to_header(fake, no_sleep):
    fake.fail_next("GET", "/v1/dns/example.com", 403,
                   {"code": "forbidden", "message": "No."}, headers={"Correlation-ID": "hdr-1"})
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError) as exc:
        client.list_records("example.com")
    assert exc.value.correlation_id == "hdr-1"
    assert "correlationId" in str(exc.value)


def test_bad_key_gives_401_and_is_not_retried(fake, no_sleep):
    delays, sleep = no_sleep
    client = DreamHostClient("wrong", fake.url, sleep=sleep)
    with pytest.raises(DreamHostError) as exc:
        client.list_records("example.com")
    assert exc.value.status == 401 and exc.value.code == "unauthorized"
    assert len(fake.requests) == 1 and delays == []


@pytest.mark.parametrize("status", [500, 503])
def test_documented_transient_errors_are_retried(fake, no_sleep, status):
    fake.fail_next("GET", "/v1/dns/example.com", status,
                   {"code": "unavailable", "message": "x"}, times=2)
    client = make_client(fake, no_sleep)
    assert client.list_records("example.com") == []
    assert len(fake.calls("GET")) == 3
    assert len(no_sleep[0]) == 2


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_client_errors_are_never_retried(fake, no_sleep, status):
    fake.fail_next("GET", "/v1/dns/example.com", status, {"code": "x", "message": "y"}, times=3)
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError):
        client.list_records("example.com")
    assert len(fake.calls("GET")) == 1 and no_sleep[0] == []


RATE_LIMIT_HEADERS = {"RateLimit-Limit": "500", "RateLimit-Remaining": "0",
                      "RateLimit-Reset": "60"}


def test_rate_limit_honours_retry_after(fake, no_sleep):
    fake.fail_next("GET", "/v1/dns/example.com", 429,
                   {"code": "rate_limit_exceeded", "message": "Too many requests. Please try again later."},
                   headers={"Retry-After": "7", **RATE_LIMIT_HEADERS})
    client = make_client(fake, no_sleep)
    client.list_records("example.com")
    assert no_sleep[0] == [7.0]
    assert len(fake.calls("GET")) == 2


def test_rate_limit_longer_than_we_will_wait_fails_fast(fake, no_sleep):
    fake.fail_next("DELETE", "/v1/dns/example.com", 429,
                   {"code": "rate_limit_exceeded", "message": "Too many requests."},
                   headers={"Retry-After": "3600", **RATE_LIMIT_HEADERS})
    fake.add_record("example.com", "_acme-challenge", "TXT", "mine")
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError, match="3600s") as exc:
        client.delete_txt_record("example.com", "_acme-challenge", "mine")
    assert exc.value.status == 429 and exc.value.code == "rate_limit_exceeded"
    assert no_sleep[0] == []
    assert len(fake.calls("DELETE")) == 1


def test_gives_up_after_max_attempts(fake, no_sleep):
    fake.fail_next("GET", "/v1/dns/example.com", 503, {"code": "unavailable", "message": "x"},
                   times=10)
    client = make_client(fake, no_sleep, max_attempts=3)
    with pytest.raises(DreamHostError) as exc:
        client.list_records("example.com")
    assert exc.value.status == 503
    assert len(fake.calls("GET")) == 3


@pytest.mark.parametrize("code", ["operation_in_progress", "idempotency_key_in_progress"])
def test_409_codes_that_say_retry_are_retried(fake, no_sleep, code):
    fake.fail_next("GET", "/v1/dns/example.com", 409, {"code": code, "message": "busy"})
    client = make_client(fake, no_sleep)
    client.list_records("example.com")
    assert len(fake.calls("GET")) == 2


@pytest.mark.parametrize("code", ["idempotency_key_conflict", "dns_record_coexistence_not_allowed",
                                  "conflict"])
def test_other_409_codes_are_not_retried(fake, no_sleep, code):
    fake.fail_next("GET", "/v1/dns/example.com", 409, {"code": code, "message": "no"})
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError):
        client.list_records("example.com")
    assert len(fake.calls("GET")) == 1


def test_write_retry_reuses_idempotency_key_and_does_not_duplicate(fake, no_sleep):
    """A timed-out/failed POST that DreamHost did execute is replayed, not repeated."""
    original = fake._dns
    seen = {"n": 0}

    def execute_then_503(method, zone, query, headers, body):
        result = original(method, zone, query, headers, body)
        if method == "POST" and seen["n"] == 0:
            seen["n"] += 1
            return 503, {}, {"code": "service_unavailable", "message": "try later"}
        return result

    fake._dns = execute_then_503
    client = make_client(fake, no_sleep)
    assert client.add_txt_record("example.com", "_acme-challenge", "tok1") is True
    posts = fake.calls("POST")
    assert len(posts) == 2
    assert posts[0][2]["Idempotency-Key"] == posts[1][2]["Idempotency-Key"]
    assert fake.txt_values("example.com", "_acme-challenge") == ["tok1"]   # exactly one record


def test_idempotency_key_reuse_with_other_body_is_a_409_conflict(fake, no_sleep):
    key = str(uuid.uuid4())
    body = {"records": [{"name": "a", "type": "TXT", "fields": {"content": "1"}}]}
    other = {"records": [{"name": "b", "type": "TXT", "fields": {"content": "2"}}]}
    headers = {"Authorization": f"Bearer {API_KEY}", "Idempotency-Key": key}
    ok = requests.post(fake.url + "/dns/example.com", json=body, headers=headers)
    assert ok.status_code == 202
    again = requests.post(fake.url + "/dns/example.com", json=other, headers=headers)
    assert again.status_code == 409 and again.json()["code"] == "idempotency_key_conflict"


def test_connection_errors_are_retried_then_reported():
    delays = []

    class Boom(requests.Session):
        def request(self, *a, **k):
            raise requests.ConnectionError("secret-host-detail")

    client = DreamHostClient(API_KEY, "https://api.dreamhost.com/v1", session=Boom(),
                             sleep=delays.append, max_attempts=3)
    with pytest.raises(DreamHostError, match="Could not reach"):
        client.list_records("example.com")
    assert len(delays) == 2


def test_non_json_error_body(fake, no_sleep):
    fake.fail_next("GET", "/v1/dns/example.com", 400, None)
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError, match="HTTP 400"):
        client.list_records("example.com")


def test_create_validation_error_from_server_is_surfaced(fake, no_sleep):
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError, match="relative name"):
        client.add_txt_record("example.com", "_acme-challenge.example.com.", "tok")


# ---------------------------------------------------------------- tasks

def test_task_failure_is_reported(fake, no_sleep):
    fake.final_task_status = "failure"
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError, match="failed.*failure"):
        client.add_txt_record("example.com", "_acme-challenge", "tok1")


def test_task_timeout(fake, no_sleep):
    fake.task_polls_needed = 10 ** 6
    now = [0.0]

    def sleep(seconds):
        now[0] += 1.0

    client = DreamHostClient(API_KEY, fake.url, sleep=sleep, monotonic=lambda: now[0],
                             task_timeout=5, task_poll_interval=1, task_first_poll_delay=1)
    with pytest.raises(DreamHostError, match="Timed out"):
        client.add_txt_record("example.com", "_acme-challenge", "tok1")


def test_task_lookup_404_is_an_error(fake, no_sleep):
    fake.fail_next("GET", "/v1/tasks/", 404, {"code": "task_not_found", "message": "No task."})
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError) as exc:
        client.add_txt_record("example.com", "_acme-challenge", "tok1")
    assert exc.value.status == 404


@pytest.mark.parametrize("bad", ["0123", "abc", "9/../me", ""])
def test_task_id_must_be_a_positive_decimal_string(fake, no_sleep, bad):
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError, match="invalid task id"):
        client._wait_for_task({"status": "scheduled", "taskId": bad or "x"}, "testing")
    assert fake.requests == []


def test_immediate_success_needs_no_polling(fake, no_sleep):
    client = make_client(fake, no_sleep)
    client._wait_for_task({"status": "success", "taskId": "1"}, "testing")
    client._wait_for_task({"status": "success"}, "testing")
    assert fake.requests == []


def test_task_polling_waits_30s_then_checks_every_60s(fake, no_sleep):
    fake.task_polls_needed = 4
    delays, sleep = no_sleep
    client = DreamHostClient(API_KEY, fake.url, sleep=sleep)   # default schedule
    client.add_txt_record("example.com", "_acme-challenge", "tok1")
    assert delays == [30.0, 60.0, 60.0, 60.0, 60.0]   # no exponential backoff
    polls = [r for r in fake.requests if r[1].startswith("/v1/tasks/")]
    assert len(polls) == len(delays)
    assert client.task_timeout == 900.0


def test_default_schedule_constants():
    import inspect
    sig = inspect.signature(DreamHostClient.__init__)
    assert sig.parameters["task_first_poll_delay"].default == 30.0
    assert sig.parameters["task_poll_interval"].default == 60.0
    assert sig.parameters["task_timeout"].default == 900.0
    assert "task_poll_max_interval" not in sig.parameters

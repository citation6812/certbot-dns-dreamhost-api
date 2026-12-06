import pytest
import requests
from certbot import errors

from certbot_dns_dreamhost_v1.client import (
    DEFAULT_BASE_URL, DreamHostClient, DreamHostError, normalize_base_url)

from conftest import API_KEY


def make_client(fake, no_sleep, **kw):
    delays, sleep = no_sleep
    kw.setdefault("task_poll_interval", 0.0)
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


# ---------------------------------------------------------------- add

def test_add_txt_record_posts_expected_payload_and_waits_for_task(fake, no_sleep):
    client = make_client(fake, no_sleep)
    assert client.add_txt_record("example.com", "_acme-challenge", "tok1") is True

    assert fake.txt_values("example.com", "_acme-challenge") == ["tok1"]
    method, path, headers, body = fake.calls("POST")[0]
    assert path == "/v1/dns/example.com"
    assert body == {"records": [{"name": "_acme-challenge", "type": "TXT",
                                 "fields": {"content": "tok1"}}]}
    assert headers["Authorization"] == f"Bearer {API_KEY}"
    assert headers["Idempotency-Key"]
    # list, post, then polled the task until success (1 scheduled + 1 success)
    polls = [r for r in fake.requests if r[1].startswith("/v1/tasks/")]
    assert len(polls) == 2


def test_add_is_idempotent_when_record_already_exists(fake, no_sleep):
    fake.add_record("example.com", "_acme-challenge", "TXT", "tok1")
    client = make_client(fake, no_sleep)
    assert client.add_txt_record("example.com", "_acme-challenge", "tok1") is False
    assert fake.calls("POST") == []


def test_existing_record_with_quoted_value_or_fqdn_name_is_recognised(fake, no_sleep):
    fake.add_record("example.com", "_acme-challenge.example.com.", "TXT", '"tok1"')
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


def test_delete_missing_record_is_a_noop(fake, no_sleep):
    client = make_client(fake, no_sleep)
    assert client.delete_txt_record("example.com", "_acme-challenge", "nope") is False
    assert fake.calls("DELETE") == []


def test_delete_tolerates_record_vanishing_between_list_and_delete(fake, no_sleep):
    fake.add_record("example.com", "_acme-challenge", "TXT", "mine")
    fake.fail_next("DELETE", "/v1/dns/example.com", 404,
                   {"code": "record_not_found", "message": "gone"})
    client = make_client(fake, no_sleep)
    assert client.delete_txt_record("example.com", "_acme-challenge", "mine") is False


def test_delete_refuses_protected_record(fake, no_sleep):
    fake.add_record("example.com", "_acme-challenge", "TXT", "mine", protected=True)
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError, match="protected"):
        client.delete_txt_record("example.com", "_acme-challenge", "mine")


# ---------------------------------------------------------------- listing / zones

def test_list_records_follows_pagination_metadata(fake, no_sleep):
    fake.page_size = 2
    for i in range(5):
        fake.add_record("example.com", f"host{i}", "A", f"192.0.2.{i}")
    client = make_client(fake, no_sleep)
    assert len(client.list_records("example.com")) == 5


def test_find_zone_skips_unknown_zones_most_specific_first(fake, no_sleep):
    client = make_client(fake, no_sleep)
    zone = client.find_zone(["_a.b.c.example.com", "b.c.example.com", "c.example.com",
                             "example.com"])
    assert zone == "example.com"
    listed = [r[1] for r in fake.calls("GET")]
    assert listed[0] == "/v1/dns/_a.b.c.example.com" and listed[-1] == "/v1/dns/example.com"


def test_find_zone_not_found(fake, no_sleep):
    client = make_client(fake, no_sleep)
    with pytest.raises(errors.PluginError, match="Unable to find a DreamHost DNS zone"):
        client.find_zone(["a.nowhere.test", "nowhere.test"])


def test_find_zone_surfaces_permission_error(fake, no_sleep):
    fake.fail_next("GET", "/v1/dns/", 403, {
        "code": "forbidden", "message": "no", "requiredPermissions": ["dns:read"]})
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError) as exc:
        client.find_zone(["example.com"])
    assert exc.value.status == 403
    assert exc.value.required_permissions == ["dns:read"]
    assert "dns:read" in str(exc.value)


def test_invalid_zone_name_is_rejected_before_any_request(fake, no_sleep):
    client = make_client(fake, no_sleep)
    with pytest.raises(errors.PluginError):
        client.list_records("example.com/../../me")
    assert fake.requests == []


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


def test_bad_key_gives_401_and_is_not_retried(fake, no_sleep):
    delays, sleep = no_sleep
    client = DreamHostClient("wrong", fake.url, sleep=sleep)
    with pytest.raises(DreamHostError) as exc:
        client.list_records("example.com")
    assert exc.value.status == 401
    assert len(fake.requests) == 1 and delays == []


@pytest.mark.parametrize("status", [500, 502, 503])
def test_transient_server_errors_are_retried(fake, no_sleep, status):
    fake.fail_next("GET", "/v1/dns/example.com", status, {"code": "oops", "message": "x"}, times=2)
    client = make_client(fake, no_sleep)
    assert client.list_records("example.com") == []
    assert len(fake.calls("GET")) == 3
    assert len(no_sleep[0]) == 2


def test_rate_limit_honours_retry_after(fake, no_sleep):
    fake.fail_next("GET", "/v1/dns/example.com", 429,
                   {"code": "rate_limit_exceeded", "message": "slow down"},
                   headers={"Retry-After": "7"})
    client = make_client(fake, no_sleep)
    client.list_records("example.com")
    assert no_sleep[0] == [7.0]


def test_retry_after_is_capped(fake, no_sleep):
    fake.fail_next("GET", "/v1/dns/example.com", 429, {"code": "rate_limit_exceeded",
                   "message": "x"}, headers={"Retry-After": "86400"})
    client = make_client(fake, no_sleep)
    client.list_records("example.com")
    assert no_sleep[0] == [120.0]


def test_gives_up_after_max_attempts(fake, no_sleep):
    fake.fail_next("GET", "/v1/dns/example.com", 503, {"code": "unavailable", "message": "x"},
                   times=10)
    client = make_client(fake, no_sleep, max_attempts=3)
    with pytest.raises(DreamHostError) as exc:
        client.list_records("example.com")
    assert exc.value.status == 503
    assert len(fake.calls("GET")) == 3


def test_409_operation_in_progress_is_retried_but_other_409_is_not(fake, no_sleep):
    fake.fail_next("GET", "/v1/dns/example.com", 409,
                   {"code": "operation_in_progress", "message": "busy"})
    client = make_client(fake, no_sleep)
    client.list_records("example.com")
    assert len(fake.calls("GET")) == 2

    fake.fail_next("GET", "/v1/dns/example.com", 409, {"code": "conflict", "message": "no"})
    with pytest.raises(DreamHostError):
        client.list_records("example.com")


def test_write_retry_reuses_idempotency_key(fake, no_sleep):
    fake.fail_next("POST", "/v1/dns/example.com", 503, {"code": "unavailable", "message": "x"})
    client = make_client(fake, no_sleep)
    client.add_txt_record("example.com", "_acme-challenge", "tok1")
    posts = fake.calls("POST")
    assert len(posts) == 2
    assert posts[0][2]["Idempotency-Key"] == posts[1][2]["Idempotency-Key"]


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
    fake.fail_next("GET", "/v1/dns/example.com", 400, None)  # body None -> empty
    client = make_client(fake, no_sleep)
    with pytest.raises(DreamHostError, match="HTTP 400"):
        client.list_records("example.com")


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
                             task_timeout=5, task_poll_interval=1)
    with pytest.raises(DreamHostError, match="Timed out"):
        client.add_txt_record("example.com", "_acme-challenge", "tok1")


def test_immediate_success_needs_no_polling(fake, no_sleep):
    # A server that answers 200 {"status": "success"} with no task id.
    fake.zones["example.com"] = []
    original = fake._new_task
    fake._new_task = lambda: {"status": "success"}
    try:
        client = make_client(fake, no_sleep)
        client.add_txt_record("example.com", "_acme-challenge", "tok1")
    finally:
        fake._new_task = original
    assert not [r for r in fake.requests if r[1].startswith("/v1/tasks/")]

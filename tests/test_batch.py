"""Batched create: all of a certificate's TXT records in one POST per zone, one task wait."""

from unittest import mock

import pytest
from certbot import errors

from certbot_dns_dreamhost_api.client import DreamHostClient, DreamHostError, MAX_TXT_PER_CREATE

from conftest import API_KEY
from test_authenticator import make_auth


@pytest.fixture(autouse=True)
def fast_tasks(monkeypatch):
    original = DreamHostClient.__init__

    def init(self, *args, **kwargs):
        kwargs.setdefault("task_poll_interval", 0.0)
        kwargs.setdefault("task_first_poll_delay", 0.0)
        kwargs["sleep"] = lambda s: None
        original(self, *args, **kwargs)

    monkeypatch.setattr(DreamHostClient, "__init__", init)


def make_client(fake):
    return DreamHostClient(API_KEY, fake.url, sleep=lambda s: None,
                           task_poll_interval=0.0, task_first_poll_delay=0.0)


def achall(identifier, validation_name, token):
    a = mock.MagicMock()
    a.identifier.value = identifier
    a.validation_domain_name.return_value = validation_name
    a.validation.return_value = token
    a.response.return_value = f"response-{token}"
    return a


def task_polls(fake):
    return [r for r in fake.requests if r[1].startswith("/v1/tasks/")]


def run(auth, achalls):
    with mock.patch("certbot.plugins.dns_common.sleep") as sleep, \
            mock.patch("certbot.plugins.dns_common.display_util.notify"):
        responses = auth.perform(achalls)
    return responses, sleep


# ------------------------------------------------------------ apex + wildcard


def test_apex_plus_wildcard_is_one_post_and_one_task(tmp_path, fake):
    auth = make_auth(tmp_path, fake)
    responses, sleep = run(auth, [
        achall("example.com", "_acme-challenge.example.com", "tok-apex"),
        achall("example.com", "_acme-challenge.example.com", "tok-wild"),
    ])
    assert responses == ["response-tok-apex", "response-tok-wild"]

    posts = fake.calls("POST")
    assert len(posts) == 1
    assert posts[0][3] == {"records": [
        {"name": "_acme-challenge", "type": "TXT", "fields": {"content": "tok-apex"}},
        {"name": "_acme-challenge", "type": "TXT", "fields": {"content": "tok-wild"}},
    ]}
    assert len({p[2]["Idempotency-Key"] for p in posts}) == 1
    # one task, polled (fake: 1 scheduled + 1 success)
    assert {p[1] for p in task_polls(fake)} == {"/v1/tasks/928001"}
    # zone probe + pre-check listing, shared name: 2 GETs total
    assert len(fake.calls("GET")) == 2
    assert sorted(fake.txt_values("example.com", "_acme-challenge")) == ["tok-apex", "tok-wild"]
    sleep.assert_called_once_with(0)   # propagation wait exactly once


def test_cleanup_removes_both_values_at_the_same_name(tmp_path, fake):
    fake.add_record("example.com", "_acme-challenge", "TXT", "someone-elses")
    auth = make_auth(tmp_path, fake)
    challs = [
        achall("example.com", "_acme-challenge.example.com", "tok-apex"),
        achall("example.com", "_acme-challenge.example.com", "tok-wild"),
    ]
    run(auth, challs)
    auth.cleanup(challs)
    assert fake.txt_values("example.com", "_acme-challenge") == ["someone-elses"]
    assert len(fake.calls("DELETE")) == 2


def test_single_challenge_through_perform_is_unchanged(tmp_path, fake):
    auth = make_auth(tmp_path, fake)
    run(auth, [achall("www.example.com", "_acme-challenge.www.example.com", "tok1")])
    posts = fake.calls("POST")
    assert len(posts) == 1
    assert posts[0][3] == {"records": [
        {"name": "_acme-challenge.www", "type": "TXT", "fields": {"content": "tok1"}}]}


# ------------------------------------------------------------------ multi-zone


def test_multi_zone_one_post_per_zone(tmp_path, fake):
    auth = make_auth(tmp_path, fake)
    run(auth, [
        achall("example.com", "_acme-challenge.example.com", "a1"),
        achall("example.com", "_acme-challenge.example.com", "a2"),
        achall("example.co.uk", "_acme-challenge.example.co.uk", "b1"),
    ])
    posts = fake.calls("POST")
    assert [p[1] for p in posts] == ["/v1/dns/example.com", "/v1/dns/example.co.uk"]
    assert len(posts[0][3]["records"]) == 2
    assert len(posts[1][3]["records"]) == 1
    assert sorted(fake.txt_values("example.com", "_acme-challenge")) == ["a1", "a2"]
    assert fake.txt_values("example.co.uk", "_acme-challenge") == ["b1"]
    # one task per POST
    assert len({p[1] for p in task_polls(fake)}) == 2


# -------------------------------------------------------------------- chunking


def test_more_than_30_records_are_chunked(fake):
    client = make_client(fake)
    recs = [("example.com", f"_acme-challenge.h{i}", f"tok{i}") for i in range(65)]
    created, existing = client.add_txt_records(recs)
    posts = fake.calls("POST")
    assert [len(p[3]["records"]) for p in posts] == [30, 30, 5]
    assert MAX_TXT_PER_CREATE == 30
    assert len(created) == 65 and existing == []
    assert len({p[1] for p in task_polls(fake)}) == 3       # one task per POST
    assert len(fake.calls("GET")) == 1                      # one listing for the zone


# ------------------------------------------------------------ existing records


def test_records_already_there_are_not_reposted(fake):
    fake.add_record("example.com", "_acme-challenge", "TXT", "tok-apex")
    client = make_client(fake)
    created, existing = client.add_txt_records([
        ("example.com", "_acme-challenge", "tok-apex"),
        ("example.com", "_acme-challenge", "tok-wild"),
    ])
    assert existing == [("example.com", "_acme-challenge", "tok-apex")]
    assert created == [("example.com", "_acme-challenge", "tok-wild")]
    assert fake.calls("POST")[0][3] == {"records": [
        {"name": "_acme-challenge", "type": "TXT", "fields": {"content": "tok-wild"}}]}


def test_duplicate_identical_challenges_are_sent_once(fake):
    client = make_client(fake)
    client.add_txt_records([
        ("example.com", "_acme-challenge", "same"),
        ("example.com", "_acme-challenge", "same"),
    ])
    assert len(fake.calls("POST")[0][3]["records"]) == 1


# --------------------------------------------------------------------- failure


def test_batch_rejection_lists_the_names(tmp_path, fake):
    fake.fail_next("POST", "/v1/dns/example.com", 409, {
        "code": "dns_record_coexistence_not_allowed", "message": "CNAME exists"})
    auth = make_auth(tmp_path, fake)
    with pytest.raises(errors.PluginError) as exc:
        run(auth, [
            achall("example.com", "_acme-challenge.example.com", "tok-apex"),
            achall("www.example.com", "_acme-challenge.www.example.com", "tok-www"),
        ])
    msg = str(exc.value)
    assert "_acme-challenge.example.com" in msg and "_acme-challenge.www.example.com" in msg
    assert "CNAME" in msg
    assert isinstance(exc.value, DreamHostError) and exc.value.code == \
        "dns_record_coexistence_not_allowed"
    assert fake.calls("POST").__len__() == 1


def test_batch_task_failure_lists_the_names(fake):
    fake.final_task_status = "failure"
    client = make_client(fake)
    with pytest.raises(DreamHostError, match=(
            r"did not finish creating the TXT records "
            r"_acme-challenge\.example\.com \(2 TXT values\)")):
        client.add_txt_records([
            ("example.com", "_acme-challenge", "tok-apex"),
            ("example.com", "_acme-challenge", "tok-wild"),
        ])


def test_cleanup_after_failed_batch_is_harmless(tmp_path, fake):
    fake.fail_next("POST", "/v1/dns/example.com", 400, {
        "code": "invalid_parameter", "message": "bad"})
    auth = make_auth(tmp_path, fake)
    challs = [
        achall("example.com", "_acme-challenge.example.com", "tok-apex"),
        achall("example.com", "_acme-challenge.example.com", "tok-wild"),
    ]
    with pytest.raises(errors.PluginError):
        run(auth, challs)
    auth.cleanup(challs)
    assert fake.calls("DELETE") == []


# ------------------------------------------------- Certbot < 5.3 compatibility


class _OldStyleAchall:
    """Certbot < 5.3 challenges only have ``.domain`` (``identifier`` came in 5.3)."""

    def __init__(self, domain, validation_name, token):
        self.domain = domain
        self._validation_name = validation_name
        self._token = token
        self.account_key = None

    def validation_domain_name(self, domain):
        assert domain == self.domain
        return self._validation_name

    def validation(self, account_key):
        return self._token

    def response(self, account_key):
        return "response-" + self._token


def test_perform_works_with_old_style_challenge_objects(tmp_path, fake):
    auth = make_auth(tmp_path, fake)
    responses, _ = run(auth, [
        _OldStyleAchall("example.com", "_acme-challenge.example.com", "tok-apex"),
        _OldStyleAchall("example.com", "_acme-challenge.example.com", "tok-wild"),
    ])
    assert responses == ["response-tok-apex", "response-tok-wild"]
    assert len(fake.calls("POST")) == 1
    assert sorted(fake.txt_values("example.com", "_acme-challenge")) == ["tok-apex", "tok-wild"]

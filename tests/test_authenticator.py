from unittest import mock

import pytest
from certbot import errors
import os

from certbot_dns_dreamhost_api import dns_dreamhost
from certbot_dns_dreamhost_api.dns_dreamhost import Authenticator

from conftest import API_KEY


@pytest.fixture(autouse=True)
def fast_tasks(monkeypatch):
    """Poll tasks without sleeping; the fake finishes after one poll."""
    original = dns_dreamhost.DreamHostClient.__init__

    def init(self, *args, **kwargs):
        kwargs.setdefault("task_poll_interval", 0.0); kwargs.setdefault("task_first_poll_delay", 0.0)
        kwargs["sleep"] = lambda s: None
        original(self, *args, **kwargs)

    monkeypatch.setattr(dns_dreamhost.DreamHostClient, "__init__", init)


def write_creds(tmp_path, fake, extra="", key=API_KEY, baseurl=True):
    path = tmp_path / "dreamhost.ini"
    lines = [f'dns_dreamhost_api_api_key = "{key}"']
    if baseurl:
        lines.append(f'dns_dreamhost_api_baseurl = "{fake.url}"')
    path.write_text("\n".join(lines) + "\n" + extra)
    os.chmod(str(path), 0o600)
    return str(path)


def make_auth(tmp_path, fake, **kw):
    config = mock.MagicMock(dns_dreamhost_api_credentials=write_creds(tmp_path, fake, **kw),
                            dns_dreamhost_api_propagation_seconds=0)
    auth = Authenticator(config, "dns-dreamhost-api")
    return auth


def test_entry_point_is_registered_as_dns_dreamhost_api():
    from importlib.metadata import entry_points
    eps = entry_points(group="certbot.plugins")
    ours = [e for e in eps if e.name == "dns-dreamhost-api"
            and e.value == "certbot_dns_dreamhost_api.dns_dreamhost:Authenticator"]
    assert ours, "package is not installed (pip install -e .)"


def test_default_propagation_matches_old_plugin():
    added = {}
    Authenticator.add_parser_arguments(lambda name, **kw: added.update({name: kw}))
    assert added["propagation-seconds"]["default"] == 120
    assert "credentials" in added


def test_perform_and_cleanup_simple_domain(tmp_path, fake):
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    auth._perform("example.com", "_acme-challenge.example.com", "tokA")
    assert fake.txt_values("example.com", "_acme-challenge") == ["tokA"]
    auth._cleanup("example.com", "_acme-challenge.example.com", "tokA")
    assert fake.txt_values("example.com", "_acme-challenge") == []


def test_perform_multi_label_domain_finds_parent_zone(tmp_path, fake):
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    auth._perform("a.b.example.com", "_acme-challenge.a.b.example.com", "tokB")
    assert fake.txt_values("example.com", "_acme-challenge.a.b") == ["tokB"]
    auth._cleanup("a.b.example.com", "_acme-challenge.a.b.example.com", "tokB")
    assert fake.txt_values("example.com", "_acme-challenge.a.b") == []


def test_perform_two_level_public_suffix(tmp_path, fake):
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    auth._perform("www.example.co.uk", "_acme-challenge.www.example.co.uk", "tokC")
    assert fake.txt_values("example.co.uk", "_acme-challenge.www") == ["tokC"]
    # co.uk (bare suffix) was never asked for a write
    assert all(r[1] != "/v1/dns/co.uk" for r in fake.calls("POST"))


def test_wildcard_plus_apex_share_one_name(tmp_path, fake):
    """`-d example.com -d *.example.com` -> two TXT values at one name."""
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    auth._perform("example.com", "_acme-challenge.example.com", "one")
    auth._perform("example.com", "_acme-challenge.example.com", "two")
    assert sorted(fake.txt_values("example.com", "_acme-challenge")) == ["one", "two"]
    auth._cleanup("example.com", "_acme-challenge.example.com", "one")
    assert fake.txt_values("example.com", "_acme-challenge") == ["two"]


def test_existing_record_is_reused(tmp_path, fake):
    fake.add_record("example.com", "_acme-challenge", "TXT", "tokA")
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    auth._perform("example.com", "_acme-challenge.example.com", "tokA")
    assert fake.calls("POST") == []


def test_zone_override(tmp_path, fake):
    auth = make_auth(tmp_path, fake, extra='dns_dreamhost_api_zone = "example.com"\n')
    auth._setup_credentials()
    auth._perform("x.y.example.com", "_acme-challenge.x.y.example.com", "tokD")
    assert fake.txt_values("example.com", "_acme-challenge.x.y") == ["tokD"]
    # the override means no zone probing at all
    assert {r[1].split("?")[0] for r in fake.calls("GET")} == {"/v1/dns/example.com"}


def test_zone_override_must_contain_the_name(tmp_path, fake):
    auth = make_auth(tmp_path, fake, extra='dns_dreamhost_api_zone = "example.org"\n')
    auth._setup_credentials()
    with pytest.raises(errors.PluginError, match="not inside the configured zone"):
        auth._perform("example.com", "_acme-challenge.example.com", "tok")


def test_unknown_domain_raises_plugin_error(tmp_path, fake):
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    with pytest.raises(errors.PluginError, match="Unable to find a DreamHost DNS zone"):
        auth._perform("nowhere.test", "_acme-challenge.nowhere.test", "tok")


def test_api_failure_during_perform_propagates(tmp_path, fake):
    fake.fail_next("POST", "/v1/dns/example.com", 403, {
        "code": "forbidden", "message": "No.", "requiredPermissions": ["dns:write"]})
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    with pytest.raises(errors.PluginError, match="dns:write"):
        auth._perform("example.com", "_acme-challenge.example.com", "tok")


def test_cleanup_never_raises_and_warns(tmp_path, fake, caplog):
    fake.add_record("example.com", "_acme-challenge", "TXT", "tokA")
    fake.fail_next("DELETE", "/v1/dns/example.com", 403,
                   {"code": "forbidden", "message": "No.", "requiredPermissions": ["dns:write"]})
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    auth._cleanup("example.com", "_acme-challenge.example.com", "tokA")  # must not raise
    assert "Unable to remove the TXT record" in caplog.text
    assert API_KEY not in caplog.text


def test_cleanup_deletes_with_the_value_dreamhost_returned(tmp_path, fake):
    """DreamHost: 'do not reconstruct the value' - use name/value exactly as listed."""
    fake.canonical_txt_quotes = True
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    auth._perform("example.com", "_acme-challenge.example.com", "tokQ")
    assert fake.zones["example.com"][0]["value"] == '"tokQ"'
    auth._cleanup("example.com", "_acme-challenge.example.com", "tokQ")
    assert fake.zones["example.com"] == []
    assert fake.calls("DELETE")[0][3]["record"]["value"] == '"tokQ"'


def test_missing_read_permission_is_explained(tmp_path, fake):
    fake.permissions = {"dns:write"}
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    with pytest.raises(errors.PluginError, match="required permissions: dns:read"):
        auth._perform("example.com", "_acme-challenge.example.com", "tok")


def test_missing_write_permission_is_explained(tmp_path, fake):
    fake.permissions = {"dns:read"}
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    with pytest.raises(errors.PluginError, match="required permissions: dns:write"):
        auth._perform("example.com", "_acme-challenge.example.com", "tok")


def test_cleanup_when_record_already_gone(tmp_path, fake):
    auth = make_auth(tmp_path, fake)
    auth._setup_credentials()
    auth._cleanup("example.com", "_acme-challenge.example.com", "tokA")
    assert fake.calls("DELETE") == []


def test_missing_api_key_is_reported(tmp_path, fake):
    path = tmp_path / "dreamhost.ini"
    path.write_text('dns_dreamhost_api_baseurl = "https://api.dreamhost.com/"\n')
    os.chmod(str(path), 0o600)
    config = mock.MagicMock(dns_dreamhost_api_credentials=str(path))
    auth = Authenticator(config, "dns-dreamhost-api")
    with pytest.raises(errors.PluginError, match="dns_dreamhost_api_api_key"):
        auth._setup_credentials()


def test_old_style_ini_with_legacy_baseurl_is_accepted(tmp_path):
    path = tmp_path / "dreamhost.ini"
    path.write_text('dns_dreamhost_api_baseurl = "https://api.dreamhost.com/"\n'
                    'dns_dreamhost_api_api_key = "k"\n')
    os.chmod(str(path), 0o600)
    auth = Authenticator(mock.MagicMock(dns_dreamhost_api_credentials=str(path)), "dns-dreamhost-api")
    auth._setup_credentials()
    assert auth._get_client().base_url == "https://api.dreamhost.com/v1"


def test_bad_task_timeout_is_rejected(tmp_path, fake):
    auth = make_auth(tmp_path, fake, extra='dns_dreamhost_api_task_timeout = "soon"\n')
    with pytest.raises(errors.PluginError, match="task_timeout"):
        auth._setup_credentials()


def test_full_perform_and_cleanup_through_certbot_api(tmp_path, fake):
    """Drive perform()/cleanup() the way Certbot does, with fake challenge objects."""
    auth = make_auth(tmp_path, fake)
    achall = mock.MagicMock()
    achall.identifier.value = "www.example.com"
    achall.validation_domain_name.return_value = "_acme-challenge.www.example.com"
    achall.validation.return_value = "validation-token"
    with mock.patch("certbot.plugins.dns_common.sleep") as sleep, \
            mock.patch("certbot.plugins.dns_common.display_util.notify"):
        auth.perform([achall])
    sleep.assert_called_once_with(0)
    assert fake.txt_values("example.com", "_acme-challenge.www") == ["validation-token"]
    auth.cleanup([achall])
    assert fake.txt_values("example.com", "_acme-challenge.www") == []


def test_loads_next_to_the_old_dreamhost_plugin(tmp_path):
    """The old certbot-dns-dreamhost (plugin name dns-dreamhost) may be installed too (SWAG
    bundles it). Certbot aborts on duplicate plugin names, so ours must have its own name."""
    import subprocess
    import sys

    import pytest
    from importlib.metadata import entry_points

    names = {e.name: (e.dist.name if e.dist else None)
             for e in entry_points(group="certbot.plugins")}
    assert names.get("dns-dreamhost-api") == "certbot-dns-dreamhost-api"
    assert names.get("dns-dreamhost") != "certbot-dns-dreamhost-api"

    if not os.path.exists(os.path.join(os.path.dirname(sys.executable), "certbot")):
        pytest.skip("certbot command not installed next to this Python")
    # `certbot plugins` only lists plugins; it never contacts an ACME server or DNS provider.
    proc = subprocess.run(
        [os.path.join(os.path.dirname(sys.executable), "certbot"), "plugins", "--authenticators",
         "--config-dir", str(tmp_path / "c"), "--work-dir", str(tmp_path / "w"),
         "--logs-dir", str(tmp_path / "l")],
        capture_output=True, text=True, timeout=120)
    out = proc.stdout + proc.stderr
    assert "Duplicate plugin name" not in out and "errored while loading" not in out, out
    assert proc.returncode == 0, out
    assert "EntryPoint(name='dns-dreamhost-api'" in out

# certbot-dns-dreamhost-v1

A [Certbot](https://certbot.eff.org/) DNS-01 authenticator plugin for **DreamHost's new `/v1` API**.

DreamHost retired its legacy API (the `?cmd=dns-add_record` one) in late November 2026, and legacy API keys
stopped working. The existing `certbot-dns-dreamhost` 1.0 plugin (2022) only speaks the legacy API, so
certificate issuance and renewal through it fail. This plugin does the same job against the new API.

It is a drop-in replacement: the Certbot plugin name is still **`dns-dreamhost`**, and the credentials
keys are still **`dns_dreamhost_api_key`** and **`dns_dreamhost_baseurl`**. Only the package name changed
(`certbot-dns-dreamhost-v1`). Wildcard certificates work.

> Unofficial. Not affiliated with or endorsed by DreamHost.

## What you need

1. A **new** DreamHost API key (legacy keys don't work). In the DreamHost panel go to *API Keys*, create a key and
   give the **DNS** scope **Full Access** (the plugin needs `dns:read` to find the zone and detect existing
   records, and `dns:write` to add/remove the challenge record). The key can be limited to DNS only.
   See [API keys overview](https://help.dreamhost.com/hc/en-us/articles/4407354972692-Connect-to-the-DreamHost-API).
2. Certbot installed with `pip` (snap/apt Certbot can't load pip-installed plugins from another environment).
   Python 3.10 or newer.

## Install

```bash
pip install certbot-dns-dreamhost-v1
```

Install it into the **same Python environment as Certbot**, and **remove the old plugin first**:

```bash
pip uninstall -y certbot-dns-dreamhost
pip install certbot-dns-dreamhost-v1
```

The old and new packages both register the Certbot plugin name `dns-dreamhost`. Certbot refuses to load
two plugins with the same name (`Duplicate plugin name dns-dreamhost ...`), so only one may be installed.

Check it loaded:

```bash
certbot plugins        # should list "dns-dreamhost" with certbot_dns_dreamhost_v1 as the entry point
```

## Credentials file

Create e.g. `/etc/letsencrypt/dreamhost.ini` (a ready-made example is in [`examples/dreamhost.ini`](examples/dreamhost.ini)):

```ini
dns_dreamhost_api_key = "<your new DreamHost API key>"
```

and lock it down, because anyone with this key can edit your DNS:

```bash
chmod 600 /etc/letsencrypt/dreamhost.ini
```

| Key | Required | Meaning |
| --- | --- | --- |
| `dns_dreamhost_api_key` | yes | New-style DreamHost API key (sent as `Authorization: Bearer ...`). |
| `dns_dreamhost_baseurl` | no | Ignored in practice. Old files with `"https://api.dreamhost.com/"` still work; it is upgraded to `https://api.dreamhost.com/v1`. Only `https` is accepted (plain `http` only for localhost). |
| `dns_dreamhost_zone` | no | Force the DNS zone (e.g. `example.com`) instead of auto-detecting it. |
| `dns_dreamhost_task_timeout` | no | Seconds to wait for DreamHost to finish creating/removing a record. Default `300`. |

## Use with Certbot

```bash
certbot certonly \
  --authenticator dns-dreamhost \
  --dns-dreamhost-credentials /etc/letsencrypt/dreamhost.ini \
  --dns-dreamhost-propagation-seconds 120 \
  -d example.com -d '*.example.com'
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--dns-dreamhost-credentials` | none (required) | Path to the INI file above. |
| `--dns-dreamhost-propagation-seconds` | `120` | Seconds to wait, after DreamHost reports the record as created, before Certbot asks the CA to validate. Raise it if validation fails with "no TXT record found". |

Try a dry run against the CA's staging environment first (`--test-cert` or `--dry-run`).

## Use with SWAG (linuxserver/docker-swag)

SWAG's image bundles the *old* `certbot-dns-dreamhost`, and SWAG's `DNSPLUGIN=dreamhost` setting selects the
plugin named `dns-dreamhost`, which is exactly the name this package provides. So the only changes are: swap the
package, and put the new key in the credentials file SWAG already uses.

1. **Keep your SWAG env vars** as they are: `VALIDATION=dns`, `DNSPLUGIN=dreamhost`, `SUBDOMAINS=wildcard` (etc.).
   `PROPAGATION=120` is optional (it becomes `--dns-dreamhost-propagation-seconds`).
2. **Update the credentials** in `/config/dns-conf/dreamhost.ini` (in your SWAG appdata folder):
   ```ini
   dns_dreamhost_api_key = "<your new DreamHost API key>"
   ```
   You can delete the `dns_dreamhost_baseurl` line, or leave it.
3. **Swap the plugin at every container start** with a custom init script. Create a folder, e.g.
   `./swag/custom-cont-init.d/`, put [`examples/swag-custom-cont-init.sh`](examples/swag-custom-cont-init.sh) in it
   as `10-dreamhost-v1.sh`, make it executable and root-owned, and mount it read-only:
   ```yaml
   services:
     swag:
       image: lscr.io/linuxserver/swag
       volumes:
         - ./swag/config:/config
         - ./swag/custom-cont-init.d:/custom-cont-init.d:ro
   ```
   The script is just:
   ```bash
   #!/bin/bash
   /lsiopy/bin/pip uninstall -y certbot-dns-dreamhost || true
   /lsiopy/bin/pip install --no-cache-dir -U certbot-dns-dreamhost-v1
   ```
   (SWAG's Certbot lives in the `/lsiopy` virtualenv. The script has to run on every start because recreating the
   container resets the venv.) Recreate the container and check the log for
   `swapping certbot-dns-dreamhost for certbot-dns-dreamhost-v1`.
4. **Verify without touching a certificate:**
   ```bash
   docker exec swag certbot plugins | grep -A5 dns-dreamhost    # entry point must say certbot_dns_dreamhost_v1
   ```

Notes:

* Don't use the `universal-package-install` mod (`INSTALL_PIP_PACKAGES=certbot-dns-dreamhost-v1`) *on its own*:
  SWAG runs it before its own plugin check, while the old plugin is still installed, and Certbot then fails with the
  duplicate-name error described above. Uninstall the old package in a custom init script, as shown.
* SWAG renews with `certbot renew` from cron inside the container; that picks up the new plugin because the init
  script has already run by then. The renewal config in `/config/etc/letsencrypt/renewal/*.conf` needs no changes.
* Pin a version (`certbot-dns-dreamhost-v1==1.0.0`) once you have tested one.

## Migrating from `certbot-dns-dreamhost` (old plugin)

1. Create a new DreamHost API key (DNS: Full Access). Old keys are dead.
2. `pip uninstall certbot-dns-dreamhost`, then `pip install certbot-dns-dreamhost-v1`.
3. Replace the key in your credentials file. Keep the file name and the variable names. `dns_dreamhost_baseurl`
   can stay or go.
4. Nothing changes in your Certbot command line, renewal configs, or SWAG variables.

Behavioural differences: the plugin now finds the DNS *zone* for the domain and sends DreamHost the record name
relative to it (the old API took the full name); it waits for DreamHost's asynchronous task to finish; it never
deletes other TXT values at the same name (needed when a wildcard and the bare domain are issued together); and
it retries safely on rate limits and transient errors.

## How it works

For each challenge (`_acme-challenge.<domain>`):

1. **Find the zone.** `GET /v1/dns/{zone}` is tried for each parent of the record name, most specific first
   (`a.b.example.com`, `b.example.com`, `example.com`, ...). A 404 means "not a zone on this account, try the next
   one". The first hit is the zone. (`dns_dreamhost_zone` skips this.)
2. **Add.** The listing from step 1 is checked: if the same TXT value is already there nothing is created.
   Otherwise `POST /v1/dns/{zone}` with `{"records":[{"name":"_acme-challenge.a","type":"TXT","fields":{"content":"<token>"}}]}`.
3. **Wait for the task.** The POST returns a `taskId`; `GET /v1/tasks/{taskId}` is polled until `success`
   (`failure`/`died`/`killed`/`canceled` raise an error; it gives up after `dns_dreamhost_task_timeout`).
   Then Certbot sleeps `propagation-seconds`.
4. **Clean up.** `DELETE /v1/dns/{zone}` with `{"record":{"name":...,"type":"TXT","value":"<token>"}}` removes only
   that value. A cleanup problem is logged as a warning (with what to delete by hand), never raised, so it can't hide the
   result of the challenge.

Writes carry an `Idempotency-Key` header (reused on retries). 429 responses honour `Retry-After` (capped at 120 s);
500/502/503/504, connection errors/timeouts and 409 `operation_in_progress` are retried with backoff (5 attempts).
400/401/403/404 are not retried. Error messages include the API's `code`, message, `requiredPermissions` and
`correlationId`, and never the API key. DreamHost-protected records (`isProtected`) are never deleted.

### API notes

Based on DreamHost's published API documentation ([developers.dreamhost.com](https://developers.dreamhost.com/)): Bearer
authentication, JSON error format, rate limits (POST 300/h, DELETE 100/h, GET 500/min), task polling and idempotency keys.
The request/response shapes of the DNS endpoints follow DreamHost's OpenAPI reference as implemented in
[lego's DreamHost provider](https://github.com/go-acme/lego/tree/master/providers/dns/dreamhost) (`POST`/`DELETE`
`/v1/dns/{domain}`, `GET /v1/tasks/{taskId}`) and the `GET /v1/dns/{domain}` listing (`{"data": [...]}`, records with
`type`, `name`, `value`, `isProtected`).

Two details are inferred rather than spelled out in the docs the author could read: that `GET /v1/dns/{name}` answers
**404** when `{name}` is not a zone on the account (used for zone discovery; `dns_dreamhost_zone` avoids it), and
that a listed TXT record's content is in `value` (the code also accepts `fields.content`).

## Development

```bash
git clone <this repo> && cd certbot-dns-dreamhost-v1
python -m venv .venv && . .venv/bin/activate
pip install -e ".[test]"
python -m pytest
```

The tests never touch the network: they run the plugin against a small stateful fake of the DreamHost API served from
a local port (`tests/conftest.py`). Please keep it that way; a test run must never write to a real DNS zone.

## License

[MIT](LICENSE), copyright (c) 2026 Christopher Ryman.

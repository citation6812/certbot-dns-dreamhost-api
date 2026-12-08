# certbot-dns-dreamhost-api

A [Certbot](https://certbot.eff.org/) DNS-01 authenticator plugin for **DreamHost's new DNS API**:
`https://api.dreamhost.com/v1`, which replaced DreamHost's retired legacy API.

## Which API, and how this differs from the old plugin

DreamHost retired its legacy API (the `https://api.dreamhost.com/?cmd=dns-add_record...` style, with the key in the
query string) in late November 2026, and legacy API keys stopped working. The old `certbot-dns-dreamhost` 1.0 plugin
(2022) only speaks the legacy API, so issuance and renewal through it fail. This plugin does the same job against the new
`/v1` API.

| | Old `certbot-dns-dreamhost` 1.0 | This plugin (`certbot-dns-dreamhost-api`) |
| --- | --- | --- |
| DreamHost API | Legacy (`?cmd=dns-...`), retired | New `/v1` (JSON, `Authorization: Bearer <key>`) |
| API key | Legacy key (no longer works) | New-style key with DNS: Full Access |
| Certbot plugin name | `dns-dreamhost` | `dns-dreamhost` (same) |
| Credentials ini keys | `dns_dreamhost_api_key`, `dns_dreamhost_baseurl` | Same names; `baseurl` is optional now |
| Behaviour | Add/remove TXT via legacy commands | Finds the zone, waits for DreamHost's async tasks, keeps other TXT values at the same name, retries rate limits safely |

It is a drop-in replacement for the old plugin in Certbot and SWAG: same plugin name and same credentials keys, so
command lines, renewal configs and SWAG's `DNSPLUGIN=dreamhost` stay the same. The old package must be **uninstalled**
first, because two packages cannot register the same plugin name (see [Install](#install)). Wildcard certificates work.

> Unofficial. Not affiliated with or endorsed by DreamHost.

## What you need

1. A **new** DreamHost API key (legacy keys don't work). In the DreamHost panel go to *API Keys*, create a key and
   give the **DNS** scope **Full Access** (no other scope is needed). That grants the two API permissions the plugin uses:
   - `dns:read` - `GET /v1/dns/{domain}`, to find which zone hosts the name and to check for an existing record;
   - `dns:write` - `POST` and `DELETE /v1/dns/{domain}`, to add and remove the challenge record.

   (Read and write are independent in DreamHost's permission model, so "Read-Only" alone cannot add records and a
   write-only key cannot look up the zone.) Checking a task (`GET /v1/tasks/{taskId}`) needs no permission.
   See [API keys overview](https://help.dreamhost.com/hc/en-us/articles/4407354972692-Connect-to-the-DreamHost-API).
2. Certbot installed with `pip` (snap/apt Certbot can't load pip-installed plugins from another environment).
   Python 3.10 or newer.

## Install

```bash
pip install certbot-dns-dreamhost-api
```

Install it into the **same Python environment as Certbot**, and **remove the old plugin first**:

```bash
pip uninstall -y certbot-dns-dreamhost
pip install certbot-dns-dreamhost-api
```

The old and new packages both register the Certbot plugin name `dns-dreamhost`. Certbot refuses to load
two plugins with the same name (`Duplicate plugin name dns-dreamhost ...`), so only one may be installed.

Check it loaded:

```bash
certbot plugins        # should list "dns-dreamhost" with certbot_dns_dreamhost_api as the entry point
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
| `dns_dreamhost_task_timeout` | no | Seconds to wait for DreamHost to finish creating/removing a record. Default `900`. DreamHost queues DNS changes; a task took about 3.5 minutes in testing. |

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
| `--dns-dreamhost-propagation-seconds` | `120` | Seconds to wait, once per certificate after DreamHost reports all the records as created, before Certbot asks the CA to validate. Raise it if validation fails with "no TXT record found". |

Try a dry run against the CA's staging environment first (`--test-cert` or `--dry-run`).

## Use with SWAG (linuxserver/docker-swag)

SWAG's image bundles the *old* `certbot-dns-dreamhost`, and SWAG's `DNSPLUGIN=dreamhost` setting selects the
plugin named `dns-dreamhost`, which is exactly the name this package provides. So the only changes are: swap the
package **before SWAG starts Certbot**, and put the new key in the credentials file SWAG already uses.

> **Tested** with `lscr.io/linuxserver/swag:latest` (5.10.0-ls505), `VALIDATION=dns`, `DNSPLUGIN=dreamhost`,
> `SUBDOMAINS=wildcard`, `STAGING=true`: a staging certificate for the base name plus the wildcard was issued with one
> batched create request, and the challenge records were removed afterwards.

1. **Keep your SWAG env vars** as they are: `VALIDATION=dns`, `DNSPLUGIN=dreamhost`, `SUBDOMAINS=wildcard` (etc.).
   `PROPAGATION=120` is optional (it becomes `--dns-dreamhost-propagation-seconds`; the plugin's default is 120).
2. **Put the credentials** in `/config/dns-conf/dreamhost.ini` (in your SWAG appdata folder; SWAG creates a template
   there on first start, or create the file yourself before the first start), mode 600:
   ```ini
   dns_dreamhost_api_key = "<your new DreamHost API key>"
   # optional, skips the zone lookup:
   dns_dreamhost_zone = "example.com"
   ```
   You don't need `dns_dreamhost_baseurl` any more. If it is missing and the *old* plugin is still the one loaded,
   Certbot fails with `Property "dns_dreamhost_baseurl" not found`; that message means the swap in step 3 didn't happen.
3. **Swap the plugin before SWAG starts, by overriding the container's entrypoint** so it runs before SWAG's own init:
   ```yaml
   services:
     swag:
       image: lscr.io/linuxserver/swag:latest
       entrypoint:
         - /bin/bash
         - -c
         - "/lsiopy/bin/pip uninstall -y certbot-dns-dreamhost; /lsiopy/bin/pip install --no-cache-dir -U certbot-dns-dreamhost-api && exec /init"
       volumes:
         - ./swag/config:/config
       # environment: URL, SUBDOMAINS, VALIDATION=dns, DNSPLUGIN=dreamhost, ... as before
   ```
   SWAG's Certbot lives in the `/lsiopy` virtualenv, which is part of the image, so the swap has to happen on every
   container start (recreating the container resets it). Check the result without touching a certificate:
   ```bash
   docker exec swag /lsiopy/bin/pip list | grep -i dreamhost      # only certbot-dns-dreamhost-api
   docker exec swag certbot plugins | grep -A5 dns-dreamhost      # entry point: certbot_dns_dreamhost_api
   ```
   Until the package is on PyPI you can install a wheel instead: build it (`python -m build -w`), bind-mount the
   folder (e.g. `./swag/wheels:/wheels:ro`) and replace the package name in the `pip install` with
   `/wheels/certbot_dns_dreamhost_api-1.0.0-py3-none-any.whl`.

Notes:

* **Why not a `/custom-cont-init.d` script?** SWAG runs those scripts *after* it has requested a missing certificate.
  On a first start, or whenever the certificate is missing, the request runs with the old plugin, fails, and SWAG then
  waits forever (`ERROR: Cert does not exist!`), so the script never runs. (Observed with 5.10.0-ls505.) The script is
  only useful when a certificate already exists and only the cron renewals need the new plugin: SWAG's startup order
  runs it before the renewal cron job, but that case was not tested. If you use it anyway
  ([`examples/swag-custom-cont-init.sh`](examples/swag-custom-cont-init.sh)), the file must be **owned by root**:
  SWAG logs "not owned by root, which is a security risk" and skips the folder's scripts otherwise (a bind mount from a
  non-root user's home is skipped).
* Don't use the `universal-package-install` mod (`INSTALL_PIP_PACKAGES=certbot-dns-dreamhost-api`) *on its own*:
  it runs after SWAG's own certificate request, while the old plugin is still installed, and Certbot then fails with the
  duplicate-name error described above.
* If the first start failed (wrong key, typo), fix `/config/dns-conf/dreamhost.ini` and restart the container; SWAG
  waits instead of retrying, so a failed start does not keep calling DreamHost.
* SWAG renews with `certbot renew` from cron inside the container; the renewal config in
  `/config/etc/letsencrypt/renewal/*.conf` needs no changes.
* Use `STAGING=true` for the first run. A base-name + wildcard certificate took about 3.5 minutes for the create task,
  then the 120 s propagation wait; cleanup then took about 3.5 minutes per record (SWAG's startup waits for it).
* Pin a version (`certbot-dns-dreamhost-api==1.0.0`) once you have tested one.

## Migrating from `certbot-dns-dreamhost` (old plugin)

1. Create a new DreamHost API key (DNS: Full Access). Old keys are dead.
2. `pip uninstall certbot-dns-dreamhost`, then `pip install certbot-dns-dreamhost-api`.
3. Replace the key in your credentials file. Keep the file name and the variable names. `dns_dreamhost_baseurl`
   can stay or go.
4. Nothing changes in your Certbot command line, renewal configs, or SWAG variables.

Behavioural differences: the plugin now finds the DNS *zone* for the domain and sends DreamHost the record name
relative to it (the old API took the full name); it waits for DreamHost's asynchronous task to finish; it never
deletes other TXT values at the same name (needed when a wildcard and the bare domain are issued together); and
it retries safely on rate limits and transient errors.

## How it works

Certbot hands the plugin **all** the challenges of a certificate at once. The plugin creates all of their TXT records
together, one create request per zone:

1. **Find the zone** for each challenge name (`_acme-challenge.<domain>`).
   `GET /v1/dns/{zone}?name=<relative name>&type=TXT` is tried for each parent of the record name,
   most specific first (`a.b.example.com`, `b.example.com`, `example.com`, ...). DreamHost answers **404 "domain not
   found"** for a name that isn't a zone on the account (or 400 for an invalid name), so the plugin moves on to the next
   candidate; the first 200 is the zone. The name filter keeps the answer small. (`dns_dreamhost_zone` skips this.)
   Each challenge name is looked up once per run, so the base name and its wildcard, which share
   `_acme-challenge.<domain>`, cost one lookup.
2. **Check and add, per zone.** One listing (`GET /v1/dns/{zone}?name=<name1>,<name2>&type=TXT`) shows which of the
   zone's challenge records already exist; those are reused. The rest go into **one** `POST /v1/dns/{zone}` with
   `{"records":[{"name":"_acme-challenge","type":"TXT","fields":{"content":"<token 1>"}}, {"name":"_acme-challenge",
   "type":"TXT","fields":{"content":"<token 2>"}}]}` (up to 30 TXT records per request; more are split into several
   requests). DreamHost validates a create request all-or-nothing. Names are relative to the zone, as the API requires.
   DreamHost's default TTL for new records is 5 minutes; the plugin does not try to change it.
   If a batched request is rejected or its task fails, the error names every record in that request.
3. **Wait for the task.** Each POST returns `202` with one `taskId` (a decimal string) for all the records in it;
   `GET /v1/tasks/{taskId}` is polled until `success` (`failure`/`died`/`killed`/`canceled` raise an error; it gives up
   after `dns_dreamhost_task_timeout`). Tasks are queued and can take several minutes, so the plugin waits 30 s before
   the first status check and then checks every 60 s (no backoff). That keeps the number of API calls low.
4. **Wait for propagation, once.** After every create task has succeeded, the plugin sleeps
   `--dns-dreamhost-propagation-seconds` **once** for the whole certificate (never once per record). It is the extra
   wait, after DreamHost reports the records created, before Certbot asks the CA to validate.
5. **Clean up.** One record at a time, because DreamHost's `DELETE` takes a single record: the record is listed and
   `DELETE /v1/dns/{zone}` is sent with the record's `name`, `type` and `value` **exactly as DreamHost returned them**
   (the API says not to reconstruct the value). Only that value is removed, so with two TXT values at
   `_acme-challenge.<domain>` each challenge removes its own. A cleanup problem is logged as a warning (with what to
   delete by hand), never raised, so it can't hide the result of the challenge.

> **Batched create is tested against the live DreamHost API** (December 8, 2026): a base name + wildcard certificate
> through SWAG (staging) made one create `POST` for both TXT values and waited for one task (3.5 minutes), then the
> per-record cleanup removed both. Batches of more than 2 records, and several zones in one run, are covered by the
> mock tests only. The create follows DreamHost's published API reference (1-38 records per request, at most 30 of one
> type, validated all-or-nothing, one task).

### API calls and timing

A DreamHost DNS task took about 3.5 minutes in live testing, so the time is dominated by task waits, not by the
requests themselves.

| Certificate | Before (one create per challenge) | Now (batched create) |
| --- | --- | --- |
| One name | 2 GET, 1 POST, about 4 task polls, then propagation wait | Same |
| Base name + wildcard (`-d example.com -d '*.example.com'`) | 2 zone lookups, 2 pre-check listings, 2 POST, 2 task waits (about 7 minutes) | 1 zone lookup (none with `dns_dreamhost_zone`), 1 listing, **1 POST**, **1 task wait** (about 3.5 minutes) |
| *n* challenges in one zone | *n* POST and *n* task waits, one after another | 1 POST and 1 task wait per 30 records |

Cleanup is unchanged: per challenge, one listing, one `DELETE` and one task wait. For base + wildcard that is two
deletes, about 7 minutes after issuance, but it runs after the certificate is issued, so it does not delay it.

Measured in the live test (zone set, so no zone lookup): 18 DreamHost calls for the whole run, 1 listing + 1 POST + 4
task polls to create, then per record 1 listing + 1 DELETE + 3 or 4 polls to clean up.

Writes carry an `Idempotency-Key` header (a UUID, reused on retries, so a request that timed out is never executed
twice). Retries, with exponential backoff and jitter:

| Response | Behaviour |
| --- | --- |
| 429 | Waits the `Retry-After` seconds. If DreamHost asks for more than 120 s (for example the hourly POST/DELETE quota is used up), the plugin fails at once with a clear message instead of stalling Certbot. `RateLimit-*` headers are written to the debug log. |
| 500, 503 (also 502, 504) | Retried, up to 5 attempts. |
| 409 `idempotency_key_in_progress`, `operation_in_progress` | Retried. |
| 409 `idempotency_key_result_unavailable` | The outcome is checked with a fresh listing instead of sending the request again. |
| 409 `dns_record_already_exists` | Treated as "already there". |
| 409 `dns_record_coexistence_not_allowed` | Error with a hint (typically a CNAME at the challenge name). |
| 400, 401, 403, 404 | Never retried. 403 includes `requiredPermissions`; `dns_record_protected` records are never deleted. |

Error messages include the API's `code`, message, details, `requiredPermissions` and `correlationId` (quote that to
DreamHost support), and never the API key. Rate limits per account: GET 500/min, POST 300/h, DELETE 100/h; a normal
issuance uses a handful of calls.

### API notes

The plugin follows DreamHost's published API reference ([developers.dreamhost.com](https://developers.dreamhost.com/)):
the overview (auth, errors, rate limits, idempotency, tasks) and the *DNS* and *Tasks* operations
(`GET`/`POST`/`PUT`/`DELETE /v1/dns/{domain}`, `GET /v1/tasks/{taskId}`). The tests run against a fake that implements
those documented behaviours: filters, 404 for unknown domains, `202` + task, `Idempotency-Key` replay and conflict,
per-permission 403s, the common error body and `Correlation-ID`, 429 with `Retry-After`.

Two details are **not** spelled out on the pages the author had and are taken from
[lego's DreamHost provider](https://github.com/go-acme/lego/tree/master/providers/dns/dreamhost) instead: the TXT record
input is `{"name", "type": "TXT", "fields": {"content": "<value>"}}`, and the task `status` values other than
`scheduled` (`success`, `failure`, `died`, `killed`, `canceled`). Any other status is treated as "still running" until the
timeout. If a real run shows a different shape, the fix is local to `client.py`.

## Development

Written with AI assistance (Grok Bot); reviewed, tested against the live DreamHost API, and maintained by Christopher Ryman.

```bash
git clone <this repo> && cd certbot-dns-dreamhost-api
python -m venv .venv && . .venv/bin/activate
pip install -e ".[test]"
python -m pytest
```

The tests never touch the network: they run the plugin against a small stateful fake of the DreamHost API served from
a local port (`tests/conftest.py`). Please keep it that way; a test run must never write to a real DNS zone.

## Disclaimer

This is an independent project. It is not affiliated with, endorsed by, or supported by DreamHost. Use it at your own risk. It changes live DNS records (temporary TXT records for certificate validation), and a mistake or an API change on DreamHost's side could break your DNS. Test with a throwaway record first and keep a copy of your DNS settings. The software is provided "as is", without warranty of any kind, and the authors are not liable for any damage, downtime, or loss arising from its use. See [LICENSE](LICENSE) for the full terms.

## License

[MIT](LICENSE), copyright (c) 2026 Christopher Ryman.

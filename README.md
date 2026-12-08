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
| Certbot plugin name | `dns-dreamhost` | `dns-dreamhost-api` (different, so both packages can be installed side by side) |
| Certbot options | `--dns-dreamhost-credentials`, `--dns-dreamhost-propagation-seconds` | `--dns-dreamhost-api-credentials`, `--dns-dreamhost-api-propagation-seconds` |
| Credentials ini keys | `dns_dreamhost_api_key`, `dns_dreamhost_baseurl` | `dns_dreamhost_api_api_key`; optional `dns_dreamhost_api_baseurl`, `dns_dreamhost_api_zone`, `dns_dreamhost_api_task_timeout` |
| SWAG | `DNSPLUGIN=dreamhost` | `DNSPLUGIN=dreamhost-api` |
| Behaviour | Add/remove TXT via legacy commands | Finds the zone, waits for DreamHost's async tasks, keeps other TXT values at the same name, retries rate limits safely |

Its Certbot plugin name, `dns-dreamhost-api`, differs from the old plugin's `dns-dreamhost`, so both packages
(`certbot-dns-dreamhost-api` and `certbot-dns-dreamhost`) can be installed **side by side**. That matters for SWAG, which bundles the old plugin: SWAG's official
[custom plugin method](https://github.com/linuxserver/docker-swag#certbot-plugins) (the `universal-package-install`
mod) can install this package and select it with `DNSPLUGIN=dreamhost-api`, with no uninstall and no entrypoint
override (see [Use with SWAG](#use-with-swag-linuxserverdocker-swag)). It supports wildcard certificates.

> **Note the ini key for the API key: `dns_dreamhost_api_api_key`.** Certbot prefixes every credentials key with the
> plugin name (`dns-dreamhost-api` -> `dns_dreamhost_api_`), so the key named `api_key` becomes
> `dns_dreamhost_api_api_key`.

> Unofficial. Not affiliated with, endorsed by, or supported by DreamHost, the Certbot project / Electronic Frontier
> Foundation, or LinuxServer.io (SWAG). DreamHost, Certbot, SWAG and other names are trademarks of their respective
> owners, used only to describe compatibility.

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

Version 1.0.0 is not on PyPI yet, so for now install from a checkout of this repository instead: `pip install .`

Install it into the **same Python environment as Certbot**. The old `certbot-dns-dreamhost` package can stay
installed; the two packages register different Certbot plugin names (`dns-dreamhost` and `dns-dreamhost-api`).

Check it loaded:

```bash
certbot plugins        # should list "dns-dreamhost-api" (entry point certbot_dns_dreamhost_api.dns_dreamhost:Authenticator)
```

## Credentials file

For example, create `/etc/letsencrypt/dreamhost-api.ini` (a ready-made example is in [`examples/dreamhost-api.ini`](examples/dreamhost-api.ini)):

```ini
dns_dreamhost_api_api_key = "<your new DreamHost API key>"
```

That one line is all you need. Lock the file down, because anyone with this key can edit your DNS:

```bash
chmod 600 /etc/letsencrypt/dreamhost-api.ini
```

Optional keys (leave them out unless you have a reason):

| Key | Default | When to set it |
| --- | --- | --- |
| `dns_dreamhost_api_zone` | auto-detected | **Recommended.** Your DNS zone, e.g. `"example.com"`. Skips the zone lookup, which saves DreamHost API calls on every run. Also forces the zone if auto-detection picks the wrong one (e.g. a delegated sub-zone). |
| `dns_dreamhost_api_task_timeout` | `900` | Rarely needed. Seconds to wait for DreamHost to finish creating or removing a record. DreamHost queues DNS changes; a task took about 3.5 minutes in testing. |
| `dns_dreamhost_api_baseurl` | `https://api.dreamhost.com/v1` | Testing only (e.g. a mock server); leave it unset. A leftover `"https://api.dreamhost.com/"` from the old plugin still works and is upgraded to `/v1`. Only `https` is accepted (plain `http` only for localhost). |

The key itself is sent as `Authorization: Bearer ...` and must be a new-style DreamHost API key with DNS: Full Access.

## Use with Certbot

```bash
certbot certonly \
  --authenticator dns-dreamhost-api \
  --dns-dreamhost-api-credentials /etc/letsencrypt/dreamhost-api.ini \
  --dns-dreamhost-api-propagation-seconds 120 \
  -d example.com -d '*.example.com'
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--dns-dreamhost-api-credentials` | none (required) | Path to the INI file above. |
| `--dns-dreamhost-api-propagation-seconds` | `120` | Seconds to wait, once per certificate after DreamHost reports all the records as created, before Certbot asks the CA to validate. Raise it if validation fails with "no TXT record found". |

Try a dry run against the CA's staging environment first (`--test-cert` or `--dry-run`).

## Use with SWAG (linuxserver/docker-swag)

SWAG's image bundles the *old* `certbot-dns-dreamhost` package (Certbot plugin `dns-dreamhost`). This plugin's
package, `certbot-dns-dreamhost-api`, registers the plugin name `dns-dreamhost-api`, so both packages can be
installed together, and SWAG's official
[custom plugin method](https://github.com/linuxserver/docker-swag#certbot-plugins), the
`universal-package-install` mod, can add this one. Before SWAG checks `DNSPLUGIN`, it runs that mod's installer when
`DOCKER_MODS` contains `universal-package-install` and `INSTALL_PIP_PACKAGES` contains `certbot-dns`
([docker-swag PR #460](https://github.com/linuxserver/docker-swag/pull/460), which fixed
[issue #445](https://github.com/linuxserver/docker-swag/issues/445)). The mod installs pip packages into SWAG's
`/lsiopy` virtualenv, where Certbot lives.

> **Tested live** (December 8, 2026) with the current SWAG image (Certbot 5.10.0) against Let's Encrypt **staging** and the real
> DreamHost API, using exactly the method below with `DNSPLUGIN=dreamhost-api`. The mod installed the plugin before the
> certificate step, and Certbot chose `dns-dreamhost-api` while SWAG's built-in `dns-dreamhost` stayed installed next to it.
> A staging certificate was issued for the base name and its wildcard, and both TXT records were cleaned up. That test
> installed a locally built wheel from a mounted folder, because the package was not on PyPI yet (see the note on
> wheel paths below).

1. **Add the plugin to your SWAG environment** (keep `URL`, `SUBDOMAINS`, `VALIDATION=dns`, ... as before):
   ```yaml
   environment:
     - VALIDATION=dns
     - DNSPLUGIN=dreamhost-api
     - DOCKER_MODS=linuxserver/mods:universal-package-install
     - INSTALL_PIP_PACKAGES=certbot-dns-dreamhost-api
   ```
   `PROPAGATION=120` is optional: it becomes `--dns-dreamhost-api-propagation-seconds`, and the plugin's default is
   already 120. Adding or changing `PROPAGATION` also counts as changed validation parameters, so SWAG revokes the
   existing certificate and requests a new one (see the first note below).
2. **Create the credentials file** `/config/dns-conf/dreamhost-api.ini` (in your SWAG appdata folder; SWAG does not
   ship a template for this name), mode 600:
   ```ini
   dns_dreamhost_api_api_key = "<your new DreamHost API key>"
   # optional, skips the zone lookup:
   dns_dreamhost_api_zone = "example.com"
   ```
3. **Recreate the container.** Check the result without touching a certificate:
   ```bash
   docker exec swag /lsiopy/bin/pip list | grep -i dreamhost      # certbot-dns-dreamhost (old) and certbot-dns-dreamhost-api
   docker exec swag certbot plugins | grep -A3 "dns-dreamhost-api"
   docker exec swag grep -E "^(authenticator|dns-dreamhost)" /config/etc/letsencrypt/cli.ini
   #   authenticator=dns-dreamhost-api
   #   dns-dreamhost-api-credentials=/config/dns-conf/dreamhost-api.ini
   ```

Notes:

* **Switching `DNSPLUGIN` from `dreamhost` to `dreamhost-api` makes SWAG revoke and delete the existing
  certificate and request a new one at startup** (SWAG treats a changed `DNSPLUGIN` as changed validation
  parameters). Back up `/config/etc/letsencrypt` first, and use `STAGING=true` for the first run.
* If the first start fails (wrong key, typo), fix `/config/dns-conf/dreamhost-api.ini` and restart the container;
  SWAG waits instead of retrying, so a failed start does not keep calling DreamHost.
* The mod reinstalls the package on every container start, so the container needs internet access to PyPI at start.
  Pin a version (`INSTALL_PIP_PACKAGES=certbot-dns-dreamhost-api==1.0.0`) once you have tested one.
* The mod can only install the package by name once it is published on PyPI. Until then, mount a built wheel and
  point `INSTALL_PIP_PACKAGES` at its full path. pip names wheels with underscores
  (`certbot_dns_dreamhost_api-...whl`), so the full path must contain `certbot-dns` somewhere else, for example in a
  folder named `certbot-dns-dreamhost-api`.
* You don't need an entrypoint override or a `/custom-cont-init.d` script. This plugin's Certbot name is different
  from the old plugin's, so the old plugin can stay installed.
* A base-name + wildcard certificate took about 3.5 minutes for the create task, then the 120 s propagation wait;
  cleanup then took about 3.5 minutes per record (SWAG's startup waits for it).

## Migrating from `certbot-dns-dreamhost` (old plugin)

1. Create a new DreamHost API key (DNS: Full Access). Legacy keys no longer work.
2. `pip install certbot-dns-dreamhost-api` (the old package can stay installed).
3. In your credentials file, rename the keys: `dns_dreamhost_api_key` -> `dns_dreamhost_api_api_key`,
   `dns_dreamhost_baseurl` -> `dns_dreamhost_api_baseurl` (optional), and put the new API key in.
4. Change the Certbot command line: `--authenticator dns-dreamhost-api`,
   `--dns-dreamhost-api-credentials <file>`, `--dns-dreamhost-api-propagation-seconds <n>`.
5. SWAG: set `DNSPLUGIN=dreamhost-api` and add the mod lines above. A changed `DNSPLUGIN` makes SWAG revoke the
   existing certificate and request a new one.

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
   candidate; the first 200 is the zone. The name filter keeps the answer small. (`dns_dreamhost_api_zone` skips this.)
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
   after `dns_dreamhost_api_task_timeout`). Tasks are queued and can take several minutes, so the plugin waits 30 s before
   the first status check and then checks every 60 s (no backoff). That keeps the number of API calls low.
4. **Wait for propagation, once.** Once DreamHost has finished adding all the TXT records, the plugin waits the
   number of seconds set by `--dns-dreamhost-api-propagation-seconds` (once for the whole certificate, not once per
   record), then lets Certbot ask the CA to validate them.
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

| Certificate | One create per challenge | Batched create (this plugin) |
| --- | --- | --- |
| One name | 2 GET, 1 POST, about 4 task polls, then propagation wait | Same |
| Base name + wildcard (`-d example.com -d '*.example.com'`) | 2 zone lookups, 2 pre-check listings, 2 POST, 2 task waits (about 7 minutes) | 1 zone lookup (none with `dns_dreamhost_api_zone`), 1 listing, **1 POST**, **1 task wait** (about 3.5 minutes) |
| *n* challenges in one zone | *n* POST and *n* task waits, one after another | 1 POST and 1 task wait per 30 records |

Cleanup is one record at a time: per challenge, one listing, one `DELETE` and one task wait. For base + wildcard that is two
deletes, about 7 minutes after issuance, but it runs after the certificate is issued, so it does not delay it.

Measured in the live SWAG test (zone set, so no zone lookup): 18 DreamHost calls for the whole run: 3 listings, 1 POST,
2 DELETEs and 12 task polls, for a base name plus wildcard.

Writes carry an `Idempotency-Key` header (a UUID, reused on retries, so a request that timed out is never executed
twice). Failed requests are retried with exponential backoff and jitter:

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

Two details, the TXT record body (`{"name": "<name>", "type": "TXT", "fields": {"content": "<value>"}}`) and the task `status`
values other than `scheduled` (`success`, `failure`, `died`, `killed`, `canceled`), were cross-checked against
[lego's DreamHost provider](https://github.com/go-acme/lego/tree/master/providers/dns/dreamhost) and confirmed in
live staging tests. The plugin also treats the spelling `cancelled` as a failure. Any other status is treated as
"still running" until the timeout.

## Development

Written with AI assistance (Grok Bot); reviewed, tested against the live DreamHost API, and maintained by Christopher Ryman.

```bash
git clone https://github.com/citation6812/certbot-dns-dreamhost-api && cd certbot-dns-dreamhost-api
python -m venv .venv && . .venv/bin/activate
pip install -e ".[test]"
python -m pytest
```

The tests never touch the network: they run the plugin against a small stateful fake of the DreamHost API served from
a local port (`tests/conftest.py`). Please keep it that way; a test run must never write to a real DNS zone.

## Disclaimer

This is an independent project. It is not affiliated with, endorsed by, or supported by DreamHost, the Certbot project / Electronic Frontier Foundation, or LinuxServer.io (SWAG). DreamHost, Certbot, SWAG and other product names are trademarks of their respective owners and are used here only to describe compatibility. Use it at your own risk. It changes live DNS records (temporary TXT records for certificate validation), and a mistake or an API change on DreamHost's side could break your DNS. Test with a throwaway record first and keep a copy of your DNS settings. The software is provided "as is", without warranty of any kind, and the authors are not liable for any damage, downtime, or loss arising from its use. See [LICENSE](LICENSE) for the full terms.

## License

[MIT](LICENSE), copyright (c) 2026 Christopher Ryman.

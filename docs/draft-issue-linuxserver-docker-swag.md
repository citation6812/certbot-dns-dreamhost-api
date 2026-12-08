<!--
DRAFT. Do not post until certbot-dns-dreamhost-api is published on PyPI and you have tried it in your own SWAG.
Target: https://github.com/linuxserver/docker-swag/issues  (or a PR, see the end)
-->

**Title:** DreamHost DNS validation broken since DreamHost retired its legacy API - switch `DNSPLUGIN=dreamhost` to a plugin for the new API

**Body:**

### Problem

SWAG bundles `certbot-dns-dreamhost` (1.0, 2022) for `DNSPLUGIN=dreamhost`. That plugin talks to DreamHost's legacy
API (`https://api.dreamhost.com/?cmd=dns-add_record`...). DreamHost retired the legacy API in late November 2026
([API keys overview](https://help.dreamhost.com/hc/en-us/articles/4407354972692-Connect-to-the-DreamHost-API):
"The previous DreamHost API is no longer available, so keys created with it don't work"), so with `VALIDATION=dns` +
`DNSPLUGIN=dreamhost` new certificates cannot be issued and existing ones cannot be renewed. The upstream plugin has not
been updated since 2022.

### Proposal

Replace `certbot-dns-dreamhost` in the Dockerfile's plugin list with
[`certbot-dns-dreamhost-api`](https://pypi.org/project/certbot-dns-dreamhost-api/) ([source](https://github.com/citation6812/certbot-dns-dreamhost-api), MIT),
a maintained plugin for DreamHost's new `/v1` API. It is designed as a drop-in:

* Same Certbot plugin name `dns-dreamhost`, so `DNSPLUGIN=dreamhost`, `cli.ini` (`dns-dreamhost-credentials`,
  `dns-dreamhost-propagation-seconds`) and existing renewal configs keep working unchanged.
* Same credential keys (`dns_dreamhost_api_key`, `dns_dreamhost_baseurl`); a leftover legacy `baseurl` is upgraded to `/v1`.
* Default propagation 120 s (same as the old plugin), so `PROPAGATION` behaves the same.
* Handles zone discovery, wildcard + apex certs (several TXT values at one name), DreamHost's async tasks, rate limits and retries.
  Unit tests run against a local fake of the API.

Required changes:

1. `Dockerfile`: `certbot-dns-dreamhost` -> `certbot-dns-dreamhost-api` (the two packages register the same plugin name,
   so they cannot both be installed; Certbot errors with "Duplicate plugin name dns-dreamhost").
2. `root/defaults/dns-conf/dreamhost.ini`: update the instructions link and sample (only `dns_dreamhost_api_key` is
   needed now; users must create a new DreamHost API key with DNS access, legacy keys don't work).
3. README/docs: note that a new-style DreamHost API key is required.

Until then, SWAG users can switch by overriding the container entrypoint to run
`/lsiopy/bin/pip uninstall -y certbot-dns-dreamhost; /lsiopy/bin/pip install certbot-dns-dreamhost-api && exec /init`
(see the plugin's README; tested with 5.10.0-ls505). A `/custom-cont-init.d` script is too late for a first issuance,
because SWAG requests the missing certificate before it runs those scripts, and the `universal-package-install` mod
alone does not work either, because it installs the package while the old plugin is still present.

Happy to open a PR for the Dockerfile and `dreamhost.ini` change if you prefer.

### Environment

- `lscr.io/linuxserver/swag:latest`, `VALIDATION=dns`, `DNSPLUGIN=dreamhost`
- Failure before the change: legacy-API key rejected / `invalid_api_key` from DreamHost during `certbot renew`

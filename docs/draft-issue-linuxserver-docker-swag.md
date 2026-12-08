<!--
DRAFT. Do not post until certbot-dns-dreamhost-api is published on PyPI and the SWAG custom-plugin
method (DNSPLUGIN=dreamhost-api) has been retested against Let's Encrypt staging.
Target: https://github.com/linuxserver/docker-swag/issues  (or a PR, see the end)
-->

**Title:** DreamHost DNS validation broken since DreamHost retired its legacy API - add `DNSPLUGIN=dreamhost-api` (new `/v1` API plugin)

**Body:**

### Problem

SWAG bundles `certbot-dns-dreamhost` (1.0, 2022) for `DNSPLUGIN=dreamhost`. That plugin talks to DreamHost's legacy
API (`https://api.dreamhost.com/?cmd=dns-add_record`...). DreamHost retired the legacy API in late November 2026
([API keys overview](https://help.dreamhost.com/hc/en-us/articles/4407354972692-Connect-to-the-DreamHost-API):
"The previous DreamHost API is no longer available, so keys created with it don't work"), so with `VALIDATION=dns` +
`DNSPLUGIN=dreamhost` new certificates cannot be issued and existing ones cannot be renewed. The upstream plugin has not
been updated since 2022.

### Proposal

Add [`certbot-dns-dreamhost-api`](https://pypi.org/project/certbot-dns-dreamhost-api/)
([source](https://github.com/citation6812/certbot-dns-dreamhost-api), MIT), a maintained plugin for DreamHost's new
`/v1` API, as a **new** `DNSPLUGIN` option, `dreamhost-api`, next to the existing `dreamhost`:

* Certbot plugin name `dns-dreamhost-api`, distinct from the old plugin's `dns-dreamhost`, so both packages can be
  installed in the same image without Certbot's "Duplicate plugin name" error. Existing `DNSPLUGIN=dreamhost` users
  keep the old behaviour until they choose to switch.
* Credentials file `/config/dns-conf/dreamhost-api.ini` with `dns_dreamhost_api_api_key` (new-style DreamHost API key
  with DNS access; legacy keys don't work).
* Default propagation 120 s, same as the old plugin.
* Finds the zone, handles wildcard + apex certs (several TXT values at one name), waits for DreamHost's async tasks,
  handles rate limits and retries. Unit tests run against a local fake of the API.

Suggested changes:

1. `Dockerfile`: add `certbot-dns-dreamhost-api` to the plugin list (keep `certbot-dns-dreamhost`).
2. Add `root/defaults/dns-conf/dreamhost-api.ini` with the sample key `dns_dreamhost_api_api_key`.
3. README/docs: list `dreamhost-api` among the `DNSPLUGIN` options and note that a new-style DreamHost API key is
   required. Optionally mark `dreamhost` as broken since the legacy API was retired.

Alternatively, if you prefer to replace the old plugin outright: point `DNSPLUGIN=dreamhost` at this plugin. That
would need the plugin to register as `dns-dreamhost` again, or a small mapping in `init-certbot-config`, and would
change behaviour for existing DreamHost users on upgrade.

Until then, SWAG users can use the official custom-plugin method without waiting for this change:

```yaml
- VALIDATION=dns
- DNSPLUGIN=dreamhost-api
- DOCKER_MODS=linuxserver/mods:universal-package-install
- INSTALL_PIP_PACKAGES=certbot-dns-dreamhost-api
```

with the credentials in `/config/dns-conf/dreamhost-api.ini`.

Happy to open a PR for the Dockerfile and `dreamhost-api.ini` if you prefer.

### Environment

- `lscr.io/linuxserver/swag:latest`, `VALIDATION=dns`, `DNSPLUGIN=dreamhost`
- Failure before the change: legacy-API key rejected / `invalid_api_key` from DreamHost during `certbot renew`

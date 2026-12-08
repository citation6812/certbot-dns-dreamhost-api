# Changelog

## 1.0.0 - unreleased

### Changed (breaking): Certbot plugin renamed `dns-dreamhost` -> `dns-dreamhost-api`

- The plugin now registers as `dns-dreamhost-api`, a name of its own, so it can be installed next to the old
  `certbot-dns-dreamhost` (plugin `dns-dreamhost`). Before, Certbot aborted with "Duplicate plugin name dns-dreamhost"
  when both were installed, which is what SWAG's image does.
- Certbot options: `--dns-dreamhost-credentials` -> `--dns-dreamhost-api-credentials`,
  `--dns-dreamhost-propagation-seconds` -> `--dns-dreamhost-api-propagation-seconds`.
- Credentials ini keys: `dns_dreamhost_api_key` -> `dns_dreamhost_api_api_key` (Certbot prefixes keys with the plugin
  name), `dns_dreamhost_baseurl` -> `dns_dreamhost_api_baseurl`, `dns_dreamhost_zone` -> `dns_dreamhost_api_zone`,
  `dns_dreamhost_task_timeout` -> `dns_dreamhost_api_task_timeout`. The old key names are not read any more.
- SWAG: use the official custom-plugin method, `DNSPLUGIN=dreamhost-api` with
  `DOCKER_MODS=linuxserver/mods:universal-package-install` and `INSTALL_PIP_PACKAGES=certbot-dns-dreamhost-api`, and
  `/config/dns-conf/dreamhost-api.ini`. The entrypoint-override workaround and `examples/swag-custom-cont-init.sh` are
  removed. Tested live with SWAG against Let's Encrypt staging.
- Distribution name stays `certbot-dns-dreamhost-api`.

Batched create:

- All of a certificate's challenge TXT records are now created together: the plugin overrides Certbot's
  `DNSAuthenticator.perform`, groups the challenges by zone and sends one `POST /v1/dns/{zone}` per zone (chunked at
  30 TXT records), then polls that request's task once. A base name + wildcard certificate (two TXT values at
  `_acme-challenge.<domain>`) now needs one POST and one task wait (about 3.5 minutes) instead of two of each
  (about 7 minutes). Tested live on December 8, 2026 through SWAG (staging): one POST, one task, both values cleaned up.
- Zone lookups are cached per challenge name for the run, so a shared `_acme-challenge` name is probed once.
- The propagation wait (`--dns-dreamhost-propagation-seconds`) still happens exactly once per certificate, after all
  create tasks have succeeded.
- A rejected or failed batched create raises a `PluginError` that lists the names in that request.
- Cleanup is unchanged: one `DELETE` per challenge, matched on the exact name and value, so two values at the same
  name are removed separately.
- CI: `actions/upload-artifact` v4 -> v6.
- Debug log line for every DreamHost API call (method, path, status; never the key), so a run's call count can be read
  from Certbot's `letsencrypt.log`.
- README: verified SWAG steps. SWAG's `/custom-cont-init.d` scripts run after the certificate request and must be
  root-owned, so the documented way to swap the old plugin is now an entrypoint override.

Aligned with DreamHost's official API reference:

- List requests use the documented `name`/`type` filters (smaller answers); the unneeded pagination handling is gone,
  since the DNS list is not paginated.
- Zone discovery relies on the documented 404 "domain not found" (400 also skipped).
- `DELETE` sends the record's `name` and `value` exactly as returned by the list (the API forbids reconstructing the
  value), so canonically-quoted TXT values are removed correctly.
- Errors: handles `dns_record_protected`, `dns_record_already_exists`, `dns_record_coexistence_not_allowed`,
  `idempotency_key_result_unavailable`; a 429 whose `Retry-After` exceeds 120 s now fails fast; `RateLimit-*` headers are
  logged at debug level.
- Task ids are validated as positive decimal strings.
- Documented the required key permissions (`dns:read` + `dns:write`) and DreamHost's 5-minute default TTL.

- First release. DNS-01 authenticator for DreamHost's new `/v1` API
  (replaces `certbot-dns-dreamhost` 1.0, which used the retired legacy API).
- Same Certbot plugin name (`dns-dreamhost`) and credentials keys
  (`dns_dreamhost_api_key`, `dns_dreamhost_baseurl`) as the old plugin.
- Task status polling now waits 30 s before the first check and then checks every 60 s (replacing the 5 s/growing-to-20 s backoff),
  which keeps API calls low while DreamHost's queued DNS tasks take minutes.

### Renamed

- Distribution renamed `certbot-dns-dreamhost-v1` -> `certbot-dns-dreamhost-api`; import package
  `certbot_dns_dreamhost_v1` -> `certbot_dns_dreamhost_api`; repository URLs now point at
  `github.com/citation6812/certbot-dns-dreamhost-api`.
- Certbot plugin name stays `dns-dreamhost` and the credentials keys stay `dns_dreamhost_*` (SWAG drop-in compatibility).

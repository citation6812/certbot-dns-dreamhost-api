# Changelog

## 1.0.0 - unreleased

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

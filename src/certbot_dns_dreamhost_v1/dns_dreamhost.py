"""Certbot DNS-01 authenticator for DreamHost (``/v1`` API).

Registered as the Certbot plugin ``dns-dreamhost`` so that
``--authenticator dns-dreamhost`` / ``--dns-dreamhost-credentials`` and SWAG's
``DNSPLUGIN=dreamhost`` behave exactly as they did with the old plugin.
"""

import logging
from typing import Any, Callable, Optional

from certbot import errors
from certbot.plugins import dns_common

from .client import DreamHostClient, DreamHostError, normalize_base_url

logger = logging.getLogger(__name__)

DEFAULT_PROPAGATION_SECONDS = 120
DEFAULT_TASK_TIMEOUT = 900.0

ACCOUNT_URL = "https://panel.dreamhost.com/index.cgi?tree=home.api"


class Authenticator(dns_common.DNSAuthenticator):
    """DNS Authenticator for DreamHost.

    Fulfils a dns-01 challenge by creating a ``_acme-challenge`` TXT record through the
    DreamHost API and removes it again afterwards.
    """

    description = "Obtain certificates using a DNS TXT record (if you are using DreamHost for DNS)."

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.credentials: Optional[dns_common.CredentialsConfiguration] = None
        self._client: Optional[DreamHostClient] = None

    @classmethod
    def add_parser_arguments(cls, add: Callable[..., None],  # pylint: disable=arguments-differ
                             default_propagation_seconds: int = DEFAULT_PROPAGATION_SECONDS) -> None:
        super().add_parser_arguments(add, default_propagation_seconds)
        add("credentials", help="DreamHost credentials INI file.")

    def more_info(self) -> str:  # pylint: disable=missing-docstring,no-self-use
        return ("This plugin configures a DNS TXT record to respond to a dns-01 challenge "
                "using the DreamHost API (v1).")

    def _setup_credentials(self) -> None:
        self.credentials = self._configure_credentials(
            "credentials",
            "DreamHost credentials INI file",
            {"api_key": f"API key with DNS read and write access ({ACCOUNT_URL})"},
        )
        # Fail early on a bad optional setting rather than half way through a challenge.
        normalize_base_url(self.credentials.conf("baseurl"))
        self._task_timeout()

    def _task_timeout(self) -> float:
        raw = self.credentials.conf("task_timeout") if self.credentials else None
        if not raw:
            return DEFAULT_TASK_TIMEOUT
        try:
            value = float(raw)
        except ValueError:
            value = -1.0
        if value <= 0:
            raise errors.PluginError(
                f"dns_dreamhost_task_timeout must be a positive number of seconds, not {raw!r}.")
        return value

    def _get_client(self) -> DreamHostClient:
        if self._client is None:
            assert self.credentials is not None
            self._client = DreamHostClient(
                self.credentials.conf("api_key"),
                self.credentials.conf("baseurl"),
                task_timeout=self._task_timeout(),
            )
        return self._client

    # -------------------------------------------------------------- helpers

    def _zone_and_name(self, validation_name: str) -> "tuple[str, str]":
        """Return ``(zone, relative_name)`` for the challenge record."""
        assert self.credentials is not None
        client = self._get_client()
        fqdn = validation_name.rstrip(".").lower()
        override = (self.credentials.conf("zone") or "").strip().rstrip(".").lower()
        if override:
            if fqdn != override and not fqdn.endswith("." + override):
                raise errors.PluginError(
                    f"{validation_name} is not inside the configured zone {override}.")
            zone = override
        else:
            # Most specific first, skipping the record name itself and bare TLDs.
            guesses = dns_common.base_domain_name_guesses(fqdn)[1:]
            zone = client.find_zone([g for g in guesses if "." in g], fqdn=fqdn)
        return zone, fqdn[: -(len(zone) + 1)]

    # --------------------------------------------------------- Authenticator

    def _perform(self, domain: str, validation_name: str, validation: str) -> None:
        zone, name = self._zone_and_name(validation_name)
        logger.debug("Adding TXT %s in zone %s", name, zone)
        self._get_client().add_txt_record(zone, name, validation)

    def _cleanup(self, domain: str, validation_name: str, validation: str) -> None:
        # Cleanup must never mask the outcome of the challenge itself, so problems are
        # reported as warnings with enough detail to remove the record by hand.
        try:
            zone, name = self._zone_and_name(validation_name)
            self._get_client().delete_txt_record(zone, name, validation)
        except (DreamHostError, errors.PluginError) as exc:
            logger.warning(
                "Unable to remove the TXT record for %s; delete it by hand in the DreamHost "
                "panel if it is still there: %s", validation_name, exc)

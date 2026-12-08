"""Certbot DNS-01 authenticator for DreamHost (``/v1`` API).

Registered as the Certbot plugin ``dns-dreamhost-api`` (``--authenticator dns-dreamhost-api``,
``--dns-dreamhost-api-credentials``, credentials ini keys ``dns_dreamhost_api_*``), a name
distinct from the old ``certbot-dns-dreamhost`` plugin's ``dns-dreamhost`` so both can be
installed together. In SWAG: ``DNSPLUGIN=dreamhost-api``.
"""

import logging
from typing import Any, Callable, List, Optional, Tuple

from certbot.display import util as display_util

from certbot import errors
from certbot.plugins import dns_common

from .client import DreamHostClient, DreamHostError, normalize_base_url

logger = logging.getLogger(__name__)

DEFAULT_PROPAGATION_SECONDS = 120
DEFAULT_TASK_TIMEOUT = 900.0

ACCOUNT_URL = "https://panel.dreamhost.com/index.cgi?tree=home.api"


def _achall_domain(achall: Any) -> str:
    """The identifier of a challenge: ``identifier.value`` (Certbot >= 5.3), else ``domain``."""
    identifier = getattr(achall, "identifier", None)
    if identifier is not None and getattr(identifier, "value", None):
        return identifier.value
    return achall.domain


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
        #: FQDN (lowercase) -> zone, so repeated/shared challenge names are probed once.
        self._zone_cache: "dict[str, str]" = {}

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
                f"dns_dreamhost_api_task_timeout must be a positive number of seconds, not {raw!r}.")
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
        cached = self._zone_cache.get(fqdn)
        if cached is not None:
            return cached, fqdn[: -(len(cached) + 1)]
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
        self._zone_cache[fqdn] = zone
        return zone, fqdn[: -(len(zone) + 1)]

    # --------------------------------------------------------- Authenticator

    def perform(self, achalls: List[Any]) -> List[Any]:
        """Create every challenge's TXT record, batched per zone, then wait once.

        Certbot calls this once with all the challenges of a certificate. The records are
        grouped by zone and each zone's records go into one create POST (split into chunks of
        30 TXT records if ever needed), so a base-name + wildcard certificate (two TXT values at
        ``_acme-challenge.<domain>``) needs one POST and one task wait instead of two of each.

        Afterwards the plugin sleeps ``--dns-dreamhost-api-propagation-seconds`` exactly once, as
        Certbot's ``DNSAuthenticator.perform`` does; that is the extra wait after DreamHost
        reports every create task done, before the CA is asked to validate.
        """
        self._setup_credentials()
        self._attempt_cleanup = True

        wanted: List[Tuple[str, str, str]] = []
        responses = []
        for achall in achalls:
            domain = _achall_domain(achall)
            validation_name = achall.validation_domain_name(domain)
            validation = achall.validation(achall.account_key)
            zone, name = self._zone_and_name(validation_name)
            wanted.append((zone, name, validation))
            responses.append(achall.response(achall.account_key))

        client = self._get_client()
        client.add_txt_records(wanted)

        display_util.notify("Waiting %d seconds for DNS changes to propagate" %
                            self.conf("propagation-seconds"))
        dns_common.sleep(self.conf("propagation-seconds"))
        return responses

    def _perform(self, domain: str, validation_name: str, validation: str) -> None:
        """Add one challenge's TXT record (one listing, one POST, one task wait).

        Certbot itself goes through :meth:`perform`, which batches; this hook is kept for the
        one-record case and for callers that use it directly.
        """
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

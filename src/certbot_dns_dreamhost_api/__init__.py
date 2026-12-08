"""DreamHost DNS-01 authenticator plugin for Certbot (DreamHost ``/v1`` API).

This package registers the Certbot plugin ``dns-dreamhost-api``. It talks to the
new DreamHost API (``https://api.dreamhost.com/v1``) and replaces the older
``certbot-dns-dreamhost`` plugin (``dns-dreamhost``), which used the retired legacy API.
"""

__version__ = "1.0.0"

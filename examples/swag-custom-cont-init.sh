#!/bin/bash
# Save as  <your-swag-appdata>/custom-cont-init.d/10-dreamhost-api.sh
# and mount that folder into the container:  - ./custom-cont-init.d:/custom-cont-init.d:ro
# The file must be executable (chmod +x) and owned by root.
#
# SWAG ships the old, broken certbot-dns-dreamhost. Certbot refuses to start when two
# packages register the same plugin name ("dns-dreamhost"), so the old one has to be
# removed before the new one is installed. Re-runs at every container start, because
# the SWAG image (and its Python venv) is replaced whenever the container is recreated.

set -eu

PIP=/lsiopy/bin/pip
[ -x "$PIP" ] || PIP=pip

# Pin the version once you have tested it. A local wheel path works too.
PACKAGE="${DREAMHOST_API_PACKAGE:-certbot-dns-dreamhost-api}"

echo "**** swapping certbot-dns-dreamhost for certbot-dns-dreamhost-api ****"
"$PIP" uninstall -y certbot-dns-dreamhost || true
"$PIP" install --no-cache-dir -U "$PACKAGE"

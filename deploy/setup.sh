#!/usr/bin/env sh
# Generate deploy/.env with random credentials. Run once on the server.
#
#   Public read-only demo (no login):
#     sh deploy/setup.sh --public triage.example.org ghcr.io/OWNER/REPO:latest
#   Private (one login for everything):
#     sh deploy/setup.sh triage.example.org ghcr.io/OWNER/REPO:latest [ADMIN_USER]
#
# Optional: REPO_URL=https://github.com/OWNER/REPO sh deploy/setup.sh ...  (linked from the demo page)
set -eu
cd "$(dirname "$0")"

ACCESS=private
if [ "${1:-}" = "--public" ]; then ACCESS=public; shift; fi
DOMAIN="${1:?usage: setup.sh [--public] DOMAIN IMAGE [ADMIN_USER]}"
IMAGE="${2:?usage: setup.sh [--public] DOMAIN IMAGE [ADMIN_USER]}"
ADMIN_USER="${3:-radiologist}"

if [ -f .env ]; then
  echo "deploy/.env already exists; delete it first to regenerate credentials." >&2
  exit 1
fi

rand() { head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 28; }
SVC_PASSWORD="$(rand)"

umask 077
{
  echo "ACCESS=$ACCESS"
  echo "DOMAIN=$DOMAIN"
  echo "IMAGE=$IMAGE"
  echo "REPO_URL=${REPO_URL:-}"
  echo "ORTHANC_SVC_PASSWORD=$SVC_PASSWORD"
  echo "DICOM_BIND=127.0.0.1"
  echo "INSTITUTION_NAME=Demo Hospital"
} > .env

if [ "$ACCESS" = public ]; then
  # A viewer account only Caddy knows; Caddy lets read requests through with it.
  VIEWER_PASSWORD="$(rand)"
  {
    echo "ORTHANC_VIEWER_AUTH=$(printf 'viewer:%s' "$VIEWER_PASSWORD" | base64 | tr -d '\n')"
    echo "ORTHANC_USERS_JSON='{\"triage\": \"$SVC_PASSWORD\", \"viewer\": \"$VIEWER_PASSWORD\"}'"
  } >> .env
  echo "Wrote deploy/.env (mode 600): public read-only demo at https://$DOMAIN"
else
  ADMIN_PASSWORD="$(rand)"
  HASH="$(docker run --rm caddy:2.10-alpine caddy hash-password --plaintext "$ADMIN_PASSWORD")"
  {
    echo "ADMIN_USER=$ADMIN_USER"
    # Single quotes stop docker compose from expanding the \$ signs in the bcrypt hash.
    echo "ADMIN_PASSWORD_HASH='$HASH'"
    echo "ORTHANC_USERS_JSON='{\"triage\": \"$SVC_PASSWORD\", \"$ADMIN_USER\": \"$ADMIN_PASSWORD\"}'"
  } >> .env
  echo "Wrote deploy/.env (mode 600)."
  echo "Login for https://$DOMAIN : $ADMIN_USER / $ADMIN_PASSWORD"
  echo "Store this password in your password manager now; it is only in deploy/.env from here on."
fi

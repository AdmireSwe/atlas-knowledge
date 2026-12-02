#!/usr/bin/env bash
# Produce a private custom-format dump and publish it only on successful completion.
set -euo pipefail
umask 077
: "${COMPOSE_PROJECT_NAME:?Choose the source Compose project}"
[[ $# == 1 ]] || { echo "Usage: backup.sh NEW_ARCHIVE" >&2; exit 2; }
archive=$1
[[ ! -e "$archive" ]] || { echo "Backup path already exists." >&2; exit 1; }
scratch=$(mktemp -- "$(dirname -- "$archive")/.atlas-backup.XXXXXXXX")
trap 'rm -f -- "$scratch"' EXIT
compose=(docker compose -f "$(dirname -- "$0")/production.yaml")
"${compose[@]}" exec -T db pg_dump -U postgres -d atlas \
    --format=custom --no-owner --no-acl --no-comments > "$scratch"
ln -- "$scratch" "$archive"
echo "Database backup completed."

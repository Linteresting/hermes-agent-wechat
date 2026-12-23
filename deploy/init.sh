#!/bin/sh
# Prepare only new files. Never read a user's Hermes installation.
set -eu
cd "$(dirname "$0")/.."
umask 077
case "${1:-}" in
    "") files=compose.yaml ;;
    --native) files=compose.yaml:compose.native.yaml ;;
    *) echo 'Usage: sh deploy/init.sh [--native]' >&2; exit 1 ;;
esac
if [ -e local ] || [ -L local ] || [ -e .env ] || [ -L .env ]; then
  echo "local/ or .env already exists. No changes made." >&2
  exit 1
fi
uid=$(id -u)
gid=$(id -g)
if [ "$uid" = 0 ]; then uid=10001; gid=10001; fi
mkdir -m 700 local
cp deploy/bridge.example.json local/bridge.json
touch local/model.key local/native.token
chmod 600 local/*
mkdir -m 700 local/outbox
if [ "$(id -u)" = 0 ]; then
  chown "$uid:$gid" local/outbox local/bridge.json local/model.key local/native.token
fi
printf 'COMPOSE_FILE=%s\nBRIDGE_UID=%s\nBRIDGE_GID=%s\n' "$files" "$uid" "$gid" > .env
echo "Prepared local/bridge.json, local/model.key, local/native.token. Fill them before startup."

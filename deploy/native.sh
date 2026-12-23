#!/bin/sh
# Manage only the optional, Compose-owned Native instance.
set -eu
cd "$(dirname "$0")/.."
umask 077
if ! grep -qx 'COMPOSE_FILE=compose.yaml:compose.native.yaml' .env 2>/dev/null; then
    echo 'First initialize a dedicated deployment with sh deploy/init.sh --native.' >&2
    exit 1
fi
dc() {
    docker compose -f compose.yaml -f compose.native.yaml "$@"
}
wx() {
    dc exec -T native wx --server http://127.0.0.1:6174 \
        --token-file /var/lib/agent-wechat/api-token "$@"
}
case "${1:-}" in
    start)
        dc up -d --wait native
        ;;
    create|login|token|token-media)
        account=${2:-personal}
        case "$account" in
            ''|-*|*[!A-Za-z0-9_-]*) echo "Invalid account ID" >&2; exit 1 ;;
        esac
        case "$1" in
            create) wx accounts create "$account" ;;
            login)
                dc exec native wx --server http://127.0.0.1:6174 \
                    --token-file /var/lib/agent-wechat/api-token --account "$account" auth login
                ;;
            token|token-media)
                path=local/native.token
                if [ ! -f "$path" ] || [ -L "$path" ] || [ -s "$path" ]; then
                    echo "Expected the empty local/native.token created by deploy/init.sh" >&2
                    exit 1
                fi
                action=$1
                set -- tokens create bridge --accounts "$account" --scopes read --scopes send --json
                if [ "$action" = token-media ]; then set -- "$@" --scopes media; fi
                wx "$@" > "$path"
                echo "Scoped grant written to local/native.token. Keep it private."
                ;;
        esac
        ;;
    *) echo "Usage: sh deploy/native.sh start | create [account] | login [account] | token [account] | token-media [account]" >&2
       exit 2 ;;
esac

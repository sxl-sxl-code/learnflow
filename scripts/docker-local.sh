#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export ENV_FILE=.env.docker APP_BIND_PREFIX=127.0.0.1:
docker compose version >/dev/null
if [[ ! -e "$ENV_FILE" ]]; then
    umask 077
    postgres=$(openssl rand -hex 24)
    redis=$(openssl rand -hex 24)
    storage=$(openssl rand -hex 24)
    auth=$(openssl rand -hex 32)
    encryption=$(openssl rand -base64 32 | tr '+/' '-_')
    tmp=$(mktemp .env.docker.XXXXXX)
    trap 'rm -f "$tmp"' EXIT
    sed -e "s/learnflow:CHANGE_ME@/learnflow:$postgres@/" \
        -e "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$postgres/" \
        -e "s/:CHANGE_ME@redis/:$redis@redis/" \
        -e "s/^REDIS_PASSWORD=.*/REDIS_PASSWORD=$redis/" \
        -e "s/^AUTH_SECRET_KEY=.*/AUTH_SECRET_KEY=$auth/" \
        -e "s/^INTEGRATION_ENCRYPTION_KEY=.*/INTEGRATION_ENCRYPTION_KEY=$encryption/" \
        -e "s/^OBJECT_STORAGE_ACCESS_KEY=.*/OBJECT_STORAGE_ACCESS_KEY=learnflow/" \
        -e "s/^MINIO_ROOT_USER=.*/MINIO_ROOT_USER=learnflow/" \
        -e "s/^OBJECT_STORAGE_SECRET_KEY=.*/OBJECT_STORAGE_SECRET_KEY=$storage/" \
        -e "s/^MINIO_ROOT_PASSWORD=.*/MINIO_ROOT_PASSWORD=$storage/" \
        -e 's/^CORS_ORIGINS=.*/CORS_ORIGINS=["http:\/\/127.0.0.1:3000"]/' \
        -e 's|^NEXT_PUBLIC_API_BASE_URL=.*|NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8010/api/v1|' \
        .env.production.example > "$tmp"
    ln "$tmp" "$ENV_FILE"
fi
if [[ $# == 0 ]]; then set -- up -d --build; fi
docker compose -p learnflow-local --env-file "$ENV_FILE" -f docker-compose.production.yml "$@"

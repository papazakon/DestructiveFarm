#!/usr/bin/env bash
set -euo pipefail
PORT=
USERNAME=
PASSWORD=${FARM_SETUP_PASSWORD-}
BIND=
INTERACTIVE=auto
REPO=https://github.com/papazakon/DestructiveFarm.git
REF=master
BASE=/opt/destructive-farm
while [[ $# -gt 0 ]]; do
    case "$1" in
        --port) PORT="$2"; shift 2 ;;
        --username|--login) USERNAME="$2"; shift 2 ;;
        --password) PASSWORD="$2"; shift 2 ;;
        --bind) BIND="$2"; shift 2 ;;
        --interactive) INTERACTIVE=yes; shift ;;
        --non-interactive) INTERACTIVE=no; shift ;;
        --repo) REPO="$2"; shift 2 ;;
        --ref) REF="$2"; shift 2 ;;
        --dir) BASE="$2"; shift 2 ;;
        *) echo "Unknown argument $1"; exit 1 ;;
    esac
done
[[ "$EUID" == 0 ]] || { echo 'Run as root or through sudo'; exit 1; }
[[ "$BASE" == /opt/* && "$BASE" != *..* && "$BASE" != *[[:space:]]* ]] || { echo 'Choose a directory below /opt without spaces'; exit 1; }
OLD_PORT=48763
OLD_USERNAME=admin
OLD_PASSWORD=
TOKEN=
SESSION_SECRET=
OLD_BIND=0.0.0.0
if [[ -f "$BASE/farm.env" ]]; then
    while IFS='=' read -r key value; do
        case "$key" in
            FARM_PORT) OLD_PORT="$value" ;;
            FARM_USERNAME) OLD_USERNAME="$value" ;;
            FARM_PASSWORD) OLD_PASSWORD="$value" ;;
            FARM_TOKEN) TOKEN="$value" ;;
            FARM_SESSION_SECRET) SESSION_SECRET="$value" ;;
            FARM_BIND) OLD_BIND="$value" ;;
        esac
    done < "$BASE/farm.env"
fi
if [[ "$INTERACTIVE" != no ]]; then
    if { exec 3<>/dev/tty; } 2>/dev/null; then
        INTERACTIVE=yes
    elif [[ "$INTERACTIVE" == yes ]]; then
        echo 'Interactive installation requires a terminal'
        exit 1
    else
        INTERACTIVE=no
    fi
fi
if [[ "$INTERACTIVE" == yes ]]; then
    if [[ -z "$PORT" ]]; then
        printf 'Порт фермы [%s]: ' "$OLD_PORT" >&3
        IFS= read -r -u 3 PORT
    fi
    if [[ -z "$USERNAME" ]]; then
        printf 'Логин [%s]: ' "$OLD_USERNAME" >&3
        IFS= read -r -u 3 USERNAME
    fi
    if [[ -z "$PASSWORD" ]]; then
        printf 'Пароль, Enter сохраняет текущий или создает новый: ' >&3
        IFS= read -rs -u 3 PASSWORD
        printf '\n' >&3
        if [[ -n "$PASSWORD" ]]; then
            printf 'Повтори пароль: ' >&3
            IFS= read -rs -u 3 CONFIRM_PASSWORD
            printf '\n' >&3
            [[ "$PASSWORD" == "$CONFIRM_PASSWORD" ]] || { echo 'Passwords differ'; exit 1; }
        fi
    fi
    if [[ -z "$BIND" ]]; then
        printf 'Адрес прослушивания [%s]: ' "$OLD_BIND" >&3
        IFS= read -r -u 3 BIND
    fi
fi
PORT=${PORT:-$OLD_PORT}
USERNAME=${USERNAME:-$OLD_USERNAME}
PASSWORD=${PASSWORD:-$OLD_PASSWORD}
BIND=${BIND:-$OLD_BIND}
[[ "$PORT" =~ ^[0-9]+$ ]] && (( PORT > 1024 && PORT < 65536 )) || { echo 'Invalid port'; exit 1; }
[[ "$USERNAME" =~ ^[a-zA-Z0-9._-]{1,64}$ ]] || { echo 'Use 1-64 letters, digits, dot, underscore or hyphen in login'; exit 1; }
[[ "$PASSWORD" != *$'\n'* && "$PASSWORD" != *$'\r'* && "$BIND" != *$'\n'* && "$BIND" != *$'\r'* ]] || { echo 'Values must fit a single line'; exit 1; }
[[ "$BIND" =~ ^[a-zA-Z0-9.:%_-]+$ ]] || { echo 'Invalid bind address'; exit 1; }
HEALTH_HOST="$BIND"
case "$BIND" in
    0.0.0.0) HEALTH_HOST=127.0.0.1 ;;
    ::) HEALTH_HOST='[::1]' ;;
    *:*) HEALTH_HOST="[$BIND]" ;;
esac
HEALTH_URL="http://$HEALTH_HOST:$PORT/healthz"
PACKAGES=()
command -v docker >/dev/null || PACKAGES+=(docker.io)
command -v git >/dev/null || PACKAGES+=(git)
command -v openssl >/dev/null || PACKAGES+=(openssl)
command -v curl >/dev/null || PACKAGES+=(curl)
if (( ${#PACKAGES[@]} )); then
    apt-get update
    apt-get install -y "${PACKAGES[@]}"
fi
systemctl enable --now docker
mkdir -p "$BASE"
if [[ ! -d "$BASE/source/.git" ]]; then
    git clone --branch "$REF" "$REPO" "$BASE/source"
else
    [[ -z "$(git -C "$BASE/source" status --porcelain)" ]] || { echo 'Source has local edits. Commit them before updating.'; exit 1; }
    git -C "$BASE/source" fetch origin "$REF"
    git -C "$BASE/source" merge --ff-only FETCH_HEAD
fi
cd "$BASE/source"
umask 077
PASSWORD=${PASSWORD:-$(openssl rand -hex 16)}
TOKEN=${TOKEN:-$(openssl rand -hex 32)}
SESSION_SECRET=${SESSION_SECRET:-$(openssl rand -hex 32)}
CONFIG_NEXT=$(mktemp "$BASE/farm.env.next.XXXXXX")
if [[ -f "$BASE/farm.env" ]]; then
    grep -vE '^(FARM_USERNAME|FARM_PASSWORD|FARM_TOKEN|FARM_PORT|FARM_BIND|FARM_SESSION_SECRET)=' "$BASE/farm.env" > "$CONFIG_NEXT" || true
fi
printf 'FARM_USERNAME=%s\nFARM_PASSWORD=%s\nFARM_TOKEN=%s\nFARM_PORT=%s\nFARM_BIND=%s\nFARM_SESSION_SECRET=%s\n' "$USERNAME" "$PASSWORD" "$TOKEN" "$PORT" "$BIND" "$SESSION_SECRET" >> "$CONFIG_NEXT"
mkdir -p "$BASE/data" "$BASE/backups"
chown 10001:10001 "$BASE/data"
docker build --build-arg FARM_REVISION="$(git rev-parse HEAD)" -t destructive-farm:next .
[[ ! -f "$BASE/farm.env" ]] || cp -p "$BASE/farm.env" "$BASE/farm.env.before-install"
mv "$CONFIG_NEXT" "$BASE/farm.env"
PREVIOUS_NAME=
if docker inspect destructive-farm >/dev/null 2>&1; then
    # SQLite's backup API includes the WAL and provides a consistent snapshot.
    docker exec destructive-farm python -c 'import sqlite3; a=sqlite3.connect("/data/farm.sqlite"); b=sqlite3.connect("/tmp/backup.sqlite"); a.backup(b); b.close()'
    docker exec destructive-farm cat /tmp/backup.sqlite > "$BASE/backups/$(date -u +%Y%m%dT%H%M%SZ).sqlite"
    docker stop -t 25 destructive-farm
    PREVIOUS_NAME="destructive-farm-previous-$(date +%s)"
    docker rename destructive-farm "$PREVIOUS_NAME"
fi
recover() {
    docker logs --tail 40 destructive-farm || true
    if [[ -n "$PREVIOUS_NAME" ]]; then
        docker stop -t 10 destructive-farm || true
        docker rename destructive-farm "destructive-farm-failed-$(date +%s)" || true
        docker rename "$PREVIOUS_NAME" destructive-farm
        docker start destructive-farm
        [[ ! -f "$BASE/farm.env.before-install" ]] || cp -p "$BASE/farm.env.before-install" "$BASE/farm.env"
        echo 'Startup check failed. Previous container restarted. Backups were preserved.'
    else
        echo 'Startup check failed. Inspect the container logs above.'
    fi
    exit 1
}
docker run -d --name destructive-farm --restart unless-stopped --network host \
    --read-only --cap-drop ALL --security-opt no-new-privileges \
    --memory 5g --pids-limit 256 --tmpfs /tmp:rw,size=512m,uid=10001,gid=10001,mode=1777 \
    --env-file "$BASE/farm.env" -v "$BASE/data:/data" \
    --health-cmd "python -c 'import urllib.request; urllib.request.urlopen(\"$HEALTH_URL\")'" \
    --health-interval 30s --health-timeout 5s --health-retries 3 destructive-farm:next || recover
for attempt in $(seq 1 30); do
    if curl --noproxy '*' -fsS "$HEALTH_URL" >/dev/null 2>&1; then
        echo "Farm started on port $PORT"
        echo "Credentials saved in $BASE/farm.env"
        cat "$BASE/farm.env"
        exit 0
    fi
    sleep 1
done
recover

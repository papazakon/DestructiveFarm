#!/usr/bin/env bash
set -euo pipefail
PORT=48763
REPO=https://github.com/papazakon/DestructiveFarm.git
REF=master
BASE=/opt/destructive-farm
while [[ $# -gt 0 ]]; do
    case "$1" in
        --port) PORT="$2"; shift 2 ;;
        --repo) REPO="$2"; shift 2 ;;
        --ref) REF="$2"; shift 2 ;;
        --dir) BASE="$2"; shift 2 ;;
        *) echo "Unknown argument $1"; exit 1 ;;
    esac
done
[[ "$EUID" == 0 ]] || { echo 'Run as root or through sudo'; exit 1; }
[[ "$PORT" =~ ^[0-9]+$ ]] && (( PORT > 1024 && PORT < 65536 )) || { echo 'Invalid port'; exit 1; }
[[ "$BASE" == /opt/* && "$BASE" != *..* && "$BASE" != *[[:space:]]* ]] || { echo 'Choose a directory below /opt without spaces'; exit 1; }
if ! command -v docker >/dev/null || ! command -v git >/dev/null; then
    apt-get update
    apt-get install -y docker.io git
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
if [[ ! -f "$BASE/farm.env" ]]; then
    printf 'FARM_PASSWORD=%s\nFARM_TOKEN=%s\n' "$(openssl rand -hex 16)" "$(openssl rand -hex 32)" > "$BASE/farm.env"
fi
# Preserve credentials on reinstall. The runtime port follows the current argument.
sed -i '/^FARM_PORT=/d' "$BASE/farm.env"
printf 'FARM_PORT=%s\n' "$PORT" >> "$BASE/farm.env"
mkdir -p "$BASE/data" "$BASE/backups"
chown 10001:10001 "$BASE/data"
docker build -t destructive-farm:next .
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
        echo 'Startup check failed. Previous container restarted. Backups were preserved.'
    else
        echo 'Startup check failed. Inspect the container logs above.'
    fi
    exit 1
}
docker run -d --name destructive-farm --restart unless-stopped --network host \
    --read-only --cap-drop ALL --security-opt no-new-privileges \
    --memory 2g --pids-limit 256 --tmpfs /tmp:rw,size=512m,uid=10001,gid=10001,mode=1777 \
    --env-file "$BASE/farm.env" -v "$BASE/data:/data" \
    --health-cmd "python -c 'import urllib.request; urllib.request.urlopen(\"http://127.0.0.1:$PORT/healthz\")'" \
    --health-interval 30s --health-timeout 5s --health-retries 3 destructive-farm:next || recover
for attempt in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
        echo "Farm started on port $PORT"
        echo "Credentials saved in $BASE/farm.env"
        cat "$BASE/farm.env"
        exit 0
    fi
    sleep 1
done
recover

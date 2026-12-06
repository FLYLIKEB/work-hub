#!/bin/bash
# Installed by the host administrator. A restricted SSH key can only call this receiver.
set -euo pipefail
umask 077
readonly state=/opt/work-hub/state image=ghcr.io/flylikeb/work-hub
read -r revision
read -r digest
read -r actor
[[ $revision =~ ^[a-f0-9]{40}$ && $digest =~ ^sha256:[a-f0-9]{64}$ && $actor =~ ^[a-zA-Z0-9_-]+$ ]]
exec 8>/run/lock/work-hub-deploy
flock -w 120 8
temp=$(mktemp -d /opt/work-hub/.deploy.XXXXXXXX)
phase=build
finish() {
    local result=$?
    trap - EXIT
    if [[ $phase == stopped || $phase == renamed ]]; then
        if [[ $phase == renamed ]]; then
            docker rm -f work-hub >/dev/null 2>&1 || true
            docker rename work-hub-previous work-hub
        fi
        if [[ -f "$temp/snapshot/complete" ]]; then
            rm -f "$state/data/hub.db" "$state/data/hub.db-shm" "$state/data/hub.db-wal"
            cp -a "$temp/snapshot/"hub.db* "$state/data/"
        fi
        docker start work-hub >/dev/null
        echo 'Restored the previous Work Hub container.' >&2
    fi
    rm -rf "$temp"
    exit "$result"
}
trap finish EXIT
export DOCKER_CONFIG="$temp/docker"
mkdir -p "$DOCKER_CONFIG"
# The last stdin line is the job-scoped registry token.
docker login ghcr.io -u "$actor" --password-stdin >/dev/null
ref="$image@$digest"
docker pull "$ref"
[[ $(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$ref") == "$revision" ]]

# No timer or manual run can write to the live database during a release.
exec 9<>"$state/data/.lock"
flock -w 300 9
mkdir "$temp/snapshot"
docker stop --time 10 work-hub >/dev/null
phase=stopped
cp -a "$state/data/"hub.db* "$temp/snapshot/"
touch "$temp/snapshot/complete"
docker rename work-hub work-hub-previous
phase=renamed
docker run -d --name work-hub --restart unless-stopped --read-only --cap-drop ALL \
    --security-opt no-new-privileges --pids-limit 128 --memory 320m --network host \
    --user 65532:65532 --mount "type=bind,src=$state,dst=/state" \
    --env "HUB_RELEASE=$revision" "$ref" >/dev/null
for attempt in {1..30}; do
    if curl -fsS --max-time 2 -D "$temp/headers" -o "$temp/status" http://127.0.0.1:8042/api/status 2>/dev/null &&
        tr -d '\r' <"$temp/headers" | grep -Fxiq "X-Hub-Revision: $revision" &&
        python3 -c 'import json,sys; assert "running" in json.load(open(sys.argv[1]))' "$temp/status" &&
        curl -fsS --max-time 5 http://127.0.0.1:8042/ | grep -F '<title>업무 허브</title>' >/dev/null; then
        phase=healthy
        docker rm work-hub-previous >/dev/null
        echo "Serving $revision from $ref"
        exit 0
    fi
    sleep 1
done
echo 'Candidate failed the revision, dashboard, or API health check.' >&2
exit 1

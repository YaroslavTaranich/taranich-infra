#!/bin/bash
# Docker Desktop only. A separate holder keeps both RAM volumes alive.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ ${1:-} == --isolated-desktop && $# == 1 ]]
[[ -z ${DOCKER_HOST:-}${DOCKER_CONTEXT:-}${DOCKER_TLS_VERIFY:-} ]]
[[ $(docker context show) == desktop-linux ]]
[[ $(docker context inspect --format '{{.Endpoints.docker.Host}}') == "unix://$HOME/.docker/run/docker.sock" ]]
lab=ti83-data-$(openssl rand -hex 8)
label="infra.rehearsal=$lab"
image=$(docker image inspect taranich-i8-lab:ubuntu24 -f '{{.Id}}')
proxy=$(docker image inspect caddy:2-alpine -f '{{.Id}}')
cleanup() {
    local id v
    for id in $(docker ps -aq --no-trunc --filter "label=$label"); do
        [[ $(docker inspect -f '{{index .Config.Labels "infra.rehearsal"}}' "$id") == "$lab" ]]
        docker rm -fv "$id" >/dev/null
    done
    for v in "$lab-source" "$lab-copy"; do
        if [[ $(docker volume ls -q --filter "label=$label") == *"$v"* ]]; then
            [[ $(docker volume inspect -f '{{index .Labels "infra.rehearsal"}}' "$v") == "$lab" ]]
            docker volume rm "$v" >/dev/null
        fi
    done
    [[ -z $(docker ps -aq --filter "label=$label") && -z $(docker volume ls -q --filter "label=$label") ]]
    echo "Cleanup OK $lab"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
for v in "$lab-source" "$lab-copy"; do
    [[ -z $(docker volume ls -q --filter "name=$v") ]]
    docker volume create --label "$label" --driver local --opt type=tmpfs --opt device=tmpfs \
        --opt o=size=128m,uid=65534,gid=65534,mode=0700 "$v" >/dev/null
done
opts=(--label "$label" --pull never --log-driver none --read-only --user 65534:65534
      --security-opt no-new-privileges --cap-drop ALL --memory 384m --memory-swap 384m
      --tmpfs /tmp:rw,mode=1777,nosuid,noexec,nodev,size=32m)
holder=$(docker run -d "${opts[@]}" --name "$lab" --network none \
    -v "$lab-source:/source:nocopy" -v "$lab-copy:/copy:nocopy" "$image" sleep 240)
[[ $(docker inspect -f '{{.HostConfig.NetworkMode}}' "$holder") == none ]]
COPYFILE_DISABLE=1 tar --no-xattrs -cf - tests/tls_lab/storage.py scripts/{infra,monitor.py,monitor_history.py,backup.py,operation.py,release_manifest.py,releases.py,select_release.py} |
    docker exec -i "$holder" tar -C /tmp -xf -
verify() {
    docker exec -w /tmp "$holder" python3 -B -u tests/tls_lab/storage.py "$@"
}
start_edge() {
    edge=$(docker run -d "${opts[@]}" --network "container:$holder" --entrypoint /bin/sh \
        -e XDG_DATA_HOME=/data -e XDG_CONFIG_HOME=/config -e HOME=/tmp --tmpfs /config:rw,mode=1777,size=8m -v "$lab-$1:/data:nocopy" "$proxy" -ec '
        umask 077
        test -w /data || exit 41
        test -w /tmp || exit 42
        test -w /config || exit 43
        cat >/tmp/Caddyfile <<EOF
{
    admin off
    auto_https disable_redirects
    skip_install_trust
    renew_interval 1s
}
https://monino.localhost:8443, https://admin.monino.localhost:8443, https://api.monino.localhost:8443 {
    tls {
        issuer internal {
            lifetime 45s
        }
    }
    respond "ok"
}
EOF
        caddy run --config /tmp/Caddyfile 2>&1 | while IFS= read -r line; do
          case "$line" in
            *"permission denied"*) echo denied >/tmp/denied ;;
          esac
        done
        exit 44')
    sleep .4
    docker inspect -f '{{.State.Status}} code={{.State.ExitCode}}' "$edge"
}
stop_edge() {
    [[ $(docker inspect -f '{{index .Config.Labels "infra.rehearsal"}}' "$edge") == "$lab" ]]
    docker rm -fv "$edge" >/dev/null
}
start_edge source
verify baseline
stop_edge
verify backup
start_edge source
verify recreated
stop_edge
verify restore
start_edge copy
verify restored
verify fail
docker exec "$edge" test -s /tmp/denied
echo "Caddy permission failure confirmed"
verify unlock
stop_edge
start_edge copy
verify recovered
stop_edge

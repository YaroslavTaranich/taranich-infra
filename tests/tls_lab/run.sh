#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ ${1:-} == --isolated-desktop && $# == 1 ]]
[[ -z ${DOCKER_HOST:-}${DOCKER_CONTEXT:-}${DOCKER_TLS_VERIFY:-} ]]
[[ $(docker context show) == desktop-linux ]]
[[ $(docker context inspect --format '{{.Endpoints.docker.Host}}') == "unix://$HOME/.docker/run/docker.sock" ]]
lab=ti83-tls-$(openssl rand -hex 8)
image=$(docker image inspect taranich-i8-lab:ubuntu24 -f '{{.Id}}')
proxy=$(docker image inspect caddy:2-alpine -f '{{.Id}}')
tmp=$(mktemp -d)
cid=''
cleanup() {
    if [[ -n $cid ]]; then
        [[ $(docker inspect -f '{{index .Config.Labels "infra.rehearsal"}}' "$cid") == "$lab" ]]
        docker rm -fv "$cid" >/dev/null
    fi
    python3 -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$tmp"
    [[ -z $(docker ps -aq --filter "label=infra.rehearsal=$lab") ]]
    echo "Cleanup OK $lab"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
cid=$(docker create --network none --label "infra.rehearsal=$lab" "$proxy")
docker cp "$cid:/usr/bin/caddy" "$tmp/caddy"
docker rm "$cid" >/dev/null
cid=''
cid=$(docker run -d --name "$lab" --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --label "infra.rehearsal=$lab" --user 65534:65534 \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m --tmpfs /lab:rw,exec,nosuid,nodev,size=128m,mode=1777 \
    --memory 512m --memory-swap 512m --env HOME=/lab --env XDG_DATA_HOME=/lab/data \
    --env XDG_CONFIG_HOME=/lab/config --pull never "$image" sleep 180)
[[ $(docker inspect -f '{{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}}' "$cid") == 'none true' ]]
cp tests/tls_lab/renew.py platform/proxy/Caddyfile.monino-transition "$tmp/"
chmod 755 "$tmp/caddy"
COPYFILE_DISABLE=1 tar --no-xattrs -C "$tmp" -cf - caddy renew.py Caddyfile.monino-transition | docker exec -i "$cid" tar -C /lab -xf -
docker exec -w /lab "$cid" python3 -B -u renew.py

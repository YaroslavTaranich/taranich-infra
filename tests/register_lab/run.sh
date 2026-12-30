#!/bin/bash
# Explicit local-only Linux ARM64 lab. No host socket, directories or network in the nested host.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ ${1:-} == --isolated-desktop && ( $# == 1 || ( $# == 2 && ( $2 == --ports || $2 == --parallel || $2 == --jino || $2 == --final ) ) ) ]]
steps=(prepare setup restore_copy listeners register return_edge)
extra=""
if [[ ${2:-} == --ports || ${2:-} == --jino ]]; then
    steps=(prepare setup "${2#--}")
    extra="openssh-server openssh-client"
elif [[ ${2:-} == --final ]]; then
    steps=(prepare setup restore_copy final)
elif [[ ${2:-} == --parallel ]]; then
    steps=(prepare setup parallel)
fi
[[ -z ${DOCKER_HOST:-}${DOCKER_CONTEXT:-}${DOCKER_TLS_VERIFY:-} ]]
[[ $(docker context show) == desktop-linux ]]
[[ $(docker context inspect --format '{{.Endpoints.docker.Host}}') == "unix://$HOME/.docker/run/docker.sock" ]]
[[ $(docker info --format '{{.Architecture}}') == aarch64 ]]
binary=.local/compose/5.4.0/docker-compose-linux-aarch64
echo "fc5d1371f1ec7987e703da94ede49af3fbfb240b83f22991a98511de7bc4b93b  $binary" | shasum -a 256 -c -
lab="ti83-register-$(openssl rand -hex 8)"
tag="$lab:local"
[[ -z $(docker image ls -q "$tag") ]]
images=(monino-i2-ti3b84d-user:a monino-i2-ti3b84d-api:a monino-i2-ti3b84d-admin:a postgres:15 caddy:2-alpine nginx:alpine)
for ref in "${images[@]}"; do [[ $(docker image inspect "$ref" -f "{{.Architecture}}") == arm64 ]]; done
tmp=$(mktemp -d)
cid='' image='' volume=''
cleanup() {
    set +e
    local failed=0
    if [[ -n $cid && $(docker inspect -f '{{index .Config.Labels "infra.rehearsal"}}' "$cid") == "$lab" ]]; then
        docker exec "$cid" sh -c 'test ! -f /var/run/docker.pid || kill -TERM "$(cat /var/run/docker.pid)"' 2>/dev/null
        sleep 5
        docker rm -fv "$cid" >/dev/null || failed=1
        if [[ -n $volume ]]; then
            [[ -z $(docker volume ls -q --filter "name=$volume") ]] || failed=1
        fi
    elif [[ -n $cid ]]; then
        failed=1
    fi
    if [[ -n $image && $(docker image inspect "$tag" -f '{{.Id}}') == "$image" ]]; then
        docker image rm "$tag" >/dev/null || failed=1
    fi
    python3 -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$tmp" || failed=1
    if [[ $failed != 0 ]]; then echo "Inspect lab $lab" >&2; exit 1; fi
    echo "Cleanup OK $lab"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
python3 -B tests/register_lab/inputs.py "$tmp/inputs"
docker build --build-arg "EXTRA=$extra" --pull=false -q -t "$tag" - <<'EOF'
FROM taranich-i8-lab:ubuntu24
ARG EXTRA
RUN apt-get -o Acquire::Retries=1 update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends docker.io docker-registry curl $EXTRA && apt-get clean
EOF
image=$(docker image inspect "$tag" -f '{{.Id}}')
echo "Starting $lab"
cid=$(docker run --name "$lab" --detach --privileged --cgroupns private --network none \
    --volume /var/lib/docker --pull never --label "infra.rehearsal=$lab" \
    --add-host ghcr.io:127.0.0.1 --add-host moninotools.ru:127.0.0.1 \
    --add-host api.moninotools.ru:127.0.0.1 --add-host admin.moninotools.ru:127.0.0.1 "$image" sleep 3600)
[[ $(docker inspect -f '{{.HostConfig.NetworkMode}} {{.HostConfig.CgroupnsMode}} {{len .Mounts}} {{(index .Mounts 0).Destination}} {{(index .Mounts 0).Type}}' "$cid") == 'none private 1 /var/lib/docker volume' ]]
volume=$(docker inspect -f '{{(index .Mounts 0).Name}}' "$cid")
docker exec "$cid" sh -ec '
    test ! -e /var/run/docker.sock
    test "$(df -Pk /var/lib/docker | tail -1 | tr -s " " | cut -d" " -f4)" -gt 4194304
    cd /sys/fs/cgroup
    test "$(cat /proc/self/cgroup)" = "0::/"
    if [ "$(cat cgroup.type)" = "domain threaded" ]; then
        echo "-cpu -cpuset -pids" > cgroup.subtree_control
    fi
    mkdir workers
    while read -r p; do echo "$p" > workers/cgroup.procs || true; done < cgroup.procs
    echo "+cpu +memory +pids +io +cpuset" > cgroup.subtree_control
    mkdir -p /root/.docker/cli-plugins
    ln -s /usr/local/bin/docker-compose /root/.docker/cli-plugins/docker-compose
    for r in ghcr.io localhost:443; do
        mkdir -p "/etc/docker/certs.d/$r"
        ln -s /lab/registry.crt "/etc/docker/certs.d/$r/ca.crt"
    done'
docker exec -d "$cid" dockerd --host=unix:///var/run/docker.sock --storage-driver=overlay2 --log-level=error
docker exec "$cid" sh -ec 'for i in $(seq 1 30); do docker info >/dev/null 2>&1 && exit 0; sleep 1; done; exit 1'
docker cp "$binary" "$cid":/usr/local/bin/docker-compose
docker cp "$tmp/inputs/." "$cid":/lab/
docker cp tests/register_lab/. "$cid":/lab/
docker image save "${images[@]}" | docker exec -i "$cid" docker load --quiet
if [[ ${2:-} == --ports ]]; then
    docker cp platform/proxy/Caddyfile.monino-transition "$cid":/lab/transition
elif [[ ${2:-} == --jino || ${2:-} == --final ]]; then
    docker cp platform/proxy/Caddyfile.monino-jino "$cid":/lab/Caddyfile.jino
    for module in i8/jino_guard i8/jino_compare i8/jino_observer operation release_manifest releases select_release; do
        docker cp "scripts/$module.py" "$cid":/lab/
    done
fi
for step in "${steps[@]}"; do
    echo "Step $step"
    docker exec -w /lab "$cid" python3 -B "$step.py"
done

#!/bin/sh
set -eu
for account in previous ti8deploy; do
  key=previous
  if [ "$account" = ti8deploy ]; then key=deploy; fi
  result=$(ssh -F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=4 \
    -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/run/ti8/known_hosts \
    -i "/run/ti8/$key" -p 2222 "$account@127.0.0.1" id -un)
  test "$result" = "$account"
done

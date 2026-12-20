#!/bin/sh
set -eu
cd /lab
umask 077
install -d -m 755 /run/sshd
mkdir -p /run/ti8
cd /run/ti8
touch fixture
for key in previous deploy host; do
  ssh-keygen -q -t ed25519 -N '' -f "$key"
done
useradd -m previous
install -d -o previous -g previous -m 700 /home/previous/.ssh
install -o previous -g previous -m 600 previous.pub /home/previous/.ssh/authorized_keys
printf '[127.0.0.1]:2222 ' > known_hosts
cat host.pub >> known_hosts
/usr/sbin/sshd -f /dev/null -h /run/ti8/host -p 2222 -o ListenAddress=127.0.0.1 \
  -o UsePAM=yes -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no
cd /lab
ansible-playbook --version | head -1
ansible-playbook -i lab.ini prepare.yml --syntax-check
play() {
  ansible-playbook -i lab.ini prepare.yml -e "$1"
}
if play '{"recovery_verified":true}' >/run/ti8/check; then exit 1; fi
grep -q 'I8 preflight refused' /run/ti8/check
if id ti8deploy >/dev/null 2>&1; then exit 1; fi
echo 'OK missing backup confirmation refused before mutation'
approved='{"backup_verified":true,"recovery_verified":true}'
play "$approved"
cat /run/ti8/previous.pub >> /home/ti8deploy/.ssh/authorized_keys
play "$approved" >/run/ti8/repeat
grep -E 'changed=0 .*failed=0' /run/ti8/repeat
cmp /run/ti8/previous.pub /home/previous/.ssh/authorized_keys
test "$(wc -l < /home/ti8deploy/.ssh/authorized_keys)" = 2
test "$(stat -c %a /etc/taranich/secrets)" = 700
test "$(stat -c %a /var/lib/taranich/host.lock)" = 600
test ! -e /var/lib/taranich/i5-owner.json
echo 'OK both logins, existing keys, permissions, inactive backup'
printf '%s\n' '{"owner":"legacy","generation":"00000000000000000000000000000000"}' > /var/lib/taranich/i5-owner.json
if play "$approved" >/run/ti8/conflict; then exit 1; fi
grep -q 'I8 scheduler already assigned' /run/ti8/conflict
grep -q 'changed=0 ' /run/ti8/conflict
echo 'OK existing scheduler refused before changes'

ARG BASE=ubuntu:24.04
FROM ${BASE}
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ansible-core openssh-server ufw systemd ca-certificates \
    && apt-get clean && find /etc/ssh -name 'ssh_host_*' -delete
WORKDIR /lab

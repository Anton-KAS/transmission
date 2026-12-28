# The guest is always Noble amd64. QEMU itself runs on the host architecture.
ARG UBUNTU=ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
FROM --platform=linux/amd64 ${UBUNTU} AS guest
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    systemd systemd-sysv dbus linux-image-virtual initramfs-tools adduser libcurl4t64 \
    libevent-2.1-7t64 libminiupnpc17 libnatpmp1t64 libssl3t64 libstdc++6 python3 curl iproute2 && \
    rm -rf /var/lib/apt/lists/* /usr/sbin/policy-rc.d && \
    echo 'MODULES=most' >/etc/initramfs-tools/conf.d/virtual && update-initramfs -u -k all && \
    echo 'LABEL=kasroot / ext4 defaults 0 1' >/etc/fstab && truncate -s 0 /etc/machine-id

FROM ${UBUNTU}
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    qemu-system-x86 e2fsprogs && rm -rf /var/lib/apt/lists/*
COPY --from=guest / /guest/

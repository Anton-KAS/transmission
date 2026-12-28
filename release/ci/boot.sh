#!/bin/bash
# Inside the offline QEMU container. Reuse an immutable disk across scenarios.
set -euo pipefail
cd /guest
mkdir test
cp -R /input/{kas,ppa} /ci/guest.sh /test-noble.sh test/
if [[ -d /input/previous ]]; then
    cp -R /input/previous test/
else
    # Bootstrap only. Exercise dpkg upgrade paths before a prior release exists.
    mkdir test/previous
    for deb in test/kas/*.deb; do
        dpkg-deb -R "$deb" /tmp/package
        version=$(dpkg-deb -f "$deb" Version)
        sed -i "s/${version//./\\.}/&~ci1/g" /tmp/package/DEBIAN/control
        dpkg-deb -Zgzip -b /tmp/package test/previous/
        rm -rf /tmp/package
    done
fi
cat >etc/systemd/system/kas-test.service <<'UNIT'
[Unit]
Wants=multi-user.target
After=multi-user.target
[Service]
Type=oneshot
StandardOutput=journal+console
StandardError=journal+console
ExecStart=/bin/bash /test/guest.sh
UNIT
truncate -s 4G /tmp/noble.img
mkfs.ext4 -q -F -L kasroot -d /guest /tmp/noble.img
accel=tcg,tb-size=48
cpu=max
if [[ -c /dev/kvm ]]; then accel=kvm; cpu=host; fi
for mode in "$@"; do
    echo "Testing $mode ($accel)"
    log=/tmp/$mode.log
    timeout 500 qemu-system-x86_64 -accel "$accel" -cpu "$cpu" -smp 2 -m 384 \
        -display none -serial stdio -monitor none -no-reboot -nic none \
        -kernel boot/vmlinuz-* -initrd boot/initrd.img-* \
        -drive file=/tmp/noble.img,format=raw,if=virtio,snapshot=on \
        -append "root=/dev/vda rw console=ttyS0 quiet scenario=$mode systemd.unit=kas-test.service systemd.show_status=false" \
        | tr -d '\r' | tee "$log"
    grep -Eq '(^|: )TEST RESULT 0$' "$log"
    grep -Eq "(^|: )PASS $mode$" "$log"
done

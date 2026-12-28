#!/bin/bash
set -euo pipefail
trap 'echo "TEST RESULT $?"; systemctl --no-block poweroff' EXIT
cd /test
ip link set lo up
mode=$(sed -n 's/.*scenario=\([^ ]*\).*/\1/p' /proc/cmdline)
prior=ppa
if [[ $mode == upgrade ]]; then
    prior=previous
fi
DISPOSABLE_VM=yes ./test-noble.sh "$mode" kas "$prior"

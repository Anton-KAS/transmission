#!/usr/bin/env bash
# Destructive integration test for an empty, offline VM. One scenario per snapshot.
set -euo pipefail
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
[[ $EUID == 0 && -d /run/systemd/system && ${DISPOSABLE_VM:-} == yes ]]
grep -qx 'VERSION_CODENAME=noble' /etc/os-release
[[ $(dpkg --print-architecture) == amd64 && $(ls /sys/class/net) == lo ]]
service=transmission-daemon
home=/var/lib/$service
conf=/etc/$service/settings.json
override=/etc/systemd/system/$service.service.d
[[ ! -e $home && ! -e /etc/$service && ! -e $override ]]
scenario=$1
kas=$(realpath "$2")
baseline=$(realpath "$3")
(cd "$kas" && sha256sum -c SHA256SUMS)
version=$(dpkg-deb -f "$kas"/transmission-common_*.deb Version)
apt=(apt-get -y --no-remove --no-install-recommends)
remote=(transmission-remote 127.0.0.1:19091 -n fixture:local-test)

configure() {
    systemctl stop "$service"
    python3 - "$conf" <<'PY'
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
settings = json.loads(path.read_text())
sep = "_" if "rpc_port" in settings else "-"
for key, value in dict(rpc_bind_address="127.0.0.1", rpc_port=19091, rpc_username="fixture",
                       rpc_password="local-test", rpc_authentication_required=True).items():
    settings[key.replace("_", sep)] = value
path.write_text(json.dumps(settings))
PY
    systemctl start "$service"
    "${remote[@]}" --session-info
}

mixed() {
    local expected result
    expected=$(dpkg-deb -f "$1" Version)
    if result=$("${apt[@]}" -s install "$1" "$2" 2>&1); then
        echo "Unexpectedly resolved $1 with $2" >&2
        exit 1
    fi
    grep -F "transmission-common (= $expected)" <<<"$result"
}

check_service() {
    [[ $(systemctl is-enabled "$service" || true) == "$enabled" ]]
    [[ $(systemctl is-active "$service" || true) == "$state" ]]
}

downloads_mode=775
case "$scenario" in
    fresh)
        for package in daemon cli; do
            mixed "$kas"/transmission-"$package"_*.deb "$baseline"/transmission-common_*.deb
            mixed "$baseline"/transmission-"$package"_*.deb "$kas"/transmission-common_*.deb
        done
        "${apt[@]}" install "$kas"/*.deb
        systemctl is-active "$service"
        systemctl is-enabled "$service"
        ss -ltn | grep -F '127.0.0.1:9091'
        [[ $(curl -s -u : -o /dev/null -w '%{http_code}' http://127.0.0.1:9091/transmission/rpc) == 401 ]]
        configure
        ;;
    active|stopped|disabled|disabled-active|upgrade)
        dpkg --compare-versions "$(dpkg-deb -f "$baseline"/transmission-common_*.deb Version)" lt "$version"
        "${apt[@]}" install "$baseline"/*.deb
        mkdir -p "$override"
        printf '[Service]\nEnvironment=UPGRADE_TEST=1\n' > "$override/local.conf"
        systemctl daemon-reload
        configure
        "${remote[@]}" --start-paused -a "magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=fixture"
        enabled=enabled
        state=active
        if [[ $scenario == disabled* ]]; then
            systemctl disable "$service"
            enabled=disabled
            downloads_mode=750
            dpkg-statoverride --update --add debian-transmission debian-transmission 750 "$home/downloads"
        fi
        if [[ $scenario == stopped || $scenario == disabled ]]; then
            systemctl stop "$service"
            state=inactive
        fi
        check_service
        before=$(systemctl show "$service" -p InvocationID --value)
        "${apt[@]}" -o Dpkg::Options::=--force-confold install "$kas"/*.deb
        check_service
        if [[ $state == active ]]; then
            [[ -n $before && $(systemctl show "$service" -p InvocationID --value) != "$before" ]]
        fi
        systemctl start "$service"
        systemctl show "$service" -p Environment | grep -F UPGRADE_TEST=1
        "${remote[@]}" -t all -i | grep -Fi aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
        ;;
    *) exit 2 ;;
esac
for package in common daemon cli; do
    [[ $(dpkg-query -W -f='${Version}' transmission-"$package") == "$version" ]]
done
pid=$(systemctl show "$service" -p MainPID --value)
[[ $(readlink "/proc/$pid/exe") == /usr/bin/transmission-daemon ]]
[[ $(stat -c %U "/proc/$pid") == debian-transmission ]]
[[ $(readlink -f "$home/info/settings.json") == "$conf" ]]
[[ $(stat -c '%U:%G:%a' "$home/downloads") == debian-transmission:debian-transmission:"$downloads_mode" ]]
[[ $(stat -c '%U:%G:%a' "$home/info/") == debian-transmission:debian-transmission:750 ]]
[[ $(stat -c '%U:%G:%a' "/etc/$service") == root:debian-transmission:2770 ]]
[[ $(stat -c '%U:%G' "$conf") == debian-transmission:debian-transmission ]]
runuser -u nobody -- test ! -r "$conf"
runuser -u debian-transmission -- test -w "$conf"
display=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["display"])' "$kas/manifest.json")
"${remote[@]}" --session-info | grep -F "$display"
web=http://127.0.0.1:19091/transmission/web
fetch() { curl -fsS -u fixture:local-test "$web/$1"; }
standard() { fetch transmission-app.js | cmp - /usr/share/transmission/public_html/transmission-app.js; }
standard
if [[ $scenario == fresh ]]; then
    mkdir -p /opt/web "$override"
    tar -xf "$kas"/transmission-web-*.tar.gz -C /opt/web
    printf '[Service]\nEnvironment=TRANSMISSION_WEB_HOME=/opt/web\n' > "$override/web.conf"
    systemctl daemon-reload
    systemctl restart "$service"
    fetch transmission-app.js | cmp - /opt/web/transmission-app.js
    echo '{"version":1,"restricted":true,"display":"label","folders":[{"path":"/fixture"}]}' >/opt/web/download-folders.json
    fetch download-folders.json | cmp - /opt/web/download-folders.json
    rm "$override/web.conf"
    systemctl daemon-reload
    systemctl restart "$service"
    standard

    systemctl stop "$service"
    mv "$conf" "$conf.saved"
    ln -s "$conf.saved" "$conf"
    if "/var/lib/dpkg/info/$service.postinst" configure "$version"; then
        echo "Unexpectedly accepted a symlink for settings.json" >&2
        exit 1
    fi
    mv -T "$conf.saved" "$conf"
fi
echo "PASS $scenario"

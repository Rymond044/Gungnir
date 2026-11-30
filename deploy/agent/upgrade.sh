#!/bin/sh
# Upgrade installed binaries without rewriting units or accounting settings.
set -eu

[ "$(id -u)" = 0 ] || { echo 'Run this script with sudo.' >&2; exit 1; }
repo=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
for name in gungnir-agent gungnir-actuator; do
    [ -x "$repo/agent/target/release/$name" ] || {
        echo "Missing release binary: $name" >&2
        exit 1
    }
done

backup=/var/backups/gungnir/$(date -u +%Y%m%dT%H%M%SZ)
install -d -m 0700 "$backup"
for name in gungnir-agent gungnir-actuator; do
    cp -p "/usr/local/bin/$name" "$backup/$name"
done
cp -p /etc/gungnir/agent.toml "$backup/agent.toml"
if [ -f /var/lib/gungnir-actuator/state.json ]; then
    cp -p /var/lib/gungnir-actuator/state.json "$backup/actuator-state.json"
fi

restore() {
    echo "Upgrade failed; restoring binaries from $backup" >&2
    systemctl stop gungnir-agent.service gungnir-actuator.service || true
    for name in gungnir-agent gungnir-actuator; do
        install -m 0755 "$backup/$name" "/usr/local/bin/$name"
    done
    cp -p "$backup/agent.toml" /etc/gungnir/agent.toml
    systemctl start gungnir-actuator.service gungnir-agent.service
}
trap restore HUP INT TERM
upgrade() {
    systemctl stop gungnir-agent.service gungnir-actuator.service || return
    for name in gungnir-agent gungnir-actuator; do
        install -m 0755 "$repo/agent/target/release/$name" "/usr/local/bin/$name" || return
    done
    # Migrate the old default; preserve custom intervals.
    sed -i -E 's/^(send_interval_secs[[:space:]]*=[[:space:]]*)10([[:space:]]*(#.*)?)$/\15\2/' /etc/gungnir/agent.toml || return
    systemctl start gungnir-actuator.service gungnir-agent.service || return
    systemctl is-active --quiet gungnir-actuator.service || return
    systemctl is-active --quiet gungnir-agent.service
}
if ! upgrade; then
    restore
    exit 1
fi
trap - HUP INT TERM
echo "Agent and actuator upgraded. Previous binaries and config: $backup"

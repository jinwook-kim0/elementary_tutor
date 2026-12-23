#!/bin/sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo '관리자 권한으로 실행해 주세요: sudo sh install-firewall.sh' >&2
    exit 1
fi

project_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)

# Verify the isolated nftables table before installing it permanently.
/usr/sbin/nft --check --file "$project_dir/firewall.nft"
install -o root -g root -m 0644 "$project_dir/firewall.nft" /etc/elementary-tutor-firewall.nft
install -o root -g root -m 0644 "$project_dir/elementary-tutor-firewall.service" /etc/systemd/system/elementary-tutor-firewall.service
systemctl daemon-reload
systemctl enable elementary-tutor-firewall.service
systemctl restart elementary-tutor-firewall.service
/usr/sbin/nft list table inet elementary_tutor_guard

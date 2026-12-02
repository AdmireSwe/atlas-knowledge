#!/bin/sh
# Install exact security builds from Debian's signed Bookworm archive.
set -eu
case "${1:-}" in
    api) extra='' ;;
    postgres) extra='zstd=1.5.4+dfsg2-5+deb12u1' ;;
    web)
        extra='
            nginx=1.22.1-9+deb12u11 nginx-common=1.22.1-9+deb12u11
            libelf1=0.188-2.1 libbpf1=1:1.1.2-0+deb12u1 libbsd0=0.11.7-2 libmnl0=1.0.4-3
            libkrb5support0=1.20.1-2+deb12u5 libk5crypto3=1.20.1-2+deb12u5
            libkeyutils1=1.6.3-2 libssl3=3.0.22-1~deb12u2 libkrb5-3=1.20.1-2+deb12u5
            libgssapi-krb5-2=1.20.1-2+deb12u5 libtirpc-common=1.3.3+ds-1 libtirpc3=1.3.3+ds-1
            libxtables12=1.8.9-2 libcap2-bin=1:2.66-4+deb12u3+b1 iproute2=6.1.0-3
        '
        ;;
    *) exit 2 ;;
esac
export DEBIAN_FRONTEND=noninteractive
scratch=$(mktemp -d)
trap 'rm -rf "$scratch" /var/lib/apt/lists/*' EXIT
chmod 0755 "$scratch"
key=/usr/share/keyrings/debian-archive-keyring.gpg
apt_at() {
    apt-get -o "Dir::Etc::sourcelist=$scratch/sources.list" -o Dir::Etc::sourceparts=- \
        -o Acquire::Retries=2 -o "Acquire::https::CaInfo=$ca" "$@"
}
ca=/etc/ssl/certs/ca-certificates.crt
if [ -f /run/secrets/build_ca ]; then
    # Debian's unprivileged apt transport needs a readable bundle for this RUN step.
    ca=$scratch/ca.pem
    install -m 0444 /run/secrets/build_ca "$ca"
fi
printf 'deb [signed-by=%s] https://deb.debian.org/debian-security bookworm-security main\n' "$key" > "$scratch/sources.list"
printf 'deb [signed-by=%s] https://deb.debian.org/debian bookworm main\n' "$key" >> "$scratch/sources.list"
set -- libpam0g=1.5.2-6+deb12u3 libpam-modules=1.5.2-6+deb12u3 \
    libpam-modules-bin=1.5.2-6+deb12u3 libpam-runtime=1.5.2-6+deb12u3 \
    libzstd1=1.5.4+dfsg2-5+deb12u1 zlib1g=1:1.2.13.dfsg-1+deb12u1 $extra
apt_at update --error-on=any
# Older pinned releases move out of the live indexes. Debian retains their signed snapshots.
if ! apt_at install --simulate --no-install-recommends "$@" >/dev/null 2>&1; then
    stamp=20261202T000000Z
    printf 'deb [signed-by=%s check-valid-until=no] https://snapshot.debian.org/archive/debian-security/%s bookworm-security main\n' "$key" "$stamp" > "$scratch/sources.list"
    printf 'deb [signed-by=%s check-valid-until=no] https://snapshot.debian.org/archive/debian/%s bookworm main\n' "$key" "$stamp" >> "$scratch/sources.list"
    apt_at update --error-on=any
fi
apt_at install -y --no-install-recommends "$@"

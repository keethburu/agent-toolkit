#!/usr/bin/env bash
# Send this reviewed script to the approved Ubuntu 24.04 amd64 VM, not a local driver.
set -euo pipefail
timeout --kill-after=10s 1200s env -i PATH=/usr/bin:/bin LANG=C bash -seu -o pipefail <<'JOB'
umask 077
ulimit -c 0
cloud-init status --wait
[[ $(uname -m) == x86_64 ]]
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"

# Pinned from the Ubuntu Noble release's signed amd64 Packages index (main).
base=https://archive.ubuntu.com/ubuntu/pool/main/g/golang-1.22
fetch() {
    local file=$1 digest=$2 size=$3 status
    status=$(curl -q --fail --silent --show-error --proto '=https' --noproxy '*' \
        --connect-timeout 15 --max-time 180 --max-filesize "$size" \
        --write-out '%{response_code}' --output "$file" "$base/$file")
    [[ "$status" == 200 ]]
    printf '%s  %s\n' "$digest" "$file" | sha256sum --check --strict
}
fetch golang-1.22-src_1.22.2-2_all.deb 1392a1a7701231c9cc1387cf1691b4f0c4cd86899a6e9cab2c5011a17c432102 19732004
fetch golang-1.22-go_1.22.2-2_amd64.deb 72536c907b3caafbddf209dd06aca7b5b760f14110236fc389ae4fa7f53891c7 25911316

# No apt installs, system changes, caches from the operator, or module downloads.
dpkg-deb -x golang-1.22-src_1.22.2-2_all.deb unpack
dpkg-deb -x golang-1.22-go_1.22.2-2_amd64.deb unpack
bootstrap=$work/unpack/usr/lib/go-1.22
src=$(find "$work/unpack/usr" -type f -path '*/src/cmd/compile/main.go')
[[ -f "$src" ]]
export HOME=$work GOROOT=$work/goroot GOCACHE=$work/cache GOPATH=$work/gopath
export GOENV=off GOWORK=off GOTOOLCHAIN=local GOPROXY=off GOSUMDB=off GOVCS='*:off' CGO_ENABLED=0
mkdir "$GOROOT"
ln -s "$bootstrap/bin" "$bootstrap/pkg" "${src%/cmd/compile/main.go}" "$GOROOT/"
go=$GOROOT/bin/go
"$go" version
"$go" build -p 6 -o "$work/compiler" cmd/compile
sha256sum "$work/compiler"
"$go" test -count=1 -short -timeout=4m -p 6 cmd/compile/...
printf '%s\n' 'ATTENDED_GO_COMPILER_OK'
JOB

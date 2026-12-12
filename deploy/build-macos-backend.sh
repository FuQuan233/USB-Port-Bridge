#!/bin/sh
set -eu

if [ "$(uname -s)" != Darwin ]; then
    echo 'Build the USB backend on a Mac with Xcode installed.' >&2
    exit 1
fi

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
destination=${1:-"$HOME/Library/Application Support/USB Port Bridge/bin"}
revision=1c2ab4594653db5859d6773bdd010303a641e98e
checkout=$(mktemp -d)
trap 'rm -rf -- "$checkout"' EXIT
git -C "$checkout" init --quiet
git -C "$checkout" fetch --quiet --depth 1 https://github.com/beriberikix/usbipd-mac.git "$revision"
git -C "$checkout" checkout --quiet --detach FETCH_HEAD
test "$(git -C "$checkout" rev-parse HEAD)" = "$revision"
git -C "$checkout" apply --check "$root/deploy/usbipd-mac-loopback.patch"
git -C "$checkout" apply "$root/deploy/usbipd-mac-loopback.patch"
swift build --package-path "$checkout" -c release --product usbipd
bin=$(swift build --package-path "$checkout" -c release --show-bin-path)
mkdir -p "$destination"
install -m 0755 "$bin/usbipd" "$destination/usbipd-bridge-mac"
install -m 0644 "$checkout/LICENSE" "$destination/usbipd-mac-LICENSE.txt"
"$destination/usbipd-bridge-mac" --version

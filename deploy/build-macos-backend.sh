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
for patch in usbipd-mac-loopback.patch usbipd-mac-hub-lookup.patch; do
    git -C "$checkout" apply "$root/deploy/$patch"
done
if [ "${CI:-}" = true ]; then
    MACOSX_DEPLOYMENT_TARGET=12.0 swift test --package-path "$checkout" \
        --filter EndpointTypeRoutingTests
fi
MACOSX_DEPLOYMENT_TARGET=12.0 swift build --package-path "$checkout" -c release \
    --product usbipd -Xlinker -headerpad_max_install_names
bin=$(swift build --package-path "$checkout" -c release --show-bin-path)
mkdir -p "$destination"
install -m 0755 "$bin/usbipd" "$destination/usbipd-bridge-mac"
helper="$destination/usbipd-bridge-mac"
# On Monterey and newer, use the OS Swift concurrency runtime. An @rpath
# reference makes PyInstaller collect the Xcode back-deployment copy.
dependencies=$(otool -L "$helper")
if printf '%s\n' "$dependencies" | grep -q '@rpath/libswift_Concurrency.dylib'; then
    install_name_tool -change '@rpath/libswift_Concurrency.dylib' \
        '/usr/lib/swift/libswift_Concurrency.dylib' "$helper"
fi
codesign --force --sign - "$helper"
install -m 0644 "$checkout/LICENSE" "$destination/usbipd-mac-LICENSE.txt"
"$helper" --version

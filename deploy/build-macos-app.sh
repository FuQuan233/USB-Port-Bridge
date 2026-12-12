#!/bin/sh
set -eu

if [ "$(uname -s)" != Darwin ]; then
    echo 'Run this build on the target Mac architecture.' >&2
    exit 1
fi

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
cd "$root"
python=${1:-python3}

sh deploy/build-macos-backend.sh "$root/vendor"
"$python" -m PyInstaller --noconfirm --clean --windowed \
    --name 'USB Port Bridge' --osx-bundle-identifier com.fuquan233.usbportbridge \
    --add-binary 'vendor/usbipd-bridge-mac:vendor' \
    --add-data 'vendor/usbipd-mac-LICENSE.txt:licenses' \
    --add-data 'LICENSE:licenses' --add-data 'licenses:licenses' \
    --distpath dist/macos --workpath build/macos --specpath build macos_client.py
codesign --verify --deep --strict 'dist/macos/USB Port Bridge.app'
echo 'Built dist/macos/USB Port Bridge.app'

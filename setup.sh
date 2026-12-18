#!/usr/bin/env bash
# Downloads the official Luau CLI from GitHub releases into ./bin
set -e
mkdir -p bin && cd bin
curl -fL -o luau.zip https://github.com/luau-lang/luau/releases/latest/download/luau-ubuntu.zip
python3 -m zipfile -e luau.zip .
chmod +x luau luau-analyze 2>/dev/null || true
rm luau.zip
echo "Luau ready: $(./luau --version 2>&1 | head -1)"

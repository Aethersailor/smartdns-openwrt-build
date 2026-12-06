#!/usr/bin/env bash
set -euo pipefail

archive="$RUNNER_TEMP/apk-tools-static.apk"
url=https://dl-cdn.alpinelinux.org/alpine/v3.24/main/x86_64/apk-tools-static-3.0.11-r0.apk
curl -fLsS --retry 3 "$url" -o "$archive"
printf '%s  %s\n' 4723d45bde5855ed0981547e92c17f4f0328f79fbdfda4aa47d769b9e03ff397 "$archive" | sha256sum --check
tar -xzf "$archive" -C "$RUNNER_TEMP" --strip-components=1 sbin/apk.static
"$RUNNER_TEMP/apk.static" --version

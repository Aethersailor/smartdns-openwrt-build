#!/usr/bin/env bash
set -euo pipefail

apk="$RUNNER_TEMP/apk.static"
url=https://gitlab.alpinelinux.org/api/v4/projects/5/packages/generic/v3.0.11/x86_64/apk.static
curl -fLsS --retry 3 "$url" -o "$apk"
printf '%s  %s\n' ac97e5fc2345d69d515e5bec0d48578ac4c003ebc835d83b9398ce11a7d4cb97 "$apk" | sha256sum --check
chmod +x "$apk"
"$apk" --version

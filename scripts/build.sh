#!/usr/bin/env bash
set -euo pipefail

work=$(mktemp -d "$RUNNER_TEMP/smartdns-sdk.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
sdk="$work/sdk"
feed="$work/packages"
output="$GITHUB_WORKSPACE/packages"
mkdir -p "$sdk" "$feed/smartdns" "$feed/luci-app-smartdns" "$output"

sdk_url=$(jq -r .sdk.url <<< "$BUILD")
sdk_hash=$(jq -r .sdk.sha256 <<< "$BUILD")
arch=$(jq -r .arch <<< "$BUILD")
recipe=$(jq -r .recipe <<< "$SOURCES")
luci=$(jq -r .luci.commit <<< "$SOURCES")
core_revision=$(jq -r .core.revision <<< "$SOURCES")
ui_version=$(jq -r '.ui | "\(.version)-r\(.revision)"' <<< "$SOURCES")
luci_revision=$(jq -r .luci.revision <<< "$SOURCES")
po_version_prefix=$(jq -r '.luci.po_version_prefix // ""' <<< "$SOURCES")
components=$(jq -r '.components | join(" ")' <<< "$BUILD")

printf 'Downloading OpenWrt SDK %s\n' "$sdk_url"
archive="$work/sdk.tar.zst"
for attempt in 1 2 3; do
    if curl -fLsS --http1.1 --continue-at - --connect-timeout 20 --max-time 900 \
        --speed-limit 32768 --speed-time 60 \
        --write-out 'SDK HTTP %{http_code}, received %{size_download} bytes in %{time_total}s\n' \
        "$sdk_url" -o "$archive"; then
        break
    else
        status=$?
    fi
    if [[ "$attempt" == 3 ]]; then
        exit "$status"
    fi
    # A refreshed Snapshot or a server that rejects ranges can invalidate the partial file.
    if [[ "$status" == 22 || "$status" == 33 ]]; then
        rm -f -- "$archive"
    fi
    sleep "$((attempt * 2))"
done
printf '%s  %s\n' "$sdk_hash" "$archive" | sha256sum --check
tar --zstd -xf "$archive" -C "$sdk" --strip-components=1

curl -fLsS --retry 3 "https://raw.githubusercontent.com/pymumu/openwrt-smartdns/$recipe/Makefile" \
    -o "$feed/smartdns/Makefile"
git -C "$feed/luci-app-smartdns" init --quiet
git -C "$feed/luci-app-smartdns" fetch --quiet --depth=1 \
    https://github.com/pymumu/luci-app-smartdns.git "$luci"
git -C "$feed/luci-app-smartdns" -c advice.detachedHead=false checkout --quiet --detach FETCH_HEAD

# Use the official prebuilt Rust compiler and OpenWrt's target linker instead
# of rebuilding the Rust host compiler from source for every SDK.
sed -i \
    -e "s/^PKG_RELEASE:=.*/PKG_RELEASE:=$core_revision/" \
    -e '/^PKG_BUILD_DEPENDS:=PACKAGE_smartdns-ui:rust\/host *$/d' \
    -e "/^define Package\/smartdns-ui$/a\  VERSION:=$ui_version" \
    -e 's/npm install --prefix/npm ci --prefix/' \
    "$feed/smartdns/Makefile"
luci_makefile="$feed/luci-app-smartdns/Makefile"
sed -i "s/^PKG_RELEASE:=.*/PKG_RELEASE:=$luci_revision/" "$luci_makefile"
{
    printf 'PKG_PO_VERSION = $(if $(DUMP),x,%s$(strip $(call findrev)))\n' "$po_version_prefix"
    cat "$luci_makefile"
} > "$work/luci-app-smartdns.mk"
mv "$work/luci-app-smartdns.mk" "$luci_makefile"

cd "$sdk"
printf 'src-link smartdnsbuild %s\n' "$feed" > feeds.conf
awk '$2 == "base" || $3 == "base" { print }' feeds.conf.default >> feeds.conf
jq -r .sdk.feeds <<< "$BUILD" >> feeds.conf
./scripts/feeds update -a
./scripts/feeds install -p smartdnsbuild smartdns luci-app-smartdns

select_package() {
    printf 'CONFIG_PACKAGE_%s=m\n' "$1" >> .config
}

touch .config
sed -i -E '/^CONFIG_ALL(=|_)/d; /^CONFIG_PACKAGE_(smartdns|luci-app-smartdns|luci-i18n-smartdns-)[^=]*=/d' .config
printf '%s\n' 'CONFIG_ALL=n' 'CONFIG_ALL_KMODS=n' 'CONFIG_ALL_NONSHARED=n' >> .config
select_package smartdns

if [[ " $components " == *" ui "* ]]; then
    select_package smartdns-ui
    RUSTUP_TOOLCHAIN=$(sed -n 's/^PKG_VERSION:=//p' feeds/packages/lang/rust/Makefile)
    export RUSTUP_TOOLCHAIN
    rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --target "$(jq -r .rust <<< "$BUILD")"
    export NEXT_TELEMETRY_DISABLED=1
fi
if [[ " $components " == *" luci "* ]]; then
    select_package luci-app-smartdns
    select_package luci-i18n-smartdns-zh-cn
    printf '%s\n' 'CONFIG_LUCI_LANG_zh_Hans=y' >> .config
fi

make defconfig
build_targets=()
if [[ " $components " == *" core "* || " $components " == *" ui "* ]]; then
    build_targets+=(package/feeds/smartdnsbuild/smartdns/compile)
fi
if [[ " $components " == *" luci "* ]]; then
    build_targets+=(package/feeds/smartdnsbuild/luci-app-smartdns/compile)
fi
make -j"$(nproc)" V=s "${build_targets[@]}"

package_dir="bin/packages/$arch/smartdnsbuild"
case " $components " in
    *" core "*) cp "$package_dir"/smartdns-[0-9]*.apk "$output/" ;;
esac
case " $components " in
    *" ui "*) cp "$package_dir"/smartdns-ui-*.apk "$output/" ;;
esac
case " $components " in
    *" luci "*) cp "$package_dir"/luci-app-smartdns-*.apk \
        "$package_dir"/luci-i18n-smartdns-zh-cn-*.apk "$output/" ;;
esac

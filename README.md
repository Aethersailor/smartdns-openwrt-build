# SmartDNS for OpenWrt

使用 OpenWrt 官方 SDK 在 GitHub Actions 编译 SmartDNS APK。每套安装包包含 `smartdns`、`luci-app-smartdns`、简体中文包 `luci-i18n-smartdns-zh-cn` 和独立的 `smartdns-ui`。

| 固件 | 下载入口 |
| --- | --- |
| OpenWrt 官方正式版，使用 APK 的版本 | [正式版 Release](https://github.com/Aethersailor/smartdns-openwrt-build/releases/latest) |
| OpenWrt 主线 Snapshot | [Snapshot 预发布](https://github.com/Aethersailor/smartdns-openwrt-build/releases/tag/snapshot) |

## 安装

在路由器上用 `ubus call system board` 查看固件版本和修订，用 `apk --print-arch` 查看软件包架构。选择对应的下载项。Snapshot 附件的 SDK 修订号见 Release 下载表。

解压并核对 `SHA256SUMS`，将文件上传至路由器的同一目录。首次安装时导入发布公钥。

```sh
cp smartdns-openwrt-build.pem /etc/apk/keys/
apk update
apk add ./smartdns-[0-9]*.apk ./luci-app-smartdns-*.apk ./luci-i18n-smartdns-zh-cn-*.apk
```

在 LuCI 的「服务 → SmartDNS」中配置。需要查询日志和统计面板时，从同一套附件加装 UI，再在 LuCI 中启用。

```sh
apk add ./smartdns-ui-*.apk
```

## 更新方式

- GitHub Actions 每 4 小时检查一次构建输入。通过 Actions 页面也可以启动指定固件系列的构建。
- SmartDNS 本体和 Rust UI 插件使用同一上游正式标签。正式版 Release 的标签与 SmartDNS 上游相同。
- LuCI 提交更新时单独编译 LuCI 与简中包。在作者为同一版 SmartDNS 更新 OpenWrt 配方中的 WebUI 提交时，单独补发 UI APK。
- OpenWrt 发布新正式版或 Snapshot SDK 更新时，使用对应新 SDK 编译。下载页的 `manifest.json` 记录每套 APK 的源码提交、SDK 修订和校验值。

[`published.json`](published.json) 记录当前发布的构建，每次成功发布后由工作流更新。

构建使用 [SmartDNS](https://github.com/pymumu/smartdns)、[OpenWrt 打包配方](https://github.com/pymumu/openwrt-smartdns)、[LuCI 应用](https://github.com/pymumu/luci-app-smartdns) 和 [WebUI](https://github.com/pymumu/smartdns-webui)。

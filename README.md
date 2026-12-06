# SmartDNS for OpenWrt

使用 OpenWrt 官方 SDK 在 GitHub Actions 编译 SmartDNS APK。[发布页](https://github.com/Aethersailor/smartdns-openwrt-build/releases/latest) 在同一个 SmartDNS 版本下提供 OpenWrt 正式版和主线 Snapshot 的 APK。构建架构为 `x86_64` 和 `aarch64_generic`。

## 安装

在路由器上用 `ubus call system board` 查看固件版本和修订，用 `cat /etc/apk/arch` 查看软件包架构。从 Release 下载表选择同一固件和架构的 APK。Snapshot 附件的 SDK 修订号也在下载表中。

下载本体、LuCI、简体中文包和签名公钥，按 `SHA256SUMS` 核对 APK，再上传至路由器的同一目录。以下以 OpenWrt `25.12.6` 的 `x86_64` 为例。首次安装时导入公钥。

```sh
prefix=openwrt-25.12.6-x86_64
cp smartdns-openwrt-build.pem /etc/apk/keys/
apk update
apk add "./$prefix-smartdns.apk" "./$prefix-luci-app-smartdns.apk" "./$prefix-luci-i18n-smartdns-zh-cn.apk"
```

在 LuCI 的「服务 → SmartDNS」中配置。需要查询日志和统计面板时，从同一套附件加装 UI，再在 LuCI 中启用。

```sh
apk add "./$prefix-smartdns-ui.apk"
```

## 更新方式

- GitHub Actions 每小时检查两种固件的构建输入。通过 Actions 页面也可以手动重建，已有 Release 支持按固件系列更新。
- SmartDNS 本体和 Rust UI 插件使用同一上游正式标签。正式版 Release 的标签与 SmartDNS 上游相同。
- LuCI 提交更新时单独编译 LuCI 与简中包。在作者为同一版 SmartDNS 更新 OpenWrt 配方中的 WebUI 提交时，单独补发 UI APK。
- OpenWrt 发布新正式版或 Snapshot SDK 更新时，使用对应新 SDK 编译，并更新同一个 SmartDNS Release 的附件。`manifest.json` 记录每个 APK 的版本、源码提交、SDK 修订和校验值。

[`published.json`](published.json) 记录当前发布的构建，每次成功发布后由工作流更新。

构建使用 [SmartDNS](https://github.com/pymumu/smartdns)、[OpenWrt 打包配方](https://github.com/pymumu/openwrt-smartdns)、[LuCI 应用](https://github.com/pymumu/luci-app-smartdns) 和 [WebUI](https://github.com/pymumu/smartdns-webui)。

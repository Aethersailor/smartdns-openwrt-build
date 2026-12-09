# SmartDNS for OpenWrt

> 本仓库保留历史源码和 Release。OpenWrt 主线 SNAPSHOT 的 SmartDNS APK 由 [OpenWrt 软件源](https://github.com/Aethersailor/openwrt-package-feed) 构建和发布。

在 GitHub Actions 中使用 OpenWrt 最新正式版的官方 SDK 编译 SmartDNS APK，覆盖 `x86_64` 和 `aarch64_generic`。[最新发布](https://github.com/Aethersailor/smartdns-openwrt-build/releases/latest)

## 安装

在路由器上用 `ubus call system board` 查看固件版本，用 `cat /etc/apk/arch` 查看软件包架构。从发布页选择对应正式版和架构的 APK。下载表同时列出构建使用的 SDK 修订号。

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

- GitHub Actions 每小时检查 OpenWrt 最新正式版及 SmartDNS 构建输入。SDK 和校验表分段下载，传输失败的分段会重试。暂时无法构建的目标在下次检查时重试。也可以在 Actions 页面手动重建。
- SmartDNS 本体和 Rust UI 插件使用同一上游正式标签。发布标签由上游标签和构建批次标识组成。
- LuCI 提交更新时单独编译 LuCI 与简中包。在作者为同一版 SmartDNS 更新 OpenWrt 配方中的 WebUI 提交时，单独补发 UI APK。
- OpenWrt 发布新正式版时，工作流使用该版本的 SDK 构建两个架构。两种架构的包组齐全后，工作流校验草稿附件并设为最新发布。上一批已验证的 APK 可继续下载。`manifest.json` 记录各目标的源码提交、SDK 修订和 APK 校验值。

[`published.json`](published.json) 记录当前发布的构建，每次成功发布后由工作流更新。

构建使用 [SmartDNS](https://github.com/pymumu/smartdns)、[OpenWrt 打包配方](https://github.com/pymumu/openwrt-smartdns)、[LuCI 应用](https://github.com/pymumu/luci-app-smartdns) 和 [WebUI](https://github.com/pymumu/smartdns-webui)。

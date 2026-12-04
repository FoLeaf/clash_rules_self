# Mihomo 域名与 DNS 隐私

| 模式 | 网站连接 | DNS |
| --- | --- | --- |
| 默认分流 | 国内网站等按规则直连 | 直连和节点使用直连 DoH。默认解析通过 `♻️ 自动选择` 连接 DoH。 |
| 全隧道 | TUN 接管的连接统一经 `加密隧道` 出口 | TUN 接管 TCP 和 UDP 的 53 端口。网站的真实 DNS 查询经隧道发送到 DoH。节点域名用直连 DoH 建立初始连接。 |

DoH 加密查询和响应。直连网站的目标 IP 对网络路径上的设备可见，未使用 ECH 的 TLS 握手还可能带有明文域名。
全隧道把网站连接也放进加密节点。客户端与节点之间的设备仍可看到节点地址、外层握手信息、连接时序和流量大小。代理出口、DNS 服务商和终端上的审计软件各自仍有可见范围。[DoH](https://www.rfc-editor.org/rfc/rfc8484.html) · [ECH](https://www.rfc-editor.org/rfc/rfc9849.html)

直连网站使用 ECH 时，浏览器会加密 TLS 握手中的真实网站域名。浏览器和网站均须支持 ECH，浏览器通常通过 DNS HTTPS 记录获取配置。Mihomo 节点的 `ech-opts` 控制到代理节点的 TLS 握手。[ECH 配置发布](https://www.rfc-editor.org/rfc/rfc9848.html) · [Mihomo TLS 配置](https://wiki.metacubex.one/config/proxies/tls/#ech-opts)

妙妙屋可以直接生成含全隧道规则的 Mihomo 订阅 YAML。使用妙妙屋下发时，按[全隧道独立订阅](mmw.md#全隧道独立订阅)配置后端，客户端直接刷新订阅。

## 在 Clash Verge Rev 中切换分流和全隧道

1. 保留原订阅。用相同的订阅 URL 新增一份远程订阅，命名为「全隧道隐私」。
2. 在「全隧道隐私」的订阅菜单中打开「编辑脚本」，粘贴 [`full-tunnel-privacy.js`](../overrides/full-tunnel-privacy.js) 并保存。脚本应挂在这份订阅上。更新订阅后，客户端会用同一份脚本处理新节点。
3. 启用 TUN 和规则模式。在 TUN 设置中开启自动路由和严格路由，并接管 `any:53` 和 `tcp://any:53`。使用订阅内置的 DNS 设置，以便脚本配置 DoH。
4. 选择「全隧道隐私」，在 `加密隧道` 组选择节点。需要原分流时，在订阅页选择原订阅。

## 在其他桌面客户端启用

1. 在 Clash Party 等支持 JavaScript 覆写的 Mihomo 客户端中，为已生成的订阅绑定 [`full-tunnel-privacy.js`](../overrides/full-tunnel-privacy.js)。让它最后执行。MiSub 的自定义 DNS 编辑器只接受 DNS YAML。
2. 刷新订阅，确认 TUN 已启动，模式为「规则」。在 `加密隧道` 组选择信任的节点。
3. 在客户端的最终配置中检查 `tun.auto-route`、`tun.strict-route` 和 TCP、UDP 的 `dns-hijack`。Windows 需要系统服务或管理员权限来创建 TUN。[Mihomo TUN 文档](https://wiki.metacubex.one/config/inbound/tun/)

全隧道使用订阅 `proxies` 中启用 TLS 的 VLESS/VMess，以及 Trojan、Hysteria2、TUIC 和 AnyTLS。节点须验证服务器身份。`加密隧道` 只收录单跳节点。没有合格节点时，该组只包含 `REJECT`。国内分流和 Steam 直连也会改走隧道。

## 验证客户端出口

1. 在物理网卡抓包。清除 DNS 缓存，再访问一个测试域名。在有 IPv6 出口的设备上也测试 IPv6。用 `dns || tls.handshake.extensions_server_name` 检查是否出现目标域名，并确认网站连接的目标地址在物理网卡上显示为节点地址。
2. 保持 TUN 运行，断开所选节点。换一个未缓存的测试域名。网站应无法访问，物理网卡上应无该网站的直连流量。

Mihomo 停止后的流量由操作系统路由决定。Windows 和 macOS 对发往局域网 DNS 的接管也有平台限制。测试时应检查物理网卡上的实际流量，尤其是已有的局域网 DNS 设置。[Mihomo DNS 接管说明](https://wiki.metacubex.one/config/inbound/tun/#dns-hijack)

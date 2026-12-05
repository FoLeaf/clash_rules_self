# miaomiaowu（mmw）订阅模板

后端订阅转换跑在 DediRock 的 `miaomiaowu` 容器（妙妙屋 v0.10.1），
`/opt/mmw/rule_templates/` 下放**规则模板**，`/opt/mmw/subscribes/` 下放每个订阅的
YAML，`/opt/mmw/data/logs/mmw.log` 是排障入口。

## 为什么需要 `my_clash.yaml`

mmw 的模板槽位**按 YAML 解析**。把 `acl4ssr-ai-chain-v2.ini` 直接放进去会报：

```
[Subscription] 模板生成失败，回退到原始文件
  error="处理模板失败: yaml: line 5: mapping values are not allowed in this context"
```

第 5 行是 `; 分流约定:`，冒号让 YAML 以为这是 mapping key。更麻烦的是它**不报错给客户端**，
而是静默回退到 `subscribes/<名字>.yaml`，客户端拿到的还是旧规则，后端日志看着也算"正常"。

所以 INI 保持唯一事实来源，另存一份编译产物 `my_clash.yaml` 给 mmw 用。

模板中的 DNS 使用 DoH，HTTP 和 SOCKS 代理端口默认仅供本机使用。重新编译时，
生成器从 `--base` 复制 DNS 和监听设置。使用带这些设置的骨架，并在刷新订阅后检查客户端最终配置。
需要让网站和 DNS 一起走加密节点时，使用[客户端全隧道覆写](privacy.md)。

## 全隧道独立订阅

1. 上传 [`mmw/full-tunnel-privacy.yaml`](../mmw/full-tunnel-privacy.yaml) 作为独立规则模板。新建 `chainproxy-privacy`，绑定这份模板，并用同一个 YAML 作为订阅原始内容。模板生成失败时，原始内容会拒绝流量。
2. 按顺序拼接 [`overrides/full-tunnel-privacy.js`](../overrides/full-tunnel-privacy.js) 和 [`mmw/full-tunnel-privacy.post_fetch.js`](../mmw/full-tunnel-privacy.post_fetch.js)，保存为一个 `post_fetch` 脚本。仅把该脚本选入 `chainproxy-privacy`。模板标记限制了脚本的应用范围。
3. 在 `chainproxy-privacy` 开启自动应用，只选该覆写脚本，并将自定义规则 ID 配置为非空且无匹配项的列表。这样全局自定义规则不会被补到全隧道规则前。保留 `chainproxy` 供日常分流使用。
4. 用 Clash/Mihomo 客户端格式下载新订阅，检查 `mode: rule`、TUN 严格路由、TCP 和 UDP DNS 接管，以及 `加密隧道` 组。订阅 YAML 已含规则和 DNS。使用手机或桌面客户端时，确认客户端实际启用了 TUN。

## 生成与部署

```bash
# 1. 从服务器拉骨架（订阅当前实际服务的 YAML）
ssh -p 42387 root@107.174.123.74 \
  "cat /opt/mmw/subscribes/mirage.yaml" > mirage.yaml

# 2. 编译：只替换 rules 段，其余字节不动；--strip-proxies 清掉节点凭据
python -B tools/build_mmw_template.py --base mirage.yaml --strip-proxies -o my_clash.yaml

# 3. 校验（需要节点时先用带节点的版本）
mihomo -t -f my_clash.yaml -d .

# 4. 上传
scp -P 42387 my_clash.yaml root@107.174.123.74:/tmp/my_clash.yaml
ssh -p 42387 root@107.174.123.74 \
  "install -o 1000 -g 1000 -m 644 /tmp/my_clash.yaml /opt/mmw/rule_templates/my_clash.yaml"
```

上传后刷新一次订阅，日志应出现：

```
[模板生成] 模板处理完成  subscribe=mirage template=my_clash.yaml result_bytes=35281
```

出现 `模板生成失败，回退到原始文件` 就是又回到旧规则了。

## chainproxy 的 DNS 引导和 UDP 兜底

`chainproxy` 使用独立的 `chainproxy-dns-compact.yaml`。从妙妙屋正在使用的
`my_clash.yaml` 生成该模板，可以保留现有分流和代理组。

```powershell
python -B tools/build_chainproxy_template.py --base my_clash.yaml -o chainproxy-dns-compact.yaml
```

生成器将 `dns.default-nameserver` 换成 IP 形式的 DoH。它把同一代理组的连续域名
兜底合并为 `OR`，并将合并后的兜底放在下一条其他策略之前。当前模板共有 339 条
规则，其中 55 条目标是 `REJECT`。代理规则和直连规则保留原顺序。

上传生成的模板后，在妙妙屋将它绑定到 `chainproxy`。保留该订阅已有的 ISP
`post_fetch` 脚本绑定。客户端沿用原订阅链接刷新即可。

## ISP 住宅落地（双跳）

外部 ISP 订阅（`ai01.teleapi.top` 那类静态住宅）的节点**不进 mmw 节点表**，而是由客户端按
`proxy-providers` 拉取；前置跳板用 mmw 里的自有节点。整条链路由一个 post_fetch 覆写脚本
生成，源码在 [`mmw/isp-chain.post_fetch.js`](../mmw/isp-chain.post_fetch.js)，
线上存在 `override_scripts` 表（hook = `post_fetch`）。

**只挂在独立订阅 `chainproxy` 上**（`/mmw/chnL6z9knWd`），`mirage` 与 `sublinkpro` 保持原样。

```
本机 → 🚀 前置（自有节点，默认 SG-AWS）
        └─ dialer-proxy ─→ 🌄 落地ISP (双跳)（provider 展开的 204 个住宅 IP）
                             └─ 🛟 落地回落 (双跳)：fallback，ISP 不可用回落 🚀 节点选择
```

实现要点：

- **provider 必须由脚本注入，不能写在模板里**。mmw 会在 post_fetch 之前剥掉模板里的
  `proxy-providers`（没有组引用时直接删，有 `use` 组时又只在自己的 provider 表里找，
  找不到就把组兜底成当前 4 个节点）。脚本的输出是最终结果，所以
  `config["proxy-providers"]` 在脚本里写才稳。
- **链式靠 provider 的 `override.dialer-proxy`**，不是逐节点改。204 个节点由 provider 展开，
  每一条都自动带上前置，不需要 mmw 节点表参与。
- **防环**：`🚀 节点选择`、`♻️ 自动选择`、`⚖️ 负载均衡` 三个组不能挂 `🛟 落地回落`，
  否则 `回落 → 落地ISP → 前置 → 节点选择 → 回落` 成环，mihomo 直接拒绝加载
  （实测报 `loop is detected in ProxyGroup`）。其余业务组都挂上。
- **落地组用 select 不用 url-test**：住宅 IP 的价值是固定出口，测速会让它漂移；
  `🛟 落地回落` 设 `lazy: true` + `interval: 3600`，不被选中时不探活，避免烧住宅流量。

### 订阅与脚本的绑定关系

`subscribe_files.selected_override_script_ids` 的语义有个坑：**空数组不是"不执行"，而是"执行全部启用的脚本"**。
要让某个订阅跑脚本，填 `[脚本id]`；要让它**不**跑，得填一个不存在的 id（当前用 `[999]`）。
日志能验证：

```
selected_ids=[999] → 跳过未选中的脚本
selected_ids=[1]   → post_fetch 脚本执行成功
```

另外别把 ISP 节点导进 mmw 节点表：`type: create` 的订阅会把表里所有启用节点都吐出来，
204 个住宅 IP 一进表，订阅体积立刻从 36KB 涨到 104KB。

验收只看一条：把某个业务组切到 `🛟 落地回落 (双跳)`，取出口 IP，必须等于
`🌄 落地ISP` 当前选中节点名里的那个 IP。实测 `US-静态01🇺🇸「梅薩」 168.158.211.179` →
`{"ip":"168.158.211.179"}`，2.5s。

改脚本后要同步两处：仓库里的 `.js` 和线上 `override_scripts.content`；只改仓库不生效。

## 几个坑

- **`*.txt.yaml` 规则集必须带 `format: text`**。转换器把 Loyalsoldier 的明文列表存成
  `direct.txt.yaml`/`gfw.txt.yaml`/`cncidr.txt.yaml`，但没写 `format`，mihomo 就按 YAML
  去解析纯文本，**规则数静默变成 0**（实测 `/providers/rules` 里三张表都是 0 条，
  补上后变成 110243 / 4453 / 9640）。后果很隐蔽：`direct.txt` 里 11 万条域名只有 625 条
  同时出现在 `ChinaDomain` 里，其余全部漏到代理；`gfw.txt` 永不命中；`cncidr.txt` 的
  国内 IP 兜底整段消失。`tools/build_mmw_template.py` 会自动补齐这三处，客户端侧
  `override/pin-google-single-egress.js` 也会按路径兜一层。
- **`proxies` 不用带**。实测模板里放 3 个节点，产出仍是 4 个：mmw 每次渲染都用自己节点表里的
  节点覆盖，并同步分组里的节点名。仓库里这份因此写成 `proxies: []`，避免把节点凭据推到公开仓库。
- **规则段的 `RULE-SET` tag 必须和 `rule-providers` 的键一致**。`Google.list` 对应的 tag 是
  `Google`，而 `cncidr.txt` 就保留扩展名，所以 tag 一律按 URL 从 provider 表反查，不靠文件名猜。
- **共用模板的订阅会一起更新**。只给 `chainproxy` 更新 DNS 和 UDP 兜底时，绑定它的独立模板。
- **模板失败不会自愈**。它只是回退，不会告警；`tests/test_mmw_template.py` 用"INI 重新编译
  后必须等于仓库里的 YAML"来卡住漂移。

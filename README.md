# 节点订阅 · Clash / V2Ray

自动采集公开免费节点、逐个验证真实可用性，并生成可直接订阅的 Clash / Mihomo 与 V2Ray 配置文件。

本仓库**只保留经过验证的节点**：每次运行都会用 [mihomo（Clash.Meta）](https://github.com/MetaCubeX/mihomo) 对候选节点真实发起 HTTPS `generate_204` 请求，连接失败、超时、无法完成 TLS/握手或配置非法的节点直接丢弃。

## 订阅地址

- [Clash / Mihomo 订阅（clash.yaml）](https://nilvox.github.io/node-subscription/clash.yaml)
- [V2Ray / v2rayN / v2rayNG 订阅（v2ray.txt）](https://nilvox.github.io/node-subscription/v2ray.txt)
- [纯 URI 列表（uri.txt）](https://nilvox.github.io/node-subscription/uri.txt)
- [抓取与验证统计（stats.json）](https://nilvox.github.io/node-subscription/stats.json)
- [订阅导航页](https://nilvox.github.io/node-subscription/)

GitHub Pages 访问较慢时，可直接使用仓库 raw 地址：

- `https://raw.githubusercontent.com/nilvox/node-subscription/main/dist/clash.yaml`
- `https://raw.githubusercontent.com/nilvox/node-subscription/main/dist/v2ray.txt`

## 工作方式

- **自动更新**：GitHub Actions 每 2 小时运行一次，也支持手动触发。
- **多数据源**：`sources.json` 中维护 137 个公开节点数据源，包括 GitHub 节点聚合仓库、每日自动更新仓库，以及 `ermao.net` 等公开网站订阅入口；自动去重，单源最多取 250 个候选，全局最多验证 6000 个、发布 1500 个节点，避免单个巨型源占满结果。
- **真实可用性验证**：候选节点交由 mihomo 逐个测速，依次尝试 `https://www.gstatic.com/generate_204` 与 `https://cp.cloudflare.com/generate_204`，任意一个成功才保留。
- **只发布可用节点**：本轮无可用节点时不会覆盖上一次结果。
- **输出格式**：Clash / Mihomo 完整配置（含自动测速策略组）、V2Ray base64 订阅、纯 URI 列表。
- **支持协议**：Shadowsocks、VMess、VLESS（含 Reality）、Trojan、Hysteria2、TUIC、AnyTLS；转换为 Clash 时会跳过 Clash 不支持的传输方式。

## 客户端

- **Clash Verge Rev / FlClash / Clash Meta for Android**：添加配置 → URL → 粘贴 Clash 订阅地址。
- **v2rayN / v2rayNG / NekoBox**：订阅设置 → 添加订阅 → 粘贴 V2Ray 订阅地址。
- 订阅内容每 2 小时刷新一次，客户端定时更新即可。

## 说明

- 免费公共节点稳定性没有保证，可能随时失效；仓库会在下一轮自动剔除失效节点。
- 所有节点均来自公开数据源，仅做聚合与可用性验证，不承诺速度、隐私或安全性。不要通过来历不明的免费节点登录账号、支付或传输敏感信息。
- 对 TLS 节点默认开启 `skip-cert-verify`（接受自签名/过期证书），这是为了最大化免费节点可用率；对安全要求高的场景请改用可信节点。
- 若某个数据源失效，会在 `dist/stats.json` 的 `source_status` 中记录错误，但不会影响其他源。

## 本地运行

```bash
pip install -r requirements.txt
python3 scripts/fetch_mihomo.py /tmp/mihomo
python3 scripts/update.py --mihomo /tmp/mihomo
```

输出写入 `dist/`。仅解析数据源、不验证节点时可运行：

```bash
python3 scripts/update.py --dry-run
```

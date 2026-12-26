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

- **自动抓取**：GitHub Actions 每 2 小时抓取全部 137 个公开数据源，解析后先全局去重，把完整的去重配置池保存到 `dist/all.yaml`，同时更新 `dist/pool-stats.json`；这一步不覆盖已验证订阅。
- **多数据源**：`sources.json` 中维护 137 个公开节点数据源，包括 GitHub 节点聚合仓库、每日自动更新仓库，以及 `ermao.net` 等公开网站订阅入口；单源最多取 250 个候选。
- **先完整去重再取样**：聚合后先按连接配置全局去重（标签、来源、显示名不影响判断），保留首次出现的配置；`stats.json`、`pool-stats.json` 记录 `duplicates_removed` 与 `duplicate_groups`。之后只从去重池里随机抽 150 个候选验证（环境变量 `SAMPLE_SIZE` 可调）。
- **连通性验证**：由设备网络的本地 mihomo 加载抽样节点，通过 mihomo API 让每个节点真实访问 `https://www.gstatic.com/generate_204` 与 `https://cp.cloudflare.com/generate_204`（超时 5 秒），任意一个成功才算通过。验证必须在使用订阅的设备网络上跑，GitHub 国外 runner 的验证结果不能代表本地网络。
- **节点命名**：发布节点统一命名为 `@yudievilla 国旗 国家/地区简称-序号`，例如 `@yudievilla 🇺🇸 US-01`。国家优先从节点名里的旗帜、中文国家/城市名或 ISO 简称识别；没有提示的通过服务器 IP 批量定位，失败用 `UN` 兜底。
- **只发布可用节点**：验证通过的节点才改名为 `@yudievilla ...` 并写入订阅；无可用节点时保留上一次已验证结果。已验证订阅由本地 `scripts/publish_local.sh` 更新。
- **输出格式**：Clash / Mihomo 完整配置（含自动测速策略组）、V2Ray base64 订阅、纯 URI 列表。
- **支持协议**：Shadowsocks、VMess、VLESS（含 Reality）、Trojan、Hysteria2、TUIC、AnyTLS；转换为 Clash 时会跳过 Clash 不支持的传输方式。

## 去重工具

`scripts/dedupe.py` 可单独清理 Clash YAML 或 V2Ray/URI 订阅里的重复节点配置（保留首次出现的配置；处理完整 Clash 配置时还会同步清理 `proxy-groups` 中被删除节点的引用）：

```bash
# 清理 Clash 配置并输出重复分组报告
python3 scripts/dedupe.py dist/clash.yaml -o /tmp/clash.dedup.yaml --report /tmp/duplicates.json

# 清理 V2Ray/URI 订阅（自动识别为输出 base64 格式）
python3 scripts/dedupe.py dist/v2ray.txt -o /tmp/v2ray.dedup.txt

# 直接覆盖原文件
python3 scripts/dedupe.py clash.yaml --in-place --report /tmp/duplicates.json
```

## 客户端

- **Clash Verge Rev / FlClash / Clash Meta for Android**：添加配置 → URL → 粘贴 Clash 订阅地址。
- **v2rayN / v2rayNG / NekoBox**：订阅设置 → 添加订阅 → 粘贴 V2Ray 订阅地址。
- 数据源池每 2 小时自动抓取去重；已验证订阅在设备网络抽样验证后更新。

## 说明

- 免费公共节点稳定性没有保证，可能随时失效；重新运行本地验证只会发布本次通过抽样的节点。
- 所有节点均来自公开数据源，仅做聚合与可用性验证，不承诺速度、隐私或安全性。不要通过来历不明的免费节点登录账号、支付或传输敏感信息。
- 对 TLS 节点默认开启 `skip-cert-verify`（接受自签名/过期证书），这是为了最大化免费节点可用率；对安全要求高的场景请改用可信节点。
- 若某个数据源失效，会在 `dist/stats.json` 的 `source_status` 中记录错误，但不会影响其他源。

## 本地运行

```bash
pip install -r requirements.txt
python3 scripts/fetch_mihomo.py /tmp/mihomo
python3 scripts/update.py --pool-only     # 抓取全部数据源 + 去重，只写 dist/all.yaml
bash scripts/publish_local.sh             # 设备网络取样验证并发布订阅
```

`fetch_mihomo.py` 会按当前系统架构（arm64/amd64）下载对应的 mihomo。输出写入 `dist/`。仅解析数据源、不验证节点时可运行：

```bash
python3 scripts/update.py --dry-run
```

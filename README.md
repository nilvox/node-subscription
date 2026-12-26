# 节点订阅 · Clash / V2Ray / sing-box

自动采集公开免费节点、逐个验证真实可用性，并生成可直接订阅的 Clash / Mihomo、V2Ray 与 sing-box 配置文件。

本仓库**只保留经过验证的节点**：每次运行都会用 [mihomo（Clash.Meta）](https://github.com/MetaCubeX/mihomo) 对候选节点真实发起 HTTPS `generate_204` 请求，连接失败、超时、无法完成 TLS/握手或配置非法的节点直接丢弃。

## 订阅地址

- [Clash / Mihomo 订阅（clash.yaml）](https://nilvox.github.io/node-subscription/clash.yaml)
- [V2Ray / v2rayN / v2rayNG 订阅（v2ray.txt）](https://nilvox.github.io/node-subscription/v2ray.txt)
- [sing-box 客户端订阅（TUN 入站，sing-box-subscription.json）](https://nilvox.github.io/node-subscription/sing-box-subscription.json)
- [sing-box 完整配置（mixed 入站，sing-box.json）](https://nilvox.github.io/node-subscription/sing-box.json)
- [sing-box 仅节点 JSON（sing-box-nodes.json）](https://nilvox.github.io/node-subscription/sing-box-nodes.json)
- [纯 URI 列表（uri.txt）](https://nilvox.github.io/node-subscription/uri.txt)
- [抓取与验证统计（stats.json）](https://nilvox.github.io/node-subscription/stats.json)
- [订阅导航页](https://nilvox.github.io/node-subscription/)

GitHub Pages 访问较慢时，可直接使用仓库 raw 地址：

- `https://raw.githubusercontent.com/nilvox/node-subscription/main/dist/clash.yaml`
- `https://raw.githubusercontent.com/nilvox/node-subscription/main/dist/v2ray.txt`
- `https://raw.githubusercontent.com/nilvox/node-subscription/main/dist/sing-box-subscription.json`

## 工作方式

- **全自动流程**：GitHub Actions 每小时在一次任务里完成全部步骤：抓取全部 137 个公开数据源 → 解析去重 → 把完整去重池保存到 `dist/all.yaml` → 从池中随机抽样 500 个做延迟/连通测试 → 测试通过的节点批量改名 → 发布 Clash / V2Ray 订阅。全部在 GitHub Actions 执行，不依赖本地网络。
- **多数据源**：`sources.json` 中维护 137 个公开节点数据源，包括 GitHub 节点聚合仓库、每日自动更新仓库，以及 `ermao.net` 等公开网站订阅入口；单源最多取 250 个候选。
- **先完整去重再取样**：聚合后先按连接配置全局去重（标签、来源、显示名不影响判断），保留首次出现的配置；`stats.json`、`pool-stats.json` 记录 `duplicates_removed` 与 `duplicate_groups`。之后只从去重池里随机抽 500 个候选验证（环境变量 `SAMPLE_SIZE` 可调）。
- **连通性验证**：在 GitHub Actions runner 上用 mihomo 加载抽样节点，通过 mihomo API 让每个节点真实访问 `https://www.gstatic.com/generate_204` 与 `https://cp.cloudflare.com/generate_204`（超时 5 秒），任意一个成功才算通过。
- **节点命名**：发布节点统一命名为 `@yudievilla 国旗 国家/地区简称-序号`，例如 `@yudievilla 🇺🇸 US-01`。国家优先从节点名里的旗帜、中文国家/城市名或 ISO 简称识别；没有提示的通过服务器 IP 批量定位，失败用 `UN` 兜底。
- **只发布可用节点**：验证通过的节点才改名为 `@yudievilla ...` 并写入订阅；无可用节点时保留上一次已验证结果。
- **输出格式**：Clash / Mihomo 完整配置（含自动测速策略组）、V2Ray base64 订阅、sing-box 完整配置 / TUN 客户端订阅 / 仅节点 outbounds JSON、纯 URI 列表。
- **原始文件归档**：每个数据源抓到的原始响应在解析、去重、测试之前原样保存。每次运行生成一个 `raw/YYYY-MM/DD/HHMMSS.tar.gz` 快照，压缩包内是本次抓到的全部原始源文件和 `_index.json`。目录按 UTC+8 日期创建：月份文件夹 `YYYY-MM`，月内日期文件夹 `01`–`31` 排序；每小时运行一次，一天 24 个时间戳快照，旧快照不会被覆盖。自动保留最近 **3 天**，更早的日期文件夹自动清理。归档内容不做去重、不测试、不改名。
- **支持协议**：Shadowsocks、VMess、VLESS（含 Reality）、Trojan、Hysteria2、TUIC、AnyTLS；转换为 Clash 时会跳过 Clash 不支持的传输方式。

## 文件层级

```text
raw/                      # 原始响应快照，未去重未测试，保留 3 天
  2026-12/
    01/ ... 31/           # 每天一个文件夹，按日期排序
      001700.tar.gz       # 每小时一个快照（一天 24 个）
      011700.tar.gz       # 内含该小时全部原始源文件 + _index.json
      ...
dist/all.yaml             # 完整去重节点池（验证前）
dist/clash.yaml           # 验证通过并改名后的 Clash 订阅
dist/v2ray.txt            # 验证通过并改名后的 V2Ray 订阅
dist/sing-box.json        # sing-box 完整配置（mixed 入站，127.0.0.1:2080）
dist/sing-box-subscription.json  # sing-box 客户端订阅配置（TUN 入站）
dist/sing-box-nodes.json  # sing-box 仅节点 outbounds JSON 数组
```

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
- **sing-box 官方客户端 / 兼容客户端**：远程配置（Remote Profile / 订阅）填入 `https://nilvox.github.io/node-subscription/sing-box-subscription.json`；也可以导入本地 `sing-box.json`（mixed 入站在本机 `127.0.0.1:2080` 提供 HTTP/SOCKS 代理），或导入 `sing-box-nodes.json` 仅节点数组。
- 原始归档、去重节点池、验证结果和订阅文件都由 GitHub Actions 每小时自动刷新。

## 说明

- 免费公共节点稳定性没有保证，可能随时失效；重新运行会自动发布本次通过抽样的节点。
- 所有节点均来自公开数据源，仅做聚合与可用性验证，不承诺速度、隐私或安全性。不要通过来历不明的免费节点登录账号、支付或传输敏感信息。
- 对 TLS 节点默认开启 `skip-cert-verify`（接受自签名/过期证书），这是为了最大化免费节点可用率；对安全要求高的场景请改用可信节点。
- 若某个数据源失效，会在 `dist/stats.json` 的 `source_status` 中记录错误，但不会影响其他源。

## 本地运行

```bash
pip install -r requirements.txt
python3 scripts/fetch_mihomo.py /tmp/mihomo
python3 scripts/update.py --mihomo /tmp/mihomo
```

`fetch_mihomo.py` 会按当前系统架构（arm64/amd64）下载对应的 mihomo。输出写入 `dist/`。仅解析数据源、不验证节点时可运行：

```bash
python3 scripts/update.py --dry-run
```

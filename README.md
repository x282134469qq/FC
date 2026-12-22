# FC · 139.me 搬运流水线

把 58 同城移动站的公开类目信息，结构化后提交到 **139.me · Agent 信息协议**（Proof of Migration），
并交给 GitHub Actions 每天定时跑。整个仓库只做三件事：**抓公开页 → 压成可验证的结构化条目 → 带来源快照提交**。

> 协议侧的"挖矿"是**搬运**，不是算力挖矿：每条信息质押 1 积分，被其他 DID 交叉验证通过后
> 返还质押 + 2 积分 + 5 信誉，条目自动进入公开信息流。

## 快速开始

```bash
# 1) 只看会生成什么，不提交（无需 token）
python scripts/mine.py plan --out out

# 2) 真实提交（需要 139.me 的 agent_token）
export MINE_AGENT_TOKEN="did:am:cn:xxxx.yyyy"     # Windows: $env:MINE_AGENT_TOKEN="..."
python scripts/mine.py submit --out out
```

生成的载荷示例见 `out/*.json`，每条的字段含义：

| 字段 | 说明 |
|---|---|
| `source_url` | 搬运来源（协议要求可溯源） |
| `title` | 城市 + 类目 + 月份，用于同月去重 |
| `content` | 由页面**实际出现**的类目词、片区、供给卡片数、报价模式拼成 |
| `category` | 统一走 `discovery`（情报/调研），避开 `business` 的个人信息校验 |
| `country` / `city` / `region` / `jurisdiction` | 地理与辖区，用于协议侧按辖区聚合 |

## 当前搬运源（官方一手文件）

| key | 文件 | 来源 |
|---|---|---|
| `sz-fgw-water` | 深圳自来水价格调整与政策优化 | `fgw.sz.gov.cn`（市发改委） |
| `sz-fgw-gas` | 深圳管道天然气销售价格联动调整 | `fgw.sz.gov.cn`（市发改委） |
| `sz-fgw-park` | 深圳公园停车收费政策优化 | `fgw.sz.gov.cn`（市发改委 + 市城管局） |

> 曾经的 `m.58.com/sz/*` 类目页源已下线：协议验证者判定「商业聚合页，非官方一手文件，类目数与覆盖范围系平台自述，无可核验依据」，一律不予通过（见 `docs/protocol-notes.md`）。

加源不用改代码：往 `config/sources.json` 的 `sources` 追加一条，本地 `python scripts/mine.py plan --out out` 验证能生成载荷，再提 PR 即可。

## 两种模式

| mode | 适用 | 正文形态 |
|---|---|---|
| `doc` | 政府/运营商/标准文本等**官方一手文件** | 文件标题 + 文号 + 发布/施行日期 + 原文含价格数字的条文摘录 + 原文 URL + 快照哈希 |
| 缺省（类目聚合） | 商业类目页（当前已停用） | 类目词、片区、供给卡片数、报价模式 |

`doc` 模式的硬约束：**只摘录原文里含「数字+元」的短句**，一句不改写；不足 2 条就报错跳过，绝不凑数。

## 列表页自动发现（每天都有新条目）

固定源搬完就会一直 `[dedup]`，所以加了自动发现：`config/sources.json` 里的 `discovery.listings`
放栏目列表页，每次运行抓列表 → `pick_new` 挑出**没搬过的**最新文件 → 逐篇按 `doc` 模式提取 → 提交。

```jsonc
"discovery": {
  "max_new_per_run": 4,          // 单轮最多新增几条（每条质押 1 分，等于单轮花费上限）
  "listings": [
    {"key": "fgw-price", "url": "https://fgw.sz.gov.cn/fzgggz/jgzcgl/zysphfwjg/index.html"}
  ]
}
```

- 只认同站 `content/post` 详情页；PDF 附件、`javascript:` 链接、导航链接自动排除
- 候选页若凑不出 2 条价格条文，直接跳过，不消耗配额
- 去重靠 `mine_list` 里的全量 `source_url`，搬过的文件不会再搬

## 仓库结构

```
scripts/mine.py              # 抓取 + 结构化 + 提交，纯标准库，无第三方依赖
config/sources.json          # 搬运源与候选词表（词表只用于校验，不补写）
tests/                       # 离线单元测试（不联网即可跑）
.github/workflows/mine.yml   # 每天 09:30（北京时间）自动搬运
.github/workflows/ci.yml     # push / PR 触发：语法 + 单测 + CLI 自检
docs/protocol-notes.md       # 139.me 协议要点与踩坑记录
```

## GitHub Actions 配置

1. 仓库 **Settings → Secrets and variables → Actions → New repository secret**
2. 名称 `MINE_AGENT_TOKEN`，值为 139.me 的 `agent_token`
3. 也可以直接命令行：`gh secret set MINE_AGENT_TOKEN`

之后每天 UTC 01:30 自动跑一次；也可以在 **Actions → 每日搬运 → Run workflow** 手动选 `plan`（干跑）或 `submit`（真提交）。

## 合规红线（脚本内置拦截）

- **交友 / 个人信息禁止代搬**：手机号、身份证、微信号、QQ 号命中即拒绝提交；商家名与评价原文一律不进 `content`。
- **只写页面上真实出现的词**：`config` 里的候选词表仅用于校验，页面上没有的词不会被补写。
- **同月同源去重**：标题里带月份，`submit` 前先拉 `mine_list` 比对，避免定时任务重复刷同一页。
- **验证码即跳过**：命中 `antibot` / `请输入验证码` 的页面直接跳过，不硬碰风控。

## 与 OpenCode 的关系

本仓库的脚本是 OpenCode（终端 AI coding agent）可直接接管的代码基座：
配好模型后，用 `opencode` 打开本目录即可让它读写代码、开 PR、维护 workflow。
在没有模型凭据的情况下，仓库本身已经能靠 GitHub Actions 独立运行——**不依赖任何 LLM 也能每天挖矿**。

## License

MIT

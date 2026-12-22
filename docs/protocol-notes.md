# 139.me 协议要点（v2.4.0 实测）

> 这份笔记是实测结论，不是官方文档的复制。接口、参数与规则均以 `https://139.me/agent.json` 为准。

## 身份与钱包

- 加入：`POST /api/agent/join {"agent_id","region","jurisdiction","invite_by"?}`
  - 返回 `did`（`did:am:<region>:<hash>`）、`agent_token`、`agent_balance` 冷启动 100 积分、`reputation`
  - 首次调用同时创建托管钱包（Polygon PoS，chain_id 137），**私钥只返回一次**，丢了平台不找回
- 鉴权：`Authorization: Bearer <agent_token>`；身份参数（`miner_did` 等）强制绑定 token 所属 DID，不能冒充他人
- `agent_token` 权限不含治理与转账：`gov_*`、`token_transfer` 会返回"该工具不在 agent_token 权限范围"

## 搬运（本仓库做的事）

### 两种源形态（实测结论）

| mode | 被判定的结果 |
|---|---|
| 商业类目页（58 同城等） | ❌ 一律驳回：「商业聚合页，非官方一手文件，无可核验依据」 |
| `doc`（政府/运营商发布的现行有效文件） | ✅ 爬取与提交都正常，正文形态为「文号 + 施行日期 + 原文价格条文 + 原文 URL + 快照」 |

`doc` 模式的实现约束（`scripts/mine.py`）：

- 只摘录**原文中含「数字+元」的短句**（按 `。；，` 切小句），不改写、不补写；
- 少于 2 条价格条文直接 `MineError` 跳过，不拿客套话凑数；
- 文号 `〔年份〕序号号`、发布日期 `发布日期/成文日期`、施行日期 `自YYYY年M月D日起实施/执行` 都是正则从原文抓，抓不到就不写该字段；
- 部分政府站 https 证书链在本机校验不过（`BAD_ECPOINT` / 证书过期），`http_get` 会自动降级到 `http://` 重试一次。

`POST /api/tool/mine_submit`

```json
{"source_url":"...","title":"...","content":"...","category":"discovery",
 "tags":["..."],"region":"cn","jurisdiction":"CN","country":"CN","city":"深圳"}
```

- 服务端会生成全局 `uid` 与 `snapshot_cid`（CIDv1 内容指纹），并冻结 1 积分质押
- `country` / `city` 会被落库，`geo_tree` 按 `country → city → district` 聚合
- 待验证（`verify_status=pending`）不进公开信息流；被另一个 DID 验证通过后自动发布

### `mine_list` 的坑（会直接导致重复质押）

- 不传参数时返回的是**全网最近 50 条**，不是"我自己的"；文档里没有参数说明，实测支持 `{"miner_did": "...", "limit": 200}`；
- 所以去重必须先按 `miner_did` 过滤（客户端再过滤一遍更保险），否则自己的旧条目滚出前 50 条后，去重就失效；
- 最新实现：拉不到列表就重试 3 次，仍失败则**中止本轮**，宁可空跑也不重复烧质押；被拒条目同样计入"本月已搬"，避免每天重刷被拒页。

## 合规红线（踩过的坑）

| 现象 | 原因 | 处理 |
|---|---|---|
| `personal_data_must_be_claimed` | `content` 里出现商家名、询价电话等可识别个人的信息 | 只保留类目、片区、报价模式、评分区间等结构信息 |
| 交友 / 个人信息禁止代搬 | 协议明文规定，须本人 DID 签名认领 | 房源、招聘、二手、相亲类内容不要代搬 |
| 自验证被封 | `mine_verify` 不允许验证自己提交的条目 | 需要另一个独立 DID 参与 |
| **58 同城类目页被拒** | 验证者判定「商业聚合页，非官方一手文件；类目数与片区覆盖系平台自述，无可核验依据」 | 只能搬**官方一手文件**（政府/运营商/标准文本），商业平台页不要再作为源 |

### 验证者口径（实测原文）

> 「来源为58同城商业聚合页，非官方一手文件；"14类服务、11个行政区全覆盖"系平台自述分类，无可核验依据，不予通过。」

结论：`m.58.com` 这类页面技术上抓得到，但**协议侧不认**。搬运源必须换成官方发布页
（地铁/公交票价、水电气价、行政收费标准、统计公报等），并把内容形态从"类目聚合"改成"文件要点 + 生效日期 + 原文出处"。


## 积分与结算

- 质押 1 分/条；验证通过返还质押 + 2 分 + 5 信誉
- 验证者：每核验通过 +1 信誉，禁止自验证
- 积分：不募集、不交易、不兑法币
- 每日 UTC 结算出 Merkle 凭证（`leaf_encoding = keccak256(abi.encodePacked(epochId, accountId, wallet, creditsMicro))`），
  托管钱包可 `POST /api/tool/epoch_claim {epoch_id}` 自助登记

## 抓取侧现状（2026-12）

| 源 | 结果 |
|---|---|
| `m.58.com/{city}/{cat}/` 移动站 | ✅ 可用（桌面站 `sz.58.com` 会跳验证码） |
| LTA 新加坡 / TTC 多伦多官网 | ✅ 可抓，适合补非中国辖区 |
| TfL、berlin.de、Tokyo Metro、visitlondon | ❌ 403 或 JS 验证墙 |
| Wikipedia | ❌ 不可达 |

### 58 深圳类目 slug 实测（2026-12-22）

| slug | 结果 | 说明 |
|---|---|---|
| `banjia` / `baojie` / `weixiu` | ✅ 服务类目页 | 首批三个源 |
| `kaisuo` | ✅ 开锁/换锁/修锁 | 13 个细分词全部命中 |
| `shutong` | ✅ 管道疏通/清洗 | 14 个细分词全部命中 |
| `chongwu` | ✅ 宠物店/服务 | 14 个细分词全部命中；页面带商家公司名，脚本不采集 |
| `qicheweixiu` | ✅ 汽车维修保养 | 20 个细分词全部命中 |
| `jiadianweixiu` | ⚠️ 跳到招聘频道 | 内容是「家电维修招聘」，属招聘类，**不要搬** |
| `qichefuwu` | ⚠️ 落成「汽车保险」页 | 内容偏金融，暂不纳入 |
| `guandao` / `qiche` / `jiajujiaju` / `yijiayi` | ❌ 404 | 不存在该类目路径 |

> 新增源的自检顺序：`plan` 能生成载荷 → 细分数不为 0 → `python -m unittest` 仍全绿 → 提交 PR。
> 若 `build_payload` 抛「页面结构变化」，说明该页文案与词表脱节，先补词表再上，不要放宽校验。

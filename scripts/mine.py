#!/usr/bin/env python3
"""139.me 搬运流水线（mining pipeline）。

做什么：把 58 同城移动站的公开类目页，压成结构化「本地信息」条目，
带上来源 URL + 页面快照哈希提交到 139.me 协议的 mine_submit 接口，
由协议侧按「搬运证明（Proof of Migration）」记账。

设计原则（对应协议合规条款）：
1. 只搬公开类目/结构信息，不搬商家名、评价原文、电话、微信、QQ —— 交友与个人信息禁止代搬。
2. 只写入**页面上真实出现**的候选词，config 里的词表仅用于校验，不允许补写。
3. 同源同月的条目跳过，避免每日定时任务重复刷同一个页面。

用法：
    python scripts/mine.py plan  --config config/sources.json --out out/
    python scripts/mine.py plan  --config config/sources.json --dry-run
    python scripts/mine.py submit --config config/sources.json          # 需要 MINE_AGENT_TOKEN

环境变量：
    MINE_AGENT_TOKEN   139.me 的 agent_token，GitHub Actions 里用 secrets 注入
    MINE_API_BASE      可选，默认取 config 里的 api_base
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

# 个人信息 / 敏感字段的拦截规则：命中即视为违规，不提交
PII_PATTERNS = {
    "手机号": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "座机/400": re.compile(r"(?<!\d)(?:400|800)[-\s]?\d{3}[-\s]?\d{4}(?!\d)"),
    "微信/QQ": re.compile(r"(微信|QQ|扣扣|VX|vx)\s*[:：]?\s*[A-Za-z0-9_-]{5,}"),
    "身份证": re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    "交友": re.compile(r"(交友|相亲|征婚)"),
}


class MineError(RuntimeError):
    """可预期的失败，交给调用方打印后退出。"""


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def http_get(url: str, ua: str, timeout: int = 25, attempts: int = 3) -> str:
    """抓页面：网络抖动重试 3 次；政府站证书异常时降级 http 再试。"""
    last_reason = ""
    for attempt in range(attempts):
        req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Language": "zh-CN,zh;q=0.9"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return _decode(resp.read())
        except urllib.error.HTTPError as exc:
            raise MineError(f"抓取失败 HTTP {exc.code}: {url}") from exc
        except (urllib.error.URLError, OSError) as exc:
            reason = str(getattr(exc, "reason", exc))
            last_reason = reason
            # 部分政府站点的证书链在本机校验不过（BAD_ECPOINT / 证书过期），退回 http 再试一次
            if url.startswith("https://") and ("SSL" in reason or "CERT" in reason.upper() or "ECPOINT" in reason.upper()):
                return http_get("http://" + url[len("https://"):], ua, timeout, attempts)
            if attempt < attempts - 1:
                time.sleep(2 * (attempt + 1))
    raise MineError(f"抓取失败（网络，已重试 {attempts} 次）: {url} -> {last_reason}")


def http_post_json(url: str, payload: dict, token: str, timeout: int = 30) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise MineError(f"接口失败 HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise MineError(f"接口失败（网络）: {exc.reason}") from exc


def html_to_text(html: str) -> str:
    text = re.sub(r"(?s)<script.*?</script>", " ", html)
    text = re.sub(r"(?s)<style.*?</style>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", text).strip()


def assert_not_captcha(html: str, url: str) -> None:
    if "antibot" in html or "请输入验证码" in html:
        raise MineError(f"被站点验证码拦截，本轮跳过：{url}")


def scan(text: str, tokens: list[str]) -> list[str]:
    """只返回页面上真实出现的候选词，保持词表顺序。"""
    return [t for t in tokens if t in text]


def check_pii(payload: dict) -> None:
    blob = f"{payload.get('title', '')} {payload.get('content', '')}"
    hits = [name for name, pat in PII_PATTERNS.items() if pat.search(blob)]
    if hits:
        raise MineError(f"内容命中个人信息规则（{','.join(hits)}），拒绝提交")


def build_payload(source: dict, html: str, now: datetime) -> dict:
    if source.get("mode") == "doc":
        return build_doc_payload(source, html, now)
    text = html_to_text(html)
    assert_not_captcha(html, source["url"])

    subs = scan(text, source["subcategories"])
    districts = scan(text, source["districts"])
    if not subs and not districts:
        raise MineError(f"页面结构变化，未提取到任何可验证字段：{source['url']}")

    # 页面上可数的客观信号：服务卡片数量、是否明码标价、是否标注保险/监管
    card_count = text.count("可服务")
    priced = "明码标价" in text
    insured = "险" in text
    oncall = "24小时" in text or "24 小时" in text
    scope_all = "全深圳" in text or "全城" in text

    lines = [f"【服务细分】{'、'.join(subs)}，共 {len(subs)} 类（页面可见）。" if subs else "【服务细分】页面未展示可解析的类目词。"]
    if districts:
        lines.append(f"【覆盖区域】{'、'.join(districts)}，共 {len(districts)} 个片区出现在页面筛选栏。")
    if scope_all:
        lines.append("【覆盖范围信号】页面出现「全深圳 / 全城」表述，说明存在跨区服务商。")
    lines.append(f"【供给密度】页面共出现 {card_count} 个「可服务」服务卡片，可作为该细分类目的供给量级参考。")
    price_note = "页面出现「明码标价」标记，部分商家为标价制" if priced else "页面未见「明码标价」标记，主流为平台内询价"
    lines.append(f"【报价模式】{price_note}。")
    extras = []
    if insured:
        extras.append("保险/保障类表述")
    if oncall:
        extras.append("24 小时/随约随到类表述")
    if extras:
        lines.append(f"【服务承诺信号】页面出现 {'、'.join(extras)}。")
    lines.append("【对 Agent 的用法】先用「片区 + 服务细分」缩小候选，再按报价模式（标价/询价）与保障条款二次筛选；"
                 "价格不在公开页给出，需进入平台询价后确认。")
    lines.append("【合规说明】本条为公开类目与供给结构聚合，已过滤商家名、评价原文与任何联系方式。")
    lines.append(f"【快照】页面正文 SHA-256 前 16 位：{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}。")

    month = now.astimezone(timezone.utc).strftime("%Y-%m")
    payload = {
        "source_url": source["url"],
        "title": f"{source['city']}{source['label']}服务市场概览（58同城{source['city']}站，{month}）",
        "content": "".join(lines),
        "category": source.get("category", "discovery"),
        "tags": source.get("tags", []),
        "region": source.get("region", "cn"),
        "jurisdiction": source.get("jurisdiction", "CN"),
        "country": source.get("country"),
        "city": source.get("city"),
    }
    check_pii(payload)
    return payload


# ---------- doc 模式：官方一手文件的价格条文摘录 ----------

DOC_PRICE = re.compile(r"\d+(?:\.\d+)?\s*元")
DOC_EFFECTIVE = re.compile(r"自\s*(20\d{2}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)\s*起?\s*(?:实施|施行|执行)")
DOC_PUBLISH = re.compile(r"(?:发布日期|成文日期)\s*[：:\s]*\s*(20\d{2}[-年]\s*\d{1,2}[-月]\s*\d{1,2}\s*日?)")
DOC_NO = re.compile(r"[\u4e00-\u9fa5]{2,12}〔\s*20\d{2}\s*〕\s*\d+\s*号")
DOC_LEAD = re.compile(r"^(?:[一二三四五六七八九十]{1,3}、|（[一二三四五六七八九十]{1,3}）|\d{1,2}[、.])\s*")

MAX_FACTS = 6
MAX_FACT_CHARS = 110


def doc_title(html: str, fallback: str) -> str:
    """取 <title> 的第一段（政府站标题形如「文件标题-栏目-网站名」）。"""
    m = re.search(r"(?s)<title>(.*?)</title>", html)
    if not m:
        return fallback
    raw = re.sub(r"\s+", " ", m.group(1)).strip()
    head = re.split(r"\s*[-_|—]\s*", raw)[0].strip()
    return head or fallback


def _trim_fact(piece: str) -> str:
    """超长条文截到价格单位处，避免截出「作为今后上下……」这种断句。

    优先在长度上限内找最后一个「元」；找不到就把窗口挪到第一个「元」附近，
    保证截出来的片段里一定带着价格。
    """
    if len(piece) <= MAX_FACT_CHARS:
        return piece
    idx = piece.rfind("元", 0, MAX_FACT_CHARS)
    if idx >= 30:
        body, start = piece[: idx + 1], 0
    else:
        idx = piece.find("元")
        if idx < 0:
            return piece[:MAX_FACT_CHARS].rstrip("，、, ") + "……"
        start = max(0, idx - (MAX_FACT_CHARS - 20))
        body = ("……" if start > 0 else "") + piece[start: idx + 1]
    tail = re.match(r"(?:/[^\s，。；、]{0,6})?", piece[idx + 1:])
    if tail and tail.group(0):
        body += tail.group(0)
    return body.rstrip("，、, (、") + "……"


def doc_facts(text: str) -> list[str]:
    """只摘录**原文里含价格数字的短句**，不改写、不补写。

    按「。；，」切到小句级别：既能把导航栏、面包屑这类无价格文字自然过滤掉，
    也能避免整段被 110 字截断截出半句话。
    """
    facts: list[str] = []
    seen: set[str] = set()
    for chunk in re.split(r"[。；;，,]", text):
        piece = DOC_LEAD.sub("", chunk.strip())
        if len(piece) < 8 or not DOC_PRICE.search(piece):
            continue
        piece = _trim_fact(piece)
        key = piece[:40]
        if key in seen:
            continue
        seen.add(key)
        facts.append(piece)
        if len(facts) >= MAX_FACTS:
            break
    return facts


def build_doc_payload(source: dict, html: str, now: datetime) -> dict:
    text = html_to_text(html)
    assert_not_captcha(html, source["url"])

    facts = doc_facts(text)
    if len(facts) < 2:
        raise MineError(f"未提取到可核验的价格条文（{len(facts)} 条），跳过：{source['url']}")

    title = doc_title(html, source["label"])
    issuer = source.get("issuer") or "官方发布机构"
    no = DOC_NO.search(text)
    pub = DOC_PUBLISH.search(text)
    eff = DOC_EFFECTIVE.search(text)

    lines = [f"【文件】{title}。"]
    lines.append(f"【发布机构】{issuer}。")
    if no:
        lines.append(f"【文号】{no.group(0).replace(' ', '')}。")
    if pub:
        lines.append(f"【发布日期】{pub.group(1).replace(' ', '')}。")
    if eff:
        lines.append(f"【施行日期】自{eff.group(1).replace(' ', '')}起。")
    lines.append("【价格条文】" + " ".join(f"（{i}）{f}。" for i, f in enumerate(facts, 1)))
    lines.append("【来源性质】政府部门网站公开发布的现行有效文件，一手来源，非商业聚合页。")
    lines.append("【原文】" + source["url"])
    lines.append(f"【快照】页面正文 SHA-256 前 16 位：{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}。")
    lines.append("【合规说明】只摘录公开价格条文原文片段，未采集任何个人信息、联系方式或评价内容。")

    month = now.astimezone(timezone.utc).strftime("%Y-%m")
    payload = {
        "source_url": source["url"],
        "title": f"{source.get('city', '')}{source['label']}（官方文件，{month}）",
        "content": "".join(lines),
        "category": source.get("category", "discovery"),
        "tags": source.get("tags", []),
        "region": source.get("region", "cn"),
        "jurisdiction": source.get("jurisdiction", "CN"),
        "country": source.get("country"),
        "city": source.get("city"),
    }
    check_pii(payload)
    return payload


def load_config(path: pathlib.Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        cfg = json.load(fh)
    if not cfg.get("sources"):
        raise MineError(f"配置里没有 sources：{path}")
    return cfg


def dedupe_keys(items: list, did: str) -> set[tuple[str, str]]:
    """把 mine_list 的返回压成 (source_url, 年月) 集合。

    mine_list 默认返回的是**全网最近的 50 条**，不是"我自己的"，
    所以必须按 miner_did 客户端再过滤一遍，否则自己的旧条目一滚出前 50 条，
    去重就失效、会重复质押。被拒条目也算"本月已搬过"，避免每天重刷同一页。
    """
    keys: set[tuple[str, str]] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        if did and item.get("miner_did") and item["miner_did"] != did:
            continue
        url = item.get("source_url") or ""
        stamp = item.get("created_at") or ""
        month = stamp[:7] if len(stamp) >= 7 else ""
        if url and month:
            keys.add((url, month))
    return keys


def fetch_existing(token: str, api_base: str) -> set[tuple[str, str]]:
    """取自己已提交条目的 (source_url, 年月) 集合，用于去重。

    用 source_url + 月份判定，而不是标题：标题措辞会随时间调整，
    但「同一个来源这一个月已经搬过」这个事实不变，这样才能真正防重复质押。

    去重护栏拿不到数据时必须**中止**，宁可这轮不提交，也不能重复质押。
    """
    did = token.split(".")[0]
    payload = {"miner_did": did, "limit": 500}
    last_exc: MineError | None = None
    resp: dict | None = None
    for attempt in range(3):
        try:
            resp = http_post_json(f"{api_base}/api/tool/mine_list", payload, token)
            break
        except MineError as exc:
            last_exc = exc
            time.sleep(2 * (attempt + 1))
    if resp is None:
        raise MineError(f"拉取已提交列表失败，去重护栏不可用，本轮中止以免重复质押：{last_exc}")
    items = resp.get("data") or []
    if isinstance(items, dict):
        items = items.get("migrations") or []
    return dedupe_keys(items, did)


def _slug(text: str, limit: int = 24) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fa5]+", "-", text).strip("-")
    return cleaned[:limit] or "doc"


def discover_links(listing_html: str, listing_url: str) -> list[dict]:
    """从栏目列表页抽出正文详情页链接。

    只保留**同站**的 content/post 链接：跨省/跨站的链接在 runner 上经常不可达，
    留着只会白耗抓取时间与重试预算。
    """
    host = urlparse(listing_url).netloc
    items: list[dict] = []
    seen: set[str] = set()
    for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', listing_html, re.S):
        href = urljoin(listing_url, m.group(1))
        text = re.sub(r"<[^>]+>", "", m.group(2))
        text = re.sub(r"\s+", " ", text).strip()
        date = ""
        dm = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})\s*$", text)
        if dm:
            date = f"{dm.group(1)}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}"
            text = text[: dm.start()].strip()
        if "content/post" not in href or len(text) < 8:
            continue
        if not href.startswith(("http://", "https://")) or urlparse(href).netloc != host:
            continue
        if href in seen:
            continue
        seen.add(href)
        items.append({"title": text, "url": href, "date": date})
    return items


def pick_new(items: list[dict], known_urls: set[str], max_try: int = 12, min_date: str = "") -> list[dict]:
    """挑出还没搬过的候选（按列表页顺序，通常最新在前），最多 max_try 条。

    多扫几条是必要的：价格类栏目里光看标题挑不出「正文有没有价格表」，
    只有真去抓详情页才知道，所以给足尝试次数、配额只按成功数计。

    min_date 用来挡掉过老的文件：早年的价目多已被后续文件取代，
    搬过去大概率被判「已失效」，白花质押。
    """
    out: list[dict] = []
    for item in items:
        if item["url"] in known_urls:
            continue
        if min_date and item.get("date") and item["date"] < min_date:
            continue
        out.append(item)
        if len(out) >= max_try:
            break
    return out


def doc_source_from(disc: dict, item: dict) -> dict:
    title = item["title"]
    city = disc.get("city", "")
    label = title[len(city):].strip() if city and title.startswith(city) else title
    return {
        "key": "disc-" + _slug(title),
        "mode": "doc",
        "city": city,
        "country": disc.get("country", "CN"),
        "region": disc.get("region", "cn"),
        "jurisdiction": disc.get("jurisdiction", "CN"),
        "category": disc.get("category", "discovery"),
        "label": (label or title)[:28],
        "issuer": disc.get("issuer", ""),
        "url": item["url"],
        "tags": disc.get("tags", []),
    }


def submit_payload(api_base: str, token: str, payload: dict) -> tuple[bool, dict]:
    resp = http_post_json(f"{api_base}/api/tool/mine_submit", payload, token)
    data = resp.get("data") or {}
    return bool(resp.get("ok") and data.get("ok")), data


def cmd_plan(cfg: dict, out_dir: pathlib.Path | None, dry_run: bool) -> int:
    now = datetime.now(timezone.utc)
    ua = cfg["user_agent"]
    failures = 0
    for src in cfg["sources"]:
        try:
            html = http_get(src["url"], ua)
            payload = build_payload(src, html, now)
        except MineError as exc:
            print(f"[skip] {src['key']}: {exc}", file=sys.stderr)
            failures += 1
            continue
        if out_dir:
            out_dir.mkdir(parents=True, exist_ok=True)
            fp = out_dir / f"{src['key']}.json"
            fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[ok] {src['key']} -> {fp}  ({len(payload['content'])} 字)")
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        if not dry_run:
            time.sleep(1)  # 对源站友好

    disc = cfg.get("discovery") or {}
    for lst in disc.get("listings") or []:
        try:
            listing_html = http_get(lst["url"], ua)
        except MineError as exc:
            print(f"[discover-skip] {lst.get('key', '?')}: {exc}", file=sys.stderr)
            continue
        items = discover_links(listing_html, lst["url"])
        head = items[0]["title"][:40] if items else "无"
        print(f"[discover] {lst.get('key', '?')}: 列表 {len(items)} 条，最新一条：{head}")
        time.sleep(1)

    return 1 if failures and failures == len(cfg["sources"]) else 0


def cmd_submit(cfg: dict, out_dir: pathlib.Path | None) -> int:
    token = os.environ.get("MINE_AGENT_TOKEN", "").strip()
    if not token:
        raise MineError("缺少 MINE_AGENT_TOKEN 环境变量（GitHub Actions 里配置 secrets.MINE_AGENT_TOKEN）")
    api_base = os.environ.get("MINE_API_BASE", cfg.get("api_base", "https://139.me")).rstrip("/")
    now = datetime.now(timezone.utc)
    ua = cfg["user_agent"]

    existing = fetch_existing(token, api_base)
    month_key = now.astimezone(timezone.utc).strftime("%Y-%m")
    submitted = 0

    def emit(src_key: str, payload: dict, ok: bool, data: dict) -> bool:
        nonlocal submitted
        if out_dir:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{src_key}.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        mig = data.get("migration") or {}
        if ok:
            submitted += 1
            print(f"[submitted] {src_key} uid={mig.get('uid')} cid={mig.get('snapshot_cid')} status={data.get('status')}")
        else:
            print(f"[rejected] {src_key}: {data.get('reason')} {data.get('hint', '')}", file=sys.stderr)
        return ok

    for src in cfg["sources"]:
        try:
            html = http_get(src["url"], ua)
            payload = build_payload(src, html, now)
        except MineError as exc:
            print(f"[skip] {src['key']}: {exc}", file=sys.stderr)
            continue
        if (src["url"], month_key) in existing:
            print(f"[dedup] {src['key']}: 该来源本月已搬过，跳过")
            continue
        try:
            ok, data = submit_payload(api_base, token, payload)
        except MineError as exc:
            print(f"[fail] {src['key']}: {exc}", file=sys.stderr)
            continue
        emit(src["key"], payload, ok, data)
        time.sleep(1)

    # ---------- 列表页自动发现：抓栏目新发布的官方文件 ----------
    disc = cfg.get("discovery") or {}
    budget = int(disc.get("max_new_per_run", 4))
    max_age_days = int(disc.get("max_age_days", 1095))
    min_date = (now.date() - timedelta(days=max_age_days)).isoformat()
    known = {url for url, _ in existing}
    if budget > 0:
        for lst in disc.get("listings") or []:
            if submitted >= budget:
                break
            merged = dict(disc)
            merged["issuer"] = lst.get("issuer", disc.get("issuer", ""))
            merged["tags"] = lst.get("tags", disc.get("tags", []))
            try:
                listing_html = http_get(lst["url"], ua)
            except MineError as exc:
                print(f"[discover-skip] {lst.get('key', '?')}: {exc}", file=sys.stderr)
                continue
            cands = pick_new(
                discover_links(listing_html, lst["url"]),
                known,
                max_try=int(lst.get("max_try", disc.get("max_try_per_listing", 12))),
                min_date=min_date,
            )
            print(f"[discover] {lst.get('key', '?')}: {len(cands)} 条新文件进入候选")
            for item in cands:
                if submitted >= budget:
                    break
                src = doc_source_from(merged, item)
                try:
                    payload = build_doc_payload(src, http_get(item["url"], ua), now)
                    ok, data = submit_payload(api_base, token, payload)
                except MineError as exc:
                    print(f"[discover-skip] {item['url']}: {exc}", file=sys.stderr)
                    continue
                known.add(item["url"])
                emit(src["key"], payload, ok, data)
                time.sleep(1)

    print(f"本轮提交 {submitted} 条")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="139.me 搬运流水线")
    parser.add_argument("action", choices=["plan", "submit"])
    parser.add_argument("--config", default="config/sources.json")
    parser.add_argument("--out", default=None, help="把生成的载荷写到目录")
    parser.add_argument("--dry-run", action="store_true", help="plan 模式：不睡眠、只打印")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(pathlib.Path(args.config))
        out_dir = pathlib.Path(args.out) if args.out else None
        if args.action == "plan":
            return cmd_plan(cfg, out_dir, args.dry_run)
        return cmd_submit(cfg, out_dir)
    except MineError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

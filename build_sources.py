#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rebuild the LibreTV subscription: collect candidates, probe them, keep only live ones.

Pipeline
--------
1. Collect candidates from:
   - ziyuanzhan monitor JSON (https://mylazily.github.io/ziyuanzhan/data/online.json)
   - optional curated LibreTV subscriptions passed with --merge
2. Drop adult / suspicious sources (name keywords + upstream tags), dedupe by host+path.
3. L1 probe: GET {api}?ac=list must return JSON with a non-empty `list`.
4. L2 probe (top N): fetch ?ac=detail&pg=1, verify the first m3u8 index and its first segment.
5. Write sources.json (LibreTV subscription), report.json / report.html and refresh the
   statistics block in README.md.

Only the Python standard library is used. Exit code is non-zero when fewer than
MIN_SOURCES live sources remain, so a bad run never overwrites a good subscription.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import gzip
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
UPSTREAM = "https://mylazily.github.io/ziyuanzhan/data/online.json"
DEFAULT_MERGES = [
    # Curated, hand-tested clean lists from the community (no adult sources).
    # Each entry lists mirrors in try order: GitHub raw first, jsDelivr fallback.
    [
        "https://raw.githubusercontent.com/rss1126/libretv-sources/main/libretv-sources.json",
        "https://cdn.jsdelivr.net/gh/rss1126/libretv-sources@main/libretv-sources.json",
    ],
    [
        "https://raw.githubusercontent.com/haojun19980728-prog/libretv-source-list/main/libretv-sources.json",
        "https://cdn.jsdelivr.net/gh/haojun19980728-prog/libretv-source-list@main/libretv-sources.json",
    ],
]
MIN_SOURCES = 10
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

# Names / upstream tags that mean adult or non-mainstream content. These never
# enter the subscription. Matching is case-insensitive on the source name.
ADULT_KEYWORDS = (
    "新极品", "麻豆", "黄色", "湿乐园", "番号", "杏吧", "搜av", "黄av", "白嫖",
    "美少女", "豆豆", "x水机", "香x儿", "老色", "色猫", "大x子", "精品x",
    "香蕉", "黑料", "成人", "色情", "情色", "伦理", "三级", "禁片", "18+",
)

# Public live-TV playlists verified by the community lists we merge from.
LIVE_SOURCES = [
    {"name": "Guovin · 国内IPv4", "url": "https://cdn.jsdelivr.net/gh/Guovin/iptv-api@gd/output/ipv4/result.m3u"},
    {"name": "Guovin · 全量(含IPv6)", "url": "https://cdn.jsdelivr.net/gh/Guovin/iptv-api@gd/output/result.m3u"},
    {"name": "suxuang · 国内IPv4", "url": "https://cdn.jsdelivr.net/gh/suxuang/myIPTV@main/ipv4.m3u"},
    {"name": "YueChan · 港澳台海外", "url": "https://cdn.jsdelivr.net/gh/YueChan/Live@main/GNTV.m3u"},
    {"name": "aptv · 综合直播", "url": "https://cdn.jsdelivr.net/gh/Kimentanm/aptv@master/m3u/iptv.m3u"},
    {"name": "IPTV-org · 中国大陆", "url": "https://iptv-org.github.io/iptv/countries/cn.m3u"},
    {"name": "fanmingming · IPv6专用", "url": "https://cdn.jsdelivr.net/gh/fanmingming/live@main/tv/m3u/ipv6.m3u"},
    {"name": "zbds · IPv4备用(txt)", "url": "https://live.zbds.top/tv/iptv4.txt"},
]

_SSL = ssl._create_unverified_context()
_M3U8_RE = re.compile(r"(https?://[^\s#$'\"]+?\.m3u8[^\s#$'\"]*)", re.I)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def is_adult(name: str, tags: list[str] | None = None, flagged: bool = False) -> bool:
    low = (name or "").lower()
    if flagged:
        return True
    if any(w in low for w in ADULT_KEYWORDS):
        return True
    for t in tags or []:
        if any(w in str(t) for w in ("成人", "色情", "情色", "福利", "伦理")):
            return True
    return False


def http_get(url: str, timeout: float) -> tuple[int, bytes, float, str]:
    """Return (status, body, elapsed_ms, error). Never raises."""
    t0 = time.perf_counter()
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Encoding": "gzip, identity",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip" and raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return r.status, raw, (time.perf_counter() - t0) * 1000, ""
    except urllib.error.HTTPError as e:
        return e.code, b"", (time.perf_counter() - t0) * 1000, f"HTTP {e.code}"
    except Exception as e:  # timeout / DNS / TLS / reset
        return 0, b"", (time.perf_counter() - t0) * 1000, f"{type(e).__name__}: {str(e)[:70]}"


def normalize_api(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    u = u.split("#")[0].strip()
    while u.endswith("/"):
        u = u[:-1]
    return u


def host_key(url: str) -> str:
    try:
        return urllib.parse.urlparse(url).netloc.lower().replace("www.", "")
    except Exception:
        return url.lower()


def dedupe_key(url: str) -> str:
    p = urllib.parse.urlparse(url)
    return host_key(url) + p.path.rstrip("/").lower()


def with_query(api: str, query: str) -> str:
    return api + ("&" if "?" in api else "?") + query


def load_remote_json(url: str, timeout: float):
    code, body, _, err = http_get(url, timeout=timeout)
    if code != 200 or not body:
        raise RuntimeError(err or f"HTTP {code}")
    return json.loads(body.decode("utf-8-sig", "ignore"))


# --------------------------------------------------------------------------- #
# candidate parsing
# --------------------------------------------------------------------------- #
def parse_upstream(obj: dict) -> list[dict]:
    out = []
    for it in obj.get("data") or []:
        api = normalize_api(it.get("api") or "")
        if not api or (it.get("status") or "").lower() not in ("ok", "online"):
            continue
        name = str(it.get("name") or host_key(api)).strip()
        tags = [str(t) for t in (it.get("tags") or [])]
        out.append({
            "name": name,
            "url": api,
            "detail": str(it.get("link") or "").rstrip("/"),
            "isAdult": is_adult(name, tags),
            "source": "ziyuanzhan",
            "_rating": float(it.get("rating") or 0),
            "_rt": int(it.get("responseTime") or 9999),
            "_count": int(it.get("resource_count") or 0),
            "_today": int(it.get("todayUpdates") or 0),
            "_tags": tags,
        })
    return out


def parse_subscription(obj, origin: str) -> list[dict]:
    if isinstance(obj, dict):
        srcs = obj.get("sources") or []
    elif isinstance(obj, list):
        srcs = obj
    else:
        srcs = []
    out = []
    for it in srcs:
        if not isinstance(it, dict):
            continue
        api = normalize_api(it.get("url") or "")
        if not api:
            continue
        name = str(it.get("name") or host_key(api)).strip()
        out.append({
            "name": name,
            "url": api,
            "detail": str(it.get("detail") or "").rstrip("/"),
            "isAdult": is_adult(name, flagged=bool(it.get("isAdult"))),
            "source": origin,
            "_rating": 0.0, "_rt": 9999, "_count": 0, "_today": 0,
            "_tags": [f"来源:{origin}"],
        })
    return out


# --------------------------------------------------------------------------- #
# probes
# --------------------------------------------------------------------------- #
def probe_l1(entry: dict, timeout: float) -> dict:
    """Interface alive? ?ac=list must return JSON with a non-empty list."""
    api = entry["url"]
    res = {"ok": False, "api_ms": None, "total": 0, "sample": "", "error": ""}
    for qs in ("ac=list", "ac=videolist"):
        code, body, ms, err = http_get(with_query(api, qs), timeout=timeout)
        res["api_ms"] = round(ms)
        if code != 200 or not body:
            res["error"] = err or f"HTTP {code}"
            continue
        try:
            j = json.loads(body.decode("utf-8-sig", "ignore"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            res["error"] = "响应不是 JSON"
            continue
        lst = (j.get("list") or []) if isinstance(j, dict) else []
        if isinstance(lst, dict):
            lst = [lst]
        if not lst:
            res["error"] = (str(j.get("msg") or "") if isinstance(j, dict) else "") or "list 为空"
            continue
        res.update(ok=True, error="",
                   total=int(j.get("total") or len(lst) or 0),
                   sample=str(lst[0].get("vod_name") or "")[:30])
        return res
    return res


def probe_l2(entry: dict, timeout: float) -> dict:
    """Playable? detail -> m3u8 index -> first segment must be downloadable."""
    res = {"play_ok": False, "ttfb_ms": None, "error": ""}
    code, body, _, err = http_get(with_query(entry["url"], "ac=detail&pg=1"), timeout=timeout)
    if code != 200 or not body:
        res["error"] = err or f"HTTP {code}"
        return res
    try:
        j = json.loads(body.decode("utf-8-sig", "ignore"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        res["error"] = "详情不是 JSON"
        return res
    lst = j.get("list") or []
    if isinstance(lst, dict):
        lst = [lst]
    play = ""
    for vod in lst:
        m = _M3U8_RE.search(str(vod.get("vod_play_url") or ""))
        if m:
            play = m.group(1)
            break
    if not play:
        res["error"] = "无 m3u8 地址"
        return res
    code, body, ms, err = http_get(play, timeout=timeout)
    if code != 200 or not body:
        res["error"] = "m3u8 " + (err or f"HTTP {code}")
        return res
    text = body.decode("utf-8", "ignore")
    if "#EXTM3U" not in text:
        res["error"] = "m3u8 内容异常"
        return res
    res["ttfb_ms"] = round(ms)
    seg = ""
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            seg = urllib.parse.urljoin(play, line)
            break
    if seg:
        scode, sbody, _, serr = http_get(seg, timeout=timeout)
        res["play_ok"] = scode == 200 and len(sbody) > 1000
        if not res["play_ok"]:
            res["error"] = "分片 " + (serr or f"HTTP {scode} / {len(sbody)}B")
    else:
        res["play_ok"] = True
    return res


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #
def build_subscription(alive: list[dict]) -> dict:
    sources = []
    for it in alive:
        s = {"name": it["name"], "url": it["url"], "isAdult": False}
        if it.get("detail"):
            s["detail"] = it["detail"]
        sources.append(s)
    return {
        "name": "ppza2 · LibreTV 自动测活源",
        "version": 2,
        "snapshotDate": now_utc().strftime("%Y-%m-%d"),
        "generatedBy": "build_sources.py",
        "sources": sources,
        "liveSources": LIVE_SOURCES,
    }


def render_html(alive: list[dict], deep: dict, meta: dict) -> str:
    def esc(s):
        return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                .replace('"', "&quot;"))

    rows = []
    for i, it in enumerate(alive, 1):
        d = deep.get(it["url"]) or {}
        if not d.get("ok"):
            play = '<span class="dim">未深测</span>'
        elif d.get("play_ok"):
            play = f'<span class="ok">可播 {d.get("ttfb_ms")}ms</span>'
        elif "play_ok" in d:
            play = f'<span class="bad">{esc(d.get("error") or "不可播")}</span>'
        else:
            play = '<span class="dim">未深测</span>'
        rows.append(
            f'<tr><td class="idx">{i}</td>'
            f'<td><div class="nm">{esc(it["name"])}</div>'
            f'<div class="src">{esc(it["source"])}</div></td>'
            f'<td class="mono">{esc(it["url"])}</td>'
            f'<td class="num">{it["_count"] or "-"}</td>'
            f'<td class="num">{d.get("api_ms") or "-"}ms</td>'
            f'<td>{play}</td></tr>'
        )
    dropped_rows = "".join(
        f'<tr><td class="nm">{esc(x["name"])}</td><td class="mono">{esc(x["url"])}</td>'
        f'<td class="bad">{esc(x["error"] or "已过滤")}</td></tr>'
        for x in meta["dropped_items"]
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LibreTV 自动测活源 · 报告</title>
<style>
:root{{--bg:#0f141b;--card:#171e28;--line:#26303d;--tx:#e8eef5;--tx2:#9fb0c0;--tx3:#6f8092;--ok:#6ee7a8;--bad:#ff8b82}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--tx);font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;font-size:14px}}
.wrap{{max-width:1120px;margin:0 auto;padding:36px 22px 64px}}
h1{{font-size:22px;margin:0 0 8px}}
.sub{{color:var(--tx2);line-height:1.7;margin-bottom:22px;font-size:13px}}
.kpis{{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:22px}}
.kpi{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:13px 17px;min-width:130px}}
.kpi b{{display:block;font-size:21px;margin-bottom:2px}}
.kpi span{{font-size:11.5px;color:var(--tx3)}}
.kpi.g b{{color:var(--ok)}} .kpi.r b{{color:var(--bad)}}
table{{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}}
th{{text-align:left;font-size:11.5px;color:var(--tx3);padding:10px 12px;border-bottom:1px solid var(--line);white-space:nowrap}}
td{{padding:10px 12px;border-bottom:1px solid #1c2531;vertical-align:middle}}
tr:last-child td{{border-bottom:0}}
.idx{{color:var(--tx3);width:36px}}
.nm{{font-weight:600}} .src{{font-size:11px;color:var(--tx3);margin-top:2px}}
.mono{{font-family:ui-monospace,Consolas,monospace;font-size:11.5px;color:var(--tx2);word-break:break-all}}
.num{{text-align:right;font-variant-numeric:tabular-nums;color:var(--tx2)}}
.ok{{color:var(--ok)}} .bad{{color:var(--bad);font-size:12.5px}} .dim{{color:var(--tx3);font-size:12.5px}}
h2{{font-size:16px;margin:30px 0 10px}}
footer{{margin-top:24px;font-size:11.5px;color:var(--tx3);line-height:1.8}}
</style></head><body><div class="wrap">
<h1>LibreTV 自动测活源 · 报告</h1>
<div class="sub">生成于 {meta["time"]} · 上游 <span class="mono">{esc(UPSTREAM)}</span><br>
每 6 小时由 GitHub Actions 重建一次；只有此刻真正返回数据的源才会进入订阅文件。</div>
<div class="kpis">
  <div class="kpi g"><b>{len(alive)}</b><span>存活点播源</span></div>
  <div class="kpi r"><b>{meta["dropped"]}</b><span>失效 / 已剔除</span></div>
  <div class="kpi"><b>{meta["deep_n"]}</b><span>深度验证 m3u8</span></div>
  <div class="kpi"><b>{meta["avg_ms"]}ms</b><span>平均接口延迟</span></div>
  <div class="kpi"><b>{len(LIVE_SOURCES)}</b><span>直播源</span></div>
</div>
<table><thead><tr><th>#</th><th>名称 / 来源</th><th>采集接口</th><th>资源数</th><th>延迟</th><th>播放验证</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<h2>未通过探测的源</h2>
<table><thead><tr><th>名称</th><th>采集接口</th><th>原因</th></tr></thead>
<tbody>{dropped_rows or '<tr><td colspan="3" class="dim">本次全部通过</td></tr>'}</tbody></table>
<footer>本页仅为接口可用性记录，不存储、不分发任何媒体文件。接口由第三方站点提供，公开接口不代表取得内容授权，请仅使用获得许可的服务与内容。</footer>
</div></body></html>"""


def render_stats_md(alive: list[dict], deep: dict, meta: dict) -> str:
    lines = [
        f"**最近构建**：{meta['time']} · 存活 **{len(alive)}** 个点播源 + {len(LIVE_SOURCES)} 个直播源 · 剔除 {meta['dropped']} 个",
        "",
        "| 源名 | 接口延迟 | 播放验证 |",
        "| --- | ---: | --- |",
    ]
    for it in alive:
        d = deep.get(it["url"]) or {}
        if not d.get("ok"):
            play = "未深测"
        elif d.get("play_ok"):
            play = f"可播（{d.get('ttfb_ms')}ms）"
        elif "play_ok" in d:
            play = "验证失败"
        else:
            play = "未深测"
        lines.append(f"| {it['name']} | {d.get('api_ms') or '-'}ms | {play} |")
    return "\n".join(lines) + "\n"


def update_readme(path: Path, block: str) -> None:
    if not path.exists():
        return
    text = path.read_text(encoding="utf-8")
    start, end = "<!-- STATS:START -->", "<!-- STATS:END -->"
    if start not in text or end not in text:
        return
    head, rest = text.split(start, 1)
    _, tail = rest.split(end, 1)
    path.write_text(f"{head}{start}\n{block}{end}{tail}", encoding="utf-8")


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser(description="LibreTV 订阅自动测活构建")
    ap.add_argument("--upstream", default=UPSTREAM, help="资源站监测 JSON")
    ap.add_argument("--merge", action="append", default=[], help="额外合并的订阅地址，可多次")
    ap.add_argument("--no-default-merge", action="store_true", help="不合并内置社区订阅")
    ap.add_argument("--deep", type=int, default=0, help="对前 N 个做 m3u8 深度探测")
    ap.add_argument("--no-probe", action="store_true", help="跳过探测，仅转换")
    ap.add_argument("--timeout", type=float, default=8.0)
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--min-rating", type=float, default=0.0)
    ap.add_argument("--keep-adult", action="store_true", help="保留成人源（默认剔除）")
    ap.add_argument("--out", default=str(BASE), help="输出目录")
    args = ap.parse_args()
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)

    # 1. collect -------------------------------------------------------------
    print(f"[1/5] 拉取上游 {args.upstream}")
    try:
        raw = load_remote_json(args.upstream, args.timeout)
        items: list[dict] = parse_upstream(raw) if isinstance(raw, dict) else []
    except Exception as e:
        print(f"      上游不可用，跳过：{e}")
        items = []
    print(f"      上游在线源 {len(items)} 条")

    merges = ([] if args.no_default_merge else DEFAULT_MERGES) + [[u] for u in args.merge]
    for group in merges:
        loaded = False
        last_err = ""
        for url in group:
            label = group[0].split("/")[-1]
            try:
                sub = load_remote_json(url, args.timeout)
                extra = parse_subscription(sub, host_key(url))
                print(f"[1/5] 合并 {label}：+{len(extra)} 条")
                items.extend(extra)
                loaded = True
                break
            except Exception as e:
                last_err = str(e)[:80]
        if not loaded:
            print(f"[1/5] 合并失败 {group[0]}：{last_err}")

    seen, uniq = set(), []
    for it in items:
        k = dedupe_key(it["url"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(it)
    items = uniq

    if not args.keep_adult:
        before = len(items)
        items = [x for x in items if not x["isAdult"]]
        print(f"[1/5] 剔除成人/可疑源 {before - len(items)} 条")
    if args.min_rating > 0:
        items = [x for x in items if x["_rating"] >= args.min_rating]
    items.sort(key=lambda x: (-x["_rating"], x["_rt"], -x["_count"]))
    print(f"[1/5] 去重过滤后候选 {len(items)} 条")

    dropped_items: list[dict] = []
    deep: dict[str, dict] = {}

    # 2. L1 probe ------------------------------------------------------------
    if args.no_probe:
        print("[2/5] 跳过探测")
        alive = items
    else:
        print(f"[2/5] L1 接口探测（{args.workers} 并发，超时 {args.timeout}s）")
        t0 = time.time()
        alive = []
        with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(probe_l1, it, args.timeout): it for it in items}
            done = 0
            for f in cf.as_completed(futs):
                it = futs[f]
                r = f.result()
                done += 1
                deep[it["url"]] = {"api_ms": r["api_ms"], "ok": r["ok"], "error": r["error"]}
                if r["ok"]:
                    it["_count"] = max(it["_count"], r["total"])
                    alive.append(it)
                else:
                    dropped_items.append({"name": it["name"], "url": it["url"],
                                          "error": r["error"] or "接口不可用"})
                if done % 15 == 0 or done == len(items):
                    print(f"      {done}/{len(items)}，存活 {len(alive)}")
        alive.sort(key=lambda x: (-x["_rating"], x["_rt"], -x["_count"]))
        print(f"      用时 {time.time() - t0:.1f}s，存活 {len(alive)} / {len(items)}")

    # 3. L2 probe ------------------------------------------------------------
    deep_n = 0
    if args.deep > 0 and alive and not args.no_probe:
        deep_n = min(args.deep, len(alive))
        print(f"[3/5] L2 深度探测前 {deep_n} 个的 m3u8 可播性")
        with cf.ThreadPoolExecutor(max_workers=min(8, deep_n)) as ex:
            futs = {ex.submit(probe_l2, it, args.timeout): it for it in alive[:deep_n]}
            for f in cf.as_completed(futs):
                it = futs[f]
                deep.setdefault(it["url"], {}).update(f.result())
        ok = sum(1 for it in alive[:deep_n] if (deep.get(it["url"]) or {}).get("play_ok"))
        print(f"      可播 {ok} / {deep_n}")
    else:
        print("[3/5] 跳过 L2 深度探测")

    if not args.no_probe and len(alive) < MIN_SOURCES:
        print(f"[x] 存活源只有 {len(alive)} 个（< {MIN_SOURCES}），放弃写入以保护现有订阅")
        return 2

    # 4. write outputs -------------------------------------------------------
    print("[4/5] 写入订阅与报告")
    sub = build_subscription(alive)
    (outdir / "sources.json").write_text(
        json.dumps(sub, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    ms_list = [v["api_ms"] for v in deep.values() if v.get("api_ms")]
    meta = {
        "time": now_utc().strftime("%Y-%m-%d %H:%M UTC"),
        "generatedAt": now_utc().isoformat(timespec="seconds"),
        "dropped": len(dropped_items),
        "deep_n": deep_n,
        "avg_ms": round(sum(ms_list) / len(ms_list)) if ms_list else 0,
        "dropped_items": dropped_items,
    }
    report = {
        "generatedAt": meta["generatedAt"],
        "upstream": args.upstream,
        "alive": len(alive),
        "dropped": len(dropped_items),
        "deep": deep_n,
        "sources": [{
            "name": it["name"], "url": it["url"], "detail": it.get("detail", ""),
            "origin": it["source"], "rating": it["_rating"], "resources": it["_count"],
            "apiMs": (deep.get(it["url"]) or {}).get("api_ms"),
            "playOk": (deep.get(it["url"]) or {}).get("play_ok"),
            "playMs": (deep.get(it["url"]) or {}).get("ttfb_ms"),
            "playError": (deep.get(it["url"]) or {}).get("error") or "",
        } for it in alive],
        "droppedItems": dropped_items,
    }
    (outdir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (outdir / "report.html").write_text(render_html(alive, deep, meta), encoding="utf-8")
    update_readme(outdir / "README.md", render_stats_md(alive, deep, meta))

    print(f"[5/5] 完成：{len(alive)} 个点播源 + {len(LIVE_SOURCES)} 个直播源，剔除 {len(dropped_items)} 个")
    print(f"      订阅 {outdir / 'sources.json'} · 报告 {outdir / 'report.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

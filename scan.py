"""历史消息关键词筛选：扫本机微信数据库，把命中关键词的消息汇成一份 HTML 报告。

用法：
    python scan.py                 # 默认最近 30 天，写到桌面
    python scan.py --days 90       # 最近 90 天
    python scan.py --days 0        # 全部历史
    python scan.py --open          # 生成后自动打开

输出：桌面\\微信关键词命中.html
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from wxdb.db import WeChatDB, list_accounts  # noqa: E402
from keywords import (  # noqa: E402
    DEFAULT_ALIASES, DEFAULT_KEYWORDS, find_hits, highlight_html, hit_keywords,
)
from monitor import DB_DIR, load_config, render_message, snippet_around  # noqa: E402

PAGE = 500
MAX_PAGES_PER_SESSION = 12
DESKTOP = Path(os.path.expanduser("~")) / "Desktop"

CARD_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  margin: 0; padding: 28px 20px 60px;
  background: #F4F5F7; color: #1B1F24;
  font: 14px/1.65 "Microsoft YaHei UI", "PingFang SC", system-ui, sans-serif;
}
.wrap { max-width: 1080px; margin: 0 auto; }
h1 { margin: 0 0 6px; font-size: 24px; letter-spacing: .2px; }
.sub { color: #6B7480; font-size: 13px; margin-bottom: 18px; }
.sub b { color: #B45309; }
.cards { display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 16px; }
.card {
  flex: 1 1 150px; background: #fff; border: 1px solid #E5E7EB; border-radius: 12px;
  padding: 12px 14px; box-shadow: 0 1px 2px rgba(16,24,40,.04);
}
.card .k { font-size: 12px; color: #6B7480; }
.card .v { font-size: 22px; font-weight: 700; margin-top: 2px; }
.chips { display: flex; gap: 8px; flex-wrap: wrap; margin: 4px 0 18px; }
.chip {
  display: inline-flex; align-items: center; gap: 6px; cursor: pointer; user-select: none;
  background: #fff; border: 1px solid #E5E7EB; border-radius: 999px; padding: 5px 12px;
  font-size: 13px; color: #374151; transition: .15s;
}
.chip:hover { border-color: #F0B37E; }
.chip.on { background: #FDEFE2; border-color: #E8833A; color: #B45309; font-weight: 600; }
.chip .n { color: #9AA2AD; font-size: 12px; }
.chip.on .n { color: #C2410C; }
.toolbar { position: sticky; top: 0; z-index: 5; background: rgba(244,245,247,.92);
  backdrop-filter: blur(6px); padding: 10px 0 12px; display: flex; gap: 10px; align-items: center; }
.toolbar input {
  flex: 1; padding: 9px 12px; border: 1px solid #D8DCE2; border-radius: 10px;
  font-size: 14px; outline: none; background: #fff;
}
.toolbar input:focus { border-color: #E8833A; box-shadow: 0 0 0 3px rgba(232,131,58,.12); }
.toolbar .count { color: #6B7480; font-size: 13px; white-space: nowrap; }
.item {
  background: #fff; border: 1px solid #E5E7EB; border-left: 4px solid #E8833A;
  border-radius: 10px; padding: 10px 14px 11px; margin-bottom: 10px;
  box-shadow: 0 1px 2px rgba(16,24,40,.04);
}
.item:hover { border-color: #F0B37E; border-left-color: #D97706; }
.head { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.who { font-weight: 600; color: #111827; }
.sess { color: #2563EB; }
.sender { color: #6B7480; font-size: 13px; }
.time { margin-left: auto; color: #9AA2AD; font-size: 12px; font-variant-numeric: tabular-nums; }
.body { margin-top: 5px; white-space: pre-wrap; word-break: break-word; color: #1F2937; }
mark { background: #FDE68A; color: #7C2D12; padding: 0 2px; border-radius: 3px; font-weight: 600; }
.hits { margin-top: 7px; display: flex; gap: 6px; flex-wrap: wrap; }
.tag { background: #FDEFE2; color: #B45309; border: 1px solid #F5CBA7; border-radius: 999px;
  font-size: 11px; padding: 1px 8px; }
.empty { background:#fff; border:1px dashed #D8DCE2; border-radius:12px; padding:40px;
  text-align:center; color:#6B7480; }
footer { margin-top: 26px; color: #9AA2AD; font-size: 12px; }
.hide { display: none !important; }
"""

JS = """
const chips = document.querySelectorAll('.chip');
const q = document.getElementById('q');
const items = Array.from(document.querySelectorAll('.item'));
const counter = document.getElementById('shown');
let only = new Set();

chips.forEach(c => c.addEventListener('click', () => {
  const kw = c.dataset.kw;
  if (only.has(kw)) { only.delete(kw); c.classList.remove('on'); }
  else { only.add(kw); c.classList.add('on'); }
  apply();
}));

function apply() {
  const text = (q.value || '').trim().toLowerCase();
  let shown = 0;
  items.forEach(el => {
    const kws = (el.dataset.kw || '').split(',').filter(Boolean);
    const okKw = only.size === 0 || kws.some(k => only.has(k));
    const okText = !text || (el.dataset.text || '').includes(text);
    const ok = okKw && okText;
    el.classList.toggle('hide', !ok);
    if (ok) shown++;
  });
  counter.textContent = '显示 ' + shown + ' / ' + items.length;
}
q.addEventListener('input', apply);
apply();
"""


def fmt_ts(ts: int) -> str:
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%m-%d %H:%M")
    except Exception:
        return ""


def collect(keywords, aliases, days: int, accounts: list[str] | None = None,
            log=print) -> tuple[list[dict], dict]:
    cutoff = int(time.time()) - days * 86400 if days > 0 else 0
    accs = list_accounts(DB_DIR) or []
    if accounts:
        accs = [a for a in accs if a.get("account") in accounts]
    rows: list[dict] = []
    per_kw: dict[str, int] = {k: 0 for k in keywords}
    sess_count: dict[str, int] = {}
    scanned = 0
    seen_accounts: set[str] = set()
    used_accounts: list[str] = []

    for a in accs:
        name = a.get("account")
        log("扫描账号 %s ..." % name)
        try:
            db = WeChatDB(db_dir=DB_DIR, account=name)
            real = getattr(db, "account", name) or name
            if real in seen_accounts:
                log("  跳过 %s：当前微信只登录了 %s，读到的数据相同" % (name, real))
                continue
            seen_accounts.add(real)
            used_accounts.append(real)
            self_info = db.get_self_info() or {}
            self_wxid = self_info.get("username") or ""
            sessions = db.get_sessions(limit=500) or []
        except Exception as exc:
            log("  跳过 %s：%s" % (name, exc))
            continue
        nick_cache: dict[str, str] = {}

        def display(user: str) -> str:
            if user in nick_cache:
                return nick_cache[user]
            try:
                v = db.get_nickname(user) or user
            except Exception:
                v = user
            nick_cache[user] = v
            return v

        for s in sessions:
            user = s.get("username")
            if not user:
                continue
            is_group = user.endswith("@chatroom")
            title = display(user)
            took = 0
            for page in range(MAX_PAGES_PER_SESSION):
                try:
                    msgs = db.get_messages(user, limit=PAGE, offset=page * PAGE) or []
                except Exception as exc:
                    log("  读取 %s 失败：%s" % (user, exc))
                    break
                if not msgs:
                    break
                stop = False
                for m in msgs:
                    ct = int(m.get("create_time") or 0)
                    if cutoff and ct < cutoff:
                        stop = True
                        continue
                    if m.get("sender_username") and m.get("sender_username") == self_wxid:
                        continue
                    sender, body = render_message(m, is_group)
                    body = body.strip()
                    hits = hit_keywords(body, keywords, aliases)
                    if not hits:
                        continue
                    sender_name = display(sender) if (is_group and sender) else ""
                    for h in hits:
                        per_kw[h] = per_kw.get(h, 0) + 1
                    rows.append({
                        "ts": ct,
                        "account": real,
                        "session": user,
                        "title": title,
                        "is_group": is_group,
                        "sender": sender_name,
                        "body": body,
                        "hits": hits,
                    })
                    took += 1
                scanned += len(msgs)
                if stop or len(msgs) < PAGE:
                    break
            if took:
                sess_count[title] = sess_count.get(title, 0) + took

    rows.sort(key=lambda r: r["ts"], reverse=True)
    raw_rows = len(rows)
    # 同一段文字被重复转发很常见，按（会话, 正文）合并，只保留最新一条并记次数
    uniq: dict[tuple, dict] = {}
    for r in rows:
        key = (r["session"], r["body"])
        if key in uniq:
            uniq[key]["repeat"] = uniq[key].get("repeat", 1) + 1
        else:
            r["repeat"] = 1
            uniq[key] = r
    rows = list(uniq.values())

    # 统计口径与列表一致：只算去重后的命中
    per_kw = {k: 0 for k in keywords}
    sess_count = {}
    for r in rows:
        for h in r["hits"]:
            per_kw[h] = per_kw.get(h, 0) + 1
        sess_count[r["title"]] = sess_count.get(r["title"], 0) + 1
    stats = {
        "rows": len(rows),
        "raw_rows": raw_rows,
        "sessions": len(sess_count),
        "scanned": scanned,
        "per_kw": per_kw,
        "top": sorted(sess_count.items(), key=lambda kv: kv[1], reverse=True)[:8],
        "cutoff": cutoff,
        "days": days,
        "accounts": used_accounts,
    }
    return rows, stats


def render_html(rows: list[dict], stats: dict, keywords, aliases) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    span = ("最近 %d 天" % stats["days"]) if stats["days"] else "全部历史"
    chips = "".join(
        '<span class="chip" data-kw="%s">%s<span class="n">%d</span></span>'
        % (html.escape(k), html.escape(k), stats["per_kw"].get(k, 0))
        for k in keywords
    )
    cards = [
        ("命中消息", stats["rows"]),
        ("重复转发", max(0, stats.get("raw_rows", stats["rows"]) - stats["rows"])),
        ("涉及会话", stats["sessions"]),
        ("扫描消息", stats["scanned"]),
    ]
    card_html = "".join(
        '<div class="card"><div class="k">%s</div><div class="v">%s</div></div>'
        % (html.escape(k), f"{v:,}") for k, v in cards
    )
    top_html = "".join(
        '<div class="card"><div class="k">%s</div><div class="v" style="font-size:16px">%d 条</div></div>'
        % (html.escape(name), n) for name, n in stats["top"]
    ) or '<div class="k">暂无</div>'

    items = []
    for r in rows:
        kw_attr = ",".join(r["hits"])
        text_attr = html.escape(
            (" ".join([r["title"], r["sender"], r["body"], " ".join(r["hits"])])).lower(),
            quote=True,
        )
        tags = "".join('<span class="tag">%s</span>' % html.escape(h) for h in r["hits"])
        sender = ('<span class="sender">%s</span>' % html.escape(r["sender"])) if r["sender"] else ""
        repeat = ('<span class="tag" style="border-color:#D8DCE2;background:#F3F4F6;color:#4B5563">'
                  '重复 %d 次</span>' % r["repeat"]) if r.get("repeat", 1) > 1 else ""
        shown = r["body"]
        found = find_hits(shown, keywords, aliases)
        if len(shown) > 1400:
            shown = snippet_around(shown, found[0], 1200) if found else (shown[:1400] + "…")
        items.append(
            '<div class="item" data-kw="%s" data-text="%s">'
            '<div class="head"><span class="sess">%s</span>%s<span class="time">%s</span></div>'
            '<div class="body">%s</div>'
            '<div class="hits">%s%s</div></div>'
            % (
                html.escape(kw_attr, quote=True), text_attr,
                html.escape(r["title"]), sender, fmt_ts(r["ts"]),
                highlight_html(shown, keywords, aliases), tags, repeat,
            )
        )
    body = "".join(items) if items else (
        '<div class="empty">这段范围内没有命中「%s」的消息。<br>'
        '可以试试把范围放宽（--days 90），或者把关键词改得更短。</div>' % "、".join(keywords)
    )
    return """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>微信关键词命中 · %(span)s</title>
<style>%(css)s</style></head>
<body><div class="wrap">
<h1>微信关键词命中</h1>
<div class="sub">关键词：<b>%(kws)s</b> · 范围：%(span)s · 生成于 %(now)s</div>
<div class="cards">%(cards)s</div>
<div class="cards">%(top)s</div>
<div class="chips">%(chips)s</div>
<div class="toolbar"><input id="q" placeholder="搜索群名 / 发送者 / 正文…">
<span class="count" id="shown"></span></div>
%(body)s
<footer>数据来自本机微信数据库的只读解析，未上传、未修改任何聊天记录。刷新方式：双击桌面「微信关键词筛选.bat」。</footer>
</div><script>%(js)s</script></body></html>
""" % dict(
        span=html.escape(span), kws=html.escape("、".join(keywords)), now=now,
        cards=card_html, top=top_html, chips=chips, body=body, css=CARD_CSS, js=JS,
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description="微信历史消息关键词筛选")
    ap.add_argument("--days", type=int, default=30, help="最近多少天，0=全部")
    ap.add_argument("--account", action="append", help="只扫指定账号目录名，可多次")
    ap.add_argument("--out", help="输出 html 路径（默认桌面）")
    ap.add_argument("--open", action="store_true", help="生成后打开")
    args = ap.parse_args(argv)

    cfg = load_config()
    keywords = [k for k in (cfg.get("keywords") or DEFAULT_KEYWORDS) if str(k).strip()]
    aliases = cfg.get("keyword_aliases") or DEFAULT_ALIASES
    print("关键词：%s" % "、".join(keywords))
    t0 = time.time()
    rows, stats = collect(keywords, aliases, args.days, args.account)
    html_text = render_html(rows, stats, keywords, aliases)
    out = Path(args.out) if args.out else (DESKTOP / "微信关键词命中.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_text, encoding="utf-8")
    print("命中 %d 条 / 扫描 %d 条 / 用时 %.1fs" % (stats["rows"], stats["scanned"], time.time() - t0))
    print("报告：%s" % out)
    if args.open:
        try:
            os.startfile(str(out))
        except Exception as exc:
            print("打开失败：%s" % exc)
    return 0


if __name__ == "__main__":
    sys.exit(main())

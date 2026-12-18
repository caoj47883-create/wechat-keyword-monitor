"""微信历史消息查询（只读数据库）

用法：
  python query.py list [--limit 40]
  python query.py chat <名字/wxid> [-n 30] [--days 7] [-k 关键词]
  python query.py search <关键词> [-n 30] [--days 7]
  python query.py events [-n 30] [-k 关键词]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from wxdb.db import WeChatDB, auto_detect_db_dir, list_accounts  # noqa: E402

DB_DIR = os.environ.get("WECHAT_DB_DIR") or auto_detect_db_dir() or ""
EVENT_LOG = BASE / "messages.jsonl"


def connect(account=None) -> WeChatDB:
    if not account:
        accts = list_accounts(DB_DIR)
        account = max(accts, key=lambda a: a.get("last_activity") or 0)["account"] if accts else None
    return WeChatDB(db_dir=DB_DIR, account=account)


def fmt_time(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%m-%d %H:%M")
    except Exception:
        return "?"


def short(t: str, n: int) -> str:
    t = (t or "").replace("\n", " / ")
    return t if len(t) <= n else t[:n] + "…"


def cmd_list(db: WeChatDB, args):
    sessions = db.get_sessions(limit=args.limit)
    print("%-28s %-24s %6s  %s" % ("会话ID", "名称", "未读", "最近消息"))
    for s in sessions:
        u = s.get("username") or ""
        name = ""
        try:
            name = db.get_nickname(u) or ""
        except Exception:
            pass
        print("%-28s %-24s %6s  %s" % (
            short(u, 28), short(name or u, 24), s.get("unread"),
            fmt_time(s.get("last_time")) + " " + short(s.get("summary") or "", 42)))


def resolve(db: WeChatDB, key: str) -> list[str]:
    key_l = key.lower()
    names: list[str] = []
    sessions = db.get_sessions(limit=500)
    try:
        for c in db.search_contact(key) or []:
            u = c.get("username") or c.get("wxid") or c.get("user")
            if u:
                names.append(u)
    except Exception:
        pass
    for s in sessions:
        u = s.get("username") or ""
        if not u:
            continue
        if u == key:
            names.insert(0, u)
            continue
        try:
            n = db.get_nickname(u) or ""
        except Exception:
            n = ""
        if key_l in (n or "").lower() and u not in names:
            names.append(u)
    # 去重保持顺序
    seen, out = set(), []
    for n in names:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def print_msgs(db: WeChatDB, user: str, msgs: list[dict], is_group: bool, args):
    title = ""
    try:
        title = db.get_nickname(user) or user
    except Exception:
        title = user
    print("=== %s (%s) ===" % (title, user))
    if not msgs:
        print("（无消息）")
        return
    for m in reversed(msgs):
        who = ""
        if is_group:
            sender = m.get("sender_username") or ""
            try:
                who = (db.get_nickname(sender) if sender else "") or sender
            except Exception:
                who = sender
            who = who or "?"
            who += ": "
        body = m.get("content") if isinstance(m.get("content"), str) else str(m.get("content"))
        body = (body or "").replace("\x00", "")
        if is_group and body.startswith(sender + ":\n"):
            body = body[len(sender) + 2:]
        body = body.replace("\n", " / ")
        if args.keyword and args.keyword not in body:
            continue
        print("%s  %s%s" % (fmt_time(m.get("create_time")), who, short(body, 300)))


def cmd_chat(db: WeChatDB, args):
    users = resolve(db, args.target)
    if not users:
        print("没有找到会话：%s" % args.target)
        return 1
    user = users[0]
    if len(users) > 1:
        print("匹配到多个，使用第一个：%s（其余：%s）" % (user, ", ".join(users[1:5])))
    fetch = max(args.limit * 6, 200)
    msgs = db.get_messages(user, limit=fetch)
    cutoff = time.time() - args.days * 86400 if args.days else 0
    picked = [m for m in msgs if int(m.get("create_time") or 0) >= cutoff]
    picked = picked[: fetch]
    picked.reverse()
    picked = picked[-args.limit:] if args.limit else picked
    print_msgs(db, user, picked, user.endswith("@chatroom"), args)
    return 0


def cmd_search(db: WeChatDB, args):
    cutoff = time.time() - args.days * 86400 if args.days else 0
    sessions = sorted(db.get_sessions(limit=300), key=lambda s: int(s.get("last_time") or 0), reverse=True)
    hits = 0
    for s in sessions[:60]:
        u = s.get("username") or ""
        if not u:
            continue
        try:
            msgs = db.get_messages(u, limit=400)
        except Exception:
            continue
        matched = [m for m in msgs
                   if int(m.get("create_time") or 0) >= cutoff
                   and args.keyword in str(m.get("content") or "")]
        if matched:
            hits += len(matched)
            print_msgs(db, u, matched[:args.limit], u.endswith("@chatroom"), args)
            print()
        if hits >= args.limit * 5:
            break
    if not hits:
        print("没有匹配到：%s" % args.keyword)
    return 0


def cmd_events(args):
    if not EVENT_LOG.exists():
        print("还没有提醒记录")
        return 0
    lines = EVENT_LOG.read_text(encoding="utf-8").splitlines()
    picked = []
    for ln in reversed(lines):
        try:
            rec = json.loads(ln)
        except Exception:
            continue
        if args.keyword and args.keyword not in json.dumps(rec, ensure_ascii=False):
            continue
        picked.append(rec)
        if len(picked) >= args.limit:
            break
    for rec in reversed(picked):
        who = rec.get("sender") or ""
        print("%s  [%s] %s%s" % (rec.get("msg_time"), rec.get("session_name"),
                                 (who + ": ") if who else "", short(rec.get("body") or "", 200)))
    print("\n共 %d 条（来源 %s）" % (len(picked), EVENT_LOG))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="微信历史消息查询")
    ap.add_argument("--account", help="指定账号目录名")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="会话列表")
    p.add_argument("--limit", type=int, default=40)

    p = sub.add_parser("chat", help="查看某会话历史")
    p.add_argument("target")
    p.add_argument("-n", "--limit", type=int, default=30)
    p.add_argument("--days", type=float, default=0)
    p.add_argument("-k", "--keyword", default="")

    p = sub.add_parser("search", help="跨会话搜索关键词")
    p.add_argument("keyword")
    p.add_argument("-n", "--limit", type=int, default=20)
    p.add_argument("--days", type=float, default=7)

    p = sub.add_parser("events", help="查看提醒事件日志")
    p.add_argument("-n", "--limit", type=int, default=30)
    p.add_argument("-k", "--keyword", default="")

    args = ap.parse_args(argv)
    if args.cmd == "events":
        return cmd_events(args)

    db = connect(args.account)
    if args.cmd == "list":
        cmd_list(db, args)
        return 0
    if args.cmd == "chat":
        return cmd_chat(db, args)
    if args.cmd == "search":
        return cmd_search(db, args)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)

"""微信新消息桌面提醒（数据库直读版，适配 Weixin 4.2.x）

- 数据来源：本地加密数据库 + WAL，只读，不注入微信进程、不改动数据
- 提醒方式：右下角桌面弹窗 + 提示音；同一会话连发合并为一个弹窗（显示 ×N）
- 事件同时落盘到 messages.jsonl，便于回溯
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from wxdb.db import WeChatDB, auto_detect_db_dir, list_accounts  # noqa: E402
from keywords import (  # noqa: E402
    DEFAULT_ALIASES as KW_ALIASES,
    DEFAULT_KEYWORDS as KW_DEFAULT,
    find_hits,
)

DB_DIR = os.environ.get("WECHAT_DB_DIR") or auto_detect_db_dir() or ""
STATE_FILE = BASE / "state.json"
EVENT_LOG = BASE / "messages.jsonl"
ERR_LOG = BASE / "monitor-error.log"
POLL_SECONDS = 2.0
DEEP_SWEEP_EVERY = 5          # 每 5 次轮询补扫一次最近会话
DEEP_SWEEP_USERS = 25
RECENT_WINDOW = 3 * 86400     # 补扫只覆盖最近 3 天有动静的会话

TEXT_MAX = 240
BASE_WIDTH = 380
POPUP_LIFE_MS = 9000
MAX_POPUPS = 4
SOUND_FILE = r"C:\Windows\Media\Windows Notify Messaging.wav"

ACCENTS = {"群聊": "#2F7DE1", "私聊": "#26A65B", "系统": "#8A8F98"}
HIT_ACCENT = "#E8833A"

CONFIG_FILE = BASE / "config.json"
DEFAULT_CONFIG = {
    "poll_seconds": POLL_SECONDS,
    "sound": True,
    "max_popups": MAX_POPUPS,
    "popup_life_ms": POPUP_LIFE_MS,
    "text_max": TEXT_MAX,
    "mute_users": [],
    "mute_groups": [],
    "mute_keywords": [],
    "show_system": False,
    # 关键词筛选：only_keywords=True 时群聊只弹命中关键词的消息，
    # 私聊默认始终提醒（有人直接找你，不该被过滤掉）
    "keywords": list(KW_DEFAULT),
    "keyword_aliases": dict(KW_ALIASES),
    "only_keywords": True,
    "private_always": True,
    "hit_popup_life_ms": 15000,
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        for k, v in raw.items():
            if not str(k).startswith("_") and k in cfg:
                cfg[k] = v
    except FileNotFoundError:
        pass
    except Exception:
        log_error("config", traceback.format_exc())
    return cfg

_GROUP_PREFIX = re.compile(r"^([A-Za-z0-9_\-]+):\n")


# ---------------------------------------------------------------- 内容美化
def _tag(xml: str, name: str) -> str:
    m = re.search(r"<%s>(.*?)</%s>" % (name, name), xml, re.S)
    return (m.group(1).strip() if m else "")


def _attr(xml: str, name: str) -> str:
    m = re.search(r'%s="([^"]*)"' % name, xml)
    return m.group(1) if m else ""


_APPMSG_KIND = {
    "4": "链接", "5": "链接", "6": "文件", "17": "位置", "19": "聊天记录",
    "33": "小程序", "36": "小程序", "49": "卡片", "51": "视频号", "52": "视频号",
    "57": "回复", "62": "拍一拍", "63": "直播", "74": "文件", "87": "群公告",
    "115": "直播", "2000": "转账", "2001": "红包",
}


def summarize(text: str, mtype: str) -> str:
    """把 XML 正文压成一句人能看懂的摘要"""
    if not text:
        return "[%s]" % mtype
    s = text.strip("\x00").strip()
    if not s.startswith("<"):
        return s
    if "<img" in s[:300]:
        return "[图片]"
    if "<voicemsg" in s:
        try:
            sec = round(int(_attr(s, "voicelength")) / 1000)
            return "[语音 %ds]" % sec if sec else "[语音]"
        except (TypeError, ValueError):
            return "[语音]"
    if "<videomsg" in s:
        return "[视频]"
    if "<emoji" in s:
        return "[表情]"
    if "<location" in s:
        label = _attr(s, "label") or _attr(s, "poiname")
        return "[位置] %s" % label if label else "[位置]"
    if "<wcpayinfo" in s:
        return "[转账/红包]"
    if "<appmsg" in s:
        atype = _tag(s, "type")
        kind = _APPMSG_KIND.get(atype, "卡片")
        if atype == "62":
            return "拍了拍"
        title = _tag(s, "title")
        if title:
            return "[%s] %s" % (kind, title)
        if kind == "文件":
            return "[文件] %s" % _attr(s, "title")
        return "[%s]" % kind
    if "<sysmsg" in s:
        return "[系统消息]"
    return "[%s]" % mtype


def render_message(msg: dict, session_is_group: bool) -> tuple[str, str]:
    """-> (发送者 wxid, 正文摘要)"""
    sender = msg.get("sender_username") or ""
    body = msg.get("content") or ""
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")
    body = body.replace("\x00", "").strip()

    if session_is_group:
        m = _GROUP_PREFIX.match(body)
        if m:
            if not sender:
                sender = m.group(1)
            body = body[m.end():]
    body = summarize(body, str(msg.get("type") or ""))

    if msg.get("sender_id") and not sender:
        sender = "uid:%s" % msg["sender_id"]
    return sender, body


def snippet_around(text: str, hit: dict, width: int = 220) -> str:
    """以命中词为中心截一段，避免长消息里关键词沉在几百字之后看不见"""
    start = max(0, int(hit["start"]) - 50)
    end = min(len(text), start + width)
    if end - start < width:
        start = max(0, end - width)
    pre = "…" if start > 0 else ""
    post = "…" if end < len(text) else ""
    return pre + text[start:end] + post


def clean_text(t: str, limit: int = TEXT_MAX) -> str:
    t = re.sub(r"\s*\n\s*", " / ", t)
    t = re.sub(r"[ \t]{2,}", " ", t).strip()
    if len(t) > limit:
        t = t[:limit] + "…"
    return t


# ---------------------------------------------------------------- 状态持久化
class State:
    def __init__(self, path: Path):
        self.path = path
        self.sessions: dict[str, dict] = {}
        self.lock = threading.Lock()
        self._load()

    def _load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.sessions = raw.get("sessions", {}) or {}
        except Exception:
            self.sessions = {}

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        with self.lock:
            data = {"version": 1, "sessions": self.sessions,
                    "updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)

    def get(self, user: str):
        s = self.sessions.get(user)
        if not s:
            return None
        return int(s.get("seq", 0)), int(s.get("local_id", 0)), int(s.get("last_time", 0))

    def mark(self, user: str, seq: int, local_id: int, last_time: int, display: str = ""):
        with self.lock:
            cur = self.sessions.get(user) or {}
            if seq < int(cur.get("seq", 0)):
                return
            self.sessions[user] = {
                "seq": int(seq),
                "local_id": int(local_id),
                "last_time": int(last_time),
                "display": display or cur.get("display", ""),
            }

    def baseline(self, user: str, last_time: int, display: str = ""):
        if user in self.sessions:
            return
        # baseline 时把这一秒视为整毫秒都已读，避免把历史消息当新消息
        self.sessions[user] = {
            "seq": int(last_time) * 1000,
            "local_id": 10 ** 9,
            "last_time": int(last_time),
            "display": display,
        }


# ---------------------------------------------------------------- 弹窗 UI
class Popup:
    def __init__(self, ui: "PopupUI", item: dict):
        tk = ui.tk
        self.ui = ui
        self.tk = tk
        self.user = item["user"]
        self.count = 1
        self.body_text = item.get("body", "")
        self.closed = False
        self.life = int(item.get("life_ms") or ui.life_ms)
        has_hit = bool(item.get("hits"))
        accent = HIT_ACCENT if has_hit else ACCENTS.get(item.get("kind"), "#2F7DE1")
        s = ui.scale

        self.win = tk.Toplevel(ui.root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        try:
            self.win.attributes("-alpha", 0.97)
        except Exception:
            pass
        self.win.configure(bg="#F2F3F5")

        outer = tk.Frame(self.win, bg="#F2F3F5", highlightthickness=1,
                         highlightbackground="#D5D8DE")
        outer.pack(fill="both", expand=True)
        tk.Frame(outer, bg=accent, width=int(5 * s)).pack(side="left", fill="y")
        inner = tk.Frame(outer, bg="#F2F3F5", padx=int(12 * s), pady=int(9 * s))
        inner.pack(side="left", fill="both", expand=True)

        head = tk.Frame(inner, bg="#F2F3F5")
        head.pack(fill="x")
        self.title_lbl = tk.Label(head, text="", bg="#F2F3F5", fg="#111418",
                                  font=("Microsoft YaHei UI", int(11 * s), "bold"), anchor="w")
        self.title_lbl.pack(side="left")
        self.count_lbl = tk.Label(head, text="", bg="#F2F3F5", fg=accent,
                                  font=("Microsoft YaHei UI", int(9 * s), "bold"))
        self.count_lbl.pack(side="left", padx=(6, 0))
        self.time_lbl = tk.Label(head, text="", bg="#F2F3F5", fg="#8A8F98",
                                 font=("Microsoft YaHei UI", int(8 * s)), anchor="e")
        self.time_lbl.pack(side="right")

        self.sender_lbl = tk.Label(inner, text="", bg="#F2F3F5", fg="#5A6472",
                                   font=("Microsoft YaHei UI", int(9 * s)), anchor="w")

        self.hit_lbl = tk.Label(inner, text="", bg="#FDF1E3", fg="#B45309",
                                font=("Microsoft YaHei UI", int(9 * s), "bold"),
                                anchor="w", padx=int(6 * s), pady=int(1 * s))

        self.body_lbl = tk.Label(inner, text="", bg="#F2F3F5", fg="#1F2328",
                                 font=("Microsoft YaHei UI", int(10 * s)), anchor="w",
                                 justify="left", wraplength=int((BASE_WIDTH - 52) * s))

        for wdg in (self.win, outer, inner, head, self.title_lbl, self.sender_lbl,
                    self.hit_lbl, self.body_lbl):
            wdg.bind("<Button-1>", lambda _e: self.close())
        self.win.bind("<Enter>", self._on_enter)
        self.win.bind("<Leave>", self._on_leave)
        self._paused = False
        self._timer = None
        self.update(item, first=True)

    # --- 内容
    def update(self, item: dict, first: bool = False):
        self.title_lbl.config(text=item.get("title", ""))
        self.time_lbl.config(text=item.get("time", ""))
        if item.get("body"):
            self.body_text = item["body"]
        hits = item.get("hits") or []
        sender = item.get("sender", "")
        s = self.ui.scale
        for wdg in (self.sender_lbl, self.hit_lbl, self.body_lbl):
            wdg.pack_forget()
        if sender:
            self.sender_lbl.config(text=sender)
            self.sender_lbl.pack(fill="x", pady=(int(3 * s), 0))
        if hits:
            self.hit_lbl.config(text="命中关键词  " + " · ".join(hits))
            self.hit_lbl.pack(fill="x", pady=(int(4 * s), 0))
        self.body_lbl.config(text=self.body_text)
        self.body_lbl.pack(fill="x", pady=(int(4 * s), 0))
        self.count_lbl.config(text=("×%d" % self.count) if self.count > 1 else "")
        self.layout(first=first)

    def layout(self, first: bool = False):
        s = self.ui.scale
        self.win.update_idletasks()
        h = self.win.winfo_reqheight()
        w = int(BASE_WIDTH * s)
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        x = sw - w - int(16 * s)
        y = sh - int(72 * s) - h
        for other in self.ui.others(self):
            try:
                oy = other.win.winfo_y()
                if oy + other.win.winfo_height() > y - int(6 * s):
                    y = oy - int(8 * s) - h
            except Exception:
                pass
        if y < int(40 * s):
            y = int(40 * s)
        self.x, self.y, self.w, self.h = x, y, w, h
        self.win.geometry("%dx%d+%d+%d" % (w, h, x, y))
        # 文字换行后实际高度可能比首次请求高一点，延时自校正一次
        self.win.after(60, self._refit)
        self.arm()

    def _refit(self):
        if self.closed:
            return
        try:
            self.win.update_idletasks()
            need = self.win.winfo_reqheight()
        except Exception:
            return
        if need > self.h + 2:
            self.h = need
            self.win.geometry("%dx%d+%d+%d" % (self.w, self.h, self.x, self.y - (need - self.h)))

    def _on_enter(self, _e):
        self._paused = True

    def _on_leave(self, _e):
        self._paused = False
        self.arm()

    def arm(self):
        if self.closed:
            return
        if self._timer:
            try:
                self.win.after_cancel(self._timer)
            except Exception:
                pass
        if not self._paused:
            self._timer = self.win.after(self.life, self.close)

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self._timer:
            try:
                self.win.after_cancel(self._timer)
            except Exception:
                pass
        try:
            self.win.destroy()
        except Exception:
            pass
        self.ui.forget(self)

    def alive(self) -> bool:
        try:
            return (not self.closed) and bool(self.win.winfo_exists())
        except Exception:
            return False


class PopupUI:
    def __init__(self, sound: bool = True, life_ms: int = POPUP_LIFE_MS,
                 max_popups: int = MAX_POPUPS):
        import tkinter as tk
        self.life_ms = int(life_ms)
        self.max_popups = int(max_popups)
        self.tk = tk
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("微信消息提醒")
        try:
            self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        except Exception:
            self.scale = 1.0
        self.q: queue.Queue = queue.Queue()
        self.popups: list[Popup] = []
        self.sound = sound
        self.root.after(120, self._drain)

    def others(self, me: Popup):
        return [p for p in self.popups if p is not me and p.alive()]

    def forget(self, p: Popup):
        if p in self.popups:
            self.popups.remove(p)

    def push(self, item: dict):
        self.q.put(item)

    def _drain(self):
        while True:
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self._show(item)
            except Exception:
                log_error("popup", traceback.format_exc())
        self.root.after(120, self._drain)

    def _play_sound(self):
        if not self.sound:
            return
        try:
            import winsound
            if os.path.exists(SOUND_FILE):
                winsound.PlaySound(SOUND_FILE, winsound.SND_FILENAME | winsound.SND_ASYNC)
            else:
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            pass

    def _show(self, item: dict):
        for p in self.popups:
            if p.user == item["user"] and p.alive():
                p.count += 1
                p.update(item)
                self._play_sound()
                return
        live = [p for p in self.popups if p.alive()]
        self.popups = live
        while len(live) >= self.max_popups:
            old = live.pop(0)
            old.close()
        p = Popup(self, item)
        self.popups.append(p)
        self._play_sound()

    def run(self):
        self.root.mainloop()


# ---------------------------------------------------------------- 日志
def log_error(where: str, text: str):
    try:
        with ERR_LOG.open("a", encoding="utf-8") as f:
            f.write("[%s] %s\n%s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), where, text))
    except Exception:
        pass


def log_event(item: dict, msg: dict):
    try:
        rec = {
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "msg_time": datetime.fromtimestamp(int(msg.get("create_time") or 0)).strftime("%Y-%m-%d %H:%M:%S"),
            "session": item["user"],
            "session_name": item["title"],
            "kind": item["kind"],
            "sender": item.get("sender_display", ""),
            "type": msg.get("type"),
            "body": item["body"],
            "hits": item.get("hits") or [],
            "sort_seq": msg.get("sort_seq"),
            "local_id": msg.get("local_id"),
        }
        with EVENT_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------- 监控核心
class Monitor:
    def __init__(self, ui, state: State, account: str | None = None, cfg: dict | None = None):
        self.ui = ui
        self.state = state
        self.account = account
        self.cfg = cfg or dict(DEFAULT_CONFIG)
        self.muted = set(self.cfg.get("mute_users") or []) | set(self.cfg.get("mute_groups") or [])
        self.mute_keywords = [k for k in (self.cfg.get("mute_keywords") or []) if k]
        self.keywords = [k for k in (self.cfg.get("keywords") or KW_DEFAULT) if str(k).strip()]
        self.aliases = self.cfg.get("keyword_aliases") or KW_ALIASES
        self.only_keywords = bool(self.cfg.get("only_keywords", True))
        self.private_always = bool(self.cfg.get("private_always", True))
        self.db: WeChatDB | None = None
        self.self_wxid = ""
        self.nick_cache: dict[str, str] = {}
        self.stop = threading.Event()

    def connect(self):
        accounts = list_accounts(DB_DIR)
        if not accounts:
            raise RuntimeError("未找到微信账号目录：%s" % DB_DIR)
        if not self.account:
            self.account = max(accounts, key=lambda a: a.get("last_activity") or 0)["account"]
        self.db = WeChatDB(db_dir=DB_DIR, account=self.account)
        me = self.db.get_self_info() or {}
        self.self_wxid = me.get("username") or ""
        name = me.get("nick_name") or self.self_wxid
        print("[%s] 已连接账号 %s (%s)" % (datetime.now().strftime("%H:%M:%S"), name, self.account), flush=True)

    def display_name(self, user: str) -> str:
        if user in self.nick_cache:
            return self.nick_cache[user]
        name = ""
        try:
            name = self.db.get_nickname(user) or ""
        except Exception:
            name = ""
        name = name or user
        self.nick_cache[user] = name
        return name

    def _catchup(self, user: str, session: dict, notify: bool = True) -> int:
        st = self.state.get(user)
        if st is None:
            self.state.baseline(user, int(session.get("last_time") or 0), self.display_name(user))
            return 0
        seq, local_id, last_time = st
        try:
            msgs = self.db.get_new_messages(user, since_seq=max(0, seq - 1), limit=200)
        except Exception:
            log_error("get_new_messages %s" % user, traceback.format_exc())
            return 0
        is_group = user.endswith("@chatroom")
        fresh = [m for m in msgs if (int(m["sort_seq"]), int(m["local_id"])) > (seq, local_id)]
        fresh.sort(key=lambda m: (int(m["sort_seq"]), int(m["local_id"])))
        title = self.display_name(user)
        kind = "群聊" if is_group else "私聊"
        sent = 0
        for m in fresh:
            sender, body = render_message(m, is_group)
            sdisp = self.display_name(sender) if is_group and sender else ""
            found = find_hits(body, self.keywords, self.aliases)
            hits: list[str] = []
            for f in found:
                if f["kw"] not in hits:
                    hits.append(f["kw"])
            body_disp = clean_text(body, int(self.cfg.get("text_max") or TEXT_MAX))
            if found:
                body_disp = clean_text(snippet_around(body, found[0]), int(self.cfg.get("text_max") or TEXT_MAX))
            item = {
                "user": user,
                "title": title,
                "kind": kind,
                "sender": ("%s：" % sdisp) if (is_group and sdisp) else "",
                "sender_display": sdisp,
                "text": body,
                "body": body_disp,
                "time": datetime.fromtimestamp(int(m.get("create_time") or 0)).strftime("%m-%d %H:%M:%S"),
                "hits": hits,
                "life_ms": int(self.cfg.get("hit_popup_life_ms") or 15000) if hits else 0,
            }
            own = (m.get("sender_username") == self.self_wxid)
            log_event(item, m)
            blocked = user in self.muted or any(k in body for k in self.mute_keywords)
            noisy = body == "拍了拍" or (m.get("type") == "系统消息" and not self.cfg.get("show_system"))
            # 关键词筛选：群聊只在命中时提醒；私聊默认始终提醒
            wanted = (not self.only_keywords) or bool(hits) or (self.private_always and not is_group)
            if notify and wanted and not own and not blocked and not noisy:
                self.ui.push(item)
                sent += 1
            self.state.mark(user, int(m["sort_seq"]), int(m["local_id"]),
                            int(m.get("create_time") or 0), title)
        if not fresh:
            self.state.mark(user, seq, local_id, int(session.get("last_time") or last_time), title)
        return sent

    def poll_once(self, tick: int) -> int:
        sessions = self.db.get_sessions(limit=500)
        sent = 0

        # 快速路径：会话摘要时间前进 → 拉取该会话新消息
        for s in sessions:
            user = s.get("username")
            if not user:
                continue
            st = self.state.get(user)
            if st is None:
                self.state.baseline(user, int(s.get("last_time") or 0), self.display_name(user))
                continue
            if int(s.get("last_time") or 0) > st[2]:
                sent += self._catchup(user, s)

        # 补扫：避免 session.db 摘要滞后导致漏消息
        if tick % DEEP_SWEEP_EVERY == 0:
            now = time.time()
            recent = sorted(
                (s for s in sessions
                 if now - int(s.get("last_time") or 0) < RECENT_WINDOW),
                key=lambda s: int(s.get("last_time") or 0), reverse=True,
            )[:DEEP_SWEEP_USERS]
            for s in recent:
                user = s.get("username")
                if user:
                    sent += self._catchup(user, s)

        self.state.save()
        return sent

    def run(self):
        while not self.stop.is_set() and self.db is None:
            try:
                self.connect()
            except Exception:
                log_error("connect", traceback.format_exc())
                print("[%s] 连接微信数据库失败，5 秒后重试" % datetime.now().strftime("%H:%M:%S"), flush=True)
                self.stop.wait(5)
        if self.db is None:
            return
        tick = 0
        while not self.stop.is_set():
            tick += 1
            try:
                self.poll_once(tick)
            except Exception:
                log_error("poll", traceback.format_exc())
                print("[%s] 读取失败，5 秒后重连：%s" % (
                    datetime.now().strftime("%H:%M:%S"),
                    traceback.format_exc().splitlines()[-1]), flush=True)
                time.sleep(5)
                try:
                    self.connect()
                except Exception:
                    log_error("reconnect", traceback.format_exc())
            self.stop.wait(POLL_SECONDS)


# ---------------------------------------------------------------- 入口
def demo(ui):
    """--test：用样例消息验证弹窗外观"""
    now = datetime.now().strftime("%m-%d %H:%M:%S")
    samples = [
        {"user": "1000000@chatroom", "title": "示例家教群", "kind": "群聊",
         "sender": "示例家长：", "sender_display": "示例家长",
         "body": "订单：DEMO01 / 【地址】：示例地址 / 【学科】：语文 / 【学员】：初一 / 【要求】：示例", "time": now},
        {"user": "wxid_demo", "title": "示例联系人", "kind": "私聊", "sender": "",
         "body": "示例私聊消息", "time": now},
        {"user": "wxid_demo2", "title": "示例群聊二", "kind": "群聊", "sender": "示例成员：",
         "sender_display": "示例成员", "body": "[图片]", "time": now},
    ]
    for s in samples:
        found = find_hits(s["body"], KW_DEFAULT, KW_ALIASES)
        s["hits"] = []
        for f in found:
            if f["kw"] not in s["hits"]:
                s["hits"].append(f["kw"])
        if s["hits"]:
            s["life_ms"] = 15000
    for i, s in enumerate(samples):
        ui.root.after(500 + i * 800, lambda it=s: ui.push(it))
    ui.root.after(3000, lambda: ui.push(samples[1]))
    ui.root.after(14000, ui.root.destroy)


def acquire_single_instance() -> bool:
    """同一时间只允许一个提醒进程，避免开机任务和手动启动重复弹窗"""
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel32.CreateMutexW(None, False, "Local\\WxMonitorSingleton")
        if not handle:
            return True
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return False
        globals()["_MUTEX_HANDLE"] = handle
        return True
    except Exception:
        return True


def main(argv=None):
    ap = argparse.ArgumentParser(description="微信新消息桌面提醒")
    ap.add_argument("--account", help="指定账号目录名（默认最近活跃）")
    ap.add_argument("--no-sound", action="store_true", help="静音")
    ap.add_argument("--test", action="store_true", help="弹窗自测")
    ap.add_argument("--once", action="store_true", help="只轮询一次并打印统计")
    args = ap.parse_args(argv)

    if "--test" not in sys.argv and "--once" not in sys.argv:
        if not acquire_single_instance():
            print("提醒程序已在运行，本次退出")
            return 0

    cfg = load_config()
    state = State(STATE_FILE)
    ui = PopupUI(sound=(not args.no_sound) and bool(cfg.get("sound", True)),
                 life_ms=int(cfg.get("popup_life_ms") or POPUP_LIFE_MS),
                 max_popups=int(cfg.get("max_popups") or MAX_POPUPS))

    if args.test:
        demo(ui)
        ui.run()
        return 0

    mon = Monitor(ui, state, account=args.account, cfg=cfg)
    if args.once:
        mon.connect()
        n = mon.poll_once(1)
        print("本次新消息：%d 条（事件日志 %s）" % (n, EVENT_LOG))
        return 0

    th = threading.Thread(target=mon.run, name="wx-poll", daemon=True)
    th.start()
    try:
        ui.run()
    finally:
        mon.stop.set()
        state.save()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)

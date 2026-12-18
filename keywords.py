"""关键词匹配：monitor.py（实时弹窗）与 scan.py（历史筛选）共用。

匹配规则：
- 关键词本身 + 别名列表里的写法都算命中（如「道法」也认「道德与法治」）；
- 返回命中区间，便于弹窗标记、HTML 报告里高亮；
- 一个词在一个关键词下只计一次（同一段文字重复出现多条时由调用方去重）。
"""

from __future__ import annotations

DEFAULT_KEYWORDS = ["文科", "语文", "历史", "道法", "政治", "地理"]

# 关键词 -> 额外认的写法（客户/家长常用不同叫法）
DEFAULT_ALIASES = {
    "文科": ["文科生", "文科类"],
    "语文": ["语文课", "语文学科"],
    "历史": ["历史课", "历史学科"],
    "道法": ["道德与法治", "道德法治", "道法课"],
    "政治": ["政治学", "政治课"],
    "地理": ["地理课", "地理学科"],
}

HIT_COLOR = "#D97706"


def _patterns(keyword: str, aliases: dict | None) -> list[str]:
    pats = [keyword]
    for extra in (aliases or {}).get(keyword) or []:
        extra = str(extra).strip()
        if extra and extra not in pats:
            pats.append(extra)
    # 长的先匹配，避免「政治」抢占「政治课」这类更具体的写法
    return sorted(pats, key=len, reverse=True)


def find_hits(text: str, keywords=None, aliases=None) -> list[dict]:
    """返回按位置排序的命中列表：[{kw, word, start, end}]，区间互不重叠。"""
    if not text:
        return []
    kws = [str(k).strip() for k in (keywords or DEFAULT_KEYWORDS) if str(k).strip()]
    spans: list[tuple[int, int, str, str]] = []
    for kw in kws:
        best = None
        for word in _patterns(kw, aliases):
            pos = text.find(word)
            if pos < 0:
                continue
            if best is None or pos < best[0]:
                best = (pos, word)
        if best:
            spans.append((best[0], best[0] + len(best[1]), kw, best[1]))
    # 去掉被更长命中覆盖的重叠区间
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    kept = []
    for s in spans:
        if any(not (s[1] <= k[0] or s[0] >= k[1]) for k in kept):
            continue
        kept.append(s)
    return [{"kw": kw, "word": word, "start": a, "end": b} for a, b, kw, word in kept]


def hit_keywords(text: str, keywords=None, aliases=None) -> list[str]:
    """命中的关键词（去重，保持出现顺序）。"""
    out: list[str] = []
    for h in find_hits(text, keywords, aliases):
        if h["kw"] not in out:
            out.append(h["kw"])
    return out


def highlight_html(text: str, keywords=None, aliases=None) -> str:
    """把 text 转义后，用 <mark> 包住命中词。"""
    import html as _html

    hits = find_hits(text, keywords, aliases)
    if not hits:
        return _html.escape(text)
    parts, cur = [], 0
    for h in hits:
        parts.append(_html.escape(text[cur:h["start"]]))
        parts.append("<mark>%s</mark>" % _html.escape(text[h["start"]:h["end"]]))
        cur = h["end"]
    parts.append(_html.escape(text[cur:]))
    return "".join(parts)

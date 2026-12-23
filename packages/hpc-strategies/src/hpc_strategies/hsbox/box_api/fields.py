"""从盒子 CEF 页面 ``innerText`` 里解析结构化字段（纯函数，便于单测）。

设计原则：

* **只解析文本，不碰网络/截图** —— 调用方拿到页面原文后调这里；
* 认不出的情况返回 ``None`` / 空值，绝不猜一个值出来（错值比没有更危险）；
* 每个解析器都对应一份真实 dump 的文本特征（见 ``tests/test_box_dom_fields.py``）。

实测来源（2026-11-10 只读 CDP dump，文件在 ``.tmp-boxapi/live/``）：

* ``client-jipaiqi/winrate-predict``: ``AI预估胜率`` / ``57.75%``；
* ``client-home``（首页）: ``青铜10``、``总体胜率 0%``、``5-0-5``；
* ``client-jipaiqi/ladder``: ``牌库剩余：24``、``手牌中：2``。
"""

from __future__ import annotations

import re

__all__ = [
    "parse_ai_win_rate",
    "parse_home_rank",
    "parse_home_stats",
    "parse_deck_counter",
    "parse_deck_cards",
    "parse_graveyard_cards",
    "RANK_TIERS",
]

RANK_TIERS = ("青铜", "白银", "黄金", "铂金", "钻石", "传说")

_RANK_LINE = re.compile(r"^(青铜|白银|黄金|铂金|钻石)\s*([1-9]\d*)$")
_LEGEND_LINE = re.compile(r"^传说\s*#?\s*([1-9]\d*)$")
_LEGEND_ANY = re.compile(r"传说\s*#?\s*([1-9]\d*)")
_PERCENT = re.compile(r"^(\d{1,3}(?:\.\d+)?)%$")
_AXIS = {"0%", "25%", "50%", "75%", "100%"}
_RECORD = re.compile(r"^\d{1,3}-\d{1,3}-\d{1,3}$")
_FORM = re.compile(r"^[胜负平]{3,}$")
_MODE_WORDS = ("标准", "狂野", "传统模式", "酒馆战棋", "竞技模式")


def _lines(text) -> list[str]:
    return [line.strip() for line in str(text or "").splitlines() if line.strip()]


def _percent(text) -> float | None:
    match = _PERCENT.match(str(text or "").strip())
    if not match:
        return None
    value = float(match.group(1))
    if 0.0 <= value <= 100.0:
        return value
    return None


def parse_ai_win_rate(text) -> float | None:
    """解析 ``winrate-predict`` 页的 AI 预估胜率（0-100 的浮点数，读不到 None）。

    页面结构（实测）：

        AI预估胜率
        57.75%
        <我方昵称>
        VS
        <对手昵称>
        ...
        0%
        25%
        50%
        75%
        100%

    只认「AI预估胜率」这一行后面紧跟的百分比，且跳过 0/25/50/75/100 的坐标轴刻度，
    避免把刻度当成读数。
    """
    lowered = str(text or "").lower()
    if "计算异常" in lowered or "error:" in lowered:
        return None
    lines = _lines(text)
    for index, line in enumerate(lines):
        low = line.lower()
        if "预估胜率" not in line and "ai胜率" not in low:
            continue
        inline = re.search(r"(\d{1,3}(?:\.\d+)?)%", line)
        if inline and 0.0 <= float(inline.group(1)) <= 100.0:
            return float(inline.group(1))
        for candidate in lines[index + 1:index + 4]:
            if candidate in _AXIS:
                break
            value = _percent(candidate)
            if value is not None:
                return value
        return None
    return None


def parse_home_rank(text) -> dict | None:
    """从盒子首页 DOM 解析当前段位。

    返回 ``{"mode", "rank", "tier", "level", "legend_number", "raw"}``；
    页面上没有段位行（未绑定账号 / 未加载）时返回 ``None``。

    * ``青铜10`` → tier=青铜, level=10；
    * ``传说`` + 名次：``传说1234`` / ``传说 #1234`` → legend_number=1234；
      只有 ``传说`` 时 legend_number=None（名次需盒子对局记录才有）。
    * ``mode`` 取段位行上方出现过的 ``标准`` / ``狂野``；但首页 DOM 的 innerText
      会把**两个页签都列出来**（不标 active），两个都出现时无法判断当前选中哪个，
      此时 ``mode`` 返回空串（宁缺勿错），由调用方按“未知模式”处理。
    """
    lines = _lines(text)
    seen_modes: list[str] = []
    for line in lines:
        if line in ("标准", "狂野"):
            if line not in seen_modes:
                seen_modes.append(line)
            continue
        mode = seen_modes[-1] if len(seen_modes) == 1 else ""
        match = _RANK_LINE.match(line)
        if match:
            tier, level = match.group(1), int(match.group(2))
            return {
                "mode": mode,
                "rank": line,
                "tier": tier,
                "level": level,
                "legend_number": None,
                "raw": line,
            }
        legend = _LEGEND_LINE.match(line)
        if legend:
            return {
                "mode": mode,
                "rank": line,
                "tier": "传说",
                "level": None,
                "legend_number": int(legend.group(1)),
                "raw": line,
            }
        if line == "传说":
            return {
                "mode": mode,
                "rank": line,
                "tier": "传说",
                "level": None,
                "legend_number": None,
                "raw": line,
            }
    return None


def parse_home_stats(text) -> dict:
    """从盒子首页解析个人战绩（拿不到就是空 dict）。

    实测结构：``总体胜率 0%`` / ``5-0-5`` / ``先手胜率 0%`` / ``2-0-2`` /
    ``后手胜率 0%`` / ``3-0-3`` / ``最近对局胜负走势`` + ``负负负负负胜``。
    ``5-0-5`` 的真实语义（胜-平-负？）未确认，原样返回 ``record``，不做换算。
    """
    lines = _lines(text)
    stats: dict = {}
    for index, line in enumerate(lines):
        label_map = {
            "总体胜率": "overall_win_rate",
            "先手胜率": "first_win_rate",
            "后手胜率": "second_win_rate",
        }
        key = label_map.get(line)
        if key is None:
            inline = line.replace("胜率", "|胜率").split("|")
            if len(inline) == 2 and "胜率" in line:
                head = line.split("胜率")[0].strip()
                key = label_map.get(head + "胜率")
        if key is None:
            continue
        for candidate in lines[index + 1:index + 4]:
            value = _percent(candidate)
            if value is not None:
                stats[key] = value
                break
            if _RECORD.match(candidate):
                stats["record"] = candidate
    for line in lines:
        if _RECORD.match(line):
            stats.setdefault("record", line)
        elif _FORM.match(line) and any(ch in line for ch in "胜负"):
            stats.setdefault("form", line)
    return stats


def parse_deck_counter(text) -> dict:
    """从 ``ladder`` 页解析记牌器摘要：牌库剩余 / 手牌数（拿不到为空 dict）。"""
    lines = _lines(text)
    result: dict = {}
    for line in lines:
        match = re.match(r"^牌库剩余[：:]\s*(\d{1,2})$", line)
        if match:
            result["deck_left"] = int(match.group(1))
            continue
        match = re.match(r"^手牌中[：:]\s*(\d{1,2})$", line)
        if match:
            result["hand"] = int(match.group(1))
    return result


_DIGITS_LINE = re.compile(r"^\d{1,2}$")
_DECK_STOP_PREFIXES = (
    "手牌中",
    "坟场",
    "墓地",
    "该功能由网易炉石盒子提供",
    "切换外置",
    "切换内嵌",
)
_GRAVEYARD_STOP_PREFIXES = (
    "牌库剩余",
    "手牌中",
    "该功能由网易炉石盒子提供",
    "切换外置",
    "切换内嵌",
)
_CARD_NAME_IGNORE = frozenset({
    "未知卡牌",
    "记牌器",
    "牌库",
    "坟场",
    "墓地",
})


def _is_digits_line(line: str) -> bool:
    return bool(_DIGITS_LINE.match(line))


def _parse_card_count_entries(section_lines: list[str]) -> dict[str, int]:
    """解析 ``<费用> / <卡名> / [张数]`` 序列，返回 ``{卡名: 张数}``。"""
    cards: dict[str, int] = {}
    idx = 0
    total = len(section_lines)
    while idx + 1 < total:
        cost_line = section_lines[idx]
        name_line = section_lines[idx + 1]
        if (not _is_digits_line(cost_line)
                or _is_digits_line(name_line)
                or name_line in _CARD_NAME_IGNORE
                or name_line.startswith("牌位")):
            idx += 1
            continue
        count = 1
        step = 2
        if idx + 2 < total and _is_digits_line(section_lines[idx + 2]):
            if idx + 3 >= total or _is_digits_line(section_lines[idx + 3]):
                count = max(1, int(section_lines[idx + 2]))
                step = 3
        cards[name_line] = cards.get(name_line, 0) + count
        idx += step
    return cards


def parse_deck_cards(text) -> dict[str, int]:
    """从 ``ladder`` 页解析牌库中剩余卡牌（``{卡名: 张数}``）。"""
    lines = _lines(text)
    start = None
    for idx, line in enumerate(lines):
        if re.match(r"^牌库剩余[：:]\s*\d{1,2}$", line):
            start = idx + 1
            break
    if start is None:
        return {}
    section: list[str] = []
    for line in lines[start:]:
        if any(line.startswith(prefix) for prefix in _DECK_STOP_PREFIXES):
            break
        section.append(line)
    return _parse_card_count_entries(section)


def parse_graveyard_cards(text) -> dict[str, int]:
    """从 ``ladder`` 页解析坟场/墓地卡牌（``{卡名: 张数}``，未切到坟场页签时返回空）。"""
    lines = _lines(text)
    start = None
    for idx, line in enumerate(lines):
        if re.match(r"^(?:坟场|墓地)(?:[：:]\s*\d{1,3})?$", line) or line in ("已死亡", "已使用"):
            # 顶部页签栏形如「牌库 / 坟场 / 牌库剩余：24」时，不能把牌库误当坟场。
            if idx + 1 < len(lines) and lines[idx + 1].startswith("牌库剩余"):
                continue
            start = idx + 1
            break
    if start is None:
        return {}
    section: list[str] = []
    for line in lines[start:]:
        if any(line.startswith(prefix) for prefix in _GRAVEYARD_STOP_PREFIXES):
            break
        section.append(line)
    return _parse_card_count_entries(section)


def parse_tracker_state_json(raw) -> dict:
    """解析 9222 记牌器 React 状态 JSON，提取牌库/坟场/阵亡随从/弃牌/手牌。"""
    import json

    if not raw:
        return {}
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            data = json.loads(text)
        except Exception:
            return {}
    elif isinstance(raw, dict):
        data = raw
    else:
        return {}
    if not isinstance(data, dict):
        return {}

    deck: dict[str, int] = {}
    deck_names: dict[str, int] = {}
    deck_total = 0
    for item in data.get("deck") or ():
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        try:
            cnt = max(1, int(item.get("num") or 1))
        except (TypeError, ValueError):
            cnt = 1
        deck_total += cnt
        if cid and cid != "VIR_001":
            deck[cid] = deck.get(cid, 0) + cnt
        if name and name != "未知卡牌":
            deck_names[name] = deck_names.get(name, 0) + cnt

    graveyard: dict[str, int] = {}
    graveyard_names: dict[str, int] = {}
    dead_minions: dict[str, int] = {}
    discarded: dict[str, int] = {}
    used_items: list[dict] = []
    for item in data.get("used") or ():
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        ct = str(item.get("ct") or "").strip()
        try:
            cnt = max(1, int(item.get("num") or 1))
        except (TypeError, ValueError):
            cnt = 1
        try:
            qp = int(item.get("qp") or 0)
        except (TypeError, ValueError):
            qp = 0
        used_items.append({
            "id": cid,
            "name": name,
            "ct": ct,
            "num": cnt,
            "qp": qp,
            "ysk": int(item.get("ysk") or 0),
            "origin": str(item.get("origin") or ""),
        })
        if qp == 1:
            if cid and cid != "VIR_001":
                discarded[cid] = discarded.get(cid, 0) + cnt
            continue
        if cid and cid != "VIR_001":
            graveyard[cid] = graveyard.get(cid, 0) + cnt
            if ct == "4":
                dead_minions[cid] = dead_minions.get(cid, 0) + cnt
        if name and name != "未知卡牌":
            graveyard_names[name] = graveyard_names.get(name, 0) + cnt

    hand_items = [dict(x) for x in (data.get("hand") or ()) if isinstance(x, dict)]
    deck_extra = [dict(x) for x in (data.get("deck_extra") or ()) if isinstance(x, dict)]

    if not (deck or deck_total or graveyard or dead_minions or discarded or hand_items or deck_extra):
        return {}

    return {
        "deck": deck,
        "deck_names": deck_names,
        "deck_total": deck_total,
        "graveyard": graveyard,
        "graveyard_names": graveyard_names,
        "dead_minions": dead_minions,
        "discarded": discarded,
        "used": used_items,
        "hand": hand_items,
        "deck_extra": deck_extra,
    }


def parse_initial_deck_from_url(url: str) -> dict[str, int]:
    """从 ``JiPai_wel.html#!CARD_ID:COUNT,...`` URL 哈希中直接解析完整初始卡表。"""
    text = str(url or "").strip()
    if "#!" not in text:
        return {}
    frag = text.split("#!", 1)[1].split("?", 1)[0]
    counts: dict[str, int] = {}
    for entry in frag.split(","):
        entry = entry.strip()
        if not entry or ":" not in entry:
            continue
        cid, raw_cnt = entry.rsplit(":", 1)
        cid = cid.strip()
        if not cid:
            continue
        try:
            qty = max(1, int(raw_cnt.strip()))
        except (TypeError, ValueError):
            qty = 1
        counts[cid] = counts.get(cid, 0) + qty
    return counts


def parse_winrate_details(text) -> dict:
    """解析 ``winrate-predict`` 页的胜率、双方战网号与逐回合耗时。"""
    lines = _lines(text)
    if not lines:
        return {}
    win_rate = parse_ai_win_rate(text)
    my_btag = ""
    oppo_btag = ""
    for idx, line in enumerate(lines):
        if line.upper() == "VS" and 0 < idx < len(lines) - 1:
            my_btag = lines[idx - 1].strip()
            oppo_btag = lines[idx + 1].strip()
            break
    turns: list[dict] = []
    idx = 0
    while idx < len(lines):
        m = re.match(r"^第\s*(\d+)\s*回合$", lines[idx])
        if m:
            elapsed = ""
            if idx + 1 < len(lines) and re.match(r"^\d{2}:\d{2}$", lines[idx + 1]):
                elapsed = lines[idx + 1]
                idx += 1
            turns.append({"turn": int(m.group(1)), "elapsed": elapsed})
        idx += 1
    if win_rate is None and not my_btag and not turns:
        return {}
    return {
        "win_rate": win_rate,
        "my_btag": my_btag,
        "oppo_btag": oppo_btag,
        "turns": turns,
    }


def parse_deck_analysis(text) -> dict:
    """解析 ``client-jipaiqi/analysis`` 页的卡组名称与构成统计。"""
    lines = _lines(text)
    if not lines:
        return {}
    deck_name = ""
    for idx, line in enumerate(lines):
        if line == "当前卡组" and idx + 1 < len(lines):
            nxt = lines[idx + 1]
            if nxt not in ("卡组构成", "卡组分析", "该功能由网易炉石盒子提供"):
                deck_name = nxt
            break
    comp: dict[str, int] = {}
    comp_map = {
        "随从": "minions",
        "法术": "spells",
        "武器": "weapons",
        "地标": "locations",
    }
    for line in lines:
        m = re.match(r"^(随从|法术|武器|地标)\s*[（(](\d+)[）)]$", line)
        if m:
            comp[comp_map[m.group(1)]] = int(m.group(2))
    if not deck_name and not comp:
        return {}
    return {
        "deck_name": deck_name,
        "composition": comp,
    }


def parse_environment_meta(text) -> list[dict]:
    """解析 ``client-jipaiqi/environment`` 页的环境主流卡组占比列表。"""
    lines = _lines(text)
    if not lines:
        return []
    decks: list[dict] = []
    for idx, line in enumerate(lines):
        m = re.match(r"^(\d+(?:\.\d+)?)\s*%\s*(.*)$", line)
        if not m or idx == 0:
            continue
        name = lines[idx - 1].strip()
        if not name or name in ("环境梯队", "卡组占比", "职业占比", "选取率最高"):
            continue
        decks.append({
            "name": name,
            "share": float(m.group(1)),
            "games": m.group(2).strip(),
        })
    return decks


def parse_box_meta_json(raw) -> dict:
    """解析 ``BOX_META_EXPRESSION`` 返回的 JSON（btag / settings / text）。"""
    import json

    if not raw:
        return {}
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            data = json.loads(text)
        except Exception:
            return {"btag": "", "settings": {}, "text": text}
    elif isinstance(raw, dict):
        data = raw
    else:
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        "btag": str(data.get("btag") or "").strip(),
        "settings": dict(data.get("settings") or {}) if isinstance(data.get("settings"), dict) else {},
        "text": str(data.get("text") or ""),
    }

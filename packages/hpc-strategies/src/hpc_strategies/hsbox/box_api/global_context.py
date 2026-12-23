# -*- coding: utf-8 -*-
"""全局炉石盒子 9222 结构化上下文（供策略、FSM、Web UI、进化等所有组件共享）。

整合全部 9222 调试页面可提取的只读结构化数据：
  * 账号与战绩：`account.my_btag` / `rank` / `stats` / `settings`
  * 初始卡表：`initial_deck`（直接从 `JiPai_wel.html#!...` URL 哈希零延迟解析）
  * 卡组分析：`analysis.deck_name` / `composition`
  * 实时胜率：`winrate.win_rate` / `my_btag` / `oppo_btag` / `turns`
  * 己方记牌器：`my`（`deck` / `graveyard` / `dead_minions` / `discarded` / `hand` / `deck_extra`）
  * 对手记牌器：`oppo`（`deck_total` / `graveyard` / `dead_minions` / `hand` / `recommendation_text`）
  * 环境梯队：`environment.top_decks`

严格约束：纯标准库，模块导入期零网络/磁盘 I/O、零后台线程，线程安全。
"""

from __future__ import annotations

import copy
import datetime as dt
import threading
import time

from hpc_strategies.hsbox.box_api.devtools import (
    BOX_META_EXPRESSION,
    DEFAULT_EXPRESSION,
    DEFAULT_PORT,
    TRACKER_STATE_EXPRESSION,
    DevToolsSocket,
    is_box_page,
    list_pages,
)
from hpc_strategies.hsbox.box_api.fields import (
    parse_box_meta_json,
    parse_deck_analysis,
    parse_environment_meta,
    parse_home_rank,
    parse_home_stats,
    parse_initial_deck_from_url,
    parse_tracker_state_json,
    parse_winrate_details,
)

_LOCK = threading.Lock()
_CACHE: dict | None = None
_CACHE_AT: float = 0.0


def empty_global_box_context(*, connected: bool = False) -> dict:
    now = time.time()
    return {
        "connected": bool(connected),
        "updated_at": now,
        "updated_at_iso": dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
        "pages": [],
        "account": {
            "my_btag": "",
            "rank": None,
            "stats": {},
            "settings": {},
        },
        "initial_deck": {},
        "initial_deck_total": 0,
        "analysis": {
            "deck_name": "",
            "composition": {},
        },
        "winrate": {
            "win_rate": None,
            "my_btag": "",
            "oppo_btag": "",
            "turns": [],
        },
        "my": {},
        "oppo": {},
        "environment": {
            "top_decks": [],
        },
    }


def _default_eval_page(page: dict, expression: str, timeout: float) -> str:
    ws_url = str(page.get("webSocketDebuggerUrl") or "")
    if not ws_url:
        return ""
    sock = DevToolsSocket(ws_url, timeout=timeout)
    try:
        return sock.evaluate(expression, timeout=timeout) or ""
    finally:
        sock.close()


def collect_global_box_context(
    *,
    host: str = "127.0.0.1",
    port: int | None = None,
    timeout: float = 0.8,
    include_home: bool = True,
    pages_provider=None,
    eval_provider=None,
) -> dict:
    """采集当前盒子 9222 所有可用页面的结构化信息并更新全局缓存（永不抛异常）。"""
    target_port = int(port if port is not None else DEFAULT_PORT)
    get_pages = pages_provider or (lambda: list_pages(host=host, port=target_port, timeout=timeout))
    eval_fn = eval_provider or (lambda page, expr: _default_eval_page(page, expr, timeout))

    try:
        pages = list(get_pages() or ())
    except Exception:
        return empty_global_box_context(connected=False)

    http_pages = [p for p in pages if is_box_page(p, target_port)]
    if not http_pages:
        return empty_global_box_context(connected=False)

    ctx = empty_global_box_context(connected=True)
    ctx["pages"] = [str(p.get("url") or "") for p in http_pages]

    def _find_page(url_part: str, exclude: tuple[str, ...] = ()) -> dict | None:
        needle = url_part.lower()
        for p in http_pages:
            u = str(p.get("url") or "").lower()
            if needle in u and not any(ex in u for ex in exclude):
                return p
        return None

    # 1) JiPai_wel.html#!... 零 WebSocket 开销直接拿初始卡表
    for p in http_pages:
        u = str(p.get("url") or "")
        if "jipai_wel" in u.lower() and "#!" in u:
            init_deck = parse_initial_deck_from_url(u)
            if init_deck:
                ctx["initial_deck"] = init_deck
                ctx["initial_deck_total"] = sum(init_deck.values())
                break

    # 2) analysis（卡组名 / 构成 / 账号 btag / 设置）
    analysis_page = _find_page("jipaiqi/analysis")
    if analysis_page is not None:
        try:
            raw_meta = eval_fn(analysis_page, BOX_META_EXPRESSION)
            meta = parse_box_meta_json(raw_meta)
            if meta.get("btag"):
                ctx["account"]["my_btag"] = meta["btag"]
            if meta.get("settings"):
                ctx["account"]["settings"].update(meta["settings"])
            ana = parse_deck_analysis(meta.get("text") or "")
            if ana:
                ctx["analysis"] = ana
        except Exception:
            pass

    # 3) winrate-predict（AI 预估胜率 / 双方 btag / 回合耗时）
    wr_page = _find_page("winrate-predict")
    if wr_page is not None:
        try:
            raw_wr = eval_fn(wr_page, DEFAULT_EXPRESSION)
            wr = parse_winrate_details(raw_wr)
            if wr:
                ctx["winrate"] = wr
                if not ctx["account"]["my_btag"] and wr.get("my_btag"):
                    ctx["account"]["my_btag"] = wr["my_btag"]
        except Exception:
            pass

    # 4) ladder（己方牌库 / 坟场 / 阵亡随从 / 弃牌 / 手牌 / 牌库顶底）
    ladder_page = _find_page("jipaiqi/ladder", exclude=("ladder-opp",))
    if ladder_page is not None:
        try:
            raw_my = eval_fn(ladder_page, TRACKER_STATE_EXPRESSION)
            my_state = parse_tracker_state_json(raw_my)
            if my_state:
                ctx["my"] = my_state
        except Exception:
            pass

    # 5) ladder-opp（对手牌库计数 / 坟场 / 阵亡随从 / 推荐打法文本）
    opp_page = _find_page("jipaiqi/ladder-opp")
    if opp_page is not None:
        try:
            raw_opp = eval_fn(opp_page, TRACKER_STATE_EXPRESSION)
            opp_state = parse_tracker_state_json(raw_opp) or {}
            raw_opp_text = eval_fn(opp_page, DEFAULT_EXPRESSION)
            if raw_opp_text:
                opp_state["recommendation_text"] = raw_opp_text
            if opp_state:
                ctx["oppo"] = opp_state
        except Exception:
            pass

    # 6) environment（环境主流卡组占比）
    env_page = _find_page("jipaiqi/environment")
    if env_page is not None:
        try:
            raw_env = eval_fn(env_page, DEFAULT_EXPRESSION)
            top_decks = parse_environment_meta(raw_env)
            if top_decks:
                ctx["environment"]["top_decks"] = top_decks
        except Exception:
            pass

    # 7) client-home（段位 / 战绩摘要，include_home=True 时读取）
    if include_home:
        home_page = _find_page("client-home")
        if home_page is not None:
            try:
                raw_home = eval_fn(home_page, DEFAULT_EXPRESSION)
                if raw_home:
                    rank = parse_home_rank(raw_home)
                    if rank is not None:
                        ctx["account"]["rank"] = rank
                    stats = parse_home_stats(raw_home)
                    if stats:
                        ctx["account"]["stats"] = stats
            except Exception:
                pass

    update_global_box_context(ctx)
    return ctx


def update_global_box_context(snapshot: dict) -> dict:
    """把外部已采集到的盒子上下文写入进程级全局缓存并返回深拷贝。"""
    global _CACHE, _CACHE_AT
    if not isinstance(snapshot, dict):
        return empty_global_box_context(connected=False)
    with _LOCK:
        _CACHE = copy.deepcopy(snapshot)
        _CACHE_AT = time.monotonic()
        return copy.deepcopy(_CACHE)


def get_global_box_context(
    *,
    refresh: bool = False,
    max_age: float = 1.0,
    host: str = "127.0.0.1",
    port: int | None = None,
    timeout: float = 0.8,
    include_home: bool = True,
) -> dict:
    """读取全局盒子上下文；缓存过期或 refresh=True 时自动向 9222 刷新。"""
    now = time.monotonic()
    with _LOCK:
        if not refresh and _CACHE is not None and (now - _CACHE_AT) <= max_age:
            return copy.deepcopy(_CACHE)
    return collect_global_box_context(
        host=host,
        port=port,
        timeout=timeout,
        include_home=include_home,
    )


def summarize_global_box_context(ctx: dict | None = None) -> dict:
    """生成给 /api/status 与浮窗使用的精简摘要。"""
    if ctx is None:
        with _LOCK:
            ctx = copy.deepcopy(_CACHE) if _CACHE is not None else None
    if not isinstance(ctx, dict) or not ctx.get("connected"):
        return {"connected": False}
    account = ctx.get("account") or {}
    analysis = ctx.get("analysis") or {}
    winrate = ctx.get("winrate") or {}
    my = ctx.get("my") or {}
    oppo = ctx.get("oppo") or {}
    return {
        "connected": True,
        "updated_at_iso": ctx.get("updated_at_iso", ""),
        "my_btag": account.get("my_btag", ""),
        "rank": account.get("rank"),
        "stats": account.get("stats") or {},
        "deck_name": analysis.get("deck_name", ""),
        "initial_deck_total": int(ctx.get("initial_deck_total") or 0),
        "my_deck_total": int(my.get("deck_total") or 0),
        "my_dead_minions": dict(my.get("dead_minions") or {}),
        "oppo_deck_total": int(oppo.get("deck_total") or 0),
        "oppo_dead_minions": dict(oppo.get("dead_minions") or {}),
        "win_rate": winrate.get("win_rate"),
    }


def clear_global_box_context() -> None:
    """清空全局缓存（供测试隔离使用）。"""
    global _CACHE, _CACHE_AT
    with _LOCK:
        _CACHE = None
        _CACHE_AT = 0.0

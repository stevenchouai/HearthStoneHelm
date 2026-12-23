# -*- coding: utf-8 -*-
"""盒子 DOM 文本清洗：把网页 ``innerText`` 变成 ``RecommendationParser`` 能吃的行。

为什么必须清洗（方案 §5.1 硬问题③）：

* 网页文本的每一行常带缩进/空格（``打出 2 号位 随从``），而
  ``RecommendationParser`` 的所有动作正则都是整行 ``^...$`` fullmatch，
  行内空格必然解析失败；
* 列表项会带 ``1.`` / ``1、`` / ``·`` / ``•`` 之类的序号；
* 每行末尾常挂装饰（``（胜率 57%）`` / ``【推荐】``），同样会让 fullmatch 失败；
* 面板上还有纯倒计时（``00:12``）、纯百分比、纯数字等噪声行。

本模块只做「去噪」——不改字、不合并行、不重排行；语义判断仍交给
``RecommendationParser``。
"""

from __future__ import annotations

import re

# 零宽字符与 NBSP：直接删掉（NBSP 若保留，行内折叠也处理不到）。
_DROP_CHARS = dict.fromkeys(
    map(ord, "\u00a0\u200b\u200c\u200d\ufeff"), None)

# 行首序号/项目符号：可循环剥 1-2 次（"1. 1、" 这类嵌套列表）。
_LEADING_PREFIX = re.compile(
    r"^(?:[0-9０-９]{1,2}[.、．]|[·•\-—–◆◇▪▫◦●○■□※★☆]+)")

# 行尾方括号：【推荐】这类是装饰，但【右1中2】是**内容**——盒子拼装推荐整行
# 写的是「进行拼装【右1中2】」，方括号里是左右/中部件编号。一律当装饰剥掉后
# 只剩「进行拼装」，parser 的 `_assemble_parts` 找不到左右+中，整条推荐归一化
# 成空串，纯 DOM 模式于是永远读不到拼装推荐（2026-11-15 群友报障：拼装面板期间
# 候选页 ladder-opp:64字(hint=1,score=1)，白等 20s 后
# `OcrRejectedError:recommendation_not_stable`）。
_TRAILING_CORNER = re.compile(r"【([^】]*)】$")

# 方括号里出现这些字/数字 → 是部件、号位、目标这类语义内容，不能剥。
_CORNER_SEMANTIC = re.compile(
    r"[0-9０-９左右中号位拼装攻击目标选择回溯维持随从法术英雄武器地标]")

# 方括号里出现这些词 → 是装饰，剥掉（「胜率57%」这类带数字的也要剥）。
_CORNER_DECORATION_WORDS = (
    "推荐", "胜率", "概率", "置信", "评分", "好评", "剩余", "倒计时", "秒",
    "%", "％",
)


def _is_corner_decoration(content: str) -> bool:
    """方括号内容算装饰吗：先看装饰词，再看有没有语义字。"""
    if any(word in content for word in _CORNER_DECORATION_WORDS):
        return True
    return _CORNER_SEMANTIC.search(content) is None

# 行尾圆括号：只有内容是「胜率/概率/推荐…」这类装饰时才剥。
_TRAILING_PAREN = re.compile(r"[（(]([^（）()]*)[）)]$")
_DECORATION_WORDS = (
    "胜率", "概率", "置信", "推荐", "评分", "好评", "剩余", "倒计时", "秒",
    "%", "％",
)

# 「打法参考A/B」是 parser 的切段信标，整行原样保留。
_REFERENCE_HEADERS = frozenset(
    {"打法参考A", "打法参考Ａ", "打法参考B", "打法参考Ｂ"})

# 语义行：即便看起来像噪声也不整行丢弃（parser 后续还要用）。
_SEMANTIC_WORDS = ("目标", "选择卡牌", "使用英雄技能", "结束回合")

# 纯噪声行：倒计时 / 纯百分比 / 纯数字。
_NOISE_PATTERNS = (
    re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$"),
    re.compile(r"^\d+(?:\.\d+)?%$"),
    re.compile(r"^\d+(?:\.\d+)?$"),
)

_INLINE_SPACE = re.compile(r"[ \t\u3000]+")


def _strip_leading_prefix(line: str) -> str:
    """剥掉行首的序号/项目符号（最多两层）。"""
    for _ in range(2):
        stripped = _LEADING_PREFIX.sub("", line, count=1)
        if stripped == line:
            break
        line = stripped
    return line


def _strip_trailing_decoration(line: str) -> str:
    """剥掉行尾装饰括号；「打法参考A/B」信标行不动。"""
    if line in _REFERENCE_HEADERS:
        return line
    for _ in range(2):
        match = _TRAILING_CORNER.search(line)
        if match is not None and _is_corner_decoration(match.group(1)):
            line = line[:match.start()]
            continue
        match = _TRAILING_PAREN.search(line)
        if match is not None and any(
                word in match.group(1) for word in _DECORATION_WORDS):
            line = line[:match.start()]
            continue
        break
    return line


def _is_noise(line: str) -> bool:
    """纯倒计时/纯百分比/纯数字行。语义行永不判噪声。"""
    if any(word in line for word in _SEMANTIC_WORDS):
        return False
    return any(pattern.fullmatch(line) is not None
               for pattern in _NOISE_PATTERNS)


def clean_dom_text(raw: str) -> str:
    """清洗盒子覆盖层网页文本，返回按行拼接的干净文本（可能为空串）。

    行内空白全部删掉，因此 ``打出 2 号位 随从`` 会变成
    ``打出2号位随从``，可被 ``RecommendationParser`` 整行匹配。
    """
    if not raw:
        return ""
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")
    text = text.translate(_DROP_CHARS)

    lines = []
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        line = _INLINE_SPACE.sub("", line)
        line = _strip_leading_prefix(line)
        line = _strip_trailing_decoration(line).strip()
        if not line:
            continue
        if _is_noise(line):
            continue
        lines.append(line)
    return "\n".join(lines)


__all__ = ["clean_dom_text"]

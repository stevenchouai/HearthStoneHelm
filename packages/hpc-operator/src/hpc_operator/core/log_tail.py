"""Bounded log records and cursor pages shared by the live console endpoints."""

from collections.abc import Iterable, Reversible
from itertools import islice
from typing import Any, TextIO


LOG_LINE_BYTES = 2048
LOG_PAGE_LINES = 120


def bounded_log_text(value: str) -> str:
    if len(value) <= LOG_LINE_BYTES // 4:
        return value
    encoded = value[: LOG_LINE_BYTES + 1].encode("utf-8", errors="replace")
    if len(encoded) <= LOG_LINE_BYTES:
        return value
    return encoded[: LOG_LINE_BYTES - 3].decode("utf-8", errors="ignore") + "…"


def bounded_lines(stream: TextIO, max_chars: int) -> Iterable[str]:
    """Read long lines in pieces and discard the remainder of an oversized record."""
    while line := stream.readline(max_chars + 1):
        if len(line) <= max_chars:
            yield line.rstrip("\r\n")
            continue
        prefix = line[: max_chars - 1] + "…"
        while line and not line.endswith("\n"):
            line = stream.readline(max_chars + 1)
        yield prefix


def log_page(
    entries: Reversible[dict[str, Any]], latest_seq: int, stream_id: str, after: int, client_stream: str,
) -> dict[str, Any]:
    """Give new viewers the recent tail and returning viewers a bounded forward page."""
    if client_stream != stream_id or not 0 < after <= latest_seq:
        lines = list(islice(reversed(entries), LOG_PAGE_LINES))[::-1]
    else:
        lines = list(islice((entry for entry in entries if entry["seq"] > after), LOG_PAGE_LINES))
    next_seq = lines[-1]["seq"] if lines else latest_seq
    return {"lines": lines, "seq": next_seq, "stream_id": stream_id, "has_more": next_seq < latest_seq}

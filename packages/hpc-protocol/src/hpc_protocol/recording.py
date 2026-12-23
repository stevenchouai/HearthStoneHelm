"""Per-match independent Zstandard (`.jsonl.zst`) & plain `.jsonl` trajectory I/O.

Each match can be written as an independent Zstandard frame (with checksum) so
offline datasets can seek directly to any `(file_path, frame_offset, frame_len)`
without decompressing surrounding frames.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional

from .models import DecisionTrace, GameObservation

try:
    import zstandard as _zstd  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - optional dependency
    _zstd = None


def is_zstd_available() -> bool:
    """Return True if the `zstandard` C extension is importable."""
    return _zstd is not None


@dataclass(frozen=True)
class FrameIndexEntry:
    """Byte offset locator for one independent compressed match frame."""

    file_path: str
    match_id: str
    frame_offset: int
    frame_len: int
    step_count: int
    winner: Optional[int] = None


def compress_zstd_frame(raw: bytes, *, level: int = 1) -> bytes:
    """Compress `raw` into one standalone Zstandard frame with checksum."""
    if _zstd is None:
        raise RuntimeError("zstandard 未安装；请安装 `hpc-protocol[zstd]`")
    cctx = _zstd.ZstdCompressor(level=level, write_checksum=True)
    return cctx.compress(raw)


def decompress_zstd_frame(frame: bytes) -> bytes:
    """Decompress one standalone Zstandard frame."""
    if _zstd is None:
        raise RuntimeError("zstandard 未安装；请安装 `hpc-protocol[zstd]`")
    dctx = _zstd.ZstdDecompressor()
    return dctx.decompress(frame)


def write_match_frame(
    path: str | Path,
    match_payload: dict[str, Any],
    *,
    append: bool = False,
    level: int = 1,
) -> FrameIndexEntry:
    """Write one match record as a standalone `.jsonl.zst` frame (or `.jsonl` line)."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    raw_line = (json.dumps(match_payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode(
        "utf-8"
    )
    use_zst = out_path.suffix.lower() == ".zst"
    blob = compress_zstd_frame(raw_line, level=level) if use_zst else raw_line

    mode = "ab" if append else "wb"
    with out_path.open(mode) as fh:
        offset = fh.tell()
        fh.write(blob)
        length = len(blob)

    return FrameIndexEntry(
        file_path=str(out_path),
        match_id=str(match_payload.get("match_id") or ""),
        frame_offset=offset,
        frame_len=length,
        step_count=len(match_payload.get("steps") or ()),
        winner=match_payload.get("winner"),
    )


def read_match_frame_at(entry: FrameIndexEntry) -> dict[str, Any]:
    """Random-access seek & read one match frame without reading the rest of the file."""
    p = Path(entry.file_path)
    with p.open("rb") as fh:
        fh.seek(entry.frame_offset)
        blob = fh.read(entry.frame_len)
    raw = decompress_zstd_frame(blob) if p.suffix.lower() == ".zst" else blob
    return json.loads(raw.decode("utf-8"))


def iter_match_records(path: str | Path) -> Iterator[dict[str, Any]]:
    """Iterate all match records from a `.jsonl` or (single/multi-frame) `.jsonl.zst` file."""
    p = Path(path)
    if p.suffix.lower() == ".zst":
        if _zstd is None:
            raise RuntimeError("zstandard 未安装；无法读取 .jsonl.zst 轨迹文件")
        dctx = _zstd.ZstdDecompressor()
        with p.open("rb") as fh:
            with dctx.stream_reader(fh, read_across_frames=True) as reader:
                text = reader.read().decode("utf-8")
        for line in text.splitlines():
            line = line.strip()
            if line:
                yield json.loads(line)
    else:
        with p.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    yield json.loads(line)


@dataclass
class MatchTrajectoryRecorder:
    """In-memory accumulator that flushes one match to `.jsonl.zst` (or `.jsonl`)."""

    match_id: str
    deck_name: str = ""
    deck_code: str = ""
    provider_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    started_at: float = field(default_factory=time.time)
    steps: list[dict[str, Any]] = field(default_factory=list)

    def record_step(
        self,
        obs: GameObservation,
        trace: DecisionTrace,
        *,
        search_probs: Optional[list[float]] = None,
        search_visits: Optional[list[int]] = None,
        root_value_logit: Optional[float] = None,
        screenshot_path: str = "",
    ) -> None:
        item: dict[str, Any] = {
            "ts": time.time(),
            "obs": obs.to_dict(),
            "trace": trace.to_dict(),
        }
        if search_probs is not None:
            item["search_probs"] = [float(x) for x in search_probs]
        if search_visits is not None:
            item["search_visits"] = [int(x) for x in search_visits]
        if root_value_logit is not None:
            item["root_value_logit"] = float(root_value_logit)
        if screenshot_path:
            item["screenshot_path"] = screenshot_path
        self.steps.append(item)

    def flush(
        self,
        output_dir: str | Path,
        *,
        winner: Optional[int] = None,
        prefer_zstd: bool = True,
        filename: str = "",
    ) -> FrameIndexEntry:
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        use_zst = bool(prefer_zstd and is_zstd_available())
        ext = ".jsonl.zst" if use_zst else ".jsonl"
        safe_id = "".join(c if c.isalnum() or c in "-_." else "_" for c in self.match_id) or "match"
        out_name = filename or f"{safe_id}{ext}"
        payload = {
            "schema_version": "1.0",
            "match_id": self.match_id,
            "deck_name": self.deck_name,
            "deck_code": self.deck_code,
            "provider_id": self.provider_id,
            "started_at": self.started_at,
            "finished_at": time.time(),
            "winner": winner,
            "metadata": dict(self.metadata),
            "steps": self.steps,
        }
        return write_match_frame(out_dir / out_name, payload, append=False)

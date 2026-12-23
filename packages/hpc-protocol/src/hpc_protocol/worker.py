"""Isolated subprocess stdio JSON-Lines worker for external `StrategyProvider` plugins.

All user `print()` calls inside the loaded strategy are redirected to `sys.stderr`
while the JSON-Lines protocol writes exclusively to the original `stdout` file
descriptor, guaranteeing that plugin logs can never corrupt RPC framing.
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Optional, TextIO

from .interfaces import StrategyProvider
from .manifest import StrategyManifest, load_manifest
from .models import PROTOCOL_SCHEMA_VERSION, DecisionTrace, GameObservation
from .wire import read_jsonl_line, write_jsonl_line


def load_strategy_from_entrypoint(
    entrypoint: str,
    *,
    search_dir: Optional[Path] = None,
) -> StrategyProvider:
    """Instantiate a `StrategyProvider` from `'module.sub:ClassOrFactory'`."""
    if ":" not in entrypoint:
        raise ValueError(f"entrypoint 必须为 'module:Symbol' 格式，当前为: {entrypoint!r}")
    mod_name, attr_name = entrypoint.split(":", 1)
    if search_dir is not None:
        search_str = str(search_dir.resolve())
        if search_str not in sys.path:
            sys.path.insert(0, search_str)
        src_dir = search_dir / "src"
        if src_dir.is_dir():
            src_str = str(src_dir.resolve())
            if src_str not in sys.path:
                sys.path.insert(0, src_str)

    module = importlib.import_module(mod_name)
    symbol = getattr(module, attr_name)
    instance = symbol() if callable(symbol) else symbol
    if not isinstance(instance, StrategyProvider):
        # Allow duck-typed providers that implement decide(obs)
        if not callable(getattr(instance, "decide", None)):
            raise TypeError(
                f"入口 {entrypoint!r} 必须返回 StrategyProvider 实例或具备 decide(obs) 方法"
            )
    return instance


def _open_protocol_stdout() -> TextIO:
    """Dup original stdout fd for protocol JSONL, then redirect sys.stdout to stderr."""
    raw_fd = os.dup(1)
    proto_out = os.fdopen(raw_fd, "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr
    return proto_out


def _run_worker_loop(
    provider: StrategyProvider,
    manifest: Optional[StrategyManifest],
    *,
    proto_in: TextIO,
    proto_out: TextIO,
) -> int:
    if hasattr(provider, "on_load"):
        provider.on_load()

    write_jsonl_line(
        proto_out,
        {
            "status": "ready",
            "protocol_version": PROTOCOL_SCHEMA_VERSION,
            "manifest": manifest.to_dict() if manifest else None,
        },
    )

    try:
        while True:
            try:
                req = read_jsonl_line(proto_in)
            except Exception as exc:
                write_jsonl_line(proto_out, {"ok": False, "error": f"帧解析失败: {exc}"})
                continue
            if req is None:
                break

            req_id = req.get("id")
            op = str(req.get("op") or "").strip().lower()
            try:
                if op == "ping":
                    write_jsonl_line(proto_out, {"id": req_id, "ok": True, "pong": True})
                elif op == "match_start":
                    if hasattr(provider, "on_match_start"):
                        provider.on_match_start(
                            match_id=str(req.get("match_id") or ""),
                            deck_name=str(req.get("deck_name") or ""),
                            deck_code=str(req.get("deck_code") or ""),
                            game_format=str(req.get("game_format") or "STANDARD"),
                        )
                    write_jsonl_line(proto_out, {"id": req_id, "ok": True})
                elif op == "decide":
                    t0 = time.perf_counter()
                    obs = GameObservation.from_dict(req["obs"])
                    trace = provider.decide(obs)
                    if not isinstance(trace, DecisionTrace):
                        raise TypeError(
                            f"decide() 必须返回 DecisionTrace，实际返回 {type(trace).__name__}"
                        )
                    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    payload = trace.to_dict()
                    if payload.get("latency_ms") is None:
                        payload["latency_ms"] = elapsed_ms
                    if not payload.get("provider_id"):
                        payload["provider_id"] = (
                            manifest.id if manifest else getattr(provider, "provider_id", "external")
                        )
                    write_jsonl_line(
                        proto_out, {"id": req_id, "ok": True, "trace": payload}
                    )
                elif op == "match_end":
                    if hasattr(provider, "on_match_end"):
                        provider.on_match_end(
                            match_id=str(req.get("match_id") or ""),
                            won=req.get("won"),
                        )
                    write_jsonl_line(proto_out, {"id": req_id, "ok": True})
                elif op == "shutdown":
                    write_jsonl_line(proto_out, {"id": req_id, "ok": True})
                    break
                else:
                    write_jsonl_line(
                        proto_out,
                        {"id": req_id, "ok": False, "error": f"不支持的 op: {op!r}"},
                    )
            except Exception as exc:
                tb = traceback.format_exc()
                sys.stderr.write(tb + "\n")
                sys.stderr.flush()
                write_jsonl_line(
                    proto_out,
                    {"id": req_id, "ok": False, "error": f"{type(exc).__name__}: {exc}"},
                )
    finally:
        try:
            if hasattr(provider, "close"):
                provider.close()
        except Exception:
            pass
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hpc-worker",
        description="Isolated JSON-Lines stdio worker for hpc StrategyProvider plugins",
    )
    parser.add_argument("--strategy-dir", type=str, default="", help="Directory containing hpc.toml")
    parser.add_argument("--entrypoint", type=str, default="", help="Override 'module:Class' entrypoint")
    args = parser.parse_args(argv)

    proto_out = _open_protocol_stdout()
    if hasattr(sys.stdin, "reconfigure"):
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    manifest: Optional[StrategyManifest] = None
    search_dir: Optional[Path] = None
    entrypoint = args.entrypoint.strip()

    try:
        if args.strategy_dir:
            search_dir = Path(args.strategy_dir).expanduser().resolve()
            manifest = load_manifest(search_dir)
            if not entrypoint:
                entrypoint = manifest.entrypoint
        if not entrypoint:
            raise ValueError("必须提供 --strategy-dir (含 hpc.toml) 或 --entrypoint")

        if search_dir is not None:
            os.chdir(search_dir)

        provider = load_strategy_from_entrypoint(entrypoint, search_dir=search_dir)
        sig = inspect.signature(provider.decide)
        if len(sig.parameters) < 1:
            raise TypeError("StrategyProvider.decide 必须接收 obs 参数")
    except Exception as exc:
        write_jsonl_line(
            proto_out,
            {"status": "error", "error": f"{type(exc).__name__}: {exc}"},
        )
        return 1

    return _run_worker_loop(provider, manifest, proto_in=sys.stdin, proto_out=proto_out)


if __name__ == "__main__":
    raise SystemExit(main())

"""Isolated strategy runners and persistent external plugin registry.

Key engineering guarantees:
1. `SubprocessStrategyRunner` spawns a dedicated background daemon thread to
   continuously drain `proc.stderr` into a bounded ring buffer — completely
   eliminating OS pipe buffer (~64 KB) deadlocks on noisy plugins.
2. `SubprocessStrategyRunner` uses a dedicated stdout reader thread + `req_id`
   keyed response map — late responses from previously timed-out turns are
   discarded and can NEVER corrupt a subsequent turn.
3. `PluginRegistryManager.import_zip_package` enforces strict Zip Slip path
   containment and rejects symlinks escaping the extraction root.
"""

from __future__ import annotations

import collections
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional

from hpc_protocol import (
    DecisionTrace,
    GameAction,
    GameObservation,
    StrategyManifest,
    StrategyProvider,
    decode_message,
    encode_message,
    load_manifest,
    utf8_subprocess_env,
)
from hpc_protocol.worker import load_strategy_from_entrypoint


class StrategyRunnerError(RuntimeError):
    """Raised when an external strategy fails startup, RPC, or timeout constraints."""


class InProcessStrategyRunner(StrategyProvider):
    """Direct in-process wrapper around a `StrategyProvider` with optional fallback."""

    def __init__(
        self,
        provider: StrategyProvider,
        *,
        fallback_provider: Optional[StrategyProvider] = None,
    ) -> None:
        self._provider = provider
        self._fallback = fallback_provider
        self.provider_id = getattr(provider, "provider_id", "in_process")
        self._loaded = False

    def on_load(self) -> None:
        if not self._loaded:
            self._provider.on_load()
            self._loaded = True

    def decide(self, obs: GameObservation) -> DecisionTrace:
        self.on_load()
        try:
            return self._provider.decide(obs)
        except Exception:
            if self._fallback is not None:
                return self._fallback.decide(obs)
            raise

    def close(self) -> None:
        self._provider.close()


class SubprocessStrategyRunner(StrategyProvider):
    """Deadlock-free isolated subprocess JSON-Lines `StrategyProvider` runner."""

    def __init__(
        self,
        strategy_dir: str | Path,
        *,
        python_executable: Optional[str] = None,
        timeout_ms: Optional[int] = None,
        fallback_provider: Optional[StrategyProvider] = None,
        extra_pythonpath: Optional[list[str]] = None,
    ) -> None:
        self.strategy_dir = Path(strategy_dir).expanduser().resolve()
        self.manifest: StrategyManifest = load_manifest(self.strategy_dir)
        self.provider_id = f"ext:{self.manifest.id}"
        self._python = python_executable or sys.executable
        self._timeout_sec = max(0.2, float(timeout_ms or self.manifest.timeout_ms) / 1000.0)
        self._fallback = fallback_provider
        self._extra_pythonpath = list(extra_pythonpath or ())

        self._proc: Optional[subprocess.Popen[str]] = None
        self._write_lock = threading.Lock()
        self._cond = threading.Condition()
        self._pending_ids: set[str] = set()
        self._responses: dict[str, dict[str, Any]] = {}
        self._ready_msg: Optional[dict[str, Any]] = None
        self._eof = False
        self._stderr_ring: collections.deque[str] = collections.deque(maxlen=250)
        self._stdout_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None

    def recent_stderr(self, limit: int = 40) -> list[str]:
        return list(self._stderr_ring)[-limit:]

    def _build_env(self) -> dict[str, str]:
        env = utf8_subprocess_env()
        paths: list[str] = [*self._extra_pythonpath]
        # Ensure current sys.path packages (e.g. hpc-protocol) are visible to child
        for mod_name in ("hpc_protocol", "hpc_operator", "hpc_strategies", "hpc_sim_pilot"):
            mod = sys.modules.get(mod_name)
            mod_file = getattr(mod, "__file__", None)
            if mod_file:
                src_dir = str(Path(mod_file).resolve().parent.parent)
                if src_dir not in paths:
                    paths.append(src_dir)
        existing = env.get("PYTHONPATH", "")
        if existing:
            paths.extend(p for p in existing.split(os.pathsep) if p and p not in paths)
        if paths:
            env["PYTHONPATH"] = os.pathsep.join(paths)
        return env

    def _build_command(self) -> list[str]:
        if self.manifest.command:
            return list(self.manifest.command)
        return [
            self._python,
            "-u",
            "-m",
            "hpc_protocol.worker",
            "--strategy-dir",
            str(self.strategy_dir),
        ]

    def _stderr_drain_loop(self, proc: subprocess.Popen[str]) -> None:
        stream = proc.stderr
        if stream is None:
            return
        try:
            for line in stream:
                self._stderr_ring.append(line.rstrip("\r\n"))
        except Exception:
            pass

    def _stdout_reader_loop(self, proc: subprocess.Popen[str]) -> None:
        stream = proc.stdout
        if stream is None:
            return
        try:
            for raw in stream:
                text = raw.strip()
                if not text:
                    continue
                try:
                    msg = decode_message(text)
                except Exception:
                    continue
                with self._cond:
                    if self._ready_msg is None and "status" in msg:
                        self._ready_msg = msg
                        self._cond.notify_all()
                        continue
                    req_id = msg.get("id")
                    # Drop stale / already-timed-out responses cleanly!
                    if isinstance(req_id, str) and req_id in self._pending_ids:
                        self._responses[req_id] = msg
                        self._cond.notify_all()
        finally:
            with self._cond:
                self._eof = True
                self._cond.notify_all()

    def start(self, *, startup_timeout_sec: float = 15.0) -> dict[str, Any]:
        if self._proc is not None and self._proc.poll() is None:
            return self._ready_msg or {"status": "ready"}
        self.close()
        with self._cond:
            self._ready_msg = None
            self._eof = False
            self._pending_ids.clear()
            self._responses.clear()

        proc = subprocess.Popen(
            self._build_command(),
            cwd=str(self.strategy_dir),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self._build_env(),
        )
        self._proc = proc
        self._stderr_thread = threading.Thread(
            target=self._stderr_drain_loop,
            args=(proc,),
            name=f"hpc-plugin-stderr-{self.manifest.id}",
            daemon=True,
        )
        self._stdout_thread = threading.Thread(
            target=self._stdout_reader_loop,
            args=(proc,),
            name=f"hpc-plugin-stdout-{self.manifest.id}",
            daemon=True,
        )
        self._stderr_thread.start()
        self._stdout_thread.start()

        deadline = time.monotonic() + max(1.0, startup_timeout_sec)
        with self._cond:
            while self._ready_msg is None and not self._eof:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)
            ready = self._ready_msg

        if not ready or ready.get("status") != "ready":
            err = (ready or {}).get("error") or "\n".join(self.recent_stderr(10)) or "worker startup timeout"
            self.close()
            raise StrategyRunnerError(f"外部策略子进程启动失败 ({self.manifest.id}): {err}")
        return ready

    def _rpc(self, op: str, payload: dict[str, Any], *, timeout_sec: Optional[float] = None) -> dict[str, Any]:
        if self._proc is None or self._proc.poll() is not None:
            self.start()
        assert self._proc is not None and self._proc.stdin is not None
        req_id = f"{op}-{uuid.uuid4().hex[:12]}"
        frame = {"id": req_id, "op": op, **payload}
        timeout = float(timeout_sec if timeout_sec is not None else self._timeout_sec)

        with self._cond:
            self._pending_ids.add(req_id)

        try:
            with self._write_lock:
                self._proc.stdin.write(encode_message(frame))
                self._proc.stdin.flush()

            deadline = time.monotonic() + timeout
            with self._cond:
                while req_id not in self._responses and not self._eof:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(timeout=remaining)
                resp = self._responses.pop(req_id, None)
        finally:
            with self._cond:
                self._pending_ids.discard(req_id)
                self._responses.pop(req_id, None)

        if resp is None:
            raise TimeoutError(f"外部策略 {self.manifest.id} RPC `{op}` 超时 ({timeout:.2f}s)")
        if not resp.get("ok"):
            raise StrategyRunnerError(f"外部策略 {self.manifest.id} 报错: {resp.get('error')}")
        return resp

    def ping(self) -> bool:
        resp = self._rpc("ping", {}, timeout_sec=3.0)
        return bool(resp.get("pong"))

    def on_load(self) -> None:
        self.start()

    def on_match_start(
        self,
        *,
        match_id: str = "",
        deck_name: str = "",
        deck_code: str = "",
        game_format: str = "STANDARD",
    ) -> None:
        try:
            self._rpc(
                "match_start",
                {
                    "match_id": match_id,
                    "deck_name": deck_name,
                    "deck_code": deck_code,
                    "game_format": game_format,
                },
                timeout_sec=3.0,
            )
        except Exception:
            pass

    def decide(self, obs: GameObservation) -> DecisionTrace:
        # Strip non-serializable runtime metadata before sending over JSON-Lines
        obs_dict = obs.to_dict()
        obs_dict["metadata"] = {
            k: v for k, v in (obs_dict.get("metadata") or {}).items()
            if isinstance(v, (str, int, float, bool, list, dict, type(None)))
        }
        try:
            resp = self._rpc("decide", {"obs": obs_dict}, timeout_sec=self._timeout_sec)
            trace = DecisionTrace.from_dict(resp["trace"])
            return trace
        except Exception as exc:
            if self._fallback is not None:
                fb = self._fallback.decide(obs)
                return DecisionTrace(
                    action=fb.action,
                    winrate=fb.winrate,
                    confidence=fb.confidence,
                    reason=f"[外部策略异常兜底: {exc}] {fb.reason}",
                    plan_preview=fb.plan_preview,
                    provider_id=f"{self.provider_id}:fallback",
                )
            raise

    def on_match_end(self, *, match_id: str = "", won: Optional[bool] = None) -> None:
        if self._proc is None or self._proc.poll() is not None:
            return
        try:
            self._rpc("match_end", {"match_id": match_id, "won": won}, timeout_sec=2.0)
        except Exception:
            pass

    def reload(self) -> dict[str, Any]:
        self.close()
        self.manifest = load_manifest(self.strategy_dir)
        return self.start()

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.poll() is None and proc.stdin is not None:
            try:
                with self._write_lock:
                    proc.stdin.write(encode_message({"id": "shutdown", "op": "shutdown"}))
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


class RemoteHttpStrategyRunner(StrategyProvider):
    """HTTP webhook `StrategyProvider` for cross-machine GPU or LLM inference servers."""

    def __init__(
        self,
        *,
        strategy_id: str,
        url: str,
        timeout_ms: int = 4000,
        fallback_provider: Optional[StrategyProvider] = None,
    ) -> None:
        self.provider_id = f"http:{strategy_id}"
        self.url = url.strip()
        self._timeout_sec = max(0.3, float(timeout_ms) / 1000.0)
        self._fallback = fallback_provider

    def decide(self, obs: GameObservation) -> DecisionTrace:
        obs_dict = obs.to_dict()
        obs_dict["metadata"] = {
            k: v for k, v in (obs_dict.get("metadata") or {}).items()
            if isinstance(v, (str, int, float, bool, list, dict, type(None)))
        }
        body = json.dumps({"obs": obs_dict, "schema_version": obs.schema_version}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.url,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout_sec) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
            trace_obj = data.get("trace", data)
            if "action" not in trace_obj:
                raise StrategyRunnerError("远程 HTTP 响应缺少 action 字段")
            return DecisionTrace.from_dict(trace_obj)
        except Exception as exc:
            if self._fallback is not None:
                fb = self._fallback.decide(obs)
                return DecisionTrace(
                    action=fb.action,
                    winrate=fb.winrate,
                    reason=f"[远程 HTTP 策略兜底: {exc}] {fb.reason}",
                    plan_preview=fb.plan_preview,
                    provider_id=f"{self.provider_id}:fallback",
                )
            raise StrategyRunnerError(f"远程策略请求失败 ({self.url}): {exc}") from exc


@dataclass
class MountedPluginRecord:
    key: str
    id: str
    name: str
    source_type: str  # local_dir | zip_installed | http
    location: str
    version: str = "0.1.0"
    entrypoint: str = ""
    deck_name: str = ""
    deck_code: str = ""
    timeout_ms: int = 4000
    enabled: bool = True
    mounted_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MountedPluginRecord":
        return cls(
            key=str(data["key"]),
            id=str(data["id"]),
            name=str(data.get("name") or data["id"]),
            source_type=str(data.get("source_type") or "local_dir"),
            location=str(data.get("location") or ""),
            version=str(data.get("version") or "0.1.0"),
            entrypoint=str(data.get("entrypoint") or ""),
            deck_name=str(data.get("deck_name") or ""),
            deck_code=str(data.get("deck_code") or ""),
            timeout_ms=int(data.get("timeout_ms") or 4000),
            enabled=bool(data.get("enabled", True)),
            mounted_at=float(data.get("mounted_at") or 0.0),
        )


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Extract zip safely, blocking Zip Slip (`..`, absolute paths, symlinks)."""
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            member = info.filename
            if member.startswith(("/", "\\")) or ".." in Path(member).parts:
                raise ValueError(f"安全拦截: 压缩包包含非法路径 {member!r}")
            # Block Unix symlinks inside zip (mode 0o120000)
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise ValueError(f"安全拦截: 压缩包不允许包含符号链接 {member!r}")
            target = (dest_resolved / member).resolve()
            if not str(target).startswith(str(dest_resolved) + os.sep) and target != dest_resolved:
                raise ValueError(f"安全拦截: 压缩包路径越界 {member!r}")
        zf.extractall(dest_resolved)


class PluginRegistryManager:
    """Persistent registry for mounted external strategies (local dir / zip / HTTP)."""

    def __init__(self, plugins_home: str | Path) -> None:
        self.plugins_home = Path(plugins_home).expanduser().resolve()
        self.installed_dir = self.plugins_home / "installed"
        self.registry_path = self.plugins_home / "registry.json"
        self._lock = threading.RLock()
        self._records: dict[str, MountedPluginRecord] = {}
        self._active_runners: dict[str, StrategyProvider] = {}
        self._load()

    def _load(self) -> None:
        if not self.registry_path.is_file():
            return
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
            items = raw.get("plugins") if isinstance(raw, dict) else []
            for item in items or []:
                rec = MountedPluginRecord.from_dict(item)
                self._records[rec.key] = rec
        except Exception:
            pass

    def _save(self) -> None:
        self.plugins_home.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": 1, "plugins": [r.to_dict() for r in self._records.values()]}
        self.registry_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def list_plugins(self) -> list[MountedPluginRecord]:
        with self._lock:
            return list(self._records.values())

    def get_plugin(self, key: str) -> Optional[MountedPluginRecord]:
        with self._lock:
            return self._records.get(key)

    def mount_local_dir(self, dir_path: str | Path) -> MountedPluginRecord:
        target = Path(dir_path).expanduser().resolve()
        manifest = load_manifest(target)
        key = f"ext:{manifest.id}"
        rec = MountedPluginRecord(
            key=key,
            id=manifest.id,
            name=manifest.name,
            source_type="local_dir",
            location=str(target),
            version=manifest.version,
            entrypoint=manifest.entrypoint,
            deck_name=manifest.deck_name,
            deck_code=manifest.default_deck,
            timeout_ms=manifest.timeout_ms,
            enabled=True,
            mounted_at=time.time(),
        )
        with self._lock:
            self._close_runner_locked(key)
            self._records[key] = rec
            self._save()
        return rec

    def import_zip_package(self, zip_path: str | Path) -> MountedPluginRecord:
        zp = Path(zip_path).expanduser().resolve()
        if not zp.is_file():
            raise FileNotFoundError(f"未找到压缩包: {zp}")
        stage = self.installed_dir / f"_stage_{uuid.uuid4().hex[:10]}"
        stage.mkdir(parents=True, exist_ok=True)
        try:
            _safe_extract_zip(zp, stage)
            manifests = sorted(stage.rglob("hpc.toml"))
            if not manifests:
                raise ValueError("压缩包中未找到 hpc.toml 策略清单")
            pkg_root = manifests[0].parent
            manifest = load_manifest(pkg_root)
            final_dir = self.installed_dir / manifest.id
            if final_dir.exists():
                shutil.rmtree(final_dir)
            final_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(pkg_root), str(final_dir))
        finally:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

        key = f"ext:{manifest.id}"
        rec = MountedPluginRecord(
            key=key,
            id=manifest.id,
            name=manifest.name,
            source_type="zip_installed",
            location=str(final_dir.resolve()),
            version=manifest.version,
            entrypoint=manifest.entrypoint,
            deck_name=manifest.deck_name,
            deck_code=manifest.default_deck,
            timeout_ms=manifest.timeout_ms,
            enabled=True,
            mounted_at=time.time(),
        )
        with self._lock:
            self._close_runner_locked(key)
            self._records[key] = rec
            self._save()
        return rec

    def mount_remote_http(
        self,
        *,
        strategy_id: str,
        name: str,
        url: str,
        timeout_ms: int = 4000,
        deck_name: str = "",
        deck_code: str = "",
    ) -> MountedPluginRecord:
        sid = str(strategy_id or "").strip()
        target_url = str(url or "").strip()
        if not sid:
            raise ValueError("远程策略 id 不能为空")
        if not (target_url.startswith("http://") or target_url.startswith("https://")):
            raise ValueError("远程策略地址必须以 http:// 或 https:// 开头")
        key = f"http:{sid}"
        rec = MountedPluginRecord(
            key=key,
            id=sid,
            name=str(name or sid).strip(),
            source_type="http",
            location=target_url,
            version="http",
            deck_name=deck_name.strip(),
            deck_code=deck_code.strip(),
            timeout_ms=max(300, min(60000, int(timeout_ms))),
            enabled=True,
            mounted_at=time.time(),
        )
        with self._lock:
            self._close_runner_locked(key)
            self._records[key] = rec
            self._save()
        return rec

    def _close_runner_locked(self, key: str) -> None:
        runner = self._active_runners.pop(key, None)
        if runner is not None:
            try:
                runner.close()
            except Exception:
                pass

    def create_provider(
        self,
        key: str,
        *,
        fallback_provider: Optional[StrategyProvider] = None,
    ) -> StrategyProvider:
        with self._lock:
            rec = self._records.get(key)
            if rec is None:
                raise KeyError(f"未找到已挂载策略: {key}")
            if rec.source_type == "http":
                runner: StrategyProvider = RemoteHttpStrategyRunner(
                    strategy_id=rec.id,
                    url=rec.location,
                    timeout_ms=rec.timeout_ms,
                    fallback_provider=fallback_provider,
                )
            else:
                manifest = load_manifest(rec.location)
                if manifest.transport == "in_process":
                    raw_prov = load_strategy_from_entrypoint(manifest.entrypoint, search_dir=Path(rec.location))
                    runner = InProcessStrategyRunner(raw_prov, fallback_provider=fallback_provider)
                else:
                    runner = SubprocessStrategyRunner(
                        rec.location,
                        timeout_ms=rec.timeout_ms,
                        fallback_provider=fallback_provider,
                    )
            self._close_runner_locked(key)
            self._active_runners[key] = runner
            return runner

    def reload_plugin(self, key: str) -> MountedPluginRecord:
        with self._lock:
            rec = self._records.get(key)
            if rec is None:
                raise KeyError(f"未找到已挂载策略: {key}")
            if rec.source_type != "http":
                manifest = load_manifest(rec.location)
                rec.name = manifest.name
                rec.version = manifest.version
                rec.entrypoint = manifest.entrypoint
                rec.deck_name = manifest.deck_name
                rec.deck_code = manifest.default_deck
                rec.timeout_ms = manifest.timeout_ms
                self._save()
            runner = self._active_runners.get(key)
            if isinstance(runner, SubprocessStrategyRunner):
                runner.reload()
            return rec

    def remove_plugin(self, key: str, *, delete_files: bool = False) -> bool:
        with self._lock:
            rec = self._records.pop(key, None)
            if rec is None:
                return False
            self._close_runner_locked(key)
            if delete_files and rec.source_type == "zip_installed":
                target = Path(rec.location).resolve()
                if str(target).startswith(str(self.installed_dir.resolve()) + os.sep) and target.exists():
                    shutil.rmtree(target, ignore_errors=True)
            self._save()
            return True

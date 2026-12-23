"""Isolated manager for custom / modded HearthPilot engine forks (`.zip` upload & Git clone).

Built-in official `vendor/HearthPilot/` is NEVER modified or overwritten.
User-imported forks live under `<project_root>/data/custom_pilots/<engine-id>/`
with metadata in `<project_root>/data/custom_pilots/registry.json`, so users
can freely test community forks (e.g. HSTF or Jassy930/HearthPilot) and switch
back to the default built-in official HearthPilot with one click.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from .paths import resolve_workspace_roots
from .planner import DEFAULT_PILOT_ROOT, _resolve_dotnet, list_checkpoints, list_strategy_labels

CUSTOM_PILOTS_REL = Path("data") / "custom_pilots"
REGISTRY_FILENAME = "registry.json"
MAX_PILOT_ZIP_BYTES = 1536 * 1024 * 1024  # 1.5 GB (forks may bundle weights + C# sources)

_GITHUB_TREE_RE = re.compile(
    r"^(https?://(?:github\.com|gitee\.com|gitlab\.com)/[^/\s]+/[^/\s]+?)(?:\.git)?/tree/([^\s/?#]+)(?:/.*)?$",
    re.IGNORECASE,
)
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/\-]{1,128}$")
_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def _slugify(text: str, fallback: str = "pilot") -> str:
    cleaned = _SLUG_RE.sub("-", str(text or "").strip()).strip("-").lower()
    return (cleaned[:28] or fallback)


def _norm_crlf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def detect_csharp_feature_diff(pilot_root: str | Path) -> bool:
    """Return True if `<pilot_root>/exp/AutoStoneWorker.cs` differs from built-in official."""
    try:
        cand = Path(pilot_root).expanduser().resolve() / "exp" / "AutoStoneWorker.cs"
        official = DEFAULT_PILOT_ROOT.resolve() / "exp" / "AutoStoneWorker.cs"
        if not cand.is_file() or not official.is_file() or cand == official:
            return False
        return _norm_crlf(cand.read_text(encoding="utf-8", errors="ignore")) != _norm_crlf(
            official.read_text(encoding="utf-8", errors="ignore")
        )
    except OSError:
        return False


def _unique_deck_substring_match(text: str, deck_names: set[str]) -> Optional[str]:
    cleaned = str(text or "").strip()
    if not cleaned or "全池" in cleaned:
        return None
    hits = [d for d in deck_names if d and d in cleaned]
    if not hits:
        return None
    maximal = [h for h in hits if not any(other != h and h in other for other in hits)]
    return maximal[0] if len(maximal) == 1 else None


def infer_pilot_root_target_deck(
    pilot_root: str | Path | None,
    *,
    display_name: str = "",
    checkpoint_name: str = "",
    deck_names: Optional[set[str]] = None,
) -> Optional[str]:
    """Infer a single target HearthPilot deck name for a deck-specific custom engine fork.

    Built-in official `vendor/HearthPilot/` is a general multi-deck engine and always
    returns None. Custom forks (e.g. `HSTF 主厨德 训练版`) are matched via:
    1. Unique deck directory under `<pilot_root>/train_decks/<deck>/` (excluding `_shared`).
    2. Single-deck `<pilot_root>/exp/standard-decks.json`.
    3. Unique maximal deck-name match against `display_name`, `<pilot_root>.name`, or checkpoint stem.
    """
    raw_root = str(pilot_root or "").strip()
    if not raw_root:
        return None
    try:
        root = Path(raw_root).expanduser().resolve()
    except OSError:
        return None
    try:
        if root == DEFAULT_PILOT_ROOT.resolve():
            return None
    except OSError:
        pass

    if deck_names is None:
        try:
            labels = list_strategy_labels(pilot_root=root if root.is_dir() else None)
        except Exception:
            labels = {}
        deck_names = {
            k.split(":", 1)[1].strip()
            for k in labels
            if isinstance(k, str) and k.startswith("hearthpilot:") and ":" in k
        }
    if not deck_names:
        return None

    # 1. Deck-specific prior directory: `<pilot_root>/train_decks/<deck_name>/`
    train_decks_dir = root / "train_decks"
    if train_decks_dir.is_dir():
        matched_train_decks: set[str] = set()
        try:
            for child in sorted(train_decks_dir.iterdir()):
                if not child.is_dir() or child.name.startswith((".", "_")):
                    continue
                if child.name in deck_names:
                    matched_train_decks.add(child.name)
                    continue
                for cfg_name in ("prior.json", "mulligan.json"):
                    cfg_file = child / cfg_name
                    if cfg_file.is_file():
                        try:
                            meta = json.loads(cfg_file.read_text(encoding="utf-8"))
                            declared = str(meta.get("deck") or "").strip()
                            if declared in deck_names:
                                matched_train_decks.add(declared)
                                break
                        except Exception:
                            pass
        except OSError:
            pass
        if len(matched_train_decks) == 1:
            return next(iter(matched_train_decks))

    # 2. Single-deck `exp/standard-decks.json`
    std_decks_file = root / "exp" / "standard-decks.json"
    if std_decks_file.is_file():
        try:
            raw_decks = json.loads(std_decks_file.read_text(encoding="utf-8"))
            if isinstance(raw_decks, dict) and len(raw_decks) == 1:
                only_deck = str(next(iter(raw_decks.keys()))).strip()
                if only_deck in deck_names:
                    return only_deck
        except Exception:
            pass

    # 3. Unique deck-name substring in engine display name / folder name / checkpoint stem
    ckpt_stem = Path(checkpoint_name).stem if checkpoint_name else ""
    for text in (display_name, root.name, ckpt_stem):
        matched = _unique_deck_substring_match(text, deck_names)
        if matched:
            return matched
    return None


def parse_git_source(raw_url: str, explicit_branch: str = "") -> tuple[str, str, str]:
    """Validate and normalize a Git URL (including GitHub/Gitee `/tree/<branch>` URLs).

    Returns `(clone_url, branch, default_display_name)`.
    """
    url = str(raw_url or "").strip()
    branch = str(explicit_branch or "").strip()
    if not url:
        raise ValueError("请输入 Git 仓库链接（例如 https://github.com/owner/HearthPilot）。")
    if url.startswith("-") or any(ch.isspace() for ch in url):
        raise ValueError("Git 链接格式无效，不允许包含空格或以 `-` 开头。")

    m_tree = _GITHUB_TREE_RE.match(url)
    if m_tree:
        repo_base = m_tree.group(1).rstrip("/")
        url_branch = m_tree.group(2).strip()
        clone_url = repo_base if repo_base.endswith(".git") else f"{repo_base}.git"
        if not branch:
            branch = url_branch
    elif url.startswith(("https://", "http://", "ssh://")):
        parsed = urlparse(url)
        if not parsed.netloc or not parsed.path.strip("/"):
            raise ValueError("Git 仓库链接不完整，请提供完整的仓库地址。")
        clone_url = url.rstrip("/")
    elif url.startswith("git@") and ":" in url:
        clone_url = url
    else:
        raise ValueError("仅支持 https://、http://、ssh:// 或 git@ 开头的 Git 仓库地址。")

    if branch:
        if branch.startswith("-") or ".." in branch or not _SAFE_BRANCH_RE.match(branch):
            raise ValueError(f"分支名称格式无效：{branch!r}")

    # Build a readable default display name like `Jassy930/HearthPilot (native-sampling)`
    name_part = clone_url.rstrip("/")
    if name_part.endswith(".git"):
        name_part = name_part[:-4]
    if "://" in name_part:
        segs = [s for s in urlparse(name_part).path.split("/") if s]
        repo_label = "/".join(segs[-2:]) if len(segs) >= 2 else (segs[-1] if segs else "CustomPilot")
    else:
        tail = name_part.split(":", 1)[-1]
        segs = [s for s in tail.split("/") if s]
        repo_label = "/".join(segs[-2:]) if len(segs) >= 2 else (segs[-1] if segs else "CustomPilot")
    display_name = f"{repo_label} ({branch})" if branch else repo_label
    return clone_url, branch, display_name


def find_pilot_root_in_dir(search_dir: Path, max_depth: int = 3) -> Optional[Path]:
    """Find the shallowest directory containing `exp/autostone_advisor_bridge.py`."""
    root = Path(search_dir).resolve()
    if (root / "exp" / "autostone_advisor_bridge.py").is_file():
        return root

    queue: list[tuple[Path, int]] = [(root, 0)]
    while queue:
        cur, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        try:
            children = sorted(p for p in cur.iterdir() if p.is_dir())
        except OSError:
            continue
        for child in children:
            if child.name in ("__MACOSX", ".git", "node_modules", ".venv", "venv", "bin", "obj"):
                continue
            if (child / "exp" / "autostone_advisor_bridge.py").is_file():
                return child.resolve()
            queue.append((child, depth + 1))
    return None


def ensure_sabberstone_xmls_offline(pilot_root: Path) -> list[str]:
    """Copy missing SabberStone XMLs from built-in official HearthPilot (offline-safe)."""
    copied: list[str] = []
    dst_parent = pilot_root / "fasterstone" / "SabberStoneCore"
    if not dst_parent.is_dir():
        return copied
    dst_xml_dir = dst_parent / "XMLs"
    src_xml_dir = DEFAULT_PILOT_ROOT.resolve() / "fasterstone" / "SabberStoneCore" / "XMLs"
    if not src_xml_dir.is_dir():
        return copied
    dst_xml_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("CardDefs.xml", "CardDefs.zhCN.xml"):
        dst_f = dst_xml_dir / fname
        src_f = src_xml_dir / fname
        if not dst_f.is_file() and src_f.is_file():
            shutil.copy2(src_f, dst_f)
            copied.append(fname)
    return copied


def _pilot_worker_dll(pilot_root: Path) -> Path:
    return pilot_root / "exp" / "bin" / "Release" / "net10.0" / "Experiment.dll"


def build_pilot_worker_dll(pilot_root: str | Path, *, timeout_sec: int = 300) -> dict[str, Any]:
    """Compile `<pilot_root>/exp/Experiment.csproj` into `Experiment.dll` via `.NET 10`."""
    root = Path(pilot_root).expanduser().resolve()
    copied_xmls = ensure_sabberstone_xmls_offline(root)
    csproj = root / "exp" / "Experiment.csproj"
    if not csproj.is_file():
        raise FileNotFoundError(f"未找到 C# 工程文件：{csproj}")

    env = dict(os.environ)
    if runtime := env.get("HPC_RUNTIME"):
        # The application's private dotnet host has no build SDK.
        env["PATH"] = os.pathsep.join(
            entry for entry in env.get("PATH", "").split(os.pathsep)
            if entry and Path(entry) != Path(runtime) / "dotnet"
        )
        dotnet = shutil.which("dotnet", path=env["PATH"])
    else:
        dotnet = _resolve_dotnet()
    if not dotnet or not Path(dotnet).is_file():
        raise RuntimeError("编译自定义引擎源码需要单独安装 .NET 10 SDK。内置引擎可直接使用。")

    dotnet_dir = str(Path(dotnet).resolve().parent)
    env["DOTNET_ROOT"] = dotnet_dir
    cur_path = env.get("PATH", "")
    if dotnet_dir not in cur_path.split(os.pathsep):
        env["PATH"] = f"{dotnet_dir}{os.pathsep}{cur_path}"

    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            [dotnet, "build", str(csproj), "-c", "Release"],
            cwd=str(root / "exp"),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"dotnet build 超时（超过 {timeout_sec} 秒），请检查网络或 NuGet 源。") from exc

    elapsed = round(time.monotonic() - t0, 2)
    combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    log_tail = "\n".join(combined.splitlines()[-25:])
    dll = _pilot_worker_dll(root)
    if proc.returncode != 0 or not dll.is_file():
        raise RuntimeError(
            f"Experiment.dll 编译失败（退出码 {proc.returncode}，耗时 {elapsed}s）：\n{log_tail[-1000:]}"
        )

    return {
        "ok": True,
        "worker_dll": str(dll),
        "elapsed_sec": elapsed,
        "copied_xmls": copied_xmls,
        "log_tail": log_tail,
    }


def _safe_extract_zip(zf: zipfile.ZipFile, dest_dir: Path) -> None:
    dest_resolved = dest_dir.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    for info in zf.infolist():
        raw_name = info.filename
        if not raw_name or raw_name.startswith("__MACOSX/") or "/__MACOSX/" in raw_name:
            continue
        parts = Path(raw_name).parts
        if any(p.startswith("._") for p in parts):
            continue
        target = (dest_resolved / raw_name).resolve()
        try:
            target.relative_to(dest_resolved)
        except ValueError as exc:
            raise ValueError(f"压缩包包含非法路径（拒绝解压）：{raw_name}") from exc
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info, "r") as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for fname in files:
            try:
                total += (Path(root) / fname).stat().st_size
            except OSError:
                pass
    return total


class CustomPilotManager:
    """Thread-safe manager for isolated custom HearthPilot forks under `data/custom_pilots/`."""

    def __init__(self, project_root: str | Path | None = None) -> None:
        if project_root is None:
            project_root = resolve_workspace_roots()[0]
        self._project_root = Path(project_root).expanduser().resolve()
        self._engines_dir = self._project_root / CUSTOM_PILOTS_REL
        self._registry_path = self._engines_dir / REGISTRY_FILENAME
        self._lock = threading.RLock()

    @property
    def engines_dir(self) -> Path:
        return self._engines_dir

    def _read_registry_locked(self) -> dict[str, dict[str, Any]]:
        if not self._registry_path.is_file():
            return {}
        try:
            raw = json.loads(self._registry_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("engines"), dict):
                return dict(raw["engines"])
        except (OSError, ValueError):
            pass
        return {}

    def _write_registry_locked(self, engines: dict[str, dict[str, Any]]) -> None:
        self._engines_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "engines": engines}, ensure_ascii=False, indent=2) + "\n"
        tmp = self._registry_path.with_suffix(".json.tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self._registry_path)

    def _resolve_entry_root(self, rec: dict[str, Any]) -> Path:
        raw = str(rec.get("root_rel") or rec.get("root_path") or "").strip()
        p = Path(raw)
        return p.resolve() if p.is_absolute() else (self._project_root / p).resolve()

    def _format_engine(
        self,
        eid: str,
        rec: dict[str, Any],
        active_resolved: Optional[Path],
    ) -> Optional[dict[str, Any]]:
        root = self._resolve_entry_root(rec)
        if not root.is_dir() or not (root / "exp" / "autostone_advisor_bridge.py").is_file():
            return None
        dll = _pilot_worker_dll(root)
        ckpts = [p.name for p in list_checkpoints(root)]
        try:
            rel_str = str(root.relative_to(self._project_root))
        except ValueError:
            rel_str = str(root)
        source_type = str(rec.get("source_type") or "zip")
        size_bytes = int(rec.get("size_bytes") or 0)
        if size_bytes <= 0:
            size_bytes = _dir_size_bytes(root)
        return {
            "id": eid,
            "name": str(rec.get("name") or root.name),
            "source_type": source_type,
            "source_label": "Git 仓库" if source_type == "git" else "ZIP 压缩包",
            "source_url": str(rec.get("source_url") or ""),
            "branch": str(rec.get("branch") or ""),
            "root_path": str(root),
            "root_rel": rel_str,
            "is_active": active_resolved is not None and root == active_resolved,
            "dll_ready": dll.is_file(),
            "has_csproj": (root / "exp" / "Experiment.csproj").is_file(),
            "csharp_feature_diff": detect_csharp_feature_diff(root),
            "checkpoints": ckpts,
            "checkpoint_count": len(ckpts),
            "size_mb": round(size_bytes / (1024 * 1024), 1),
            "created_at": float(rec.get("created_at") or root.stat().st_mtime),
        }

    def list_engines(self, active_pilot_root: str | Path | None = None) -> list[dict[str, Any]]:
        active_resolved: Optional[Path] = None
        if active_pilot_root:
            p = Path(active_pilot_root).expanduser()
            active_resolved = p.resolve() if p.is_absolute() else (self._project_root / p).resolve()
        with self._lock:
            reg = self._read_registry_locked()
            items: list[dict[str, Any]] = []
            dirty = False
            for eid in list(reg.keys()):
                item = self._format_engine(eid, reg[eid], active_resolved)
                if item is None:
                    reg.pop(eid, None)
                    dirty = True
                else:
                    items.append(item)
            if dirty:
                self._write_registry_locked(reg)
        items.sort(key=lambda x: x["created_at"], reverse=True)
        return items

    def get_engine(self, pilot_id: str, active_pilot_root: str | Path | None = None) -> Optional[dict[str, Any]]:
        pid = str(pilot_id or "").strip()
        if not pid:
            return None
        for item in self.list_engines(active_pilot_root=active_pilot_root):
            if item["id"] == pid:
                return item
        return None

    def _finalize_imported_engine(
        self,
        *,
        container_dir: Path,
        pilot_root: Path,
        eid: str,
        display_name: str,
        source_type: str,
        source_url: str,
        branch: str,
        auto_build: bool,
        force_build: bool = False,
    ) -> dict[str, Any]:
        copied_xmls = ensure_sabberstone_xmls_offline(pilot_root)
        dll_ready = _pilot_worker_dll(pilot_root).is_file()
        build_info: Optional[dict[str, Any]] = None
        build_warning = ""
        if auto_build and (force_build or not dll_ready):
            try:
                build_info = build_pilot_worker_dll(pilot_root)
                dll_ready = True
            except Exception as exc:
                build_warning = str(exc)

        size_bytes = _dir_size_bytes(container_dir)
        try:
            root_rel = str(pilot_root.resolve().relative_to(self._project_root))
        except ValueError:
            root_rel = str(pilot_root.resolve())
        try:
            container_rel = str(container_dir.resolve().relative_to(self._project_root))
        except ValueError:
            container_rel = str(container_dir.resolve())

        rec = {
            "name": display_name[:64],
            "source_type": source_type,
            "source_url": source_url,
            "branch": branch,
            "root_rel": root_rel,
            "container_rel": container_rel,
            "size_bytes": size_bytes,
            "created_at": time.time(),
        }
        with self._lock:
            reg = self._read_registry_locked()
            reg[eid] = rec
            self._write_registry_locked(reg)

        engine = self._format_engine(eid, rec, None)
        assert engine is not None
        return {
            "engine": engine,
            "copied_xmls": copied_xmls,
            "built": bool(build_info and build_info.get("ok")),
            "build_info": build_info,
            "build_warning": build_warning,
        }

    def import_zip(
        self,
        *,
        filename: str = "",
        file_path: str = "",
        raw_bytes: Optional[bytes] = None,
        custom_name: str = "",
        auto_build: bool = True,
        force_build: bool = False,
    ) -> dict[str, Any]:
        src_path: Optional[Path] = None
        if file_path:
            src_path = Path(file_path).expanduser().resolve()
            if not src_path.is_file():
                raise ValueError(f"找不到上传的压缩包：{src_path}")
            if src_path.stat().st_size > MAX_PILOT_ZIP_BYTES:
                raise ValueError("压缩包体积超过 1.5 GB 限制。")
            filename = filename or src_path.name
        elif raw_bytes is not None:
            if len(raw_bytes) > MAX_PILOT_ZIP_BYTES:
                raise ValueError("压缩包体积超过 1.5 GB 限制。")
            if not raw_bytes:
                raise ValueError("上传的压缩包内容为空。")
        else:
            raise ValueError("请先选择要上传的魔改 HearthPilot `.zip` 压缩包。")

        stem = Path(filename or "custom-pilot.zip").stem
        display_name = str(custom_name or "").strip() or stem
        eid = f"pilot-{_slugify(stem)}-{uuid.uuid4().hex[:6]}"
        self._engines_dir.mkdir(parents=True, exist_ok=True)
        container_dir = self._engines_dir / eid

        try:
            if src_path is not None:
                with zipfile.ZipFile(src_path, "r") as zf:
                    _safe_extract_zip(zf, container_dir)
            else:
                import io

                with zipfile.ZipFile(io.BytesIO(raw_bytes or b""), "r") as zf:
                    _safe_extract_zip(zf, container_dir)

            pilot_root = find_pilot_root_in_dir(container_dir)
            if pilot_root is None:
                raise ValueError(
                    "压缩包内未找到有效的 HearthPilot 目录（缺少 exp/autostone_advisor_bridge.py）。"
                )
            return self._finalize_imported_engine(
                container_dir=container_dir,
                pilot_root=pilot_root,
                eid=eid,
                display_name=display_name,
                source_type="zip",
                source_url=Path(filename).name if filename else "uploaded.zip",
                branch="",
                auto_build=auto_build,
                force_build=force_build,
            )
        except Exception:
            shutil.rmtree(container_dir, ignore_errors=True)
            raise

    def clone_git(
        self,
        *,
        url: str,
        branch: str = "",
        custom_name: str = "",
        auto_build: bool = True,
        timeout_sec: int = 240,
    ) -> dict[str, Any]:
        clone_url, resolved_branch, default_name = parse_git_source(url, branch)
        git_bin = shutil.which("git")
        if not git_bin:
            raise RuntimeError("系统未安装 git，无法拉取远程仓库（请先安装 Git 或改用 .zip 上传）。")

        display_name = str(custom_name or "").strip() or default_name
        eid = f"pilot-{_slugify(display_name, 'git')}-{uuid.uuid4().hex[:6]}"
        self._engines_dir.mkdir(parents=True, exist_ok=True)
        container_dir = self._engines_dir / eid

        cmd = [git_bin, "clone", "--depth", "1"]
        if resolved_branch:
            cmd.extend(["--branch", resolved_branch])
        cmd.extend(["--", clone_url, str(container_dir)])

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
            if proc.returncode != 0:
                err_tail = "\n".join(((proc.stderr or "") + "\n" + (proc.stdout or "")).strip().splitlines()[-10:])
                raise RuntimeError(f"Git 拉取失败（退出码 {proc.returncode}）：{err_tail}")

            pilot_root = find_pilot_root_in_dir(container_dir)
            if pilot_root is None:
                raise ValueError(
                    "拉取的仓库中未找到有效的 HearthPilot 目录（缺少 exp/autostone_advisor_bridge.py）。"
                )
            return self._finalize_imported_engine(
                container_dir=container_dir,
                pilot_root=pilot_root,
                eid=eid,
                display_name=display_name,
                source_type="git",
                source_url=clone_url,
                branch=resolved_branch,
                auto_build=auto_build,
                force_build=False,
            )
        except Exception:
            shutil.rmtree(container_dir, ignore_errors=True)
            raise

    def rebuild_engine(self, pilot_id: str) -> dict[str, Any]:
        pid = str(pilot_id or "").strip()
        with self._lock:
            reg = self._read_registry_locked()
            rec = reg.get(pid)
            if rec is None:
                raise ValueError(f"未找到自定义引擎：{pid}")
            root = self._resolve_entry_root(rec)
        build_info = build_pilot_worker_dll(root)
        engine = self.get_engine(pid)
        return {"ok": True, "engine": engine, "build_info": build_info}

    def delete_engine(self, pilot_id: str) -> dict[str, Any]:
        pid = str(pilot_id or "").strip()
        with self._lock:
            reg = self._read_registry_locked()
            rec = reg.get(pid)
            if rec is None:
                raise ValueError(f"未找到自定义引擎：{pid}")
            container_raw = str(rec.get("container_rel") or rec.get("root_rel") or "")
            container = (self._project_root / container_raw).resolve()
            engines_root = self._engines_dir.resolve()
            try:
                container.relative_to(engines_root)
            except ValueError as exc:
                raise ValueError("安全校验失败：拒绝删除自定义引擎目录之外的路径。") from exc
            if container == engines_root:
                raise ValueError("安全校验失败：不能删除引擎根目录。")
            root = self._resolve_entry_root(rec)
            reg.pop(pid, None)
            self._write_registry_locked(reg)

        if container.exists():
            shutil.rmtree(container, ignore_errors=True)
        return {"ok": True, "deleted_id": pid, "deleted_root": str(root)}

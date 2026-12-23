"""Self-contained portable AutoStone model bundle (`.zip` with `torch.export` `.pt2` graphs).

Allows community authors who modify neural network layers (e.g. extra attention,
normalization, MLP, or action-body layers on top of HearthPilot V8) to export a
single zero-code `.zip` bundle (`portable_model.json` + `policy_value.pt2` +
optional `delta_adv.pt2` / `clock_head.pt2`).

End users can import that single `.zip` directly into HearthPilot-Client's Model
Manager for live auto-battle, read-only overlay advice, and paired evaluation
against official checkpoints — with ZERO external engine source directory
switching and ZERO untrusted `.py` code execution.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
import io
import json
from pathlib import Path
import sys
from threading import Thread
import time
from typing import Any, Optional
import zipfile

import torch
from torch import nn
from ._training_metadata import (
    PORTABLE_FORMAT_VERSION,
    PORTABLE_MANIFEST_FILENAME,
    _find_manifest_member,
    is_portable_model_path,
    is_portable_zip_bytes,
    read_portable_manifest,
)

# Keys synced into `portable_model.json["config"]` so upstream `autostone_gpu_server`
# and C# `AutoStoneGpuClient` receive exact protocol dimensions and masking flags.
_CONFIG_EXPORT_KEYS = (
    "sem_dim",
    "emb_dim",
    "d_model",
    "n_heads",
    "ffn_dim",
    "history_layers",
    "state_layers",
    "n_plan_tokens",
    "policy_hidden",
    "value_hidden",
    "dropout",
    "value_dropout",
    "max_events",
    "dense_dim",
    "tok_attr_dim",
    "max_comp",
    "event_delta_dim",
    "ev_type_vocab",
    "use_omniscient_critic",
    "arch_version",
    "use_delta_head",
    "delta_arch",
    "mask_eot_dead_features",
    "use_clock_head",
    "history_mode",
    "eot_mask_version",
)


def _move_exported_program(ep: Any, device: str | torch.device) -> nn.Module:
    """Relocate a `torch.export.ExportedProgram` cleanly to CPU / MPS / CUDA."""
    target = torch.device(device)

    def _remap(val: Any) -> Any:
        if isinstance(val, torch.device):
            return target
        if isinstance(val, (list, tuple)):
            return type(val)(_remap(x) for x in val)
        if isinstance(val, dict):
            return {k: _remap(v) for k, v in val.items()}
        return val

    for node in ep.graph.nodes:
        if node.kwargs:
            node.kwargs = _remap(dict(node.kwargs))
        if node.args:
            node.args = _remap(node.args)
    ep.graph.lint()
    mod = ep.module()
    mod.to(target)
    return mod


class _PortableModelConfig:
    """Hashable, mutable config matching upstream `AutoStoneConfig` for `InferenceWorker` batch keys."""

    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)

    def __repr__(self) -> str:
        items = ", ".join(f"{k}={v!r}" for k, v in self.__dict__.items())
        return f"_PortableModelConfig({items})"


def _cfg_namespace(raw_cfg: dict[str, Any]) -> _PortableModelConfig:
    return _PortableModelConfig(
        sem_dim=int(raw_cfg.get("sem_dim", 256)),
        emb_dim=int(raw_cfg.get("emb_dim", 256)),
        d_model=int(raw_cfg.get("d_model", 256)),
        n_heads=int(raw_cfg.get("n_heads", 8)),
        ffn_dim=int(raw_cfg.get("ffn_dim", 1024)),
        history_layers=int(raw_cfg.get("history_layers", 3)),
        state_layers=int(raw_cfg.get("state_layers", 3)),
        n_plan_tokens=int(raw_cfg.get("n_plan_tokens", 2)),
        policy_hidden=int(raw_cfg.get("policy_hidden", 256)),
        value_hidden=int(raw_cfg.get("value_hidden", 192)),
        dropout=float(raw_cfg.get("dropout", 0.10)),
        value_dropout=float(raw_cfg.get("value_dropout", 0.30)),
        max_events=int(raw_cfg.get("max_events", 256)),
        dense_dim=int(raw_cfg.get("dense_dim", 128)),
        tok_attr_dim=int(raw_cfg.get("tok_attr_dim", 44)),
        max_comp=int(raw_cfg.get("max_comp", 6)),
        event_delta_dim=int(raw_cfg.get("event_delta_dim", 6)),
        ev_type_vocab=int(raw_cfg.get("ev_type_vocab", 16)),
        use_omniscient_critic=bool(raw_cfg.get("use_omniscient_critic", True)),
        arch_version=int(raw_cfg.get("arch_version", 3)),
        use_delta_head=bool(raw_cfg.get("use_delta_head", False)),
        delta_arch=int(raw_cfg.get("delta_arch", 1)),
        mask_eot_dead_features=bool(raw_cfg.get("mask_eot_dead_features", False)),
        use_clock_head=bool(raw_cfg.get("use_clock_head", False)),
        history_mode=str(raw_cfg.get("history_mode", "none") or "none"),
        eot_mask_version=int(raw_cfg.get("eot_mask_version", 1)),
    )


class _PolicyValueExportWrapper(nn.Module):
    def __init__(self, model: nn.Module, *, include_history: bool = False) -> None:
        super().__init__()
        self.model = model
        self.include_history = include_history

    def forward(
        self,
        dense: torch.Tensor,
        deck: torch.Tensor,
        deck_counts: torch.Tensor,
        played: torch.Tensor,
        played_counts: torch.Tensor,
        tok_ids: torch.Tensor,
        tok_zone: torch.Tensor,
        tok_slot: torch.Tensor,
        tok_attrs: torch.Tensor,
        tok_comp_ids: torch.Tensor,
        tok_comp_roles: torch.Tensor,
        tok_mask: torch.Tensor,
        act_info: torch.Tensor,
        act_ids: torch.Tensor,
        act_flags: torch.Tensor,
        act_mask: torch.Tensor,
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        batch = {
            "dense": dense,
            "deck": deck,
            "deck_counts": deck_counts,
            "played": played,
            "played_counts": played_counts,
            "tok_ids": tok_ids,
            "tok_zone": tok_zone,
            "tok_slot": tok_slot,
            "tok_attrs": tok_attrs,
            "tok_comp_ids": tok_comp_ids,
            "tok_comp_roles": tok_comp_roles,
            "tok_mask": tok_mask,
            "act_info": act_info,
            "act_ids": act_ids,
            "act_flags": act_flags,
            "act_mask": act_mask,
        }
        out = self.model(batch, return_aux=False, return_rep=True)
        return (
            out["value_logit"].contiguous(),
            out["policy_logits"].contiguous(),
            out["state_rep"].contiguous(),
            out["tok_rep"].contiguous(),
            out["tok_mask"].contiguous(),
        )


class _DeltaHeadExportWrapper(nn.Module):
    """Lightweight standalone wrapper holding ONLY `delta_adv_head` + `delta_xattn`."""

    def __init__(self, model: Any) -> None:
        super().__init__()
        self.delta_adv_head = model.delta_adv_head
        self.delta_xattn = model.delta_xattn

    def forward(
        self,
        h_root: torch.Tensor,
        h_eot: torch.Tensor,
        root_tok: torch.Tensor,
        root_mask: torch.Tensor,
        eot_tok: torch.Tensor,
        eot_mask: torch.Tensor,
    ) -> torch.Tensor:
        feat = torch.cat((h_eot, h_eot - h_root, h_eot * h_root), dim=-1)
        base = self.delta_adv_head(feat).squeeze(-1).float()
        if self.delta_xattn is not None:
            base = base + self.delta_xattn(root_tok, root_mask, eot_tok, eot_mask)
        return base


class _ClockHeadExportWrapper(nn.Module):
    def __init__(self, model: Any) -> None:
        super().__init__()
        self.clock_head = model.clock_head

    def forward(self, state_rep: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        out = self.clock_head(state_rep)
        return out["goldfish_logits"], out["survival_logits"]


class PortableAutoStoneAdapter:
    """Drop-in runtime adapter exposing the exact `AutoStoneNet` inference contract."""

    def __init__(
        self,
        *,
        pv_module: nn.Module,
        delta_module: Optional[nn.Module],
        clock_module: Optional[nn.Module],
        cfg: _PortableModelConfig,
        has_delta_xattn: bool,
        device: torch.device,
    ) -> None:
        self._pv = pv_module
        self._delta = delta_module
        self._clock = clock_module
        self.config = cfg
        self.device = device
        self.training = False
        # Upstream `autostone_gpu_server._predict_eager` checks `model.delta_xattn is not None`
        # to decide whether to pass token representations into `predict_delta_adv`.
        self.delta_xattn = True if (delta_module is not None and has_delta_xattn) else None
        self.delta_adv_head = True if delta_module is not None else None
        self.clock_head = True if clock_module is not None else None

    def eval(self) -> "PortableAutoStoneAdapter":
        self.training = False
        return self

    def __call__(
        self,
        batch: dict[str, torch.Tensor],
        return_aux: bool = False,
        return_rep: bool = False,
    ) -> dict[str, torch.Tensor]:
        del return_aux
        dense = batch["dense"]
        bsz = int(dense.shape[0])
        dev = dense.device

        deck = batch["deck"]
        deck_counts = batch["deck_counts"]
        if deck.shape[1] == 0:
            deck = torch.zeros((bsz, 1), dtype=torch.long, device=dev)
            deck_counts = torch.zeros((bsz, 1), dtype=dense.dtype, device=dev)

        played = batch["played"]
        played_counts = batch["played_counts"]
        if played.shape[1] == 0:
            played = torch.zeros((bsz, 1), dtype=torch.long, device=dev)
            played_counts = torch.zeros((bsz, 1), dtype=dense.dtype, device=dev)

        tok_ids = batch["tok_ids"]
        tok_zone = batch["tok_zone"]
        tok_slot = batch["tok_slot"]
        tok_attrs = batch["tok_attrs"]
        tok_mask = batch["tok_mask"]
        orig_tok_len = int(tok_ids.shape[1])

        if orig_tok_len == 0:
            tok_ids = torch.zeros((bsz, 1), dtype=torch.long, device=dev)
            tok_zone = torch.zeros((bsz, 1), dtype=torch.long, device=dev)
            tok_slot = torch.zeros((bsz, 1), dtype=torch.long, device=dev)
            tok_attrs = torch.zeros((bsz, 1, self.config.tok_attr_dim), dtype=dense.dtype, device=dev)
            tok_mask = torch.zeros((bsz, 1), dtype=torch.bool, device=dev)

        if "tok_comp_ids" in batch and batch["tok_comp_ids"].shape[1] == tok_ids.shape[1]:
            tok_comp_ids = batch["tok_comp_ids"]
            tok_comp_roles = batch["tok_comp_roles"]
        else:
            t_len = int(tok_ids.shape[1])
            mc = max(1, int(self.config.max_comp))
            tok_comp_ids = torch.zeros((bsz, t_len, mc), dtype=torch.long, device=dev)
            tok_comp_roles = torch.zeros((bsz, t_len, mc), dtype=torch.long, device=dev)

        act_info = batch["act_info"]
        act_ids = batch["act_ids"]
        act_flags = batch["act_flags"]
        act_mask = batch["act_mask"]
        orig_act_len = int(act_info.shape[1])
        if orig_act_len == 0:
            act_info = torch.zeros((bsz, 1, 5), dtype=torch.long, device=dev)
            act_ids = torch.zeros((bsz, 1, 2), dtype=torch.long, device=dev)
            act_flags = torch.zeros((bsz, 1, 4), dtype=dense.dtype, device=dev)
            act_mask = torch.zeros((bsz, 1), dtype=torch.bool, device=dev)

        value_logit, policy_logits, state_rep, tok_rep, out_tok_mask = self._pv(
            dense.contiguous(),
            deck.long().contiguous(),
            deck_counts.contiguous(),
            played.long().contiguous(),
            played_counts.contiguous(),
            tok_ids.long().contiguous(),
            tok_zone.long().contiguous(),
            tok_slot.long().contiguous(),
            tok_attrs.contiguous(),
            tok_comp_ids.long().contiguous(),
            tok_comp_roles.long().contiguous(),
            tok_mask.bool().contiguous(),
            act_info.long().contiguous(),
            act_ids.long().contiguous(),
            act_flags.contiguous(),
            act_mask.bool().contiguous(),
        )

        if orig_act_len == 0:
            policy_logits = value_logit.new_empty((bsz, 0))

        result: dict[str, torch.Tensor] = {
            "value_logit": value_logit,
            "policy_logits": policy_logits,
        }
        if return_rep:
            result["state_rep"] = state_rep.contiguous()
            result["tok_rep"] = (tok_rep[:, :orig_tok_len] if orig_tok_len else tok_rep[:, :1]).contiguous()
            result["tok_mask"] = (out_tok_mask[:, :orig_tok_len] if orig_tok_len else out_tok_mask[:, :1]).contiguous()
        return result

    def predict_delta_adv(
        self,
        h_root: torch.Tensor,
        h_eot: torch.Tensor,
        root_tok: Optional[torch.Tensor] = None,
        root_mask: Optional[torch.Tensor] = None,
        eot_tok: Optional[torch.Tensor] = None,
        eot_mask: Optional[torch.Tensor] = None,
    ) -> torch.Tensor:
        if self._delta is None:
            raise ValueError("该便携模型不含 Delta 评估头")
        bsz = max(int(h_root.shape[0]), int(h_eot.shape[0]))
        dev = h_root.device
        d_model = int(self.config.d_model)
        if h_root.shape[0] == 1 and bsz > 1:
            h_root = h_root.expand(bsz, -1)
        if h_eot.shape[0] == 1 and bsz > 1:
            h_eot = h_eot.expand(bsz, -1)
        if root_tok is None or root_tok.shape[1] == 0:
            root_tok = torch.zeros((bsz, 1, d_model), dtype=h_root.dtype, device=dev)
            root_mask = torch.zeros((bsz, 1), dtype=torch.bool, device=dev)
        else:
            if root_tok.shape[0] == 1 and bsz > 1:
                root_tok = root_tok.expand(bsz, -1, -1)
            if root_mask is not None and root_mask.shape[0] == 1 and bsz > 1:
                root_mask = root_mask.expand(bsz, -1)
        if eot_tok is None or eot_tok.shape[1] == 0:
            eot_tok = torch.zeros((bsz, 1, d_model), dtype=h_eot.dtype, device=dev)
            eot_mask = torch.zeros((bsz, 1), dtype=torch.bool, device=dev)
        else:
            if eot_tok.shape[0] == 1 and bsz > 1:
                eot_tok = eot_tok.expand(bsz, -1, -1)
            if eot_mask is not None and eot_mask.shape[0] == 1 and bsz > 1:
                eot_mask = eot_mask.expand(bsz, -1)
        assert root_mask is not None and eot_mask is not None
        # `torch.export` `.pt2` guards require contiguous strides; upstream `autostone_gpu_server`
        # passes `.expand(N, ...)` zero-stride views for `h_root` / `root_tok` / `root_mask` whenever
        # evaluating N >= 2 candidate end-of-turn lines.
        return self._delta(
            h_root.contiguous(),
            h_eot.contiguous(),
            root_tok.contiguous(),
            root_mask.bool().contiguous(),
            eot_tok.contiguous(),
            eot_mask.bool().contiguous(),
        )

    def predict_clock(self, state_rep: torch.Tensor) -> dict[str, torch.Tensor]:
        if self._clock is None:
            raise ValueError("该便携模型不含 Clock 评估头")
        goldfish, survival = self._clock(state_rep.contiguous())
        return {"goldfish_logits": goldfish, "survival_logits": survival}


def load_portable_model(
    path: str | Path,
    device: str | torch.device = "cpu",
) -> tuple[PortableAutoStoneAdapter, dict[str, int]]:
    """Load a self-contained portable model (from `.zip` or unpacked dir) without source code."""
    from torch.export import load as export_load

    p = Path(path)
    target_device = torch.device(device)

    if p.is_file() and p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p, "r") as zf:
            manifest_member = _find_manifest_member(zf)
            if not manifest_member:
                raise ValueError(f"压缩包内缺少 {PORTABLE_MANIFEST_FILENAME}")
            prefix = str(Path(manifest_member).parent)
            if prefix == ".":
                prefix = ""

            def _read_bytes(rel: str) -> bytes:
                full = f"{prefix}/{rel}" if prefix else rel
                return zf.read(full)

            meta = json.loads(zf.read(manifest_member).decode("utf-8"))
            files = meta.get("files") or {}
            pv_bytes = _read_bytes(str(files.get("policy_value") or "policy_value.pt2"))
            delta_name = files.get("delta_adv")
            delta_bytes = _read_bytes(str(delta_name)) if delta_name else None
            clock_name = files.get("clock_head")
            clock_bytes = _read_bytes(str(clock_name)) if clock_name else None
    else:
        base_dir = p.parent if p.name == PORTABLE_MANIFEST_FILENAME else p
        meta = read_portable_manifest(base_dir)
        files = meta.get("files") or {}
        pv_bytes = (base_dir / str(files.get("policy_value") or "policy_value.pt2")).read_bytes()
        delta_name = files.get("delta_adv")
        delta_bytes = (base_dir / str(delta_name)).read_bytes() if delta_name else None
        clock_name = files.get("clock_head")
        clock_bytes = (base_dir / str(clock_name)).read_bytes() if clock_name else None

    if meta.get("format") != PORTABLE_FORMAT_VERSION:
        raise ValueError(f"不支持的便携模型版本：{meta.get('format')!r}")

    raw_vocab = meta.get("vocab")
    if isinstance(raw_vocab, dict):
        vocab = {str(k): int(v) for k, v in raw_vocab.items()}
    elif isinstance(raw_vocab, list):
        vocab = {str(tok): idx for idx, tok in enumerate(raw_vocab)}
    else:
        raise ValueError("便携模型缺少有效词表 vocab")

    raw_cfg = meta.get("config") or {}
    cfg = _cfg_namespace(raw_cfg)

    pv_mod = _move_exported_program(export_load(io.BytesIO(pv_bytes)), target_device)
    delta_mod = (
        _move_exported_program(export_load(io.BytesIO(delta_bytes)), target_device)
        if delta_bytes
        else None
    )
    clock_mod = (
        _move_exported_program(export_load(io.BytesIO(clock_bytes)), target_device)
        if clock_bytes
        else None
    )
    adapter = PortableAutoStoneAdapter(
        pv_module=pv_mod,
        delta_module=delta_mod,
        clock_module=clock_mod,
        cfg=cfg,
        has_delta_xattn=bool(raw_cfg.get("has_delta_xattn", False)),
        device=target_device,
    )
    return adapter, vocab


def _make_dummy_tensors(
    cfg: _PortableModelConfig,
    vocab_size: int,
    *,
    bsz: int,
    tok_len: int,
    act_len: int,
    deck_len: int = 8,
    played_len: int = 6,
    seed: int = 42,
) -> tuple[torch.Tensor, ...]:
    gen = torch.Generator().manual_seed(seed)
    mc = max(1, int(cfg.max_comp))
    return (
        torch.randn((bsz, int(cfg.dense_dim)), generator=gen),
        torch.randint(0, max(2, vocab_size), (bsz, deck_len), dtype=torch.long, generator=gen),
        torch.rand((bsz, deck_len), generator=gen),
        torch.randint(0, max(2, vocab_size), (bsz, played_len), dtype=torch.long, generator=gen),
        torch.rand((bsz, played_len), generator=gen),
        torch.randint(0, max(2, vocab_size), (bsz, tok_len), dtype=torch.long, generator=gen),
        torch.randint(1, 9, (bsz, tok_len), dtype=torch.long, generator=gen),
        torch.randint(0, 10, (bsz, tok_len), dtype=torch.long, generator=gen),
        torch.randn((bsz, tok_len, int(cfg.tok_attr_dim)), generator=gen),
        torch.randint(0, max(2, vocab_size), (bsz, tok_len, mc), dtype=torch.long, generator=gen),
        torch.randint(0, 4, (bsz, tok_len, mc), dtype=torch.long, generator=gen),
        torch.ones((bsz, tok_len), dtype=torch.bool),
        torch.stack(
            [
                torch.randint(0, 12, (bsz, act_len), generator=gen),
                torch.randint(0, tok_len + 1, (bsz, act_len), generator=gen),
                torch.randint(0, tok_len + 1, (bsz, act_len), generator=gen),
                torch.randint(0, 8, (bsz, act_len), generator=gen),
                torch.randint(0, 4, (bsz, act_len), generator=gen),
            ],
            dim=-1,
        ).long(),
        torch.randint(0, max(2, vocab_size), (bsz, act_len, 2), dtype=torch.long, generator=gen),
        torch.rand((bsz, act_len, 4), generator=gen),
        torch.ones((bsz, act_len), dtype=torch.bool),
    )


def validate_portable_model(path: str | Path) -> dict[str, Any]:
    """Validate a portable model bundle by loading its graphs and running a smoke pass."""
    meta = read_portable_manifest(path)
    adapter, vocab = load_portable_model(path, device="cpu")
    cfg = adapter.config
    tensors = _make_dummy_tensors(cfg, len(vocab), bsz=2, tok_len=6, act_len=4, deck_len=5, played_len=3)
    batch = {
        "dense": tensors[0],
        "deck": tensors[1],
        "deck_counts": tensors[2],
        "played": tensors[3],
        "played_counts": tensors[4],
        "tok_ids": tensors[5],
        "tok_zone": tensors[6],
        "tok_slot": tensors[7],
        "tok_attrs": tensors[8],
        "tok_comp_ids": tensors[9],
        "tok_comp_roles": tensors[10],
        "tok_mask": tensors[11],
        "act_info": tensors[12],
        "act_ids": tensors[13],
        "act_flags": tensors[14],
        "act_mask": tensors[15],
    }
    with torch.inference_mode():
        out = adapter(batch, return_rep=True)
        if not torch.isfinite(out["value_logit"]).all():
            raise ValueError("便携模型价值输出含非有限数值")
        if not torch.isfinite(out["policy_logits"]).all():
            raise ValueError("便携模型策略输出含非有限数值")
        if adapter.delta_adv_head is not None:
            # Exercise BOTH bsz=1 and bsz=2 expanded (zero-stride) root views, matching
            # `autostone_gpu_server` EV reranking for multi-action turns.
            adv_single = adapter.predict_delta_adv(
                out["state_rep"][:1],
                out["state_rep"][1:],
                out["tok_rep"][:1],
                out["tok_mask"][:1],
                out["tok_rep"][1:],
                out["tok_mask"][1:],
            )
            adv_expanded = adapter.predict_delta_adv(
                out["state_rep"][:1].expand(2, -1),
                out["state_rep"],
                out["tok_rep"][:1].expand(2, -1, -1),
                out["tok_mask"][:1].expand(2, -1),
                out["tok_rep"],
                out["tok_mask"],
            )
            if not torch.isfinite(adv_single).all() or not torch.isfinite(adv_expanded).all():
                raise ValueError("便携模型 Delta 输出含非有限数值")
    return {
        "vocab_size": len(vocab),
        "arch_version": int(cfg.arch_version),
        "d_model": int(cfg.d_model),
        "has_delta_head": bool(cfg.use_delta_head),
        "display_name": str(meta.get("display_name") or ""),
        "deck_name": str(meta.get("deck_name") or ""),
        "deck_code": str(meta.get("deck_code") or ""),
        "custom_layers": list((meta.get("config") or {}).get("custom_layers") or ()),
    }


def export_portable_model(
    *,
    pilot_dir: str | Path,
    ckpt_path: str | Path,
    out_zip: str | Path,
    display_name: str = "",
    deck_name: str = "",
    deck_code: str = "",
    include_source_pt: bool = False,
) -> dict[str, Any]:
    """Export any official or modded HearthPilot `.pt` checkpoint to a self-contained `.zip`."""
    from torch.export import Dim, export as torch_export, load as export_load, save as export_save
    from .planner import evict_pilot_module_cache

    pilot_root = Path(pilot_dir).expanduser().resolve()
    exp_dir = pilot_root / "exp"
    if not (exp_dir / "train_autostone.py").is_file():
        raise FileNotFoundError(f"未在 {exp_dir} 中找到 train_autostone.py")
    ckpt = Path(ckpt_path).expanduser().resolve()
    if not ckpt.is_file():
        raise FileNotFoundError(f"未找到模型权重：{ckpt}")

    # Load using the author's exact `train_autostone.py`
    evict_pilot_module_cache(pilot_root)
    if str(exp_dir) not in sys.path:
        sys.path.insert(0, str(exp_dir))
    import train_autostone as ta  # noqa: PLC0415

    t0 = time.monotonic()
    model, vocab = ta.load_checkpoint(ckpt, "cpu")
    model.eval()
    cfg = model.config

    if str(getattr(cfg, "history_mode", "none")) != "none":
        raise ValueError(
            f"当前便携导出仅支持 history_mode='none'（实测主流 R12a / 主厨德均为 none），"
            f"收到 history_mode={getattr(cfg, 'history_mode', '')!r}"
        )

    cfg_dict = asdict(cfg) if is_dataclass(cfg) else dict(vars(cfg))
    export_cfg: dict[str, Any] = {k: cfg_dict.get(k) for k in _CONFIG_EXPORT_KEYS if k in cfg_dict}
    export_cfg["has_delta_xattn"] = bool(getattr(model, "delta_xattn", None) is not None)
    export_cfg["use_delta_head"] = bool(getattr(model, "delta_adv_head", None) is not None)
    export_cfg["use_clock_head"] = bool(getattr(model, "clock_head", None) is not None)

    known_official_keys = {
        "sem_dim", "emb_dim", "d_model", "n_heads", "ffn_dim",
        "history_layers", "state_layers", "n_plan_tokens", "policy_hidden",
        "value_hidden", "dropout", "value_dropout", "max_events", "dense_dim",
        "tok_attr_dim", "max_comp", "event_delta_dim", "ev_type_vocab",
        "use_omniscient_critic", "arch_version", "use_delta_head", "delta_arch",
        "mask_eot_dead_features", "eot_mask_version", "use_clock_head", "history_mode",
    }
    custom_layers = sorted(
        k for k, v in cfg_dict.items() if k not in known_official_keys and bool(v)
    )
    export_cfg["custom_layers"] = custom_layers

    # Symbolic dynamic dimensions covering every realistic Hearthstone board & batch
    b_dim = Dim("batch", min=1, max=2048)
    d_dim = Dim("deck_len", min=1, max=512)
    p_dim = Dim("played_len", min=1, max=512)
    t_dim = Dim("tok_len", min=1, max=512)
    a_dim = Dim("act_len", min=1, max=512)
    dyn_pv = (
        {0: b_dim},
        {0: b_dim, 1: d_dim},
        {0: b_dim, 1: d_dim},
        {0: b_dim, 1: p_dim},
        {0: b_dim, 1: p_dim},
        {0: b_dim, 1: t_dim},
        {0: b_dim, 1: t_dim},
        {0: b_dim, 1: t_dim},
        {0: b_dim, 1: t_dim},
        {0: b_dim, 1: t_dim},
        {0: b_dim, 1: t_dim},
        {0: b_dim, 1: t_dim},
        {0: b_dim, 1: a_dim},
        {0: b_dim, 1: a_dim},
        {0: b_dim, 1: a_dim},
        {0: b_dim, 1: a_dim},
    )

    cfg_ns = _cfg_namespace(export_cfg)
    pv_wrap = _PolicyValueExportWrapper(model).eval()
    sample = _make_dummy_tensors(cfg_ns, len(vocab), bsz=3, tok_len=12, act_len=7, deck_len=8, played_len=6)
    ep_pv = torch_export(pv_wrap, sample, dynamic_shapes=dyn_pv, strict=True)
    buf_pv = io.BytesIO()
    export_save(ep_pv, buf_pv)
    pv_bytes = buf_pv.getvalue()

    delta_bytes: Optional[bytes] = None
    delta_wrap: Optional[_DeltaHeadExportWrapper] = None
    if export_cfg["use_delta_head"]:
        with torch.inference_mode():
            ref0 = pv_wrap(*sample)
        delta_wrap = _DeltaHeadExportWrapper(model).eval()
        bd = Dim("delta_batch", min=1, max=2048)
        tr = Dim("root_tok", min=1, max=512)
        te = Dim("eot_tok", min=1, max=512)
        d_state = int(ref0[2].shape[-1])
        d_tok = int(ref0[3].shape[-1])
        # CRITICAL: Always export `delta_adv` with 6 INDEPENDENT, CONTIGUOUS tensors of
        # DISTINCT token lengths (`tr != te`). Passing `(ref0[2], ref0[2], ref0[3], ...)`
        # causes `torch.export` to (1) alias `h_root` with `h_eot` (`h_eot - h_root` -> 0!),
        # and (2) bake a non-contiguous slice stride guard from `ref0[3]` into `delta_adv.pt2`!
        g_delta = torch.Generator().manual_seed(101)
        d_h_root = torch.randn((3, d_state), generator=g_delta, dtype=ref0[2].dtype).contiguous()
        d_h_eot = torch.randn((3, d_state), generator=g_delta, dtype=ref0[2].dtype).contiguous()
        d_root_tok = torch.randn((3, 5, d_tok), generator=g_delta, dtype=ref0[3].dtype).contiguous()
        d_root_mask = torch.ones((3, 5), dtype=torch.bool).contiguous()
        d_eot_tok = torch.randn((3, 7, d_tok), generator=g_delta, dtype=ref0[3].dtype).contiguous()
        d_eot_mask = torch.ones((3, 7), dtype=torch.bool).contiguous()
        ep_delta = torch_export(
            delta_wrap,
            (d_h_root, d_h_eot, d_root_tok, d_root_mask, d_eot_tok, d_eot_mask),
            dynamic_shapes=(
                {0: bd},
                {0: bd},
                {0: bd, 1: tr},
                {0: bd, 1: tr},
                {0: bd, 1: te},
                {0: bd, 1: te},
            ),
            strict=True,
        )
        buf_d = io.BytesIO()
        export_save(ep_delta, buf_d)
        delta_bytes = buf_d.getvalue()

    clock_bytes: Optional[bytes] = None
    if export_cfg["use_clock_head"]:
        with torch.inference_mode():
            ref0 = pv_wrap(*sample)
        clock_wrap = _ClockHeadExportWrapper(model).eval()
        bc = Dim("clock_batch", min=1, max=2048)
        d_state = int(ref0[2].shape[-1])
        c_state = torch.randn((3, d_state), dtype=ref0[2].dtype).contiguous()
        ep_clock = torch_export(clock_wrap, (c_state,), dynamic_shapes=({0: bc},), strict=True)
        buf_c = io.BytesIO()
        export_save(ep_clock, buf_c)
        clock_bytes = buf_c.getvalue()

    # Numerical fidelity check across completely different dynamic shapes (including distinct
    # non-aliased `h_root != h_eot` and `root_tok_len != eot_tok_len` for `delta_adv`)!
    loaded_pv = export_load(io.BytesIO(pv_bytes)).module()
    loaded_delta = export_load(io.BytesIO(delta_bytes)).module() if delta_bytes else None
    max_val_diff = 0.0
    max_pol_diff = 0.0
    max_delta_diff = 0.0
    for shapes in ((1, 3, 1, 1, 1), (5, 17, 11, 10, 8)):
        inp = _make_dummy_tensors(
            cfg_ns, len(vocab), bsz=shapes[0], tok_len=shapes[1], act_len=shapes[2],
            deck_len=shapes[3], played_len=shapes[4], seed=shapes[0] * 31 + shapes[1],
        )
        inp_eot = _make_dummy_tensors(
            cfg_ns, len(vocab), bsz=shapes[0], tok_len=shapes[1] + 2, act_len=shapes[2],
            deck_len=shapes[3], played_len=shapes[4], seed=shapes[0] * 97 + shapes[1] + 7,
        )
        with torch.inference_mode():
            ref = pv_wrap(*inp)
            got = loaded_pv(*inp)
            max_val_diff = max(max_val_diff, float((ref[0] - got[0]).abs().max().item()))
            max_pol_diff = max(max_pol_diff, float((ref[1] - got[1]).abs().max().item()))
            if delta_wrap is not None and loaded_delta is not None:
                ref_eot = pv_wrap(*inp_eot)
                got_eot = loaded_pv(*inp_eot)
                ref_d = delta_wrap(ref[2], ref_eot[2], ref[3], ref[4], ref_eot[3], ref_eot[4])
                got_d = loaded_delta(
                    got[2].contiguous(),
                    got_eot[2].contiguous(),
                    got[3].contiguous(),
                    got[4].contiguous(),
                    got_eot[3].contiguous(),
                    got_eot[4].contiguous(),
                )
                max_delta_diff = max(max_delta_diff, float((ref_d - got_d).abs().max().item()))

    if max(max_val_diff, max_pol_diff, max_delta_diff) > 1e-3:
        raise RuntimeError(
            f"便携导出数值校验未通过：val={max_val_diff:.2e}, pol={max_pol_diff:.2e}, delta={max_delta_diff:.2e}"
        )

    files_map: dict[str, str] = {"policy_value": "policy_value.pt2"}
    if delta_bytes is not None:
        files_map["delta_adv"] = "delta_adv.pt2"
    if clock_bytes is not None:
        files_map["clock_head"] = "clock_head.pt2"
    if include_source_pt:
        files_map["source_pt"] = ckpt.name

    from .custom_pilot import detect_csharp_feature_diff  # noqa: PLC0415

    csharp_feature_diff = detect_csharp_feature_diff(pilot_root)

    manifest = {
        "format": PORTABLE_FORMAT_VERSION,
        "display_name": display_name.strip() or ckpt.stem,
        "deck_name": deck_name.strip(),
        "deck_code": deck_code.strip(),
        "source_checkpoint": ckpt.name,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "torch_version": torch.__version__,
        "csharp_feature_diff": csharp_feature_diff,
        "vocab": {str(k): int(v) for k, v in vocab.items()},
        "config": export_cfg,
        "files": files_map,
        "verification": {
            "max_val_diff": round(max_val_diff, 8),
            "max_pol_diff": round(max_pol_diff, 8),
            "max_delta_diff": round(max_delta_diff, 8),
        },
    }

    out_path = Path(out_zip).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(PORTABLE_MANIFEST_FILENAME, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        zf.writestr("policy_value.pt2", pv_bytes)
        if delta_bytes is not None:
            zf.writestr("delta_adv.pt2", delta_bytes)
        if clock_bytes is not None:
            zf.writestr("clock_head.pt2", clock_bytes)
        if include_source_pt:
            zf.write(ckpt, arcname=ckpt.name)

    elapsed = round(time.monotonic() - t0, 2)
    warning = (
        "检测到该魔改仓库修改了 C# AutoStoneWorker.cs 特征编码：纯便携 .pt2 在官方引擎下可能存在特征尺度偏差导致掉分，"
        "建议直接在「定时与系统 → HearthPilot 神经网络引擎」上传完整魔改引擎 .zip 或通过 Git 链接拉取运行。"
        if csharp_feature_diff
        else ""
    )
    return {
        "out_zip": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "elapsed_sec": elapsed,
        "custom_layers": custom_layers,
        "has_delta_head": bool(delta_bytes),
        "has_clock_head": bool(clock_bytes),
        "csharp_feature_diff": csharp_feature_diff,
        "warning": warning,
        "verification": manifest["verification"],
    }


def build_mixed_inference_worker_class(exp_dir: str | Path) -> type:
    """Return an `InferenceWorker` subclass that seamlessly loads BOTH `.pt` and portable bundles."""
    exp_str = str(Path(exp_dir).resolve())
    if exp_str not in sys.path:
        sys.path.insert(0, exp_str)
    from autostone_gpu_server import InferenceWorker  # noqa: PLC0415
    from train_autostone import eot_mask_tag_ids  # noqa: PLC0415

    class MixedInferenceWorker(InferenceWorker):
        def reload(self, slot, path, *, mask_eot_dead_features=None, eot_mask_version=None):
            if is_portable_model_path(path):
                if not 0 <= slot <= 255:
                    raise ValueError("Slot must be in 0..255")
                model, vocab = load_portable_model(path, self.device)
                model.eval()
                if mask_eot_dead_features is not None:
                    model.config.mask_eot_dead_features = bool(mask_eot_dead_features)
                if eot_mask_version is not None:
                    model.config.eot_mask_version = int(eot_mask_version)
                with self.lock:
                    self.slots[slot] = (
                        model,
                        vocab,
                        model.config,
                        vocab.get("TAG_406", 0),
                        *eot_mask_tag_ids(vocab, model.config),
                    )
                return vocab
            return super().reload(
                slot,
                path,
                mask_eot_dead_features=mask_eot_dead_features,
                eot_mask_version=eot_mask_version,
            )

    return MixedInferenceWorker


@contextmanager
def mixed_gpu_server(
    exp_dir: str | Path,
    *checkpoints: str | Path,
    device: str = "auto",
    bf16: bool = False,
    mask_eot_dead_features: Optional[bool] = None,
    eot_mask_version: Optional[int] = None,
):
    """Context manager running upstream `AutoServer` with mixed `.pt` + portable model support."""
    exp_str = str(Path(exp_dir).resolve())
    if exp_str not in sys.path:
        sys.path.insert(0, exp_str)
    from autostone_gpu_server import AutoServer  # noqa: PLC0415

    if device == "auto":
        if torch.cuda.is_available():
            resolved_dev = "cuda"
        elif getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
            resolved_dev = "mps"
        else:
            resolved_dev = "cpu"
    else:
        resolved_dev = device

    worker_cls = build_mixed_inference_worker_class(exp_dir)
    worker = worker_cls(resolved_dev, bool(bf16), compile_model=False)
    try:
        for slot, ckpt in enumerate(checkpoints):
            worker.reload(
                slot,
                Path(ckpt),
                mask_eot_dead_features=mask_eot_dead_features,
                eot_mask_version=eot_mask_version,
            )
        with AutoServer(("127.0.0.1", 0), worker) as server:
            port = server.server_address[1]
            listener = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            listener.start()
            try:
                yield port
            finally:
                server.shutdown()
                listener.join()
    finally:
        worker.close()

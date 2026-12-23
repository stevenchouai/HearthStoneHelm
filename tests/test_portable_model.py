from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import torch
from torch import nn
from torch.export import Dim, export as torch_export, save as export_save

ROOT = Path(__file__).resolve().parents[1]
for cand in (
    ROOT / "packages" / "hpc-protocol" / "src",
    ROOT / "packages" / "hpc-operator" / "src",
    ROOT / "packages" / "hpc-sim-pilot" / "src",
):
    s = str(cand)
    if cand.is_dir() and s not in sys.path:
        sys.path.insert(0, s)

from hpc_sim_pilot.portable_model import (  # noqa: E402
    PORTABLE_FORMAT_VERSION,
    PORTABLE_MANIFEST_FILENAME,
    is_portable_model_path,
    is_portable_zip_bytes,
    load_portable_model,
    validate_portable_model,
)
from hpc_sim_pilot.training_service import HearthPilotTrainingService  # noqa: E402


class _TinyPV(nn.Module):
    """Minimal AutoStone-compatible graph with custom extra layer (no train_autostone needed)."""

    def __init__(self, dense_dim: int = 8, tok_attr_dim: int = 4, d_model: int = 16) -> None:
        super().__init__()
        self.dense_proj = nn.Linear(dense_dim, d_model)
        self.custom_attr_proj = nn.Linear(tok_attr_dim, d_model)
        self.val_head = nn.Linear(d_model, 1)
        self.pol_head = nn.Linear(4, 1)
        self.d_model = d_model

    def forward(
        self,
        dense, deck, deck_counts, played, played_counts,
        tok_ids, tok_zone, tok_slot, tok_attrs, tok_comp_ids, tok_comp_roles, tok_mask,
        act_info, act_ids, act_flags, act_mask,
    ):
        cls = self.dense_proj(dense)
        tok_rep = self.custom_attr_proj(tok_attrs)
        state_rep = torch.cat((cls, cls), dim=-1)
        value_logit = self.val_head(cls + tok_rep.mean(dim=1)).squeeze(-1).float()
        policy_logits = self.pol_head(act_flags).squeeze(-1).float()
        policy_logits = policy_logits.masked_fill(~act_mask, -torch.inf)
        return value_logit, policy_logits, state_rep, tok_rep, tok_mask


class _TinyDelta(nn.Module):
    def __init__(self, d_model: int = 16) -> None:
        super().__init__()
        self.fc = nn.Linear(d_model * 6, 1)

    def forward(self, h_root, h_eot, root_tok, root_mask, eot_tok, eot_mask):
        feat = torch.cat((h_eot, h_eot - h_root, h_eot * h_root), dim=-1)
        return self.fc(feat).squeeze(-1).float()


def _build_tiny_portable_zip(out_zip: Path) -> Path:
    dense_dim, tok_attr_dim, max_comp, d_model = 8, 4, 2, 16
    vocab = {"<PAD>": 0, "TAG_406": 1, "CORE_FP1_002": 2, "VAC_507": 3}

    pv = _TinyPV(dense_dim, tok_attr_dim, d_model).eval()
    delta = _TinyDelta(d_model).eval()

    b = Dim("batch", min=1, max=64)
    d = Dim("deck_len", min=1, max=32)
    p = Dim("played_len", min=1, max=32)
    t = Dim("tok_len", min=1, max=32)
    a = Dim("act_len", min=1, max=32)
    sample = (
        torch.randn(2, dense_dim),
        torch.zeros(2, 3, dtype=torch.long),
        torch.ones(2, 3),
        torch.zeros(2, 2, dtype=torch.long),
        torch.ones(2, 2),
        torch.ones(2, 4, dtype=torch.long),
        torch.ones(2, 4, dtype=torch.long),
        torch.zeros(2, 4, dtype=torch.long),
        torch.randn(2, 4, tok_attr_dim),
        torch.zeros(2, 4, max_comp, dtype=torch.long),
        torch.zeros(2, 4, max_comp, dtype=torch.long),
        torch.ones(2, 4, dtype=torch.bool),
        torch.zeros(2, 3, 5, dtype=torch.long),
        torch.zeros(2, 3, 2, dtype=torch.long),
        torch.randn(2, 3, 4),
        torch.ones(2, 3, dtype=torch.bool),
    )
    ep_pv = torch_export(
        pv,
        sample,
        dynamic_shapes=(
            {0: b}, {0: b, 1: d}, {0: b, 1: d}, {0: b, 1: p}, {0: b, 1: p},
            {0: b, 1: t}, {0: b, 1: t}, {0: b, 1: t}, {0: b, 1: t}, {0: b, 1: t}, {0: b, 1: t}, {0: b, 1: t},
            {0: b, 1: a}, {0: b, 1: a}, {0: b, 1: a}, {0: b, 1: a},
        ),
        strict=True,
    )
    buf_pv = io.BytesIO()
    export_save(ep_pv, buf_pv)

    bd = Dim("delta_batch", min=1, max=64)
    tr = Dim("root_tok", min=1, max=32)
    te = Dim("eot_tok", min=1, max=32)
    ep_d = torch_export(
        delta,
        (
            torch.randn(2, d_model * 2),
            torch.randn(2, d_model * 2),
            torch.randn(2, 3, d_model),
            torch.ones(2, 3, dtype=torch.bool),
            torch.randn(2, 5, d_model),
            torch.ones(2, 5, dtype=torch.bool),
        ),
        dynamic_shapes=({0: bd}, {0: bd}, {0: bd, 1: tr}, {0: bd, 1: tr}, {0: bd, 1: te}, {0: bd, 1: te}),
        strict=True,
    )
    buf_d = io.BytesIO()
    export_save(ep_d, buf_d)

    manifest = {
        "format": PORTABLE_FORMAT_VERSION,
        "display_name": "测试便携主厨德",
        "deck_name": "主厨德",
        "deck_code": "AAECAZICTEST",
        "vocab": vocab,
        "config": {
            "arch_version": 3,
            "d_model": d_model,
            "dense_dim": dense_dim,
            "tok_attr_dim": tok_attr_dim,
            "max_comp": max_comp,
            "max_events": 16,
            "history_mode": "none",
            "use_delta_head": True,
            "has_delta_xattn": True,
            "use_clock_head": False,
            "mask_eot_dead_features": False,
            "eot_mask_version": 1,
            "custom_layers": ["per_zone_attr", "act_body"],
        },
        "files": {"policy_value": "policy_value.pt2", "delta_adv": "delta_adv.pt2"},
    }
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(PORTABLE_MANIFEST_FILENAME, json.dumps(manifest).encode("utf-8"))
        zf.writestr("policy_value.pt2", buf_pv.getvalue())
        zf.writestr("delta_adv.pt2", buf_d.getvalue())
    return out_zip


def test_portable_zip_load_empty_edges_and_service_lifecycle(tmp_path):
    zip_path = _build_tiny_portable_zip(tmp_path / "tiny-portable.zip")
    raw = zip_path.read_bytes()
    assert is_portable_model_path(zip_path)
    assert is_portable_zip_bytes(raw)

    info = validate_portable_model(zip_path)
    assert info["display_name"] == "测试便携主厨德"
    assert info["deck_name"] == "主厨德"
    assert info["custom_layers"] == ["per_zone_attr", "act_body"]

    # Verify adapter handles empty actions / empty played / empty deck / empty tok cleanly
    adapter, vocab = load_portable_model(zip_path, device="cpu")
    assert len(vocab) == 4
    # Regression guard: upstream `autostone_gpu_server.InferenceWorker` uses `(model, vocab_size, cfg, ...)` as dict key
    batch_key = (adapter, len(vocab), adapter.config, 1, frozenset(), None, 1)
    assert hash(batch_key) is not None
    assert {batch_key: ["ok"]}[batch_key] == ["ok"]
    adapter.config.mask_eot_dead_features = True
    assert adapter.config.mask_eot_dead_features is True
    empty_batch = {
        "dense": torch.randn(3, 8),
        "deck": torch.zeros(3, 0, dtype=torch.long),
        "deck_counts": torch.zeros(3, 0),
        "played": torch.zeros(3, 0, dtype=torch.long),
        "played_counts": torch.zeros(3, 0),
        "tok_ids": torch.zeros(3, 0, dtype=torch.long),
        "tok_zone": torch.zeros(3, 0, dtype=torch.long),
        "tok_slot": torch.zeros(3, 0, dtype=torch.long),
        "tok_attrs": torch.zeros(3, 0, 4),
        "tok_comp_ids": torch.zeros(3, 0, 2, dtype=torch.long),
        "tok_comp_roles": torch.zeros(3, 0, 2, dtype=torch.long),
        "tok_mask": torch.zeros(3, 0, dtype=torch.bool),
        "act_info": torch.zeros(3, 0, 5, dtype=torch.long),
        "act_ids": torch.zeros(3, 0, 2, dtype=torch.long),
        "act_flags": torch.zeros(3, 0, 4),
        "act_mask": torch.zeros(3, 0, dtype=torch.bool),
    }
    with torch.inference_mode():
        out = adapter(empty_batch, return_rep=True)
        assert out["value_logit"].shape == (3,)
        assert out["policy_logits"].shape == (3, 0)
        adv = adapter.predict_delta_adv(out["state_rep"][:1], out["state_rep"][1:2])
        assert adv.shape == (1,)
        # Regression guard: upstream `autostone_gpu_server` expands single root state/tokens to
        # N >= 2 candidate end-of-turn lines (zero-stride non-contiguous view) with distinct `tr != te`.
        h_root_1 = torch.randn(1, 32)
        h_eot_4 = torch.randn(4, 32)
        r_tok_1 = torch.randn(1, 3, 16)
        r_mask_1 = torch.ones(1, 3, dtype=torch.bool)
        e_tok_4 = torch.randn(4, 6, 16)
        e_mask_4 = torch.ones(4, 6, dtype=torch.bool)
        adv_expanded = adapter.predict_delta_adv(
            h_root_1.expand(4, -1),
            h_eot_4,
            r_tok_1.expand(4, -1, -1),
            r_mask_1.expand(4, -1),
            e_tok_4,
            e_mask_4,
        )
        assert adv_expanded.shape == (4,)
        assert torch.isfinite(adv_expanded).all()
        # Non-aliasing guard: changing `h_root` must affect `predict_delta_adv` (never `h_eot - h_eot`)
        adv_shifted = adapter.predict_delta_adv(
            (h_root_1 + 5.0).expand(4, -1),
            h_eot_4,
            r_tok_1.expand(4, -1, -1),
            r_mask_1.expand(4, -1),
            e_tok_4,
            e_mask_4,
        )
        assert not torch.allclose(adv_expanded, adv_shifted)

    # Full TrainingService import -> list -> export -> training-refusal -> delete lifecycle
    svc = HearthPilotTrainingService(project_root=tmp_path)
    res = svc.import_model_or_backup(filename="tiny-portable.zip", raw_bytes=raw)
    assert res["ok"] is True
    assert res["kind"] == "portable"
    model = res["model"]
    assert model["source"] == "portable"
    assert model["is_portable"] is True
    assert model["trainable"] is False
    assert model["primary_deck_label"] == "主厨德"
    assert model["custom_layers"] == ["per_zone_attr", "act_body"]

    # Exporting portable model yields a valid re-packaged portable .zip
    exported_path, exported_name = svc.export_weight_file(model["id"])
    assert exported_name.endswith("-portable.zip")
    assert is_portable_model_path(exported_path)

    # Attempting to train from a portable model must fail cleanly with a Chinese explanation
    svc.environment_overview = lambda: {"online_ready": True, "offline_ready": True, "summary": "ok"}  # type: ignore[method-assign]
    with pytest.raises(ValueError, match="便携推理包"):
        svc.start_training({"mode": "online", "start_model_id": model["id"]})

    # Deleting portable model removes the entire unpacked directory cleanly
    unpacked_dir = Path(model["checkpoint_path"]).parent
    assert unpacked_dir.is_dir()
    del_res = svc.delete_model(model["id"])
    assert del_res["ok"] is True
    assert not unpacked_dir.exists()

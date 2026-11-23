"""Unit tests for 2-node DDP and --resume / --start_epoch support in scripts/train_convnext_ordinal_grader.py."""

from __future__ import annotations

import argparse
import ast
import math
import os
import py_compile
import re
import sys
import warnings
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
TRAIN_SCRIPT = SCRIPTS_DIR / "train_convnext_ordinal_grader.py"

PURE_PYTHON_HELPERS = (
    "compute_grade_weights",
    "strip_module_prefix",
    "get_dist_env",
    "make_lr_lambda",
    "compute_resume_step",
    "advance_scheduler_to_step",
    "build_arg_parser",
    "_clean_tag",
)


def _load_pure_python_helpers() -> dict[str, Any]:
    """Load pure-Python helper functions directly from train_convnext_ordinal_grader.py without requiring torch."""
    source = TRAIN_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(TRAIN_SCRIPT))
    wanted = set(PURE_PYTHON_HELPERS)
    selected = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted]
    assert {n.name for n in selected} == wanted, f"Missing expected helpers in {TRAIN_SCRIPT}"

    mod = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(mod)
    namespace: dict[str, Any] = {
        "__builtins__": __builtins__,
        "Any": Any,
        "Callable": Callable,
        "Counter": Counter,
        "Path": Path,
        "argparse": argparse,
        "math": math,
        "os": os,
        "re": re,
        "warnings": warnings,
    }
    exec(compile(mod, str(TRAIN_SCRIPT), "exec"), namespace)
    return namespace


def _import_train_module() -> Any:
    """Import train_convnext_ordinal_grader when torch + transformers are available."""
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import train_convnext_ordinal_grader as mod

    return mod


# ---------------------------------------------------------------------------
# Non-torch tests (syntax, AST structure, CLI args, pure-Python helpers)
# ---------------------------------------------------------------------------


def test_train_script_compiles_cleanly() -> None:
    compiled = py_compile.compile(str(TRAIN_SCRIPT), doraise=True)
    assert compiled is not None


def test_ast_contains_ddp_and_resume_structure() -> None:
    source = TRAIN_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(TRAIN_SCRIPT))

    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    assert "DistributedWeightedSampler" in classes
    sampler_methods = {n.name for n in classes["DistributedWeightedSampler"].body if isinstance(n, ast.FunctionDef)}
    assert {"__init__", "set_epoch", "__iter__", "__len__"}.issubset(sampler_methods)

    main_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    attr_calls: set[str] = set()
    for node in ast.walk(main_fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr_calls.add(node.func.attr)

    for required_call in (
        "init_process_group",
        "destroy_process_group",
        "DistributedDataParallel",
        "set_device",
        "all_reduce",
        "barrier",
        "broadcast",
        "set_epoch",
    ):
        assert required_call in attr_calls, f"Expected {required_call} call in main()"

    # Verify dist.destroy_process_group() is placed inside a finally block
    finally_calls: set[str] = set()
    for node in ast.walk(main_fn):
        if isinstance(node, ast.Try):
            for stmt in node.finalbody:
                for sub in ast.walk(stmt):
                    if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                        finally_calls.add(sub.func.attr)
    assert "destroy_process_group" in finally_calls

    # Verify both best_convnext_ordinal.pt and last_convnext_ordinal.pt are saved,
    # and optimizer_state_dict / scheduler_state_dict are only included in last_convnext_ordinal.pt
    assert "best_convnext_ordinal.pt" in source
    assert "last_convnext_ordinal.pt" in source
    assert '"optimizer_state_dict"' in source
    assert '"scheduler_state_dict"' in source

    # Check best checkpoint dict literal keeps exact lightweight keys
    best_ckpt_keys: set[str] | None = None
    last_ckpt_keys: set[str] | None = None
    for node in ast.walk(main_fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == "ckpt" and isinstance(node.value, ast.Dict):
                best_ckpt_keys = {k.value for k in node.value.keys if isinstance(k, ast.Constant)}
            elif node.targets[0].id == "last_ckpt" and isinstance(node.value, ast.Dict):
                last_ckpt_keys = {k.value for k in node.value.keys if isinstance(k, ast.Constant)}

    assert best_ckpt_keys == {
        "backbone",
        "full_hw",
        "corner_size",
        "mean",
        "std",
        "temperature",
        "best_val_mae",
        "epoch",
        "state_dict",
    }
    assert last_ckpt_keys is not None
    assert {"optimizer_state_dict", "scheduler_state_dict", "opt_step"}.issubset(last_ckpt_keys)


def test_cli_args_resume_and_start_epoch() -> None:
    helpers = _load_pure_python_helpers()
    parser = helpers["build_arg_parser"]()

    default_args = parser.parse_args(["--dataset_dir", "/data/ds", "--output_dir", "/data/out"])
    assert default_args.resume is None
    assert default_args.start_epoch is None
    assert default_args.epochs == 12
    assert default_args.batch_size == 8
    assert default_args.grad_accum == 2

    resumed_args = parser.parse_args(
        [
            "--dataset_dir",
            "/data/ds",
            "--output_dir",
            "/data/out",
            "--resume",
            "/data/out/best_convnext_ordinal.pt",
            "--start_epoch",
            "4",
        ]
    )
    assert resumed_args.resume == Path("/data/out/best_convnext_ordinal.pt")
    assert resumed_args.start_epoch == 4


def test_get_dist_env_single_and_multi_node(monkeypatch: pytest.MonkeyPatch) -> None:
    helpers = _load_pure_python_helpers()
    get_dist_env = helpers["get_dist_env"]

    for var in ("WORLD_SIZE", "RANK", "LOCAL_RANK"):
        monkeypatch.delenv(var, raising=False)
    assert get_dist_env() == (False, 0, 0, 1)

    monkeypatch.setenv("WORLD_SIZE", "1")
    monkeypatch.setenv("RANK", "0")
    monkeypatch.setenv("LOCAL_RANK", "0")
    assert get_dist_env() == (False, 0, 0, 1)

    monkeypatch.setenv("WORLD_SIZE", "2")
    monkeypatch.setenv("RANK", "1")
    monkeypatch.setenv("LOCAL_RANK", "0")
    assert get_dist_env() == (True, 1, 0, 2)


def test_pure_python_weights_prefix_and_lr_continuity() -> None:
    helpers = _load_pure_python_helpers()

    # compute_grade_weights matches 1 / (count ** power)
    records = [{"grade": 10}, {"grade": 10}, {"grade": 10}, {"grade": 10}, {"grade": 5}]
    weights = helpers["compute_grade_weights"](records, power=0.5)
    assert weights == pytest.approx([0.5, 0.5, 0.5, 0.5, 1.0])

    # strip_module_prefix only removes leading "module."
    sd = {
        "module.backbone.weight": 1,
        "module.sub.module.bias": 2,
        "head.0.weight": 3,
    }
    assert helpers["strip_module_prefix"](sd) == {
        "backbone.weight": 1,
        "sub.module.bias": 2,
        "head.0.weight": 3,
    }

    # compute_resume_step
    assert helpers["compute_resume_step"](1, 250) == 0
    assert helpers["compute_resume_step"](4, 250) == 750

    # make_lr_lambda + advance_scheduler_to_step with a pure-Python LambdaLR stub
    total_steps = 1200
    warmup_steps = max(10, int(total_steps * 0.08))
    lr_fn = helpers["make_lr_lambda"](total_steps, warmup_steps)
    assert lr_fn(0) == pytest.approx(1.0 / warmup_steps)
    assert lr_fn(warmup_steps - 1) == pytest.approx(1.0)
    assert lr_fn(warmup_steps) == pytest.approx(1.0)
    assert lr_fn(total_steps) == pytest.approx(0.05)
    assert lr_fn(total_steps + 50) == pytest.approx(0.05)

    class _FakeOptimizer:
        def __init__(self, lrs: list[float]) -> None:
            self.param_groups = [{"lr": lr} for lr in lrs]

    class _FakeLambdaLR:
        def __init__(self, optimizer: _FakeOptimizer, fn: Callable[[int], float]) -> None:
            self.optimizer = optimizer
            self.base_lrs = [g["lr"] for g in optimizer.param_groups]
            self.fn = fn
            self.last_epoch = -1
            self._step_count = 0
            self.step()

        def step(self) -> None:
            self._step_count += 1
            self.last_epoch += 1
            scale = self.fn(self.last_epoch)
            for group, base_lr in zip(self.optimizer.param_groups, self.base_lrs, strict=True):
                group["lr"] = base_lr * scale

    ref_opt = _FakeOptimizer([3e-5, 3e-4])
    ref_sched = _FakeLambdaLR(ref_opt, lr_fn)
    resume_step = helpers["compute_resume_step"](4, 100)  # 300 steps completed (epochs 1..3)
    for _ in range(resume_step):
        ref_sched.step()

    res_opt = _FakeOptimizer([3e-5, 3e-4])
    res_sched = _FakeLambdaLR(res_opt, lr_fn)
    helpers["advance_scheduler_to_step"](res_sched, resume_step)

    assert res_sched.last_epoch == ref_sched.last_epoch == resume_step
    assert res_sched._step_count == ref_sched._step_count == resume_step + 1
    assert [g["lr"] for g in res_opt.param_groups] == pytest.approx([g["lr"] for g in ref_opt.param_groups], rel=1e-12)

    for _ in range(50):
        ref_sched.step()
        res_sched.step()
        assert [g["lr"] for g in res_opt.param_groups] == pytest.approx(
            [g["lr"] for g in ref_opt.param_groups], rel=1e-12
        )


# ---------------------------------------------------------------------------
# PyTorch runtime tests (skipped locally if torch is unavailable; run on Spark)
# ---------------------------------------------------------------------------


def test_distributed_weighted_sampler_shard_lengths_and_determinism() -> None:
    torch = pytest.importorskip("torch")
    mod = _import_train_module()

    for n_records, world_size in ((100, 2), (101, 2), (101, 3)):
        records = [{"grade": (i % 10) + 1} for i in range(n_records)]
        samplers = [
            mod.DistributedWeightedSampler(records, num_replicas=world_size, rank=r, power=0.5, seed=42)
            for r in range(world_size)
        ]

        expected_len = math.ceil(n_records / world_size)
        for s in samplers:
            s.set_epoch(1)
            assert len(s) == expected_len

        shards_e1 = [list(s) for s in samplers]
        assert all(len(shard) == expected_len for shard in shards_e1)

        # Determinism across repeated draws for same epoch
        shards_e1_repeat = [list(s) for s in samplers]
        assert shards_e1 == shards_e1_repeat

        # Reconstructing strided draw matches torch.multinomial with seed + epoch
        g = torch.Generator()
        g.manual_seed(42 + 1)
        weights = torch.as_tensor(mod.compute_grade_weights(records, power=0.5), dtype=torch.double)
        expected_full = torch.multinomial(weights, expected_len * world_size, replacement=True, generator=g).tolist()
        for r in range(world_size):
            assert shards_e1[r] == expected_full[r : expected_len * world_size : world_size]

        # Different epochs yield distinct sequences
        for s in samplers:
            s.set_epoch(4)
        shards_e4 = [list(s) for s in samplers]
        assert shards_e4 != shards_e1


def test_distributed_weighted_sampler_grade_balance() -> None:
    pytest.importorskip("torch")
    mod = _import_train_module()

    # Skewed dataset: 16x more grade-10 cards than grade-4 cards
    # With power=0.5, total grade-10 weight / total grade-4 weight = sqrt(16) = 4.0
    # (instead of 16.0 under uniform sampling), so grade-4 gets 4x boosted per card.
    records = [{"grade": 10}] * 1600 + [{"grade": 4}] * 100
    s0 = mod.DistributedWeightedSampler(records, num_replicas=2, rank=0, power=0.5, seed=42)
    s1 = mod.DistributedWeightedSampler(records, num_replicas=2, rank=1, power=0.5, seed=42)

    counts = Counter()
    for epoch in range(1, 21):
        s0.set_epoch(epoch)
        s1.set_epoch(epoch)
        for idx in list(s0) + list(s1):
            counts[records[idx]["grade"]] += 1

    observed_ratio = counts[10] / counts[4]
    assert 3.6 <= observed_ratio <= 4.4, f"Expected ~4.0 grade-10:grade-4 ratio under power=0.5, got {observed_ratio}"


def test_resume_scheduler_lr_continuity_torch() -> None:
    torch = pytest.importorskip("torch")
    mod = _import_train_module()

    epochs = 12
    steps_per_epoch = 40
    total_steps = steps_per_epoch * epochs
    warmup_steps = max(10, int(total_steps * 0.08))
    start_epoch = 4

    def _make_opt_and_sched() -> tuple[Any, Any]:
        p1 = torch.nn.Parameter(torch.zeros(4))
        p2 = torch.nn.Parameter(torch.zeros(4))
        opt = torch.optim.AdamW(
            [
                {"params": [p1], "lr": 3e-5, "weight_decay": 0.02},
                {"params": [p2], "lr": 3e-4, "weight_decay": 0.01},
            ]
        )
        sched = torch.optim.lr_scheduler.LambdaLR(opt, mod.make_lr_lambda(total_steps, warmup_steps))
        return opt, sched

    # Reference uninterrupted training (epochs 1..12)
    ref_opt, ref_sched = _make_opt_and_sched()
    ref_lrs_from_e4: list[tuple[float, float]] = []
    for ep in range(1, epochs + 1):
        for _ in range(steps_per_epoch):
            if ep >= start_epoch:
                ref_lrs_from_e4.append((ref_opt.param_groups[0]["lr"], ref_opt.param_groups[1]["lr"]))
            ref_opt.step()
            ref_sched.step()

    # Resumed training at epoch 4 WITHOUT scheduler_state_dict (like Epoch 2/3 best_convnext_ordinal.pt)
    res_opt, res_sched = _make_opt_and_sched()
    resume_step = mod.compute_resume_step(start_epoch, steps_per_epoch)
    mod.advance_scheduler_to_step(res_sched, resume_step)

    res_lrs_from_e4: list[tuple[float, float]] = []
    for _ep in range(start_epoch, epochs + 1):
        for _ in range(steps_per_epoch):
            res_lrs_from_e4.append((res_opt.param_groups[0]["lr"], res_opt.param_groups[1]["lr"]))
            res_opt.step()
            res_sched.step()

    assert len(res_lrs_from_e4) == len(ref_lrs_from_e4) == (epochs - start_epoch + 1) * steps_per_epoch
    for (ref_bb, ref_hd), (res_bb, res_hd) in zip(ref_lrs_from_e4, res_lrs_from_e4, strict=True):
        assert res_bb == pytest.approx(ref_bb, rel=1e-12, abs=1e-15)
        assert res_hd == pytest.approx(ref_hd, rel=1e-12, abs=1e-15)


def test_resume_checkpoint_weights_only_and_module_prefix_torch(tmp_path: Path) -> None:
    torch = pytest.importorskip("torch")
    mod = _import_train_module()

    model = torch.nn.Linear(4, 9)
    opt = torch.optim.AdamW(model.parameters(), lr=1e-4)
    sched = torch.optim.lr_scheduler.LambdaLR(opt, mod.make_lr_lambda(100, 10))

    # Run a few steps to populate AdamW moment buffers and scheduler state
    for _ in range(5):
        x = torch.randn(2, 4)
        loss = model(x).sum()
        opt.zero_grad()
        loss.backward()
        opt.step()
        sched.step()

    prefixed_sd = {f"module.{k}": v.clone() for k, v in model.state_dict().items()}
    last_path = tmp_path / "last_convnext_ordinal.pt"
    torch.save(
        {
            "epoch": 3,
            "opt_step": 5,
            "best_val_mae": 0.4123,
            "temperature": 1.15,
            "state_dict": prefixed_sd,
            "optimizer_state_dict": opt.state_dict(),
            "scheduler_state_dict": sched.state_dict(),
        },
        last_path,
    )

    loaded = torch.load(last_path, map_location="cpu", weights_only=True)
    restored_model = torch.nn.Linear(4, 9)
    restored_model.load_state_dict(mod.strip_module_prefix(loaded["state_dict"]))
    for p_orig, p_rest in zip(model.parameters(), restored_model.parameters(), strict=True):
        assert torch.allclose(p_orig, p_rest)

    restored_opt = torch.optim.AdamW(restored_model.parameters(), lr=1e-4)
    restored_sched = torch.optim.lr_scheduler.LambdaLR(restored_opt, mod.make_lr_lambda(100, 10))
    restored_opt.load_state_dict(loaded["optimizer_state_dict"])
    restored_sched.load_state_dict(loaded["scheduler_state_dict"])
    assert restored_sched.last_epoch == sched.last_epoch == 5
    assert restored_opt.param_groups[0]["lr"] == pytest.approx(opt.param_groups[0]["lr"], rel=1e-12)

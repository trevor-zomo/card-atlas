"""Exercise fit, resume and inference without any real held-out records."""

import json
import sys
from pathlib import Path

import pytest

torch = pytest.importorskip("torch")
transformers = pytest.importorskip("transformers")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import eval_vision_and_vlm as ev  # noqa: E402
import train_convnext_ordinal_grader as cv  # noqa: E402
import train_multiview_ordinal_grader as mv  # noqa: E402

from test_multiview_ordinal_grader import _save_tiny_hf_backbone, _write_synthetic_dataset  # noqa: E402


@pytest.mark.parametrize(("kind", "paired"), [("convnextv2", False), ("dinov2", False), ("dinov2", True)])
def test_selection(tmp_path, monkeypatch, kind, paired):
    d = _write_synthetic_dataset(tmp_path / "mini", n_test=0)
    (d / "test.jsonl").unlink()
    if paired:
        (d / "same_card_pairs.jsonl").rename(d / "same_card_pairs_train.jsonl")
    for split in ["train", "val"]:
        file = d / f"{split}.jsonl"
        rows = list(map(json.loads, file.read_text().splitlines()))
        for r in rows:
            paths = r.get("views", r.get("paths"))
            r["paths"] = {k.removeprefix("c_"): v for k, v in paths.items() if not k.startswith("e_")}
            r.pop("views", None)
            r.update(split=split, dataset_version="v7", sample_weight=1.0, card_design_id=r["id"])
        file.write_text("".join(json.dumps(r) + "\n" for r in rows))
    bb = tmp_path / kind
    _save_tiny_hf_backbone(kind, bb)
    transformers.ConvNextImageProcessor().save_pretrained(bb)
    conv = kind == "convnextv2"
    script = cv if conv else mv
    name = "convnext" if conv else "multiview"
    out = tmp_path / "out"

    def forbidden(*a, **kw):
        pytest.fail("Tried to fit on validation")

    monkeypatch.setattr(script, "fit_temperature", forbidden)
    args = [
        "fit",
        "--backbone",
        str(bb),
        "--selection_only",
        "--v7_schedule",
        "--dataset_dir",
        str(d),
        "--output_dir",
        str(out),
        "--full_h",
        "48",
        "--full_w",
        "40",
        "--corner_size",
        "32",
        "--batch_size",
        "4",
        "--grad_accum",
        "2",
        "--workers",
        "0",
        "--log_every",
        "1",
    ]
    if not conv:
        args += ["--embed_dim", "32", "--views", "base"]
        if not paired:
            args += ["--pair_ratio", "0", "--pair_weight", "0"]
    for epoch in (1, 2):
        extra = ["--resume", str(out / f"last_{name}_ordinal.pt")] if epoch == 2 else []
        monkeypatch.setattr(sys, "argv", args + ["--epochs", str(epoch), *extra])
        script.main()
        for label in ["last", "best"]:
            ckpt = torch.load(out / f"{label}_{name}_ordinal.pt", map_location="cpu", weights_only=True)
            assert ckpt["temperature"] == 1.0
            if label == "last":
                assert ckpt["opt_step"] == epoch * 2 and ckpt["epoch"] == epoch
        assert not list(out.glob("*test*"))
        assert not any("test" in json.loads(s) for s in (out / "metrics_stream.jsonl").read_text().splitlines())
    infer = ev.run_inference

    def checked(model, loader, device, **kw):
        assert (loader.dataset.full_h, loader.dataset.full_w, loader.dataset.corner_size) == (48, 40, 32)
        return infer(model, loader, device, **kw)

    monkeypatch.setattr(ev, "run_inference", checked)
    assert (
        ev.main(
            [
                "--checkpoint",
                str(out / f"best_{name}_ordinal.pt"),
                "--dataset_dir",
                str(d),
                "--split",
                "val",
                "--out_dir",
                str(out / "inference"),
                "--workers",
                "0",
            ]
        )
        == 0
    )
    assert (out / "inference" / "preds_val.npz").is_file()


def test_failed_save_preserves_last_checkpoint(monkeypatch, tmp_path):
    from v7.training import save_checkpoint

    dest = tmp_path / "last.pt"
    dest.write_bytes(b"previous")

    def fail(state, path):
        path.write_bytes(b"partial")
        raise OSError("write interrupted")

    monkeypatch.setattr(torch, "save", fail)
    with pytest.raises(OSError, match="interrupted"):
        save_checkpoint({}, dest)
    assert dest.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [dest]

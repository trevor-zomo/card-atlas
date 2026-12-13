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
        if epoch == 2:
            # Simulate a crash between appending metrics and publishing the new checkpoint.
            with (out / "metrics_stream.jsonl").open("a") as stream:
                stream.write('{"type":"epoch","epoch":2}\n{"type":"step"')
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
    from v7.training import restore_run, verify_winner

    state = torch.load(out / f"last_{name}_ordinal.pt", map_location="cpu", weights_only=True)
    stream = list(map(json.loads, (out / "metrics_stream.jsonl").read_text().splitlines()))
    assert [e["epoch"] for e in stream if e["type"] == "epoch"] == [1, 2]
    verify_winner(out, name, stream)
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    source = out / f"last_{name}_ordinal.pt"
    restore_run(source, state, fresh, name, 3)
    verify_winner(fresh, name, stream)
    with pytest.raises(ValueError, match="disagree"):
        restore_run(source, {**state, "best_val_mae": -1}, fresh, name, 3)
    (fresh / f"best_{name}_ordinal.pt").unlink()
    with pytest.raises(ValueError, match="Missing"):
        restore_run(fresh / source.name, state, fresh, name, 3)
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
    # Exercise the actual offline -> HTTP serving boundary with the same tiny weights.
    import base64

    import numpy as np
    import train_ensemble_fusion as fusion
    from v7.serving import FrozenGrader
    from v7.training import digest

    member = "convnext" if conv else ("dino_pairs" if paired else "dino_control")
    run = tmp_path / "run"
    fit = run / "final/fit"
    fit.mkdir(parents=True)
    best = out / f"best_{name}_ordinal.pt"
    (run / member).mkdir()
    (run / member / best.name).hardlink_to(best)
    (fit.parent / "models.sha256").write_text(f"{digest(best)}  {member}/{best.name}\n")
    cfg = dict(model_names=[member], use_cv_fusion=False, vision=dict(temperature=1.3, weights=[1.0]))
    with np.load(out / "inference" / "preds_val.npz") as archive:
        _, expected = fusion.predict_fusion(cfg, {member: archive["probs"]})
        refs = dict(zip(archive["ids"].tolist(), expected.tolist(), strict=True))
    decision = dict(selected=member, models={member: cfg}, validation_reference=refs,
                    validation={member: {"mae_cont": 0.5}},
                    serving={"tta": False, "member_temperature": 1.0, "views": "v7",
                             "feature_method": "six-view-pixels-v1"})
    (fit / "decision.json").write_text(json.dumps(decision))
    (fit / "selected_model.json").write_text(json.dumps(cfg))
    (fit.parent / "decision.sha256").write_text("".join(
        f"{digest(path)}  {path.name}\n" for path in fit.glob("*.json")))
    server = FrozenGrader(run, d, "cpu")
    assert server.health_payload()["members"] == [member]
    paths = json.loads((d / "val.jsonl").read_text().splitlines()[0])["paths"]
    response = server.grade(*(base64.b64encode((d / paths[k]).read_bytes()).decode() for k in ("front", "back")))
    assert sum(response["probs"].values()) == pytest.approx(1.0, abs=0.0005)
    with pytest.raises(ValueError, match="probability mismatch"):
        server.verify_reference(d, {next(iter(refs)): [0] * 10})
    (fit / "selected_model.json").write_text("{}")
    with pytest.raises(ValueError, match="checksum"):
        FrozenGrader(run, d, "cpu")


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


@pytest.mark.parametrize("use_cv", [False, True])
@pytest.mark.parametrize("dino", ["dino_control", "dino_pairs"])
def test_served_blends_match_calibrated_offline_vectors(use_cv, dino):
    import threading

    import extract_card_cv_features as features
    import numpy as np
    import train_ensemble_fusion as fusion
    from PIL import Image
    from v7.finalize import FEATURES
    from v7.serving import FrozenGrader, live_corners

    server = object.__new__(FrozenGrader)
    server.device = torch.device("cpu")
    server.lock = threading.Lock()
    front = Image.new("RGB", (320, 448), (105, 105, 105))
    corners = live_corners(front)
    args = ((48, 40), 32, cv.IMAGENET_MEAN, cv.IMAGENET_STD)
    logits = {"convnext": torch.linspace(2, -5, 9)[None, :], dino: torch.linspace(5, -2, 9)[None, :]}
    server.members = {"convnext": (lambda f, b, c: logits["convnext"], args),
                      dino: (lambda full, c: {"logits": logits[dino]}, args)}
    probs = {k: np.asarray([ev.logits_to_probs(v[0].tolist(), 1.0)], dtype=np.float32) for k, v in logits.items()}
    raw = features.extract_features(front, front, corners, already_cropped=True)
    flags = features.feature_validity(raw)
    assert not flags["front_lr_ratio"]
    projected = {k: raw[k] if flags[k] else None for k in FEATURES}
    model = dict(model_names=["convnext", dino], vision={"temperature": 1.3, "weights": [0.4, 0.6]},
                 use_cv_fusion=use_cv, cv_feature_names=list(FEATURES))
    if use_cv:
        training = np.repeat(probs[dino], 3, axis=0)
        data = fusion._cv_data([projected] * 3, FEATURES)
        model["residual"] = fusion._fit_residuals(training, data, np.array([6., 7., 8.]), FEATURES, (1.,))[1.]
        assert model["residual"] is not None
    _, expected = fusion.predict_fusion(model, probs, [projected])
    server.config = {**model, "requires_feature_validity": use_cv}
    result, *_ = server.predict(front, front, corners)
    np.testing.assert_allclose(result, expected[0], rtol=0, atol=1e-7)


@pytest.mark.parametrize("name", ["multiview", "convnext"])
def test_legacy_resume_keeps_the_actual_previous_winner(tmp_path, name):
    from v7.training import restore_legacy_best

    last = tmp_path / f"last_{name}_ordinal.pt"
    best = tmp_path / f"best_{name}_ordinal.pt"
    output = tmp_path / "restart"
    output.mkdir()
    state = dict(epoch=4, best_val_mae=0.4, backbone="small", state_dict={"w": torch.ones(1)})
    torch.save(state, last)
    with pytest.raises(ValueError, match="Missing prior"):
        restore_legacy_best(last, state, output, name)
    torch.save({**state, "epoch": 2, "state_dict": {"w": torch.zeros(1)}}, best)
    restore_legacy_best(last, state, output, name)
    assert best.read_bytes() == (output / best.name).read_bytes()
    with pytest.raises(ValueError, match="disagree"):
        restore_legacy_best(last, {**state, "best_val_mae": 0}, output, name)

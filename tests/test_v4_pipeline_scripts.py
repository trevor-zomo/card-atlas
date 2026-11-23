"""Check the v4 queue without using Docker, a network, or a GPU."""

import ast
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
QUEUE = SCRIPTS / "queue_v4_training_pipeline.sh"
V4_CONTAINER = "convnext-grader-v4-dinov2-ddp"
QUEUE_ENV = {
    key: value
    for key, value in os.environ.items()
    if key
    not in {"BACKBONE_ID", "IMAGE", "MASTER_PORT", "VLM_MAX_PAIRS", "POLL_SECONDS", "INPUT_WAIT_SECONDS", "VLM_URL"}
}


def run_queue(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(QUEUE), *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=env if env is not None else QUEUE_ENV,
    )


@pytest.fixture(scope="module")
def plan() -> str:
    result = run_queue("--dry-run")
    assert result.returncode == 0, result.stderr
    return result.stdout


def command_for(plan: str, container: str) -> list[str]:
    line = next(line for line in plan.splitlines() if f"--name {container} " in line)
    return shlex.split(line)


def inline_python(plan: str, container: str) -> str:
    line = next(line for line in plan.splitlines() if f"--name {container} " in line)
    command = line.split(maxsplit=2)[2]
    capture = '''docker() {
        while [[ $# -gt 1 && $1 != -c ]]; do shift; done
        [[ $1 == -c ]] && printf '%s' "$2"
    }
    '''
    result = subprocess.run(["bash", "-c", capture + command], capture_output=True, text=True, check=True)
    return result.stdout


def assert_order(plan: str, *steps: str) -> None:
    positions = [plan.index(step) for step in steps]
    assert positions == sorted(positions)


def test_bash_syntax() -> None:
    result = subprocess.run(["bash", "-n", str(QUEUE)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert os.access(QUEUE, os.X_OK)


def test_dry_run_is_side_effect_free_and_orders_the_pipeline(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("docker", "ssh", "tmux", "flock", "sleep", "tee"):
        path = bin_dir / tool
        path.write_text('#!/bin/sh\nprintf "Unexpected invocation: %s\\n" "$0" >&2\nexit 10\n')
        path.chmod(0o755)
    env = {**QUEUE_ENV, "PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path)}

    result = run_queue("--dry-run", env=env)
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    assert sorted(tmp_path.iterdir()) == [bin_dir]
    assert_order(
        result.stdout,
        "Wait for v3 completion",
        "convnext-grader-v3-ddp",
        "Step A",
        "--name card-v4-eval-v3-val ",
        "--name card-v4-eval-v3-test ",
        "--name card-v4-cv-features ",
        "Step B",
        "--name card-v4-precache-rank1 ",
        "--name card-v4-precache-rank0 ",
        "docker exec -d card-tensorboard",
        f"docker create --pull never --name {V4_CONTAINER}",
        f"docker start {V4_CONTAINER}",
        f"{V4_CONTAINER} \n[",
        "Step C",
        "--name card-v4-fusion ",
        "--name card-v4-score-exports ",
        "--compare_reports",
        "Step D",
        "--name card-v4-select-vlm-pairs ",
        "--name card-v4-compare-vlm ",
        "--name card-v4-build-distill ",
        "v4 pipeline complete",
    )
    assert "--name card-v4-train-lora " not in result.stdout


def test_roce_and_training_options_on_both_ranks(plan: str) -> None:
    launch = [shlex.split(line) for line in plan.splitlines() if "docker create" in line]
    assert len(launch) == 2
    for argv, rank in zip(launch, (0, 1), strict=True):
        assert argv[:2] == ["Spark", f"#{2 - rank}"]
        for flag, value in (
            ("--name", V4_CONTAINER),
            ("--network", "host"),
            ("--gpus", "all"),
            ("--device", "/dev/infiniband"),
            ("--ulimit", "memlock=-1"),
            ("--entrypoint", "torchrun"),
            ("--backbone", "facebook/dinov2-large"),
            ("--img_size", "384"),
            ("--epochs", "10"),
            ("--batch_size", "4"),
            ("--grad_accum", "2"),
            ("--pair_ratio", "0.25"),
            ("--pair_weight", "0.30"),
        ):
            assert argv[argv.index(flag) + 1] == value
        assert argv[argv.index("--pair_index") + 1].endswith("/same_card_pairs_train.jsonl")
        assert {
            "--ipc=host",
            "--nnodes=2",
            "--nproc_per_node=1",
            f"--node_rank={rank}",
            "--master_addr=192.168.100.11",
            "--master_port=29500",
            "NCCL_IB_DISABLE=0",
            "NCCL_IB_HCA=rocep1s0f1,roceP2p1s0f1",
            "NCCL_IB_GID_INDEX=3",
            "NCCL_SOCKET_IFNAME=enp1s0f1np1",
            "GLOO_SOCKET_IFNAME=enp1s0f1np1",
            "TORCH_NCCL_ASYNC_ERROR_HANDLING=1",
            "HF_HUB_OFFLINE=1",
            "--gradient_checkpointing",
            "--phone_aug",
            "--tta",
        } <= set(argv)
    for host in (0, 1):
        cache = command_for(plan, f"card-v4-precache-rank{host}")
        assert "CUDA_VISIBLE_DEVICES=" in cache
        assert "NVIDIA_VISIBLE_DEVICES=void" in cache
        assert "--gpus" not in cache
        assert "facebook/dinov2-large" in cache
    assert "--peer_status_url http://192.168.100.10:18765/status" in plan
    assert "--tb_logdir /work/tb_logs/spark2_dinov2_v4_multisource" in plan
    assert "--stream /work/models/dinov2_ordinal_grader_v4/metrics_stream.jsonl" in plan


def test_existing_workloads_use_read_only_commands_except_new_watcher(plan: str) -> None:
    source = QUEUE.read_text()
    destructive = r"\bdocker\s+(?:(?:container|compose|system)\s+)?(?:rm|stop|kill|restart|prune|down)\b"
    assert not re.search(destructive, source)
    assert not re.search(destructive, plan)
    assert not re.search(r"\b(?:kill|pkill|killall|kill-session)\b", source)
    lines = [line.strip() for line in plan.splitlines()]
    assert all(" docker inspect " in line for line in lines if "convnext-grader-v3-ddp " in line)
    assert len([line for line in lines if "docker exec -d card-tensorboard " in line]) == 1
    assert all(line.split()[-1] == V4_CONTAINER for line in lines if "docker start " in line)
    assert command_for(plan, "card-v4-compare-vlm")[1] == "#1"


def test_lora_is_opt_in_and_pair_limit_is_bounded() -> None:
    result = run_queue("--dry-run", "--run_vlm_lora=1")
    assert result.returncode == 0, result.stderr
    assert_order(result.stdout, "--name card-v4-build-distill ", "train_psa_grader_lora.py", "v4 pipeline complete")
    compare = command_for(result.stdout, "card-v4-compare-vlm")
    assert compare[compare.index("--max-pairs") + 1] == "750"
    assert compare[compare.index("--vlm-url") + 1] == "http://127.0.0.1:8001/v1/chat/completions"
    code = inline_python(result.stdout, "card-v4-train-lora")
    compile(code, "v4 LoRA adapter", "exec")
    result = run_queue("--dry-run", env={**QUEUE_ENV, "VLM_MAX_PAIRS": "0"})
    assert result.returncode != 0
    assert "positive integer" in result.stderr


def test_selects_top_aligned_psa_6_to_10_and_keeps_the_same_batch(plan: str, tmp_path: Path) -> None:
    cv_root = tmp_path / "diffs"
    cv_root.mkdir()
    assets = {}
    for name in ("sheet_png", "corners_png", "ref_aligned", "target_aligned"):
        (cv_root / name).touch()
        assets[name] = name
    source = cv_root / "cv_diffs.jsonl"
    rows = [
        {
            "pair_id": pair_id,
            "ref": {"grade": 10},
            "target": {"grade": grade},
            "alignment_ok": aligned,
            "cv_metrics": {"alignment_corr": correlation},
            "artifacts": assets,
        }
        for pair_id, grade, aligned, correlation in (
            ("a", 6, True, 0.75),
            ("b", 8, True, 0.9),
            ("unaligned", 7, False, 0.99),
            ("below_range", 5, True, 0.98),
        )
    ]
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    selected = tmp_path / "selected" / "pairs.jsonl"
    code = inline_python(plan, "card-v4-select-vlm-pairs")
    select = [sys.executable, "-c", code, str(source), str(selected), "1"]
    subprocess.run(select, check=True, capture_output=True)
    row = json.loads(selected.read_text())
    assert row["pair_id"] == "b"
    assert row["artifacts"]["sheet_png"] == str((cv_root / "sheet_png").resolve())
    source.write_text("")
    subprocess.run(select, check=True, capture_output=True)
    assert json.loads(selected.read_text()) == row


def test_optional_lora_passes_distill_chat_and_uses_original_heldout_splits(tmp_path: Path) -> None:
    trainer = tmp_path / "train_psa_grader_lora.py"
    trainer.write_text('''import sys
from pathlib import Path

def PsaSportsDataset(root, split, **options):
    return root / split.name

def _resize_to_multiple_of_28(image, side):
    return image.resize((side, side))

def main():
    distill = Path(sys.argv[2])
    train = PsaSportsDataset(distill, distill / "train.jsonl", augment=True, full_max_side=28)
    val = PsaSportsDataset(distill, distill / "val.jsonl", full_max_side=28)
    test = PsaSportsDataset(distill, distill / "test.jsonl", full_max_side=28)
    assert [row["grade"] for row in train.records] == [8, 7]
    for idx in range(len(train)):
        messages, images = train[idx]
        assert messages == train.records[idx]["messages"]
        assert images[0].size == (28, 28)
    assert val.parent.name == test.parent.name == "heldout"
    assert val.name == "val.jsonl" and test.name == "test.jsonl"
''')
    Image.new("RGB", (2, 3)).save(tmp_path / "card.png")
    rows = (
        {"psa_grade": 8, "summary": "The top corner shows wear."},
        {"higher_card": "B", "grade_a": 7, "grade_b": 9},
    )
    with (tmp_path / "distill_train.jsonl").open("w") as out:
        for target in rows:
            messages = [
                {"role": "user", "content": [{"type": "image"}]},
                {"role": "assistant", "content": json.dumps(target)},
            ]
            out.write(json.dumps({"images": ["card.png"], "messages": messages}) + "\n")
    result = run_queue("--dry-run", "--run_vlm_lora=1")
    assert result.returncode == 0, result.stderr
    code = inline_python(result.stdout, "card-v4-train-lora")
    subprocess.run(
        [sys.executable, "-c", code, str(trainer), str(tmp_path / "heldout"), "--dataset_dir", str(tmp_path)],
        check=True,
        capture_output=True,
    )


def fake_spark(tmp_path: Path, stubs: dict[str, str]) -> dict[str, str]:
    (tmp_path / "card-grading").mkdir()
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    (ssh_dir / "sparky2_ed25519").touch()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {"flock": "exit 0", **stubs}.items():
        path = bin_dir / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
    return {**QUEUE_ENV, "PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path)}


def test_failed_v3_stops_before_starting_any_stage(tmp_path: Path) -> None:
    env = fake_spark(tmp_path, {
        "ssh": '''case "$*" in
  *inspect*convnext-grader-v3-ddp*) echo 'exited 137' ;;
  *logs*convnext-grader-v3-ddp*) echo 'fixture training failure' ;;
  *) echo 'Unexpected SSH command' >&2; exit 91 ;;
esac''',
        "docker": '''case "$*" in
  inspect*convnext-grader-v3-ddp) echo 'exited 0' ;;
  *) echo 'Unexpected Docker command' >&2; exit 91 ;;
esac''',
    })

    result = run_queue(env=env)
    assert result.returncode == 1
    assert "fixture training failure" in result.stdout
    assert "Spark #2 has state 'exited 137'" in result.stdout
    assert "Step A" not in result.stdout
    assert "Unexpected" not in result.stdout
    log_path = tmp_path / "card-grading/logs/queue_v4_training_pipeline.log"
    assert "exited 137" in log_path.read_text()


def test_completed_run_does_not_create_new_ddp_or_call_the_vlm(tmp_path: Path) -> None:
    fake_docker = '''case "$*" in
  *inspect*io.card-grading.v4-config*) echo 'facebook/dinov2-large|morgans-voice:sparktts-unsloth-ngc|29500' ;;
  *inspect*convnext-grader-*) echo 'exited 0' ;;
  *container*ls*convnext-grader-v4-dinov2-ddp*) echo 'owned-rank-id' ;;
  *run*card-v4-cv-features*) echo 'fixture CV resume check' ;;
  *for*file*do*) exit 0 ;;
  *) printf 'Unexpected command %s\n' "$*" >&2; exit 91 ;;
esac'''
    env = fake_spark(tmp_path, {"ssh": fake_docker, "docker": fake_docker})
    distill = tmp_path / "card-grading/datasets/vlm_distill_v4"
    distill.mkdir(parents=True)
    (distill / "distill_train.jsonl").write_text("{}\n")
    (distill / "distill_val.jsonl").write_text("{}\n")
    (distill / "distill_stats.json").write_text('{"split_verification": {"ok": true}}\n')

    result = run_queue(env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fixture CV resume check" in result.stdout
    assert "v4 pipeline complete" in result.stdout
    assert "Unexpected" not in result.stdout


def test_scoreboard_contains_metrics_for_dino_and_selected_fusion(plan: str, tmp_path: Path) -> None:
    dino = tmp_path / "dino"
    ensemble = tmp_path / "ensemble"
    dino.mkdir()
    ensemble.mkdir()
    convnext_test = tmp_path / "v3_test_preds.npz"
    for path, order, grades, predictions in (
        (convnext_test, ["a", "b"], [8, 9], [8, 9]),
        (dino / "test_preds.npz", ["b", "a"], [9, 8], [8, 10]),
    ):
        np.savez(
            path, ids=order, grades=grades, sources=["rea", "rea"], sports=["baseball", "baseball"],
            pred_cont=predictions, probs=np.eye(10)[np.array(predictions) - 1], logits=np.zeros((2, 9)),
        )
    model = {
        "model_names": ["convnext_v3", "dinov2_v4"],
        "vision": {"weights": [0.5, 0.5], "temperature": 1},
        "use_cv_fusion": False,
    }
    (ensemble / "fusion_model.json").write_text(json.dumps(model))
    cv = tmp_path / "features.jsonl"
    cv.touch()
    code = inline_python(plan, "card-v4-score-exports")
    subprocess.run(
        [sys.executable, "-c", code, str(convnext_test), str(dino), str(cv), str(ensemble)],
        env={**QUEUE_ENV, "PYTHONPATH": str(SCRIPTS)}, check=True, capture_output=True,
    )
    dino_report = dino / "dinov2_v4_eval_report.json"
    ensemble_report = ensemble / "ensemble_v4_eval_report.json"
    scoreboard = tmp_path / "comparison"
    subprocess.run(
        [
            sys.executable, str(SCRIPTS / "eval_vision_and_vlm.py"), "--compare_reports",
            str(dino_report), str(dino_report), str(dino_report), str(ensemble_report),
            "--names", "v2", "v3", "dinov2_v4", "ensemble_v4", "--out", str(scoreboard),
        ],
        check=True, capture_output=True,
    )
    report = json.loads(scoreboard.with_suffix(".json").read_text())
    assert report["metrics"]["mae_cont"]["dinov2_v4"] == 1.5
    assert report["metrics"]["mae_cont"]["ensemble_v4"] == 0.75
    assert "ensemble_v4" in scoreboard.with_suffix(".md").read_text()


def argparse_options(file: Path) -> set[str]:
    """Read the argparse definitions without importing Torch or other optional dependencies."""
    tree = ast.parse(file.read_text())
    return {
        arg.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_argument"
        for arg in node.args
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
    }


@pytest.mark.parametrize(
    "script",
    [
        "eval_vision_and_vlm.py",
        "extract_card_cv_features.py",
        "train_multiview_ordinal_grader.py",
        "tb_v2_watcher.py",
        "train_ensemble_fusion.py",
        "card_vlm_compare.py",
        "build_vlm_distill_dataset.py",
        "train_psa_grader_lora.py",
    ],
)
def test_queue_options_match_the_python_cli(script: str) -> None:
    file = SCRIPTS / script
    assert file.is_file(), f"Missing pipeline dependency {script}"
    available = argparse_options(file)
    result = run_queue("--dry-run", "--run_vlm_lora=1")
    assert result.returncode == 0, result.stderr
    prefix = f"/work/scripts/{script}"
    commands = [shlex.split(line) for line in result.stdout.splitlines() if f"{prefix} " in line]
    assert commands
    for argv in commands:
        supplied = {arg.split("=", 1)[0] for arg in argv[argv.index(prefix) + 1 :] if arg.startswith("--")}
        assert supplied <= available, f"{script} does not accept {supplied - available}"


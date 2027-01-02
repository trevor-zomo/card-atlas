"""Check Core ML retrieval on independent scans and grade decoding on saved or test logits."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from scripts.train_multiview_ordinal_grader import cumulative_logits_to_probs  # noqa: E402


def feature_prints(pairs: Path, build: Path, work: Path):
    """Ask CardGradingKit for its current Vision fingerprints and independent nearest matches."""
    records = json.loads(pairs.read_text())
    if not isinstance(records, list) or not 2 <= len(records) <= 512:
        raise ValueError("Supply between 2 and 512 different cards with two independent scans each")
    files, seen = [], set()
    for name in ("gallery", "probe"):
        for pair in records:
            image = (pairs.parent / pair[name]).resolve(strict=True)
            if not image.is_relative_to(pairs.parent.resolve()) or not image.is_file():
                raise ValueError("Each photo must be a regular file inside the private sample folder")
            digest = hashlib.sha256(image.read_bytes()).digest()
            if digest in seen:
                raise ValueError("Duplicate image bytes in the sample. Use a separate capture per probe.")
            seen.add(digest)
            files.append(image)
    if not (build / "libCardGradingKit.a").is_file():
        raise ValueError("Build CardGradingKit first with swift build --package-path apple --build-tests")
    tool = work / "prints"
    subprocess.run(["xcrun", "swiftc", "-O", "-I", build, "-L", build, "-lCardGradingKit",
                    ROOT / "apple/scripts/measure_features.swift", "-o", tool], check=True)
    raw = work / "observations.bin"
    results = json.loads(subprocess.check_output([tool, raw, *files]))
    data = np.fromfile(raw, dtype=np.float32).reshape(len(files), results["dimensions"])
    if not np.isfinite(data).all():
        raise ValueError("Nonfinite Vision feature print")
    count = len(records)
    return data[:count], data[count:], results


def retrieval(mb, gallery):
    # Squared Euclidean distance minus the probe's squared length and negated.
    # Every gallery row is compared with the same probe, so its rank is unchanged.
    @mb.program(input_specs=[mb.TensorSpec(shape=(1, gallery.shape[1]))])
    def search(probe):
        return mb.linear(x=probe, weight=2*gallery, bias=-(gallery**2).sum(axis=1), name="scores")

    return search


def decoder(mb, temperature):
    # The ordinal grader produces nine cumulative logits. A nonmonotonic
    # sequence must still give nonnegative probabilities summing to one.
    @mb.program(input_specs=[mb.TensorSpec(shape=(1, 9))])
    def decode(logits):
        scaled = mb.real_div(x=logits, y=np.float32(max(temperature, 1e-4)))
        levels = mb.split(x=mb.sigmoid(x=scaled), num_splits=9, axis=1)
        last = np.ones((1, 1), dtype=np.float32)
        masses = []
        for level in levels:
            current = mb.minimum(x=last, y=level)
            masses.append(mb.sub(x=last, y=current))
            last = current
        distribution = mb.concat(values=[*masses, last], axis=1)
        total = mb.reduce_sum(x=distribution, axes=[1], keep_dims=True)
        probabilities = mb.real_div(x=distribution, y=total, name="probabilities")
        grades = np.arange(1, 11, dtype=np.float32).reshape(1, 10)
        return probabilities, mb.linear(x=probabilities, weight=grades, name="expected")

    return decode


def compile_model(ct, program, path):
    model = ct.convert(program, source="milinternal", convert_to="mlprogram",
                       minimum_deployment_target=ct.target.macOS13, skip_model_load=True,
                       compute_precision=ct.precision.FLOAT32)
    model.save(str(path))


def predict(model, inputs: dict, outputs: dict, repeats: int):
    times, predictions = [], []
    for index in range(len(next(iter(inputs.values())))):
        row = {name: np.ascontiguousarray(value[index:index+1]) for name, value in inputs.items()}
        for iteration in range(repeats):
            start = perf_counter()
            answer = model.predict(row)
            times.append(1000 * (perf_counter() - start))
            for name, target in outputs.items():
                actual = np.asarray(answer[name]).reshape(-1)
                if not np.isfinite(actual).all():
                    raise ValueError(f"Nonfinite Core ML output for {name}")
                np.testing.assert_allclose(actual, target[index].reshape(-1), rtol=2e-5, atol=2e-5)
            if not iteration:
                predictions.append(answer)
    return {"first_ms": round(times[0], 4), "warm_ms": round(median(times[1:]), 4)}, predictions


def evaluate(args, work):
    import coremltools as ct
    from coremltools.converters.mil import Builder as mb

    gallery, probes, vision = feature_prints(args.pairs, args.build, work)
    reference = 2 * probes @ gallery.T - (gallery**2).sum(axis=1)
    np.testing.assert_array_equal(np.argmax(reference, axis=1), vision["nearest"])
    logits = (np.load(args.logits, allow_pickle=False) if args.logits else
              np.vstack([8 * ((np.arange(10)[:, None] > np.arange(9)) * 2 - 1),
                         np.zeros(9), [3, -2, 1, 4, -6, 0, 1, -2, -8]]))
    logits = np.asarray(logits, dtype=np.float32)
    if logits.ndim != 2 or not len(logits) or logits.shape[1] != 9 or not np.isfinite(logits).all():
        raise ValueError("Expected finite nine-column ordinal logits")
    probabilities, expected = cumulative_logits_to_probs(logits, args.temperature)
    search_path, decoder_path = work / "search.mlpackage", work / "decoder.mlpackage"
    compile_model(ct, retrieval(mb, gallery), search_path)
    compile_model(ct, decoder(mb, args.temperature), decoder_path)
    times = vision["milliseconds"]
    report = {"cards": len(probes), "dimensions": gallery.shape[1],
              "vision_first_ms": round(times[0], 3), "vision_warm_ms": round(median(times[1:]), 3),
              "logits": len(logits), "logit_source": "supplied" if args.logits else "test vectors",
              "repeats": args.repeats, "image_grader_run": False, "compute_units": {}}
    for units in (ct.ComputeUnit.CPU_ONLY, ct.ComputeUnit.ALL):
        search = ct.models.MLModel(str(search_path), compute_units=units)
        grade = ct.models.MLModel(str(decoder_path), compute_units=units)
        lookup, answers = predict(search, {"probe": probes}, {"scores": reference}, args.repeats)
        found = [int(np.argmax(a["scores"])) for a in answers]
        np.testing.assert_array_equal(found, vision["nearest"])
        grading, _ = predict(grade, {"logits": logits},
                             {"probabilities": probabilities, "expected": expected}, args.repeats)
        report["compute_units"][units.name] = {
            "retrieval": lookup, "ordinal_decode": grading, "vision_agreement": len(found),
            "same_card_first": sum(i == value for i, value in enumerate(found)),
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pairs", type=Path, help="JSON array with gallery and probe image paths per physical card")
    parser.add_argument("--build", type=Path, default=ROOT / "apple/.build/debug")
    parser.add_argument("--logits", type=Path, help="optional N by 9 .npy file of frozen grader logits")
    parser.add_argument("--temperature", type=float, default=1.0)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if sys.platform != "darwin" or args.repeats < 1 or not 0 < args.temperature < float("inf"):
        parser.error("Use macOS and positive repeats and temperature")
    with tempfile.TemporaryDirectory(prefix="cardatlas-coreml-") as directory:
        print(json.dumps(evaluate(args, Path(directory)), indent=2))


if __name__ == "__main__":
    main()

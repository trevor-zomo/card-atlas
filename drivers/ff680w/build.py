"""Build only the private FF-680W backend. No install target or device access."""

import argparse
import ctypes
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TARGET = HERE.parents[1] / "src/card_grading/_epsonds_card_v1.so"
TRIAL_TARGET = HERE / "_epsonds_lead_trial_v1.so"
RELEASE = "sane-backends-1.4.0"
URL = f"https://gitlab.com/-/project/429008/uploads/843c156420e211859e974f78f64c3ea3/{RELEASE}.tar.gz"
SHA256 = "f99205c903dfe2fb8990f0c531232c9a00ec9c2c66ac7cb0ce50b4af9f407a72"


def build(work: Path, archive: Path | None, *, lead_trial: bool = False) -> None:
    if not archive:
        archive = work / "source.tar.gz"
        subprocess.run(["curl", "-fsSL", "--retry", "2", "--max-time", "120", URL, "-o", archive], check=True)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise SystemExit(f"Wrong checksum for {RELEASE}. Existing driver left in place.")
    subprocess.run(["tar", "-xzf", archive, "-C", work], check=True)
    source = work / RELEASE
    for header in ("card-log.h", "card-inspect.h", "card-params.h", "card-img.h", "card-scan.h", "card-tone.h"):
        shutil.copy(HERE / header, source / "backend")
    # The app's plugin must never contain the maintenance setter.
    target = TRIAL_TARGET if lead_trial else TARGET
    if lead_trial:
        shutil.copy(HERE / "lead-trial.h", source / "backend")
        with (source / "backend/card-inspect.h").open("a") as out:
            out.write('\n#include "lead-trial.h"\n')
    env = dict(os.environ, BACKENDS="epsonds")
    for key, flag in (("CPPFLAGS", "--cflags-only-I"), ("LDFLAGS", "--libs-only-L")):
        jpeg = subprocess.check_output(["pkg-config", flag, "libjpeg"], text=True).strip()
        env[key] = f"{jpeg} {env.get(key, '')}".strip()
    steps = [
        ["patch", "-p1", "-i", str(HERE / "epsonds-card.patch")],
        ["./configure", f"--prefix={work}/local", "--disable-static", "--disable-nls",
         "--without-gphoto2", "--without-avahi", "--without-snmp", "--with-usb=yes"],
        ["make", "-j4", "-C", "lib"],
        ["make", "-j4", "-C", "sanei"],
        ["make", "-j4", "-C", "backend", "libsane-epsonds.la"],
    ]
    for command in steps:
        print("Running", *command, flush=True)
        result = subprocess.run(command, cwd=source, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        if result.returncode:
            raise SystemExit(result.stdout[-4000:])

    product = source / "backend/.libs/libsane-epsonds.so"
    plugin = ctypes.CDLL(str(product))
    for name in ("sane_init", "sane_open", "sane_epsonds_card_prepare_v1", "sane_epsonds_card_read_v1",
                 "sane_epsonds_card_inspect_v1", "sane_epsonds_card_speed_v1",
                 "sane_epsonds_card_flags_v1", "sane_epsonds_card_prepare_v2", "sane_epsonds_card_window_v1",
                 "sane_epsonds_card_formats_v1", "sane_epsonds_card_options_v1", "sane_epsonds_card_read_v2",
                 "sane_epsonds_card_pilot_v1", "sane_epsonds_card_applied_v1",
                 "sane_epsonds_card_replies_v1", "sane_epsonds_card_listen_v1",
                 "sane_epsonds_card_tone_v1", "sane_epsonds_card_look_v1"):
        getattr(plugin, name)
    # Publish only after the patch, build, dynamic dependencies and ABI have all checked out.
    if hasattr(plugin, "sane_epsonds_trial_move_v1"):
        raise SystemExit("Obsolete FF-680W trial entry point. Existing driver left in place.")
    for name in ("sane_epsonds_trial_move_v2", "sane_epsonds_trial_control_v1"):
        if hasattr(plugin, name) != lead_trial:
            raise SystemExit("Unexpected FF-680W trial entry points. Existing driver left in place.")
    with tempfile.TemporaryDirectory(dir=target.parent) as stage:
        binary = Path(stage) / target.name
        shutil.copy(product, binary)
        binary.replace(target)
    print(f"Built {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help=f"Use a local, checksum-verified {RELEASE}.tar.gz")
    parser.add_argument("--lead-trial", action="store_true",
                        help="Build the separate, local-only lead-position trial module instead of the app driver")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="card-epsonds-") as tmp:
        build(Path(tmp), args.archive, lead_trial=args.lead_trial)

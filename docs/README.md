# CardAtlas Documentation

[← Back to Project README](../README.md)

CardAtlas documentation is organized by audience and workflow so you can jump straight to the task you need—whether you are scanning your first box, setting up the iPhone app for a card show, tuning an Epson FastFoto feeder, auditing grading accuracy, or deploying on a NAS.

---

## Collector & App Guides

| Guide | What you'll find |
| --- | --- |
| **[Collector's User Guide](user-guide.md)** | First-card walkthrough, web app views & keyboard shortcuts, two-lane background pipeline, Review inbox, Quick Review, storage & pull lists, Guided cleanup, scan repair, and undo/recovery |
| **[Mac, iPhone & iPad Apps](apple-apps.md)** | Building `CardAtlas.app` (macOS) and the Xcode iOS app, guided camera capture, offline Card Show Mode with Apple Vision, offline upload queue, and on-device matching benchmarks |
| **[Scanning & Hardware](scanning-and-hardware.md)** | Duplex feeder workflow (Epson FastFoto FF-680W), folder import, sleeve-aware extraction, scanner calibration (`Calibrate Scanner.command`), and building the experimental FF-680W card driver |
| **[Grading, Identification & Pricing](grading-and-pricing.md)** | VLM card reader setup (vLLM / Qwen2.5-VL), condition & centring rules, grade confidence, Rescan Center, Grading Center & PSA submission tracking, `prices.db` / pricing logic, `settings.json`, and SQLite history and spreadsheet import/export |

## Inspection & Diagnostics

| Guide | What you'll find |
| --- | --- |
| **[Boundary, Defect & Consistency Workbench](inspection-and-diagnostics.md)** | Physical edge inspection, corner workbench & straightening, defect overlays (rounding, dings, fraying, chipping, scanner shadows), corner sensitivity, edge recovery, print-frame recovery, black-border wear, creases/scratches, surface texture, cross-load shading profiles, and consistency/calibration studies |

## Development & Operations

| Guide | What you'll find |
| --- | --- |
| **[Development, Testing & Deployment](development.md)** | System architecture (Python backend, web UI, SwiftUI apps, SQLite storage), `scripts/check.py`, browser harness & UI screenshot checks, Swift contract verification, Docker deployment, auth cookies, and CI workflows |
| **[Agent & Contributor Policy](../AGENTS.md)** | Verification quality bar, real-scan proof rules, visual design tokens, pricing/dataset guardrails, and Apple build conventions |

## Author's Homelab & Private ML Research

> [!NOTE]
> The documents below cover the author's private homelab (Proxmox NAS + dual NVIDIA DGX Spark training nodes) and private sports-card grading datasets. You do **not** need any of this hardware or data to run CardAtlas.

| Document | Scope |
| --- | --- |
| **[Homelab Operations](../ops/README.md)** | Turn-on-and-forget auto-start for NAS (Proxmox CT 107), Spark #1, and Spark #2, systemd user services, model promotion, and router DHCP reservations |
| **[V7 Training Guide](training_v7.md)** | Two-Spark distributed training (`ConvNeXt V2 Large` and `DINOv2 Large`), run staging, throughput benchmarks, checkpoint recovery, finalization, and frozen-winner serving checks |
| **[PSA Grading Dataset v7](dataset_v7.md)** | 75,354-certificate all-sports dataset splits, draw schedules, matched comparisons, acquisition gaps, and package validation |
| **[PSA Grading Dataset v6](dataset_v6.md)** | 55,143-certificate v6 release splits, verification checks, scanner pilot coverage, and rebuild pipeline |
| **[PSA Dataset Audit (v5)](dataset_audit_v5.md)** | Label-leakage experiments, barcode/crop audits, repeat-certificate detection, and era/source confounding analysis |
| **[Private Research & Source Permissions](research.md)** | Marketplace terms & rights register, restricted backup integrity, historical evaluation exposure audits, grading history UUIDs, and the reserved scanner pilot |

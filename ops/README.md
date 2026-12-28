# Homelab Ops — Turn-On-And-Forget Auto-Start

[← Project README](../README.md) · [Development & Deployment](../docs/development.md) · [Documentation Index](../docs/README.md)

Everything needed so **NAS (Proxmox CT 107)**, **Spark #1**, and **Spark #2** come back cleanly after a reboot with zero manual `tmux` commands.

## Services by Host

| Host | Recommended Static IP | Auto-Start Services |
|---|---|---|
| **NAS (Proxmox)** | `192.168.4.107` (`nas.local`) | LXC CT 107 (`card-grading`, `onboot: 1`) → Docker `restart: unless-stopped` on `:8765` |
| **Card Grading CT 107** | `192.168.4.226` (`card-grading.local`) | `card-grading-backend` (`:8765`), SQLite catalogue (`cards.db` + `cards.csv` mirror) |
| **Spark #1** | `192.168.4.59` (`sparky1.local`) · QSFP `192.168.100.10` | Docker `card-vlm` (`:8001`, `ops/spark1/docker-compose.yml`) · systemd user `spark-exporter.service` (`:18765`) · `spark-monitor.service` (`:6007`) |
| **Spark #2** | `192.168.4.213` (`sparky2.local`) · QSFP `192.168.100.11` | Docker `card-grader` (`:8002`, `ensemble-v4`) & `card-tensorboard` (`:6006`, `ops/spark2/docker-compose.yml`) · systemd user `spark-exporter.service` (`:18765`) |

## Install / Check

```bash
# Install & enable auto-start systemd units on both Sparks (safe while training runs)
bash ops/install_spark_services.sh

# Check all services across NAS + Spark #1 + Spark #2
bash ops/install_spark_services.sh --status
```

- **Start at boot:** the Spark services are systemd *user* units, which start at boot only when
  "lingering" is on for their user. The install turns it on where it is off and stops with the
  command to run if it cannot; `--status` shows it for each Spark (`starts at boot (linger)  yes`).
- **`--status` goes on past what is down:** a Spark that is off is reported and the rest is still
  checked. A `.local` name that gets no answer is asked again at the machine's address (the ones
  below; override with `SPARK1_ADDR`, `SPARK2_ADDR`, `APP_ADDR`).
- **The catalogue:** `cards.db` holds the cards and `cards.csv` mirrors it. Removing `cards.csv`
  alone does not empty a library (the cards come back from `cards.db`): remove both to start over.

## Promoting a New Grader Model (e.g. `ensemble-v5`)
On Spark #2 (`~/card-grading/ops/`), set the new checkpoint paths in `.env` and run:
```bash
docker compose -f ~/card-grading/ops/docker-compose.yml up -d card-grader
```
Copy the reports (`fusion_report.json`, `ensemble_*_eval_report.json`) along with `fusion_model.json`: the
average error shown in Tools comes from them, and without them none is shown.

## Router DHCP Reservations
Pin these 4 MACs in your router so neither IPs nor mDNS ever drift across reboots:
- `nas` → `192.168.4.107`
- `card-grading` (CT 107) → `192.168.4.226`
- `sparky1` → `192.168.4.59` (`4c:bb:47:2c:f0:2d`)
- `sparky2` → `192.168.4.213` (`4c:bb:47:2a:86:f9`)

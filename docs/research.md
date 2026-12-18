# Private card research and source permissions

## Rights review on December 17, 2026

This register covers existing material. A public catalog, blockchain identifier or API endpoint does not itself grant a license to reproduce data. No separate rights grant was available in the project. Check the agreement effective at acquisition and obtain written scope before additional copying, collection, training, model distribution or product use. Record any permission reference, scope, expiry and applicable deletion requirements outside Git. These are conservative project decisions pending review, not legal determinations.

| Source | Published restrictions to review | Retention and backup | Additional training | App display and commercial distribution |
|---|---|---|---|---|
| Collector Crypt | [Terms §§1, 4.3, 4.6 and 10.1](https://collectorcrypt.com/terms-of-service) cover APIs and restrict automated access, copying and commercial uses | Review existing retention, block backup pending documented scope | Hold | Hold |
| Fanatics Collect | [Terms §§3 and 4](https://support.fanaticscollect.com/en_us/terms-of-use-r11C70QTge) restrict scraping, download and reproduction | Review | Hold | Hold |
| Robert Edward Auctions | [Terms of service](https://collectrea.com/terms) address ownership of site content and images | Review | Hold | Hold |
| Huggins & Scott | [Website terms](https://hugginsandscott.com/terms) address website copyright and third-party rights | Review | Hold | Hold |
| Personal scanner pilot | Existing private captures with independent outcome evidence required for evaluation | Private library and backup | Separate from marketplace training | No public release |

The tools below audit locally held files. They never contact marketplaces. Keep all original data, row-level evidence and audit outputs private. Never put them in the application volume, public exports, Git, the phone guide or the financial data project. The register does not alter existing training jobs or enforce policy on legacy collection scripts.

## Source integrity and restricted backups

Run `scripts/research_archive.py` on Spark 1 with Python 3.10 or later. Use the card-grading root containing both builds and the catalog. The inventory hashes each byte, records file times separately from unknown acquisition time, and retains only field types from the catalog in the schema.

```sh
umask 077
cd ~/card-research
python3 tools/research_archive.py inventory ~/card-grading inventory-20261217
python3 tools/research_archive.py verify ~/card-grading inventory-20261217
```

Inventory directories are write-once. Use a new name for later snapshots. Keep the originals in place. The source original photo directories are under build/v6 and build/v7, separate from the processed training releases.

The sender requires a private JSON grant with source `collector_crypt`, action `restricted_backup`, the exact `catalog_sha256`, a nonempty `reference` to the actual authorization, optional ISO `expires`, and explicit boolean `covers_full_catalog` and `covers_original_photos`. The operator must confirm its authenticity and retention terms. A reference alone cannot establish rights.

For authorized material, provision a 0700 directory on an independent restricted volume outside the application mount, with capacity for the backup and temporary restore. Stage the reviewed tool on both hosts. Pipe the binary stream directly through SSH. From a coordinator with the project's host aliases and a private grant on Spark 1, run the following for a new snapshot.

```sh
set -o pipefail
ssh sparky1 'cd ~/card-research && python3 tools/research_archive.py send ~/card-grading inventory-20261217 grant.json' |
  ssh nas 'sudo -n python3 /data/card-research/research_archive.py receive /data/card-research/cc-20261217'
ssh nas 'sudo -n python3 /data/card-research/research_archive.py restore-test /data/card-research/cc-20261217'
```

A receiver verifies checksums before publishing. The restore test reads all bytes into a fresh temporary tree, rechecks hashes against the inventory and removes the temporary tree. Compare the manifest hash independently on each host. Record the result and date before treating the archive as recovered. A processed release, local checksum manifest or successful transmission alone is insufficient.

## Inventory and historical evaluation

Keep `research_archive.py` and `research_inventory.py` alongside each other. On Spark 1, from the private research directory, run the following against the original release directories and the verified manifest.

```sh
python3 tools/research_inventory.py ~/card-grading inventory-20261217/manifest.json audit-v7-20261217
```

Each new audit builds a private SQLite index and a separate CSV at `audit-v7-20261217/test_no_prior_fit_extended.csv`. Use the IDs to filter predictions after freezing model choices. The original test split and its historical subset are untouched. The stricter cohort excludes any additional ID or certificate matches to earlier training, validation or calibration membership. The audit includes both endpoints of v4 distillation comparisons, v1, v2, v3, v5 including barcode candidates, and the v6 parent. Membership indicates possible exposure, not evidence of a specific training run consuming an example. Regrades under a different certificate may remain undetected.

The database contains restricted catalog IDs and certificate observations, image checksums, accepted and quarantined candidates, release memberships and evidence for test exclusions. It intentionally omits owner, wallet, token, listing and offer fields. It does not infer physical ownership. Repeated certificates are a review signal. The four sources retain their own IDs, with no new automatic specimen merges. Use the report for counts and the inputs table for the exact source file checksums.

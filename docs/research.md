# Private card research and source permissions

[← Project README](../README.md) · [Documentation Index](README.md)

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

The December 17 audit covered 163,712 candidates and 75,354 included records. It reconciled both original photo hashes for 8,808 included Collector Crypt cards. Of the 5,174 test records in the earlier warm-start subset, one also appeared in v1 training and 25 appeared in v4 distillation pairs, including two in validation. The remaining 5,148 IDs define the extended subset. Report its denominator separately. Never use those results for model selection.

The `certificate_review` view pairs source observations by grading company and certificate. Inspect the two creation times, blockchains, matching card and vault details, image comparisons and admission decisions together. A null comparison means missing evidence. In this inventory, 17 of 21 repeated certificate pairs have all four photos. Three pairs match byte for byte on both faces. Source timestamps describe the observations. They cannot prove a sale, transfer or blockchain migration.

The second audit on Spark 1 is in `~/card-research/audit-v7-20261217-r2`. It adds the comparison view and reproduces the first evaluation list byte for byte. Eight pairs have one admitted record each. No pair has both records in the release. Run `sha256sum -c checksums.sha256` inside that directory to check the results. The independent verification receipt on the NAS contains aggregate counts and digests only. It cannot restore the source files.

## Grading history in the personal library

On first use, the server adds per-library UUIDs to the SQLite database for each scan and its physical copy. The scan key includes its original catalog ID and scan timestamp. A confirmed rescan shares the original copy's history while keeping its own capture ID. Choosing a separate copy or undoing a link restores the previous identity. Matching titles, similar pictures and the same issue number never establish a link. An independently recorded history stays with its submitted scan if a link is disputed.

Use **Card history** on the original scan to record an actual submission, then to record its return. The date you enter describes the event. The saved estimate is the one available when you enter the submission. Log it before seeing the result to preserve a prospective comparison. The service records the entry time separately. Verification means that the operator checked the exact copy against a PSA holder or grade report. The server does not query PSA. Personal grades, estimated grades and checked outcomes are separate.

If the identification or photographs change while a card is away, review the original evidence before entering a return. The app rejects stale submissions and certificates that already belong to an active record. **Void record** retains the evidence and excludes that entry from the working reference. Use the library's database-aware backup and restore process. A new library built solely from CSV generates its own IDs and lacks the grading history.

## Reserved scanner pilot

### Selecting cards without revealing predictions

Use the following mode for a box pull or before updating an older server. It opens the existing SQLite database read-only, takes a shared lock, and checks that the library agrees with the CSV signature. It runs without initializing identities, reading grading outcomes or importing an edited CSV. Use a new output directory on each run.

```sh
umask 077
pilot=logs/dataset_build_v6/scanner_v6
(cd "$pilot" && shasum -a 256 --quiet -c SHA256SUMS) &&
  .venv/bin/python -m card_grading.scanner_reference --pull-list-only \
    --library my_cards --pilot "$pilot" --out logs/scanner-pull-01
```

`pull_list.csv` contains the cards that match the frozen identity, resolution and both image hashes, in box and scan order. Use the missing DPI column for the next scan unless a second scan is already listed. Check the exact physical copy in hand. The list omits grade predictions, certificates and prices.

`review.csv` separates discrepancies. The first identity columns are the frozen pilot fields. Columns beginning with `library_` show what the selected library currently records. A face marked `pilot` matches the frozen evaluation image. A face marked `archived_original` matches the original file digest for the same card and side. Keep that case out of the working evaluation until the discrepancy is resolved. A missing or different image needs separate review.

### Connecting independently checked grades

Keep the original scanner pilot unchanged. Run the following from the project root against the intended personal library. The command initializes missing capture IDs under the catalogue lock and writes a new private working directory. It never changes the frozen manifest or fills a grade from a prediction.

```sh
umask 077
pilot=logs/dataset_build_v6/scanner_v6
(cd "$pilot" && shasum -a 256 --quiet -c SHA256SUMS) &&
  .venv/bin/python -m card_grading.scanner_reference \
    --library my_cards --pilot "$pilot" --out logs/scanner-working-01
```

Use a fresh destination after each batch of confirmations. The first 150 IDs remain reserved even if a library no longer contains all of them.

- Keep every ID in `excluded_captures.csv` out of training, tuning and calibration. Pass the file with `--exclude` to the calibration and consistency tools. It includes confirmed linked captures.
- Check `reference_grades.csv` for identity, DPI and face mismatches in `check_fields`. Compare the physical copy and scans before changing anything. Never force two libraries into agreement by copying IDs.
- Capture the missing resolution on the same physical card and confirm the link in Rescan Center. Reusing existing image bytes does not count as another scan.
- Use only `eligible` outcomes for a whole-grade analysis. Half grades are preserved separately. Ambiguous evidence and outstanding returns stay out. A two-resolution comparison also needs the paired capture. Count each physical copy once and keep the sample out of model selection.

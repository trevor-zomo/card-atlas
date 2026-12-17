# AGENTS.md — `trading_card_grading_capstone`

## Verification & Quality Bar

- **Fast local verification commands:**
  - Python tests & lint: `.venv/bin/pytest` and `.venv/bin/ruff check src tests`
  - Web UI script harness: `node tests/page_harness.js`
  - Swift package tests: `swift test --package-path apple`
- **Prove fixes end-to-end on real scans:** Before reporting scanning, cropping, identification, or pricing changes, verify against real library scans (using an APFS clone `cp -Rc my_cards <tmp>` for tests) and confirm downstream actions (`Assess`, `Identify`, prices) succeed. Repair already-scanned cards affected by a bug, not only future scans.
- **Web UI verification:** Run `tests/page_harness.js` (catches script-load regressions) and capture screenshots via `python scripts/page_shot.py <url> out.png --width 390 --full` against `python scripts/pretend_server.py --clone <tmp> --port 8770`.
- **Visual design language:** Keep the neutral grey surfaces + single indigo accent theme (`:root` tokens in `src/card_grading/app_static/index.html` and `AppColors` in `apple/Sources/CardGradingApp/Views/Theme.swift`): larger type, tonal borderless buttons, natural-case player names (`nice()` / `CardLogic.nice`), bottom tab bar on phones, no gradients or spaced-capitals labels.

## Pricing & Dataset Guardrails

- **Free pricing only:** Never add paid pricing APIs. Populate `my_cards/checklist.csv` and `my_cards/price_guide.csv` via `card-grading-sets --library my_cards --add <year> <maker> --list <file> --source "..."`.
- **Sports cards only:** Collect sports cards exclusively for grader training data (no Pokémon or non-sport cards). Keep collectors polite (low request rate, backoff on 403/429, never bypass Cloudflare/DataDome bot challenges), and treat scraped data as private/non-publishable.

## Apple App Build Rules

- **Do not run `apple/scripts/generate_xcodeproj.py`:** Add new Swift files directly to `apple/CardGrading.xcodeproj/project.pbxproj` so Xcode settings and signing configuration are preserved.
- Check `git status` after running `./apple/scripts/build_macos_app.sh` and never commit `xcuserdata/`.
- Offline matching benchmark: `python -m card_grading.offline --library <clone> --output guide.json` then `swift run -c release CardGradingSelfTest --match guide.json <clone>/cards.csv <clone>` inside `apple/`.

## Git & Multi-Agent Concurrency

- **Commit verified work as you go** on the active branch (do not push unless asked). If another session left uncommitted changes in the checkout, snapshot/commit them separately first.
- **Coordinate on shared checkouts:** Before editing or restarting a server, check `/api/jobs` (or `/api/job`) so active card scans are not interrupted. Isolate parallel agent work in git worktrees, and always stub scanner functions in test servers so they never touch `scanimage` or physical hardware.

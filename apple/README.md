# CardAtlas Apple Apps (`macOS` · `iOS` · `iPadOS`)

[← Project README](../README.md) · [Full Mac & iOS Guide](../docs/apple-apps.md) · [Documentation Index](../docs/README.md)

Native SwiftUI apps for **macOS 14+** and **iOS / iPadOS 17+**, powered by the shared `CardGradingKit` Swift 6 package.

## Quick Commands

```bash
# Build and launch CardAtlas.app on macOS
./apple/scripts/build_macos_app.sh
open apple/build/CardAtlas.app

# Run Swift package tests (or a targeted filter)
swift test --package-path apple
swift test --package-path apple --filter PhotoCaptureTests

# Verify Swift JSON decoding against a fresh Python backend state
sample="$(mktemp)"
python scripts/pretend_server.py --demo --state-out "$sample"
swift run --package-path apple CardGradingSelfTest --strict "$sample"
rm "$sample"
```

For iPhone/iPad builds, open [`CardGrading.xcodeproj`](CardGrading.xcodeproj) in Xcode, select the **`CardGrading-iOS`** scheme, configure your Signing Team, and run (`⌘R`).

## Targets (`Package.swift`)

| Target | Role |
| --- | --- |
| `CardGradingKit` | Shared API client, Bonjour discovery, local server manager, offline guide/cache, upload queue, and Apple Vision Card Show Mode |
| `CardGradingApp` | SwiftUI macOS & iOS/iPadOS user interface (`Sources/CardGradingApp/Views/Theme.swift` mirrors the web theme) |
| `CardGradingSelfTest` | Headless CLI for `--strict` server contract checks and `--match` offline Apple Vision benchmarks |
| `CardGradingKitTests` | Unit tests covering capture, uploads, offline guide matching, lanes, collection, and organization |

> [!IMPORTANT]
> **Xcode project rule:** Do **not** run `apple/scripts/generate_xcodeproj.py`—add new Swift files directly to `CardGrading.xcodeproj/project.pbxproj` so signing and Xcode settings stay intact. Never commit `xcuserdata/`.

See [`docs/apple-apps.md`](../docs/apple-apps.md) for guided camera capture, offline Card Show Mode, upload queue rules, and the 1,047-card matching benchmark.

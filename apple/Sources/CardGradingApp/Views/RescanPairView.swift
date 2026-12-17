import CardGradingKit
import SwiftUI

struct RescanPairView: View {
    @EnvironmentObject private var store: AppStore
    let scan: Card
    let item: RescanItem?
    let open: (Card) -> Void
    let edit: (Card) -> Void
    let navigate: (RescanPage) -> Void
    @State private var selection = ""
    @State private var back = false
    @State private var saving = false
    @State private var errorMessage: String?
    @State private var enlarged: Card?

    private var linked: Bool { scan.duplicate == "rescan" }
    private var originals: [Card] {
        let preferred = item?.targetID ?? scan.sameAs
        let ids = [preferred] + (item?.candidates ?? []).filter { $0 != preferred }
        return ids.filter { !$0.isEmpty }.compactMap { store.card(withId: $0) }
    }

    private func path(_ card: Card) -> String { back ? card.backFile : card.frontFile }

    var body: some View {
        let choices = originals
        let original = choices.first(where: { $0.cardId == selection }) ?? choices.first
        let eligible = original.map { item?.candidates.contains($0.cardId) == true } ?? false
        VStack(alignment: .leading, spacing: 14) {
            Button("All matches") { navigate(.matches) }.buttonStyle(.tonal)
            Text(linked ? "These scans are linked to one card. Select an image to enlarge it."
                 : item?.reason ?? "Check the front and back before combining measurements.")
                .font(.reading)
            if choices.count > 1 {
                Picker("Original copy", selection: Binding(get: { original?.cardId ?? "" }, set: { selection = $0 })) {
                    ForEach(choices) { card in
                        Text([card.copyLabel, card.cardId].filter { !$0.isEmpty }.joined(separator: " · ")).tag(card.cardId)
                    }
                }.pickerStyle(.menu)
            }
            Picker("Face", selection: $back) {
                Text("Front").tag(false)
                Text("Back").tag(true)
            }.pickerStyle(.segmented).labelsHidden()
            HStack(alignment: .top, spacing: 14) {
                face(original, label: "Original")
                face(scan, label: "New scan")
            }
            if let errorMessage { NoticeBanner(text: errorMessage, tone: .alert) }
            if !linked {
                FlowLayout(spacing: 10) {
                    if eligible, let original {
                        Button("Confirm same copy") { Task { await resolve(original) } }.buttonStyle(.primary)
                    } else {
                        Button("Edit new scan") { edit(scan) }.buttonStyle(.tonal)
                    }
                    Button("Keep separate") { Task { await resolve(nil) } }.buttonStyle(.tonal)
                    if saving { ProgressView().controlSize(.small) }
                }
                .disabled(!store.connectionStatus.isOnline || saving)
                Text("Keep separate counts this scan as its own card. Confirming a match preserves both scans and opens a measurement review.")
                    .font(.note).foregroundStyle(AppColors.muted)
            }
        }
        .sheet(item: $enlarged) { card in
            ZoomableImageSheet(relativePath: path(card), title: "\(card.rescanTitle) · \(card.cardId)",
                               version: store.imageVersions[card.cardId] ?? 0, geometry: nil, initialShowOverlay: false)
        }
    }

    private func face(_ card: Card?, label: String) -> some View {
        VStack(spacing: 8) {
            Text(label).font(.heading)
            if let card {
                Button { enlarged = card } label: {
                    CachedCardImage(relativePath: path(card), width: 960, version: store.imageVersions[card.cardId] ?? 0)
                        .id(path(card))
                        .aspectRatio(5 / 7, contentMode: .fit)
                        #if os(macOS)
                        .frame(maxHeight: 322)
                        #endif
                        .clipShape(RoundedRectangle(cornerRadius: 9))
                }
                .buttonStyle(.plain)
                .disabled(path(card).isEmpty)
                .accessibilityLabel("Enlarge \(label) \(back ? "back" : "front")")
                Text(card.rescanTitle).font(.item.weight(.semibold))
                let setName = SetInventory.title(year: card.year, brand: card.brand)
                Text(setName.isEmpty ? "Set unknown" : setName).font(.note.weight(.medium))
                Text(card.cardId).font(.fine).textSelection(.enabled)
                if !card.copyLabel.isEmpty { Text(card.copyLabel).font(.note).foregroundStyle(AppColors.accent) }
                Text(card.scanSummary).font(.note).foregroundStyle(AppColors.muted)
                Button("Open card") { open(card) }.buttonStyle(.tonal)
            } else {
                Text("No matching original").font(.note).foregroundStyle(AppColors.muted)
            }
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: .infinity)
    }

    private func resolve(_ card: Card?) async {
        guard !saving, let client = store.client else { return }
        saving = true
        defer { saving = false }
        do {
            let result = try await client.resolveRescan(scan, original: card)
            await store.refresh()
            if let run = result.runID { navigate(.run(run)) }
            else { navigate(.matches); store.showToast("Saved as a separate card.") }
        } catch { errorMessage = error.localizedDescription }
    }
}

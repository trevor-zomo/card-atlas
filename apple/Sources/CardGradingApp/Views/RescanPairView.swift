import CardGradingKit
import SwiftUI

struct RescanPairView: View {
    @EnvironmentObject private var store: AppStore
    let scan: Card
    let item: RescanItem?
    let open: (Card) -> Void
    let edit: (Card) -> Void
    let navigate: (RescanPage) -> Void
    var compareCopies = false
    @State private var selection = ""
    @State private var back = false
    @State private var saving = false
    @State private var errorMessage: String?
    @State private var enlarged: Card?
    @State private var region = ""
    @State private var turnedFaces = Set<String>()
    @State private var manuallyTurned = Set<String>()
    @State private var printWarning: String?
    @State private var checked: CopyReview?
    @State private var alignment: APIClient.ScanComparison?

    private var linked: Bool { scan.duplicate == "rescan" }
    private var side: String { back ? "back" : "front" }
    private var inSession: Bool { store.state.rescanSession?.current?.scanID == scan.cardId }
    private var originals: [Card] {
        if compareCopies {
            return store.keptCards.filter {
                !scan.cardCode.isEmpty && $0.cardCode == scan.cardCode && $0.cardId != scan.cardId
            }
        }
        let preferred = item?.targetID ?? scan.sameAs
        let ids = [preferred] + (item?.candidates ?? []).filter { $0 != preferred }
        return ids.filter { !$0.isEmpty }.compactMap { store.card(withId: $0) }
    }

    private func path(_ card: Card) -> String { back ? card.backFile : card.frontFile }

    var body: some View {
        let choices = originals
        let original = choices.first(where: { $0.cardId == selection }) ?? choices.first
        let pair = original.flatMap { store.copyReview(scan, earlier: $0) }
        let eligible = original.map { item?.candidates.contains($0.cardId) == true } == true
        VStack(alignment: .leading, spacing: 14) {
            if inSession {
                Button("Back to session") { navigate(.session) }.buttonStyle(.tonal)
            } else if compareCopies {
                Button("All copies") { navigate(.copies(scan.cardId)) }.buttonStyle(.tonal)
            } else {
                Button("All matches") { navigate(.matches) }.buttonStyle(.tonal)
            }
            Text(compareCopies ? "Compare wear and print marks on these separate copies." :
                 linked ? "These scans are linked to one card. Select an image to enlarge it."
                 : item?.reason ?? "Check the front and back before combining measurements.")
                .font(.reading)
            if let facts = item?.facts, !facts.isEmpty {
                Text(facts.joined(separator: " · ")).font(.note).foregroundStyle(AppColors.muted)
            }
            if choices.count > 1 {
                Picker("Original copy", selection: Binding(get: { original?.cardId ?? "" }, set: { selection = $0 })) {
                    ForEach(choices) { card in
                        Text([card.copyLabel, card.cardId].filter { !$0.isEmpty }.joined(separator: " · ")).tag(card.cardId)
                    }
                }.pickerStyle(.menu).disabled(saving)
            }
            Picker("Face", selection: $back) {
                Text("Front").tag(false)
                Text("Back").tag(true)
            }.pickerStyle(.segmented).labelsHidden()
            FlowLayout(spacing: 10) {
                Picker("Area", selection: $region) {
                    Text("Whole card").tag("")
                    ForEach(CornerPosition.allCases) { corner in
                        Text("\(corner.label) corner").tag(corner.rawValue)
                    }
                    Text("Print detail").tag("detail")
                }.pickerStyle(.menu).labelsHidden()
                Button(turnedFaces.contains(side) ? "Reset right image" : "Turn right image") {
                    manuallyTurned.insert(side)
                    if !turnedFaces.insert(side).inserted { turnedFaces.remove(side) }
                }.buttonStyle(.tonal)
            }
            HStack(alignment: .top, spacing: 14) {
                face(original, label: compareCopies ? original?.copyLabel ?? "Copy" : "Original")
                face(scan, label: compareCopies ? scan.copyLabel : "New scan")
            }
            if linked || compareCopies || eligible, let checked,
               let placement = alignment?.printPlacement(for: checked, current: pair, turnedFaces: turnedFaces) {
                printPanel(placement)
            }
            if let printWarning { NoticeBanner(text: printWarning, tone: .warn) }
            if let errorMessage { NoticeBanner(text: errorMessage, tone: .alert) }
            if !linked && !compareCopies {
                if let block = pair?.linkIssue ?? scan.rescanBlocked, !block.isEmpty {
                    NoticeBanner(text: block, tone: .warn)
                } else if eligible, let original, let pair, printWarning == nil, checked == pair {
                    DisclosureGroup("Check all four images before linking") {
                        InboxComparison(earlier: original, scan: scan) { approval in
                            Task { await resolve(approval) }
                        }.padding(.top, 10)
                    }.disabled(saving).id(pair)
                }
                FlowLayout(spacing: 10) {
                    if !eligible || printWarning != nil {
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
        .task(id: pair) {
            checked = nil
            alignment = nil
            turnedFaces.removeAll()
            manuallyTurned.removeAll()
            printWarning = nil
            errorMessage = nil
            guard let original, let pair, let client = store.client, store.connectionStatus.isOnline else { return }
            let comparison = try? await client.compareScans(scan: scan.cardId, original: original.cardId)
            guard !Task.isCancelled, store.isCurrent(client),
                  store.copyReview(scan, earlier: original) == pair else { return }
            guard let comparison else {
                if scan.pendingMatch { printWarning = "Couldn’t compare these scans. Refresh to check them again." }
                return
            }
            checked = pair
            alignment = comparison
            printWarning = comparison.warning
            turnedFaces.formUnion(comparison.halfTurn.subtracting(manuallyTurned))
        }
        .sheet(item: $enlarged) { card in
            ZoomableImageSheet(relativePath: path(card), title: "\(card.rescanTitle) · \(card.cardId)",
                               version: store.imageVersions[card.cardId] ?? 0, geometry: nil, initialShowOverlay: false,
                               rotation: card.cardId == scan.cardId && turnedFaces.contains(side) ? 180 : 0)
        }
    }

    private func printPanel(_ placement: APIClient.ScanComparison.PrintPlacement) -> some View {
        SectionCard(padding: 14, spacing: 8) {
            Text("Aligned print shift").font(.heading)
            Text("Scan \(placement.scan) relative to reference \(placement.target)")
                .font(.note).foregroundStyle(AppColors.muted).textSelection(.enabled)
            shiftRow("Front", placement.front)
            shiftRow("Back", placement.back)
            if placement.front.range != nil || placement.back.range != nil {
                Text("Ranges show the middle 80% of shifts across measured areas of the artwork.")
                    .font(.note).foregroundStyle(AppColors.muted)
            }
            Text("Print placement alone can’t identify a physical copy.")
                .font(.note).foregroundStyle(AppColors.muted)
        }
    }

    private func shiftRow(_ face: String, _ shift: APIClient.ScanComparison.PrintPlacement.Shift) -> some View {
        FlowLayout(spacing: 8) {
            Text("\(face) · \(shift.estimate)").font(.reading.weight(.medium))
            if let range = shift.range {
                Text("Range \(range)").font(.note).foregroundStyle(AppColors.muted)
            }
        }.monospacedDigit()
    }

    private func face(_ card: Card?, label: String) -> some View {
        VStack(spacing: 8) {
            Text(label).font(.heading)
            if let card {
                let rotated = card.cardId == scan.cardId && turnedFaces.contains(side)
                Button { enlarged = card } label: {
                    comparisonImage(card, turned: rotated)
                        .rotationEffect(.degrees(rotated ? 180 : 0))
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
                if !compareCopies && !card.copyLabel.isEmpty { Text(card.copyLabel).font(.note).foregroundStyle(AppColors.accent) }
                Text(card.scanSummary).font(.note).foregroundStyle(AppColors.muted)
                if !back { metrics(card, turned: rotated) }
                Button("Open card") { open(card) }.buttonStyle(.tonal)
            } else {
                Text("No matching original").font(.note).foregroundStyle(AppColors.muted)
            }
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: .infinity)
    }

    @ViewBuilder private func comparisonImage(_ card: Card, turned: Bool) -> some View {
        let version = store.imageVersions[card.cardId] ?? 0
        if let corner = CornerPosition(rawValue: region) {
            let opposite: [CornerPosition: CornerPosition] = [.tl: .br, .tr: .bl, .bl: .tr, .br: .tl]
            CachedCornerImage(cardId: card.cardId, side: side, corner: turned ? opposite[corner] ?? corner : corner,
                              version: version, contentMode: .fit)
                .id("\(card.cardId)-\(side)-\(region)-\(turned)")
        } else {
            CachedCardImage(relativePath: path(card), width: region == "detail" ? 1600 : 960, version: version)
                .id(path(card)).scaleEffect(region == "detail" ? 2.8 : 1)
        }
    }

    private func metrics(_ card: Card, turned: Bool) -> some View {
        VStack(spacing: 3) {
            if !card.cardSize.isEmpty { Text("\(CardLogic.nice(card.cardSize)) size") }
            if let axes = card.currentCentering?.oriented(halfTurn: turned) {
                if !axes.leftRight.isEmpty { Text("Left/right \(axes.leftRight)") }
                if !axes.topBottom.isEmpty { Text("Top/bottom \(axes.topBottom)") }
            } else {
                Text("Centering unavailable")
            }
            if card.hasCompleteFaces {
                if !card.cornerWear.isEmpty { Text("Corner wear \(card.cornerWear) mm") }
                if let marks = card.borderShare { Text("Border marks \(marks)") }
            }
        }.font(.note).foregroundStyle(AppColors.muted).monospacedDigit()
    }

    private func resolve(_ approval: CopyReview.Approval?) async {
        guard !saving, let client = store.client else { return }
        saving = true
        let fromSession = inSession
        defer { saving = false }
        do {
            guard store.connectionStatus.isOnline, store.card(withId: scan.id) == scan else {
                throw APIError.httpError(409, "Refresh the current match before saving.")
            }
            if let approval {
                try store.checkCopyReview(approval.review, using: client)
                let selected = originals.first { $0.id == selection } ?? originals.first
                guard selected == approval.review.earlier, checked == approval.review, printWarning == nil else {
                    throw APIError.httpError(409, "Check the selected original before linking.")
                }
            }
            let result = try await client.resolveRescan(scan, original: approval?.review.earlier, approval: approval)
            guard store.isCurrent(client) else { return }
            await store.refresh()
            guard store.isCurrent(client) else { return }
            if fromSession { navigate(.session) }
            else if let run = result.runID { navigate(.run(run)) }
            else { navigate(.matches) }
            store.showToast(result.linked ? "Scans linked. Check measurement history for proposed changes." :
                                result.separateMessage, undo: result.activityID)
        } catch {
            if store.isCurrent(client) { errorMessage = error.localizedDescription }
        }
    }
}

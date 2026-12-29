import CardGradingKit
import SwiftUI

struct InboxEditor: Identifiable {
    let id: String
    var repairKind: String?
}

struct InboxCardView: View {
    @EnvironmentObject private var store: AppStore
    let item: ReviewItem
    let card: Card
    let earlier: Card?
    let load: ImportReceipt?
    let remaining: Int
    @ObservedObject var save: CollectionSave
    @Binding var presented: CollectionPage?
    @Binding var editor: InboxEditor?
    let showSummary: () -> Void

    @State private var detail: IdentityDetail?
    @State private var ready = Set<RepairSide>()
    @State private var chosen = ""
    @State private var proposed: Card?
    @State private var evidenceError: String?

    #if os(macOS)
    static let evidenceHeight: CGFloat = 326
    #else
    static let evidenceHeight: CGFloat = 220
    #endif

    private var identity: IdentityItem? { store.state.identityQueue?.items.first { $0.id == item.id } }
    private var match: RescanItem? { store.state.rescanCenter?.first { $0.id == item.id && $0.kind == .match } }
    private var comparing: Bool { item.kind == "duplicate" || item.kind == "match" }

    private var quick: IdentityFields? {
        guard item.kind == "suggested", let detail, detail.item.version == identity?.version,
              detail.item.checkPair != true, detail.warning.isEmpty, !card.frontFile.isEmpty,
              !card.backFile.isEmpty else { return nil }
        return detail.quick
    }

    private var choices: [Card] {
        guard let match else { return earlier.map { [$0] } ?? [] }
        let ids = [match.targetID] + match.candidates.filter { $0 != match.targetID }
        return ids.filter { !$0.isEmpty }.compactMap { store.card(withId: $0) }
    }

    private var original: Card? { choices.first(where: { $0.id == chosen }) ?? choices.first }

    private func canLink(_ other: Card) -> Bool {
        if let match { return match.candidates.contains(other.id) }
        return !other.cardCode.isEmpty && other.cardCode == card.cardCode
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Button(load == nil ? "See list" : "Import summary", action: showSummary).buttonStyle(.tonal)
                Spacer()
                Text("\(remaining) left" + (load.map { " in \($0.batch)" } ?? ""))
                    .font(.note).monospacedDigit().foregroundStyle(AppColors.muted)
            }.padding(.horizontal, 16).padding(.top, 12)
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if let load {
                        Text([load.title, CardLogic.placeText(card), card.copyLabel, card.id]
                            .filter { !$0.isEmpty }.joined(separator: " · "))
                            .font(.note).foregroundStyle(AppColors.muted)
                    }
                    if comparing { comparison }
                    else { evidence }
                }.frame(maxWidth: 690).frame(maxWidth: .infinity).padding(16)
            }
            CollectionFeedback(save: save)
            if store.connectionStatus.isOnline {
                FlowLayout(spacing: 9) {
                    actions
                    Button(item.later ? "Return to inbox" : "Review later") {
                        save.perform(store) { client in
                            let reply = try await client.toggleLater(item)
                            return (item.later ? "Returned to the inbox." : "Saved for later.", reply.activityID)
                        }
                    }.buttonStyle(.tonal)
                }
                .frame(maxWidth: .infinity).padding(14).background(AppColors.panelBackground)
            }
        }
        .task(id: identity?.version) { await loadDetail() }
        .confirmationDialog("Link these scans as one physical card?", isPresented: Binding(
            get: { proposed != nil }, set: { if !$0 { proposed = nil } }
        ), titleVisibility: .visible, presenting: proposed) { frozen in
            Button("Confirm rescan") { decide(other: frozen, same: true) }
            Button("Cancel", role: .cancel) {}
        } message: { frozen in
            Text("Keep both scans of \(frozen.id). Only the original will count toward your collection value.")
        }
    }

    @ViewBuilder private var evidence: some View {
        HStack {
            VStack(alignment: .leading, spacing: 4) {
                Text(item.title).font(.title2.bold())
                Text(card.cardCode.isEmpty ? card.id : card.rescanTitle)
                    .font(.note).foregroundStyle(AppColors.muted)
            }
            Spacer(minLength: 8)
            if let location = card.location, !CardLogic.isRescan(card) {
                Button(location.title) { presented = .storage(.card(card.id)) }
                    .buttonStyle(.tonal).controlSize(.small)
            }
        }
        if let clue = detail?.quick ?? detail?.clue {
            VStack(alignment: .leading, spacing: 4) {
                Text(quick != nil ? "Checklist match" : "Compare with the checklist")
                    .font(.note).foregroundStyle(AppColors.muted)
                Text("\(CardLogic.nice(clue.player)) · \(clue.setAndNumber)").font(.item.bold())
            }.frame(maxWidth: .infinity, alignment: .leading).padding(12)
                .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 12))
        }
        CatalogPair(card: card, detail: detail, height: Self.evidenceHeight) { side, available in
            if available { ready.insert(side) } else { ready.remove(side) }
        }
        if let error = evidenceError {
            NoticeBanner(text: error, tone: .warn)
            Button("Reload evidence") { Task { await store.refresh(); await loadDetail() } }.buttonStyle(.tonal)
        } else if let warning = detail?.warning, !warning.isEmpty {
            Text(warning).font(.reading.weight(.medium))
        } else {
            Text(quick != nil ? "The printed name and number match the local checklist." : FeederReview.displayAdvice(item.reason))
                .font(.reading)
        }
        if item.kind == "pair" {
            Text("Check that both sides belong to this physical card before confirming.")
                .font(.note).foregroundStyle(AppColors.muted)
        }
        if item.kind == "rescan", let active = store.state.rescanSession?.current, active.cardID != item.id {
            Text("Finish the rescan for \(active.cardID) first.").font(.note).foregroundStyle(AppColors.muted)
        }
    }

    @ViewBuilder private var comparison: some View {
        Text(item.title).font(.title2.bold())
        Text(FeederReview.displayAdvice(match?.reason ?? item.reason)).font(.reading)
        let available = choices
        if available.count > 1 {
            Picker("Earlier copy", selection: Binding(get: { original?.id ?? "" }, set: { chosen = $0 })) {
                ForEach(available) { other in Text("\(other.copyLabel) · \(other.id)").tag(other.id) }
            }.pickerStyle(.menu)
        }
        if let original {
            InboxComparison(earlier: original, scan: card).id(original.id)
            Text(canLink(original) ? "Separate copy counts both cards. Same card combines the scans." :
                "Check the earlier card’s identity before linking these scans. You can also keep a separate copy.")
                .font(.note).foregroundStyle(AppColors.muted)
        } else {
            CatalogPair(card: card)
            Text("No matching original is available. Check the card details.").font(.reading)
        }
    }

    @ViewBuilder private var actions: some View {
        if comparing {
            if let original, canLink(original) {
                Button("Same card") { proposed = original }.buttonStyle(.tonal(.accent))
            } else if let original, store.state.identityQueue?.items.contains(where: { $0.id == original.id }) == true {
                Button("Verify earlier card") { editor = InboxEditor(id: original.id) }.buttonStyle(.primary)
            } else {
                Button("Check details") { presented = .card(item.id, [item.id]) }.buttonStyle(.tonal)
            }
            Button("Separate copy") { decide(other: original, same: false) }.buttonStyle(.tonal(.accent))
                .disabled(original == nil && item.kind != "match")
        } else if item.kind == "rescan" {
            let active = store.state.rescanSession?.current != nil
            Button(active ? "Resume rescan" : "Start rescan") {
                if active { presented = .rescan(.session) }
                else {
                    save.perform(store) { client in
                        try await client.changeSession(.start, cardIDs: [item.id])
                        return ("", nil)
                    } after: { presented = .rescan(.session) }
                }
            }.buttonStyle(.primary)
        } else {
            if ["pair", "quality", "missing"].contains(item.kind) {
                Button(item.kind == "pair" ? "Compare and repair" : "Check scans") {
                    editor = InboxEditor(id: item.id, repairKind: item.kind)
                }.buttonStyle(.primary)
            }
            if let quick, let detail {
                Button("Confirm \(CardLogic.nice(quick.player))") {
                    save.perform(store) { client in
                        let reply = try await client.decideIdentity(detail.item, decision: .confirm(quick))
                        let price = Double(reply.price).map(CardLogic.formatMoney) ?? "No local price"
                        return ("\(CardLogic.nice(quick.player)) confirmed · \(price)", reply.activityID)
                    }
                }.buttonStyle(.primary).disabled(ready.count < 2)
            }
            if identity != nil {
                Button(item.kind == "pair" ? "Verify identity" : "Check details") { editor = InboxEditor(id: item.id) }
                    .buttonStyle(quick != nil || item.kind == "pair" ? .tonal : .primary)
            }
        }
    }

    private func loadDetail() async {
        detail = nil
        evidenceError = nil
        guard !comparing, let identity, store.connectionStatus.isOnline, let client = store.client else { return }
        do {
            let result = try await client.identityDetail(item.id)
            guard !Task.isCancelled, store.isCurrent(client) else { return }
            guard result.item.id == item.id, result.item.version == identity.version else {
                evidenceError = "This reading changed. Reload before checking the identity."
                return
            }
            detail = result
        } catch {
            if !Task.isCancelled, store.isCurrent(client) { evidenceError = error.localizedDescription }
        }
    }

    private func decide(other: Card?, same: Bool) {
        save.perform(store) { client in
            if item.kind == "match" {
                let result = try await client.resolveRescan(card, original: same ? other : nil)
                return (result.linked ? "Scans linked. Check measurement history for proposed changes." :
                            result.separateMessage, result.activityID)
            }
            guard let other else { throw APIError.httpError(409, "Check the earlier card again.") }
            let reply = try await client.compareDuplicate(card, with: other, sameCopy: same)
            let message = (reply.toConfirm ?? 0) > 0 ? "Choose a matching original to finish." :
                same ? "Linked to \(other.id). Check measurement history for proposed changes." : "Kept as a separate copy."
            return (message, reply.activityID)
        }
    }
}

struct InboxComparison: View {
    let earlier, scan: Card
    @State private var side = RepairSide.front
    @State private var turns: [String: Int] = [:]

    var body: some View {
        Picker("Face", selection: $side) {
            Text("Front").tag(RepairSide.front)
            Text("Back").tag(RepairSide.back)
        }.pickerStyle(.segmented).labelsHidden()
        HStack(alignment: .top, spacing: 12) {
            face(earlier, title: "Earlier card")
            face(scan, title: "New scan")
        }
    }

    private func face(_ card: Card, title: String) -> some View {
        let key = card.id + side.rawValue
        return VStack(spacing: 6) {
            Text(title).font(.item.bold())
            CatalogFace(card: card, side: side, angle: turns[key] ?? 0, height: InboxCardView.evidenceHeight)
            Text(card.id).font(.note.bold()).textSelection(.enabled)
            if let location = card.location { Text(location.title).font(.note) }
            Text(card.scanSummary).font(.note).foregroundStyle(AppColors.muted)
            Button("Rotate view") { turns[key] = ((turns[key] ?? 0) + 90) % 360 }
                .buttonStyle(.tonal).controlSize(.small)
                .accessibilityLabel("Rotate view of \(card.id)")
        }.multilineTextAlignment(.center).frame(maxWidth: .infinity)
    }
}

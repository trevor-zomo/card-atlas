import CardGradingKit
import SwiftUI

/// Keep the physical copy stable even when resolving its last reason removes it from the filtered walk.
struct InHandReview: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    let id: String
    let returning: Bool
    @ObservedObject var save: CollectionSave
    @Binding var presented: CollectionPage?
    let next: () -> Void
    @State private var editor: InboxEditor?
    @State private var linking: Comparison?

    private struct Comparison { let candidate, original: Card }

    private var item: ReviewItem? { store.state.home?.inbox?.items.first { $0.id == id } }
    private var held: PullEntry? {
        store.state.home?.storage?.pulls.first { $0.id == id && $0.state == "pulled" }
    }

    var body: some View {
        VStack(spacing: 0) {
            if let card = store.card(withId: id), let entry = held {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        SectionCard(padding: 16) {
                            Text(card.location?.title ?? card.physicalLocation)
                                .font(.title2.bold()).foregroundStyle(AppColors.accent)
                            Text(card.rescanTitle).font(.heading)
                            Text([CardLogic.displaySubtitle(card), card.copyLabel, id].filter { !$0.isEmpty }.joined(separator: " · "))
                                .font(.note).foregroundStyle(AppColors.muted)
                            if let item, item.kind == "duplicate", let original = store.card(withId: item.targetID) {
                                compare(card, original: original)
                            } else {
                                CatalogPair(card: card, height: 225)
                            }
                            Text(FeederReview.displayAdvice(item?.reason ?? "Compare both sides with the card you’re holding.")).font(.reading)
                            if !card.setAside.isEmpty { Text(card.setAside).font(.note).foregroundStyle(AppColors.muted) }
                        }
                        controls(card)
                        Text("This card stays on the return list until you put it back.")
                            .font(.note).foregroundStyle(AppColors.muted)
                    }.frame(maxWidth: 690).frame(maxWidth: .infinity).padding(16)
                }
                FlowLayout(spacing: 10) {
                    Button("Return & continue") {
                        save.perform(store) { client in
                            let result = try await client.changePull(.return, card: card, entry: entry)
                            return ("\(id) · Returned to storage.", result.activityID)
                        } after: { next() }
                    }.buttonStyle(.tonal).disabled(!store.connectionStatus.isOnline)
                    advance
                }.frame(maxWidth: .infinity).padding(14).background(AppColors.panelBackground)
            } else {
                ContentUnavailableView("No longer marked as pulled", systemImage: "shippingbox",
                    description: Text("Check the return list if you still have \(id) in hand."))
                advance.padding()
            }
        }
        .background(AppColors.pageBackground)
        .sheet(item: $editor) { step in
            let handoff = CleanupReview(cardID: step.id, backTitle: "Back to card") { message, receipt in
                editor = nil
                save.saved(message, receipt)
            }
            if let kind = step.repairKind {
                ScanRepairView(cardID: step.id, kind: kind, cleanup: handoff)
            } else {
                IdentityReviewView(cardID: step.id, cleanup: handoff)
            }
        }
        .confirmationDialog("Link these scans as one physical card?", isPresented: Binding(
            get: { linking != nil }, set: { if !$0 { linking = nil } }
        ), titleVisibility: .visible, presenting: linking) { pair in
            Button("Confirm rescan") { decide(pair, same: true) }
            Button("Cancel", role: .cancel) {}
        } message: { pair in
            Text("Keep both scans. Only \(pair.original.id) will count toward your collection value.")
        }
    }

    private var advance: some View {
        Button(returning ? "Back to returns" : "Next card", action: next).buttonStyle(.primary)
    }

    @ViewBuilder private func compare(_ card: Card, original: Card) -> some View {
        InboxComparison(earlier: original, scan: card).id([card.editVersion, original.editVersion])
        let pair = Comparison(candidate: card, original: original)
        FlowLayout(spacing: 10) {
            if !original.cardCode.isEmpty && original.cardCode == card.cardCode {
                Button("Same card") { linking = pair }.buttonStyle(.tonal)
            } else {
                Button("Check earlier card") { presented = .card(original.id, [original.id]) }.buttonStyle(.tonal)
            }
            Button("Separate copy") { decide(pair, same: false) }.buttonStyle(.tonal)
        }.disabled(!store.connectionStatus.isOnline)
    }

    private func decide(_ pair: Comparison, same: Bool) {
        save.perform(store) { client in
            let reply = try await client.compareDuplicate(pair.candidate, with: pair.original, sameCopy: same)
            let message = (reply.toConfirm ?? 0) > 0 ? "Choose a matching original to finish." :
                same ? "Linked to \(pair.original.id)." : "Kept as a separate copy."
            return (message, reply.activityID)
        }
    }

    private func controls(_ card: Card) -> some View {
        FlowLayout(spacing: 10) {
            if item?.kind == "match" {
                Button("Compare scans") { presented = .rescan(.pair(id)) }
            }
            Button("Compare & repair") { editor = InboxEditor(id: id, repairKind: item?.kind ?? "all") }
            if store.state.identityQueue?.items.contains(where: { $0.id == id }) == true {
                Button("Verify identity") { editor = InboxEditor(id: id) }
            }
            if !CardLogic.isRescan(card) {
                if store.state.home?.gradingCenter != nil, !card.cardCode.isEmpty {
                    Button("Inspect for grading") { presented = .grading(id) }
                }
                PrepareCopyRescan(card: card) { dismiss() }
                Button("Find this card") { presented = .storage(.card(id)) }
            }
            if let item, !item.later {
                Button("Review later") {
                    save.perform(store) { client in
                        let result = try await client.toggleLater(item)
                        return ("Saved for later. \(id) is still out.", result.activityID)
                    } after: { next() }
                }.disabled(!store.connectionStatus.isOnline)
            }
        }.buttonStyle(.tonal)
    }
}

/// Freeze the target while the confirmation is on screen and disclose any setup it would replace.
struct PrepareCopyRescan: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    let leave: () -> Void
    @State private var target: Card?

    var body: some View {
        Button("Prepare rescan") { target = card }
            .disabled(CardLogic.isRescan(card) || CardLogic.boxNameError(card.batch) != nil || store.isScanLaneBusy)
            .confirmationDialog("Prepare a second scan?", isPresented: Binding(
                get: { target != nil }, set: { if !$0 { target = nil } }
            ), titleVisibility: .visible, presenting: target) { copy in
                Button("Set up in Add cards") {
                    guard let current = store.card(withId: copy.id), current.editVersion == copy.editVersion,
                          !store.isScanLaneBusy else {
                        store.showToast("Check the card again before rescanning.")
                        return
                    }
                    store.prepareRescan(for: copy)
                    leave()
                }
                Button("Cancel", role: .cancel) {}
            } message: { copy in
                let previous = store.preparedRescanID
                let warning = previous.map { $0 == copy.id ? "" : " This replaces the setup for \($0)." } ?? ""
                Text("\(copy.rescanTitle) · \(copy.id). Include both sides of this card only. Use photos or files for valuable or protected cards.\(warning)")
            }
    }
}

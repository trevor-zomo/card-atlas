import CardGradingKit
import SwiftUI

struct StorageCard: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    let location: StorageLocation
    let storage: CollectionStorage
    @ObservedObject var save: CollectionSave
    @Binding var presented: CollectionPage?
    @Binding var move: StorageMove?
    let go: (String) -> Void

    var body: some View {
        let entry = storage.pulls.first { $0.id == card.id }
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                SectionCard(spacing: 12) {
                    Text(location.title).font(.title2.bold()).foregroundStyle(AppColors.ink).textSelection(.enabled)
                    if !location.custom {
                        Text("Assumes the original scan order. Update this if the card has moved.")
                            .font(.note).foregroundStyle(AppColors.muted)
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        Text(card.rescanTitle).font(.heading)
                        let details = [SetInventory.title(year: card.year, brand: card.brand), card.copyLabel, card.id]
                        Text(details.filter { !$0.isEmpty }.joined(separator: " · "))
                            .font(.note).foregroundStyle(AppColors.muted).textSelection(.enabled)
                    }
                    CatalogPair(card: card, height: 205)
                    if let issue = store.decisionHoldReason(for: card) {
                        NoticeBanner(text: FeederReview.displayAdvice(issue), tone: .warn)
                    }
                    FlowLayout(spacing: 9) {
                        Button("Open card") { presented = .card(card.id, [card.id]) }.buttonStyle(.tonal)
                        if store.sharedImageIssue(for: card) != nil, card.canRepairScans, store.state.scanRepairs != nil {
                            Button("Repair scans") { presented = .repairs(cardID: card.id) }.buttonStyle(.tonal(.accent))
                        }
                        if let item = store.state.home?.inbox?.items.first(where: { $0.id == card.id }) {
                            Button(item.title) {
                                presented = .inbox(.review(group: item.group, preferred: item.id))
                            }.buttonStyle(.tonal(.accent))
                        }
                        Button("Move card") { move = StorageMove(cards: [card]) }
                            .buttonStyle(.tonal(.accent)).disabled(card.hasPositionConflict || !store.connectionStatus.isOnline)
                        let mine = entry?.kinds.contains("personal") == true
                        Button(mine ? "Remove my pick" : "Add to pull list") {
                            change(mine ? .remove : .add, entry)
                        }.buttonStyle(.tonal).disabled(!store.connectionStatus.isOnline)
                    }
                    if let entry {
                        Text("\(PullEntry.status(entry.state)) · \(entry.reasons)")
                            .font(.reading).foregroundStyle(AppColors.muted)
                        FlowLayout(spacing: 9) {
                            PullActions(entry: entry) { change($0, entry) }
                            Button("Pull list") { presented = .storage(.pulls(container: location.container)) }
                                .buttonStyle(.tonal)
                        }
                    }
                }
                neighbors
                if let copies = storage.copies.first(where: { $0.cardIDs.contains(card.id) }) {
                    measuredCopies(copies)
                }
                Text(["Original scan", card.id, store.stackDate(card), CardLogic.placeText(card)]
                    .filter { !$0.isEmpty }.joined(separator: " · "))
                    .font(.note).foregroundStyle(AppColors.muted)
            }.frame(maxWidth: 690).frame(maxWidth: .infinity).padding(16)
        }
    }

    @ViewBuilder private var neighbors: some View {
        let pair = storage.neighbors(of: card)
        if pair.previous != nil || pair.next != nil {
            Text("Nearby in \(location.binder.isEmpty ? location.box : location.binder)").font(.heading)
            if let id = pair.previous { row(id, note: "Previous · \(id)") }
            if let id = pair.next { row(id, note: "Next · \(id)") }
        }
    }

    @ViewBuilder private func row(_ id: String, note: String) -> some View {
        if let nearby = store.card(withId: id) {
            Button { go(id) } label: { StorageRow(card: nearby, note: note) }.buttonStyle(.plain)
        }
    }

    private func measuredCopies(_ copies: PhysicalCopies) -> some View {
        let projection = store.copyComparisonPresentation(for: copies, currentCard: card)
        return SectionCard {
            Text("Physical copies · \(projection.totalCount)").font(.heading)
            if let limit = projection.limit, !projection.leaders.isEmpty {
                Text(projection.leaders.count == 1 ? "Best measured copy · \(projection.leaders[0])" :
                        "\(projection.leaders.count) tied for the highest scan limit")
                    .font(.item.bold()).foregroundStyle(AppColors.accent)
                Text("A scan limit of \(limit) is an upper bound. Check the surface and edges in person before grading.")
                    .font(.reading)
            } else {
                Text("Measure at least two copies and resolve conflicting scans to compare limits.").font(.reading)
            }
            Text("\(projection.measuredCount) of \(projection.totalCount) have comparable measurements.")
                .font(.note).foregroundStyle(AppColors.muted)
            ForEach(projection.entries) { entry in
                if let copy = store.card(withId: entry.id) {
                    let mark = entry.isLeader ? (projection.leaders.count > 1 ? "Tied" : "Highest") : ""
                    let copyHeld = store.hasActiveMeasurementHold(for: copy) || copy.aiGradingPaused
                    let limit = entry.ceiling.map { "Limit \($0)" } ?? (copyHeld ? "" : "No limit")
                    let note = store.activeScanLimitReason(for: copy)
                    let text = [mark, limit, note, entry.id].filter { !$0.isEmpty }
                    if entry.isCurrent {
                        Text("This copy · \(text.joined(separator: " · "))").font(.item.weight(.medium))
                    } else { row(entry.id, note: text.joined(separator: " · ")) }
                }
            }
            Button("Compare side by side") { presented = .rescan(.compareCopies(card.id)) }.buttonStyle(.tonal)
        }
    }

    private func change(_ action: PullAction, _ entry: PullEntry?) {
        save.perform(store) { client in
            let reply = try await client.changePull(action, card: card, entry: entry)
            return (action.confirmation, reply.activityID)
        }
    }
}

struct MoveCardsView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    let selection: StorageMove
    @ObservedObject var save: CollectionSave
    @State private var draft: StorageDestination
    @State private var restore = false

    init(selection: StorageMove, save: CollectionSave) {
        self.selection = selection
        self.save = save
        _draft = State(initialValue: StorageDestination(selection.cards.count == 1 ? selection.cards[0].location : nil))
    }

    private var current: Bool {
        let ids = Dictionary(uniqueKeysWithValues: store.state.cards.filter { !$0.hasPositionConflict }
            .map { ($0.id, $0.editVersion ?? "") })
        return selection.cards.allSatisfy { !$0.hasPositionConflict && ids[$0.id] == $0.editVersion && $0.editVersion != nil }
    }

    var body: some View {
        let cards = selection.cards
        let issue = draft.issue(count: cards.count)
        let valid = current
        VStack(spacing: 0) {
            CollectionHeader(title: cards.count == 1 ? "Move card" : "Move \(cards.count) cards",
                             closeTitle: "Cancel", saving: save.busy)
            ScrollView {
                SectionCard(spacing: 14) {
                    Text(cards.count == 1 ? "\(cards[0].rescanTitle) · \(cards[0].id)" :
                            "In physical order, from \(cards.first?.id ?? "") to \(cards.last?.id ?? "").")
                        .font(.item.weight(.semibold))
                    if cards.count > 1 {
                        DisclosureGroup("Check selected cards") {
                            LazyVStack(alignment: .leading) {
                                ForEach(cards) { card in Text("\(card.id) · \(card.rescanTitle)").font(.note) }
                            }
                        }
                    }
                    Text("Only the physical location changes. The original import, scan order and images stay the same.")
                        .font(.reading).foregroundStyle(AppColors.muted)
                    Picker("Store in", selection: $draft.inBinder) {
                        Text("Box").tag(false)
                        Text("Binder").tag(true)
                    }.pickerStyle(.segmented)
                    let names = store.state.home?.storage?.containers.filter {
                        $0.kind == (draft.inBinder ? "binder" : "box")
                    } ?? []
                    field(draft.inBinder ? "Binder" : "Box", draft.inBinder ? $draft.binder : $draft.box, names: names)
                    if draft.inBinder {
                        field("Page", $draft.page, numeric: true)
                    } else {
                        field("Row", $draft.row)
                        field("Divider", $draft.divider)
                    }
                    field(cards.count == 1 ? "Slot" : "First slot", $draft.slot, numeric: true)
                    if cards.count > 1 {
                        Text("Enter a first slot to number these cards consecutively. Leave it blank to share one location.")
                            .font(.note).foregroundStyle(AppColors.muted)
                    }
                    if !valid {
                        NoticeBanner(text: "A selected card changed. Close this move and check the current locations.", tone: .warn)
                    } else if let issue { Text(issue).font(.note).foregroundStyle(AppColors.muted) }
                }.padding(16)
            }
            if save.problem != nil || !store.connectionStatus.isOnline { CollectionFeedback(save: save) }
            FlowLayout(spacing: 10) {
                if cards.contains(where: { $0.location?.custom == true }) {
                    Button("Use scan order") { restore = true }.buttonStyle(.tonal)
                }
                Button(cards.count == 1 ? "Save location" : "Move selected cards") { move(to: draft) }
                    .buttonStyle(.primary).disabled(issue != nil)
            }
            .disabled(!valid || !store.connectionStatus.isOnline).padding(16)
        }
        .disabled(save.busy).interactiveDismissDisabled(save.busy).background(AppColors.pageBackground)
        .confirmationDialog("Restore the original scan locations?", isPresented: $restore, titleVisibility: .visible) {
            Button("Use scan order") { move(to: nil) }
        }
        #if os(macOS)
        .frame(minWidth: 445, idealWidth: 510, minHeight: 540, idealHeight: 740)
        #endif
    }

    private func field(_ label: String, _ value: Binding<String>, numeric: Bool = false,
                       names: [StorageContainer] = []) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(label).font(.note.weight(.medium))
            HStack {
                TextField(label, text: value).textFieldStyle(.plain).fieldSurface()
                    #if os(iOS)
                    .keyboardType(numeric ? .numberPad : .default)
                    .autocorrectionDisabled()
                    #endif
                if !names.isEmpty {
                    Menu("Existing") {
                        ForEach(names) { item in Button(item.name) { value.wrappedValue = item.name } }
                    }.fixedSize()
                }
            }
        }
    }

    private func move(to destination: StorageDestination?) {
        save.perform(store) { client in
            guard current else { throw APIError.httpError(409, "Review the selected cards before moving them.") }
            let result = try await client.moveCards(selection.cards, to: destination)
            let message = result.changed == 0 ? "Already at this location." :
                destination == nil ? "Restored the original locations." : "Location saved."
            return (message, result.activityID)
        } after: { save.completedMove = selection.id; dismiss() }
    }
}

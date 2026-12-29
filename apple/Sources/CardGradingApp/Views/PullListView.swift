import CardGradingKit
import SwiftUI

extension PullAction {
    var confirmation: String {
        switch self {
        case .add: "Added to My picks."
        case .remove: "Removed from My picks."
        case .pull: "Marked as pulled."
        case .return: "Returned to storage."
        case .reset: "Back on the pull list."
        }
    }
}

struct PullActions: View {
    @EnvironmentObject private var store: AppStore
    let entry: PullEntry
    let perform: (PullAction) -> Void

    var body: some View {
        Group {
            switch entry.state {
            case "pulled":
                Button("Mark returned") { perform(.return) }.buttonStyle(.primary)
            case "returned":
                Button("Pull again") { perform(.reset) }.buttonStyle(.tonal)
            default:
                Button("Mark pulled") { perform(.pull) }.buttonStyle(.primary)
            }
        }.disabled(!store.connectionStatus.isOnline)
    }
}

struct PullListView: View {
    @EnvironmentObject private var store: AppStore
    let storage: CollectionStorage
    let loadID: String
    @ObservedObject var save: CollectionSave
    @Binding var presented: CollectionPage?
    @State private var container: String
    @State private var reason: String
    @State private var status = ""
    @State private var walking: String?
    @State private var heldID: String?
    @State private var skipped = Set<String>()

    init(storage: CollectionStorage, initialContainer: String, initialReason: String, loadID: String,
         save: CollectionSave, presented: Binding<CollectionPage?>) {
        self.storage = storage
        self.loadID = loadID
        self.save = save
        _presented = presented
        _container = State(initialValue: initialContainer)
        _reason = State(initialValue: initialReason)
    }

    private var rows: [PullEntry] {
        let ids = loadID.isEmpty ? nil : Set(store.state.home?.receipt(loadID)?.cardIDs ?? [])
        return storage.list(container: container, reason: reason, within: ids)
    }

    var body: some View {
        let entries = rows
        if let walking {
            let pending = entries.filter { $0.state == walking }
            if let heldID {
                InHandReview(id: heldID, returning: walking == "pulled", save: save, presented: $presented) {
                    self.heldID = nil
                }.id(heldID)
            } else {
                walk(walking, pending: pending)
            }
        } else {
            let shown = entries.filter { status.isEmpty || $0.state == status }
            let counts = Dictionary(grouping: entries, by: \.state).mapValues(\.count)
            filters(counts)
            list(shown)
            let pull = (counts["waiting"] ?? 0) > 0 && (status.isEmpty || status == "waiting")
            let returning = (counts["pulled"] ?? 0) > 0 && (status.isEmpty || status == "pulled")
            if !shown.isEmpty {
                FlowLayout(spacing: 10) {
                    if pull {
                        Button("Walk through box") { begin("waiting") }.buttonStyle(.primary)
                    }
                    if returning {
                        Button("Return cards") { begin("pulled") }.buttonStyle(pull ? .tonal : .primary)
                    }
                    StoragePrintButton("Print pull sheet", content: .pulls(shown))
                }.frame(maxWidth: .infinity).padding(14).background(AppColors.panelBackground)
            }
        }
    }

    private func filters(_ counts: [String: Int]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            if let load = store.state.home?.receipt(loadID) {
                Text(load.title).font(.item.bold())
            }
            FlowLayout(spacing: 10) {
                StoragePicker(storage: storage, selection: $container)
                Picker("Reason", selection: $reason) {
                    ForEach(["", "review", "aside", "rescan", "submit", "personal"], id: \.self) { key in
                        Text(PullEntry.reason(key)).tag(key)
                    }
                }.pickerStyle(.menu).labelsHidden().accessibilityLabel("Reason")
                Picker("Status", selection: $status) {
                    ForEach(["", "waiting", "pulled", "returned"], id: \.self) { key in
                        Text(PullEntry.status(key)).tag(key)
                    }
                }.pickerStyle(.menu).labelsHidden().accessibilityLabel("Status")
            }
            Text("\(counts["waiting"] ?? 0) to pull · \(counts["pulled"] ?? 0) out · \(counts["returned"] ?? 0) returned")
                .font(.note).monospacedDigit().foregroundStyle(AppColors.muted)
        }.frame(maxWidth: .infinity, alignment: .leading).padding(16)
    }

    private func list(_ entries: [PullEntry]) -> some View {
        let cards = Dictionary(uniqueKeysWithValues: store.state.cards.map { ($0.id, $0) })
        return ScrollView {
            LazyVStack(spacing: 9) {
                if entries.isEmpty {
                    ContentUnavailableView("Nothing on this list", systemImage: "checkmark.circle",
                        description: Text("Change a filter or add a card from Find this card."))
                }
                ForEach(entries) { entry in
                    if let card = cards[entry.id] {
                        Button { presented = .storage(.card(entry.id)) } label: {
                            StorageRow(card: card, note: "\(PullEntry.status(entry.state)) · \(entry.reasons) · \(card.id)")
                        }.buttonStyle(.plain)
                    }
                }
            }
            .padding(.horizontal, 16).padding(.bottom, 12)
        }.id([container, reason, status])
    }

    private func change(_ action: PullAction, card: Card, entry: PullEntry, after: @escaping () -> Void = {}) {
        save.perform(store) { client in
            let result = try await client.changePull(action, card: card, entry: entry)
            return ("\(card.id) · \(action.confirmation)", result.activityID)
        } after: { after() }
    }

    private func begin(_ action: String) {
        skipped.removeAll()
        walking = action
    }

    @ViewBuilder private func walk(_ stage: String, pending: [PullEntry]) -> some View {
        HStack {
            Button("Back to list") { walking = nil }.buttonStyle(.tonal)
            Spacer()
            Text("\(pending.count) left to \(stage == "pulled" ? "return" : "pull")")
                .font(.item.weight(.medium)).monospacedDigit()
        }.padding(14)
        if let next = pending.first(where: { !skipped.contains($0.id) }), let card = store.card(withId: next.id) {
            ScrollView {
                SectionCard {
                    Text(card.location?.title ?? next.id).font(.title2.bold()).foregroundStyle(AppColors.accent)
                    if card.location?.custom == false {
                        Text("Original scan order").font(.note).foregroundStyle(AppColors.muted)
                    }
                    Text(card.rescanTitle).font(.heading)
                    Text([CardLogic.displaySubtitle(card), card.copyLabel, card.id].filter { !$0.isEmpty }.joined(separator: " · "))
                        .font(.note).foregroundStyle(AppColors.muted)
                    CatalogPair(card: card, height: 210)
                    Text(next.reasons).font(.reading.weight(.medium))
                    if next.kinds.contains("review"), let item = store.state.home?.inbox?.items.first(where: { $0.id == card.id }) {
                        Text(FeederReview.displayAdvice(item.reason)).font(.note).foregroundStyle(AppColors.muted)
                    }
                    if next.kinds.contains("aside"), !card.setAside.isEmpty {
                        Text(card.setAside).font(.note).foregroundStyle(AppColors.muted)
                    }
                    if next.kinds.contains("rescan"), let request = store.state.rescanCenter?.first(where: { $0.id == card.id }) {
                        Text(FeederReview.displayAdvice(request.reason)).font(.note).foregroundStyle(AppColors.muted)
                    }
                    Button("Nearby cards & location") { presented = .storage(.card(card.id)) }.buttonStyle(.tonal)
                }.frame(maxWidth: 670).frame(maxWidth: .infinity).padding(.horizontal, 16).padding(.bottom, 12)
            }.id(card.id)
            FlowLayout(spacing: 10) {
                let returning = stage == "pulled"
                Button(returning ? "Check in hand" : "Pull & review") {
                    if returning { heldID = card.id }
                    else {
                        change(.pull, card: card, entry: next) { heldID = card.id }
                    }
                }.buttonStyle(.primary).disabled(!store.connectionStatus.isOnline)
                Button(returning ? "Mark returned" : "Mark pulled") {
                    change(returning ? .return : .pull, card: card, entry: next)
                }.buttonStyle(.tonal).disabled(!store.connectionStatus.isOnline)
                Button("Skip") { skipped.insert(next.id) }.buttonStyle(.tonal)
            }
            .frame(maxWidth: .infinity).controlSize(.large).padding(14).background(AppColors.panelBackground)
            .id([next.id, next.version, card.editVersion ?? ""])
        } else {
            Spacer()
            VStack(spacing: 14) {
                Image(systemName: pending.isEmpty ? "checkmark.circle" : "arrow.clockwise.circle")
                    .font(.largeTitle).foregroundStyle(AppColors.accent)
                Text(pending.isEmpty ? (stage == "pulled" ? "All cards returned" : "Pulls complete") :
                        "\(pending.count) skipped").font(.title2.bold())
                if !pending.isEmpty {
                    Button("Revisit skipped cards") { skipped.removeAll() }.buttonStyle(.primary)
                } else if stage == "waiting" && rows.contains(where: { $0.state == "pulled" }) {
                    Button("Return cards") { begin("pulled") }.buttonStyle(.primary)
                }
                Button("View pull list") { walking = nil }.buttonStyle(.tonal)
            }.padding(16)
            Spacer()
        }
    }
}

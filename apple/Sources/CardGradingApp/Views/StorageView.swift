import CardGradingKit
import SwiftUI

enum StoragePage: Hashable {
    case boxes, find(container: String = "", ids: [String]? = nil), card(String)
    case pulls(container: String = "", reason: String = "", load: String = "")

    var title: String {
        switch self {
        case .boxes: "Boxes & binders"
        case .find: "Find a card"
        case .card: "Find this card"
        case .pulls: "Pull list"
        }
    }
}

struct StorageView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    @StateObject private var save = CollectionSave()
    @State private var page: StoragePage
    @State private var presented: CollectionPage?
    @State private var move: StorageMove?

    init(initial: StoragePage) { _page = State(initialValue: initial) }

    var body: some View {
        VStack(spacing: 0) {
            CollectionHeader(title: page.title, saving: save.busy)
            if let storage = store.state.home?.storage {
                switch page {
                case .boxes: boxes(storage)
                case .find(let container, let ids):
                    StorageSearch(storage: storage, initialContainer: container, ids: ids, save: save,
                                  presented: $presented, move: $move)
                case .card(let id):
                    if let card = store.card(withId: id), let location = card.location, !CardLogic.isRescan(card) {
                        StorageCard(card: card, location: location, storage: storage,
                                    save: save, presented: $presented, move: $move, go: { page = .card($0) })
                            .id(id)
                    } else {
                        ContentUnavailableView("Copy unavailable", systemImage: "rectangle.stack",
                                               description: Text("Check Activity for changes to this card."))
                    }
                case .pulls(let container, let reason, let load):
                    PullListView(storage: storage, initialContainer: container, initialReason: reason, loadID: load,
                                 save: save, presented: $presented)
                }
                CollectionFeedback(save: save)
            } else {
                ContentUnavailableView("Storage unavailable", systemImage: "shippingbox")
            }
        }
        .disabled(save.busy)
        .background(AppColors.pageBackground)
        .interactiveDismissDisabled(save.busy)
        .sheet(item: $presented) { $0 }
        .sheet(item: $move) { selected in
            MoveCardsView(selection: selected, save: save)
        }
        .onChange(of: store.collectionSource) { _, _ in move = nil; presented = nil; dismiss() }
        #if os(macOS)
        .frame(minWidth: 520, idealWidth: 720, minHeight: 540, idealHeight: 820)
        #endif
    }

    private func boxes(_ storage: CollectionStorage) -> some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 14) {
                Text("Cards start in their original scan positions. Assign a new location when you move them.")
                    .font(.reading).foregroundStyle(AppColors.muted)
                FlowLayout(spacing: 10) {
                    Button("Find or move", systemImage: "magnifyingglass") { presented = .storage(.find()) }
                        .buttonStyle(.primary)
                    Button("Pull list", systemImage: "checklist") { presented = .storage(.pulls()) }
                        .buttonStyle(.tonal)
                    if !storage.containers.isEmpty {
                        StoragePrintButton("Print labels", content: .labels(storage.containers))
                    }
                }
                ForEach(storage.containers) { container in
                    SectionCard(padding: 16) {
                        let count = container.cardIDs.count
                        OrganizerLink(symbol: container.kind == "binder" ? "book.closed" : "shippingbox",
                                      title: container.title,
                                      subtitle: "\(count.formatted()) \(count == 1 ? "card" : "cards")") {
                            presented = .storage(.find(container: container.id))
                        }
                        FlowLayout(spacing: 8) {
                            Button("Pull list") { presented = .storage(.pulls(container: container.id)) }
                                .buttonStyle(.tonal)
                            StoragePrintButton("Print label", content: .labels([container]))
                        }
                    }
                }
            }.frame(maxWidth: 680).frame(maxWidth: .infinity).padding(16)
        }
    }
}

/// A frozen selection keeps both the physical order for consecutive slots and the
/// versions the collector saw. A server refresh cannot change the target of a move.
struct StorageMove: Identifiable {
    let id = UUID()
    let cards: [Card]
}

struct StoragePicker: View {
    let storage: CollectionStorage
    @Binding var selection: String

    var body: some View {
        Picker("Storage", selection: $selection) {
            Text("All boxes & binders").tag("")
            ForEach(storage.containers) { container in Text(container.title).tag(container.id) }
            if !selection.isEmpty && !storage.containers.contains(where: { $0.id == selection }) {
                Text("Empty location").tag(selection)
            }
        }.pickerStyle(.menu).labelsHidden().accessibilityLabel("Box or binder")
    }
}

private struct StorageSearch: View {
    @EnvironmentObject private var store: AppStore
    let storage: CollectionStorage
    let ids: [String]?
    @ObservedObject var save: CollectionSave
    @Binding var presented: CollectionPage?
    @Binding var move: StorageMove?
    @State private var container: String
    @State private var query = ""
    @State private var selecting = false
    @State private var selection = Set<String>()

    init(storage: CollectionStorage, initialContainer: String, ids: [String]?, save: CollectionSave,
         presented: Binding<CollectionPage?>, move: Binding<StorageMove?>) {
        self.storage = storage
        self.ids = ids
        self.save = save
        _container = State(initialValue: initialContainer)
        _presented = presented
        _move = move
    }

    private var results: [Card] {
        let filter = ids.map { ActiveSetFilter(year: "", brand: "", name: "Selected cards", cardIds: Set($0)) }
        let cards = CardLogic.filterAndSort(cards: store.state.cards, search: query, batch: "", filter: .all,
                                            sort: .storage, activeSet: filter, storage: storage)
        return cards.filter { $0.location != nil && (container.isEmpty || $0.location?.container == container) }
    }

    var body: some View {
        let cards = results
        let chosen = cards.filter { selection.contains($0.id) }
        VStack(alignment: .leading, spacing: 10) {
            TextField("Player, #number, card ID or location", text: $query)
                .textFieldStyle(.plain).fieldSurface()
            HStack {
                StoragePicker(storage: storage, selection: $container)
                Spacer()
                Button(selecting ? "Cancel" : "Select cards") {
                    selecting.toggle()
                    selection.removeAll()
                }.buttonStyle(.tonal).disabled(!store.connectionStatus.isOnline)
            }
            Text("\(cards.count.formatted()) in physical order").font(.note).foregroundStyle(AppColors.muted)
        }.padding(16)
        ScrollView {
            LazyVStack(spacing: 8) {
                if cards.isEmpty {
                    ContentUnavailableView("No cards here", systemImage: "magnifyingglass",
                        description: Text("Try another number or change the storage filter."))
                }
                ForEach(cards) { card in
                    Button {
                        if selecting {
                            if !selection.insert(card.id).inserted { selection.remove(card.id) }
                        } else { presented = .storage(.card(card.id)) }
                    } label: {
                        StorageRow(card: card, check: selecting ? selection.contains(card.id) : nil)
                    }.buttonStyle(.plain)
                }
            }.padding(.horizontal, 16).padding(.bottom, 12)
        }.id([query, container])
        .onChange(of: query) { _, _ in selection.removeAll() }
        .onChange(of: container) { _, _ in selection.removeAll() }
        .onChange(of: save.completedMove) { _, _ in selection.removeAll(); selecting = false }
        if selecting {
            FlowLayout(spacing: 10) {
                Button(chosen.count == cards.count ? "Clear" : "Select all \(cards.count)") {
                    selection = chosen.count == cards.count ? [] : Set(cards.map(\.id))
                }.buttonStyle(.tonal)
                Button("Move \(chosen.count) selected") { move = StorageMove(cards: chosen) }
                    .buttonStyle(.primary).disabled(chosen.isEmpty || !store.connectionStatus.isOnline)
            }.padding(14).background(AppColors.panelBackground)
        }
    }
}

struct StorageRow: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    var note: String = ""
    var check: Bool?

    var body: some View {
        HStack(spacing: 12) {
            CachedCardImage(relativePath: card.frontFile, width: 160, version: store.imageVersions[card.id] ?? 0)
                .frame(width: 46, height: 65).clipShape(RoundedRectangle(cornerRadius: 5))
            VStack(alignment: .leading, spacing: 3) {
                Text(card.rescanTitle).font(.item.weight(.semibold)).foregroundStyle(AppColors.ink)
                Text(card.location?.title ?? card.id).font(.note.weight(.medium)).foregroundStyle(AppColors.accent)
                Text(note.isEmpty ? card.id : note).font(.note).foregroundStyle(AppColors.muted)
            }.multilineTextAlignment(.leading)
            Spacer(minLength: 4)
            if let check {
                Image(systemName: check ? "checkmark.circle.fill" : "circle")
                    .font(.title3).foregroundStyle(AppColors.accent)
                    .accessibilityLabel(check ? "Selected" : "Select")
            } else { Image(systemName: "chevron.right").font(.note).foregroundStyle(AppColors.muted) }
        }.padding(12).panelSurface(cornerRadius: 12).contentShape(Rectangle())
    }
}

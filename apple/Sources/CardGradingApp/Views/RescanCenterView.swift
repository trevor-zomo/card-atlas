import CardGradingKit
import SwiftUI

enum RescanPage: Hashable, Identifiable {
    case pull, session, matches, history, pair(String), copies(String), compareCopies(String), preview(MeasurementScope), run(String)

    var id: Self { self }
    var section: Self {
        switch self {
        case .pair, .copies, .compareCopies: .matches
        case .preview, .run: .history
        default: self
        }
    }

    var title: String {
        switch self {
        case .pair: "Compare scans"
        case .copies, .compareCopies: "Physical copies"
        case .preview: "Measurement preview"
        case .history: "Measurement history"
        case .run: "Review measurements"
        default: "Rescan Center"
        }
    }
}

struct RescanCenterLink: View {
    @EnvironmentObject private var store: AppStore
    @State private var page: RescanPage?
    var showHistory = false

    var body: some View {
        let items = store.state.rescanCenter ?? []
        let pulls = items.filter { $0.kind == .capture }
        let groups = store.positionGroups.count
        let matches = items.count - pulls.count
        let pulled = pulls.filter(\.pulled).count
        let first = pulls.filter { $0.priority == 0 }.count
        let sessionNote = store.state.rescanSession.map {
            $0.current == nil ? "Session results · \($0.done) reviewed" : "Resume · Card \($0.done + 1) of \($0.total)"
        }
        let note = matches > 0 ? "\(matches) to match · \(pulls.count) to rescan" :
            pulled > 0 ? "\(pulled) of \(pulls.count) pulled" :
            first > 0 ? "\(pulls.count) to check · \(first) first" : "\(pulls.count) to check · Find cards by box"
        SectionCard(padding: 16) {
            Button {
                page = groups > 0 ? .matches : sessionNote != nil ? .session : matches > 0 ? .matches : .pull
            } label: {
                HStack(spacing: 12) {
                    Image(systemName: "viewfinder").font(.title2).foregroundStyle(AppColors.accent)
                        .frame(width: 42, height: 42).background(AppColors.accentSoft, in: RoundedRectangle(cornerRadius: 12))
                    VStack(alignment: .leading, spacing: 3) {
                        Text("Rescan Center").font(.heading).foregroundStyle(AppColors.ink)
                        Text(groups > 0 ? "Review feeder positions · \(groups) waiting" :
                                sessionNote ?? (items.isEmpty ? "No cards waiting" : note))
                            .font(.note).foregroundStyle(AppColors.muted)
                    }
                    Spacer()
                    Image(systemName: "chevron.right").foregroundStyle(AppColors.muted)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if showHistory {
                Button("Measurement history") { page = .history }.buttonStyle(.tonal)
            }
        }
        .sheet(item: $page) { RescanCenterView(initial: $0) }
    }
}

private struct PositionGroupView: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    let back: () -> Void
    let choose: (PositionDecision) -> Void
    let open: (Card) -> Void

    var body: some View {
        Button("All matches", action: back).buttonStyle(.tonal)
        Text("Review feeder positions").font(.heading)
        NoticeBanner(text: card.positionIssue ?? "Review this group before grading.", tone: .warn)
        Text("Different positions in one feeder pass cannot be the same physical card. Every scan stays saved. Grading is paused for this group.")
            .font(.reading)
        if let plan = card.positionReview, plan.complete {
            Text("Group of \(plan.members.count) scans").font(.heading)
            Text("Counted cards · \(plan.counted.count)").font(.heading)
            Text("These count separately in feeder order.").font(.note).foregroundStyle(AppColors.muted)
            rows(plan.counted)
            Text("Unassigned scans · \(plan.unassigned.count)").font(.heading)
            if !plan.unassigned.isEmpty {
                Text("These stay out of totals and comparisons until reviewed separately.").font(.reading)
                rows(plan.unassigned)
            }
        } else {
            Text("A complete separation plan is unavailable. Check \(card.id) in the library and Activity.").font(.reading)
            rows([card.id])
        }
        if let decision = store.positionDecision(for: card) {
            Button("Separate this group…") { choose(decision) }.buttonStyle(.primary)
                .disabled(store.reopeningPositions)
            Text("This clears grades from combined scans and checks measurements again. All images stay saved. Separation cannot be undone.")
                .font(.note).foregroundStyle(AppColors.muted)
        } else {
            if card.positionReview?.complete == true {
                Text("Reconnect and refresh to verify every member before separating this group.").font(.reading)
            }
            Button("Refresh") { Task { await store.refresh() } }.buttonStyle(.tonal)
        }
    }

    @ViewBuilder private func rows(_ ids: [String]) -> some View {
        ForEach(ids, id: \.self) { id in
            if let member = store.card(withId: id) {
                SectionCard(padding: 12) {
                    Text(member.id).font(.item.bold()).textSelection(.enabled)
                    Text(member.rescanTitle).font(.note)
                    CatalogPair(card: member, height: 165)
                    Button("View card") { open(member) }.buttonStyle(.tonal)
                }
            } else {
                Text("Missing record · \(id)").font(.reading).foregroundStyle(AppColors.warn)
            }
        }
    }
}

private extension PositionReview {
    var confirmation: String {
        let held = unassigned.isEmpty ? "none" : unassigned.joined(separator: ", ")
        return "Count \(counted.count) separately (\(counted.joined(separator: ", "))). Unassigned scans (\(unassigned.count)) · \(held). All images stay saved. This cannot be undone."
    }
}

private extension PositionResult {
    var summary: String {
        let held = unassigned.isEmpty ? "none" : unassigned.joined(separator: ", ")
        return "All scans saved. Counted separately (\(counted.count)) · \(counted.joined(separator: ", ")). Unassigned (\(unassigned.count)) · \(held)."
    }
}

struct RescanCenterView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var store: AppStore
    @State private var page: RescanPage
    @State private var detail: CardDetailContext?
    @State private var editing: Card?
    @State private var query = ""
    @State private var box = ""
    @State private var filter = PullFilter.all
    @State private var byBox = false
    @State private var savingIDs = Set<String>()
    @State private var errorMessage: String?
    @State private var proposedPositions: PositionDecision?
    @State private var separated: PositionResult?
    private let onPrepare: (() -> Void)?

    init(initial: RescanPage, onPrepare: (() -> Void)? = nil) {
        _page = State(initialValue: initial)
        self.onPrepare = onPrepare
    }

    private enum PullFilter: String, CaseIterable {
        case all = "All cards", requested = "Flagged in review", left = "Still to pull", pulled = "Pulled", returned = "Returned"

        func matches(_ item: RescanItem, returned: Bool) -> Bool {
            switch self {
            case .all: true
            case .requested: item.requested
            case .left: !item.pulled && !returned
            case .pulled: item.pulled
            case .returned: returned
            }
        }
    }

    private var items: [RescanItem] { store.state.rescanCenter ?? [] }
    private var pending: [RescanItem] {
        let lookup = cards
        return items.filter { $0.kind == .match && lookup[$0.id]?.hasPositionConflict != true }
    }
    private var matchCount: Int { pending.count + store.positionGroups.count }
    private var cards: [String: Card] { Dictionary(store.state.cards.map { ($0.cardId, $0) }, uniquingKeysWith: { a, _ in a }) }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                #if os(macOS)
                HStack {
                    Text(page.title).font(.title2.bold())
                    Spacer()
                    Button("Done") { dismiss() }.buttonStyle(.tonal).keyboardShortcut(.cancelAction)
                }.padding(.horizontal, 18).padding(.top, 14)
                #endif
                Picker("Section", selection: Binding(get: { page.section }, set: { page = $0 })) {
                    Text("Pull list").tag(RescanPage.pull)
                    if store.state.rescanSession != nil || page == .session { Text("Session").tag(RescanPage.session) }
                    Text(matchCount == 0 ? "Matches" : "Matches (\(matchCount))").tag(RescanPage.matches)
                    Text("History").tag(RescanPage.history)
                }
                .pickerStyle(.segmented).labelsHidden()
                .padding(.horizontal).padding(.vertical, 10)
                if !store.connectionStatus.isOnline {
                    NoticeBanner(text: "Showing the saved library. Reconnect to save decisions.", tone: .warn)
                        .padding(.horizontal)
                }
                if let errorMessage {
                    NoticeBanner(text: errorMessage, tone: .alert).padding(.horizontal)
                }
                if store.reopeningPositions { ProgressView("Separating this group…") }
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        content
                    }
                    .frame(maxWidth: 780)
                    .frame(maxWidth: .infinity)
                    .padding(16)
                }
                .id(page == .session ? store.state.rescanSession?.step ?? "" : String(describing: page))
                .refreshable { await store.refresh() }
            }
            .background(AppColors.pageBackground)
            #if os(iOS)
            .navigationTitle(page.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
            #endif
            .onChange(of: page) { _, _ in
                errorMessage = nil
                proposedPositions = nil
            }
            .onChange(of: store.collectionSource) { _, _ in
                errorMessage = nil
                proposedPositions = nil
                separated = nil
            }
            .onChange(of: store.state.cards) { _, _ in
                if let decision = proposedPositions, case .pair(let id) = page,
                   store.card(withId: id).flatMap(store.positionDecision) != decision {
                    proposedPositions = nil
                    errorMessage = "The group changed. Review the latest feeder positions before continuing."
                }
            }
            .confirmationDialog("Separate these feeder positions?", isPresented: Binding(
                get: { proposedPositions != nil }, set: { if !$0 { proposedPositions = nil } }
            ), titleVisibility: .visible, presenting: proposedPositions) { decision in
                Button("Separate this group", role: .destructive) { reopen(decision) }
                Button("Cancel", role: .cancel) {}
            } message: { decision in
                Text(decision.plan.confirmation)
            }
            .onChange(of: store.serverURLString) { _, _ in dismiss() }
            .sheet(item: $detail) { context in
                CardDetailView(initialCardId: context.initialCardId, cardIds: context.cardIds)
            }
            .sheet(item: $editing) { card in
                if let issue = store.card(withId: card.id)?.positionIssue {
                    VStack(spacing: 14) {
                        NoticeBanner(text: issue, tone: .warn)
                        Button("Review feeder positions") { editing = nil; page = .pair(card.id) }.buttonStyle(.tonal)
                    }.padding()
                } else { EditCardDetailsSheet(card: card) }
            }
            .onChange(of: store.preparedTarget) { _, target in
                if target != nil && detail != nil { dismiss(); onPrepare?() }
            }
        }
        #if os(macOS)
        .frame(minWidth: 620, idealWidth: 760, minHeight: 500, idealHeight: 740)
        #endif
    }

    @ViewBuilder private var content: some View {
        switch page {
        case .pull: pullList
        case .session:
            if let session = store.state.rescanSession {
                if let item = session.current, let held = [item.cardID, item.scanID].compactMap({ $0 })
                    .first(where: { store.card(withId: $0)?.hasPositionConflict == true }) {
                    Button("Review feeder positions") { page = .pair(held) }.buttonStyle(.primary)
                } else {
                    GuidedSessionView(session: session, open: open, edit: { editing = $0 }, navigate: { page = $0 })
                }
            } else {
                Button("Return to pull list") { page = .pull }.buttonStyle(.tonal)
            }
        case .matches: matches
        case .copies(let id): copies(of: id)
        case .compareCopies(let id):
            if let card = store.card(withId: id) {
                RescanPairView(scan: card, item: nil, open: open, edit: { editing = $0 },
                               navigate: { page = $0 }, compareCopies: true)
            }
        case .pair(let id):
            if let card = store.card(withId: id), card.hasPositionConflict {
                PositionGroupView(card: card, back: { page = .matches },
                                  choose: { proposedPositions = $0 }, open: open)
            } else if let scan = store.card(withId: id), CardLogic.isRescan(scan) {
                RescanPairView(scan: scan, item: pending.first { $0.cardID == id }, open: open,
                               edit: { editing = $0 }, navigate: { page = $0 })
            } else {
                Text("This scan has already been reviewed.").font(.reading)
                Button("All matches") { page = .matches }.buttonStyle(.tonal)
            }
        case .history: MeasurementHistoryView { page = $0 }
        case .preview(let scope): MeasurementPreviewView(scope: scope) { page = $0 }
        case .run(let id): MeasurementRunView(id: id, open: open, prepare: prepare, navigate: { page = $0 })
        }
    }

    private func reopen(_ decision: PositionDecision) {
        guard !store.reopeningPositions, let client = store.client else { return }
        separated = nil
        errorMessage = nil
        Task {
            do {
                let result = try await store.reopenPositions(decision, confirmed: true)
                guard store.isCurrent(client) else { return }
                separated = result
                page = .matches
                store.showToast("Group separated. Check the results in Rescan Center.")
            } catch {
                if store.isCurrent(client) {
                    errorMessage = error.localizedDescription + " Check the current library and Activity before trying again."
                }
            }
        }
    }

    private func open(_ card: Card) {
        detail = CardDetailContext(initialCardId: card.cardId, cardIds: [card.cardId])
    }

    private func prepare(_ card: Card) {
        store.prepareRescan(for: card)
        if store.preparedRescanID == card.cardId { dismiss(); onPrepare?() }
    }

    private struct PullRow: Identifiable {
        let entry: RescanItem
        let card: Card
        let returned: Bool
        var id: String { entry.cardID }
        var container: String { card.location?.container ?? card.batch }
        var section: String { card.location == nil ? CardLogic.loadKey(card) : container }
        var location: String {
            if let loc = card.location { return loc.binder.isEmpty ? loc.box : "Binder " + loc.binder }
            return card.batch
        }
    }

    private var pullList: some View {
        let lookup = cards
        let storage = store.state.home?.storage
        let order = Dictionary(uniqueKeysWithValues: (storage?.orderedIDs ?? []).enumerated().map { ($1, $0) })
        let returned = Set(storage?.list(state: "returned").map(\.id) ?? [])
        let all = items.filter { $0.kind == .capture && lookup[$0.id]?.hasPositionConflict != true }.compactMap { item in
            lookup[item.cardID].map { PullRow(entry: item, card: $0, returned: returned.contains(item.id)) }
        }
        let locations = Dictionary(all.map { ($0.container, $0.location) }, uniquingKeysWith: { saved, _ in saved })
        let boxes = locations.keys.sorted { $0.localizedStandardCompare($1) == .orderedAscending }
        let rows = all.filter {
            (box.isEmpty || box == $0.container) && filter.matches($0.entry, returned: $0.returned)
                && $0.card.matchesComparison(query)
        }.sorted {
            if !byBox && $0.entry.priority != $1.entry.priority { return $0.entry.priority < $1.entry.priority }
            if let left = order[$0.id], let right = order[$1.id] { return left < right }
            if $0.card.batch != $1.card.batch { return $0.card.batch.localizedStandardCompare($1.card.batch) == .orderedAscending }
            return ($0.card.position, $0.id) < ($1.card.position, $1.id)
        }
        let pulled = rows.filter(\.entry.pulled).count
        let putBack = rows.filter(\.returned).count
        let grouped = Dictionary(grouping: rows) { byBox ? $0.section : String($0.entry.priority) }
        let keys = rows.reduce(into: [String]()) { keys, row in
            let key = byBox ? row.section : String(row.entry.priority)
            if keys.last != key && !keys.contains(key) { keys.append(key) }
        }
        return Group {
            TextField("Name, number, card ID or location", text: $query).textFieldStyle(.roundedBorder)
                .autocorrectionDisabled()
            FlowLayout(spacing: 8) {
                Picker("Storage", selection: $box) {
                    Text(storage == nil ? "All boxes" : "All locations").tag("")
                    ForEach(boxes, id: \.self) { Text(locations[$0] ?? $0).tag($0) }
                }
                Picker("List", selection: $filter) {
                    ForEach(PullFilter.allCases.filter { $0 != .returned || storage != nil }, id: \.self) { Text($0.rawValue).tag($0) }
                }
                Picker("Order", selection: $byBox) {
                    Text("Priority").tag(false)
                    Text(storage == nil ? "Box order" : "Physical order").tag(true)
                }
            }
            .pickerStyle(.menu).labelsHidden()
            .onChange(of: boxes) { _, available in
                if !available.contains(box) { box = "" }
            }
            if store.state.guidedRescans, !rows.isEmpty || store.state.rescanSession != nil {
                SessionLaunch(items: rows.filter { store.canPrepareRescan($0.card) }.map(\.entry)) { page = $0 }
            }
            if rows.isEmpty {
                ContentUnavailableView(all.isEmpty ? "No cards need a rescan" : "No cards match this filter",
                                       systemImage: "checkmark.rectangle.stack")
            } else {
                ProgressView(value: Double(pulled + putBack), total: Double(rows.count)) {
                    Text("\(rows.count) \(rows.count == 1 ? "card" : "cards") · \(pulled) pulled" +
                         (putBack > 0 ? " · \(putBack) returned" : ""))
                        .font(.item.weight(.semibold))
                }
                .tint(AppColors.accent)
            }
            ForEach(keys, id: \.self) { key in
                if let group = grouped[key], let first = group.first {
                    let title = byBox ? first.location : first.entry.group
                    Text(title).font(.heading).padding(.top, 6)
                    ForEach(group) { row in pullRow(row) }
                }
            }
        }
    }

    private func pullRow(_ row: PullRow) -> some View {
        let item = row.entry, card = row.card
        let sharedIssue = store.sharedImageIssue(for: card)
        return SectionCard(padding: 14, spacing: 10) {
            HStack(alignment: .top, spacing: 12) {
                RescanThumb(card: card, open: open)
                VStack(alignment: .leading, spacing: 4) {
                    Button(card.rescanTitle) { open(card) }.font(.item.weight(.semibold)).buttonStyle(.plain)
                    Text(card.physicalLocation).font(.fine).foregroundStyle(AppColors.muted)
                    Text(FeederReview.displayAdvice(item.reason)).font(.note).fixedSize(horizontal: false, vertical: true)
                    if !item.locations.isEmpty {
                        Text(item.locationSummary).font(.note.weight(.medium))
                            .foregroundStyle(AppColors.accent).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            if let sharedIssue {
                NoticeBanner(text: sharedIssue, tone: .warn)
            }
            FlowLayout(spacing: 8) {
                Button {
                    Task { await toggle(item, card) }
                } label: {
                    Label(item.pulled ? "Pulled" : row.returned ? "Pull again" : "Mark pulled", systemImage: item.pulled ? "checkmark.circle.fill" : "circle")
                }
                .buttonStyle(.tonal)
                .disabled(savingIDs.contains(item.id) || !store.connectionStatus.isOnline)
                .accessibilityLabel("\(item.pulled ? "Return to box" : "Mark pulled") \(card.rescanTitle)")
                Button("Prepare rescan") { prepare(card) }.buttonStyle(.primary)
                    .disabled(!store.canPrepareRescan(card) || store.isScanLaneBusy)
            }
        }
    }

    private func toggle(_ item: RescanItem, _ card: Card) async {
        guard savingIDs.insert(item.id).inserted else { return }
        defer { savingIDs.remove(item.id) }
        do {
            try await store.setPulled(!item.pulled, card: card)
            errorMessage = nil
        } catch { errorMessage = error.localizedDescription }
    }

    private var matches: some View {
        let lookup = cards
        let groups = store.positionGroups
        let linked = store.state.cards.filter { !$0.hasPositionConflict && $0.duplicate == "rescan" }.reversed()
        return Group {
            if let separated {
                SectionCard(padding: 14) {
                    Text("Group separated").font(.heading)
                    Text(separated.summary).font(.reading).textSelection(.enabled)
                    if !separated.unassigned.isEmpty {
                        Text("Review unassigned scans here before counting them.").font(.note)
                    }
                    Button("Dismiss") { self.separated = nil }.buttonStyle(.tonal)
                }
            }
            if !groups.isEmpty {
                Text("Feeder positions · grading paused").font(.heading)
                ForEach(groups) { card in
                    if let plan = card.positionReview, plan.complete {
                        matchLine(card, reason: "\(plan.counted.count) counted · \(plan.unassigned.count) unassigned · Review this group")
                    } else {
                        matchLine(card, reason: "Check the saved records before separating these scans.")
                    }
                }
            }
            Text("Compare both sides before combining scans. A separate card keeps its own grade and price.")
                .font(.note).foregroundStyle(AppColors.muted)
            if pending.isEmpty && groups.isEmpty {
                Text("No matches waiting for confirmation.").font(.heading)
            }
            ForEach(pending) { item in
                if let scan = lookup[item.cardID] { matchLine(scan, reason: item.reason) }
            }
            if !linked.isEmpty {
                Text("Linked scans").font(.heading)
                ForEach(Array(linked)) { scan in
                    matchLine(scan, reason: "Linked to \(scan.sameAs)")
                }
            }
        }
    }

    private func matchLine(_ scan: Card, reason: String) -> some View {
        Button {
            page = .pair(scan.cardId)
        } label: {
            SectionCard(padding: 12) {
                HStack(alignment: .center, spacing: 12) {
                    RescanThumb(card: scan)
                    VStack(alignment: .leading, spacing: 4) {
                        Text(scan.rescanTitle).font(.item.weight(.semibold))
                        Text(scan.cardId).font(.fine).foregroundStyle(AppColors.muted)
                        Text(reason).font(.note).fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.right").foregroundStyle(AppColors.accent)
                }
            }
        }.buttonStyle(.plain)
    }

    @ViewBuilder private func copies(of id: String) -> some View {
        if let chosen = store.card(withId: id), !chosen.cardCode.isEmpty {
            let copies = store.keptCards.filter { $0.cardCode == chosen.cardCode }
            Text("\(chosen.rescanTitle) · \(copies.count) physical cards").font(.heading)
            if copies.count > 1 {
                Button("Compare side by side") { page = .compareCopies(id) }.buttonStyle(.tonal)
            }
            ForEach(copies) { card in
                SectionCard(padding: 14) {
                    HStack(alignment: .top, spacing: 12) {
                        RescanThumb(card: card, open: open)
                        VStack(alignment: .leading, spacing: 5) {
                            Text(card.copyLabel.isEmpty ? card.cardId : card.copyLabel).font(.heading)
                            Text(card.boxLocation).font(.fine).foregroundStyle(AppColors.muted)
                            Text(card.scanSummary(in: store.state.cards)).font(.item.weight(.medium))
                            Text(card.scanLimitReason).font(.note)
                        }
                    }
                    if let issue = store.sharedImageIssue(for: card) {
                        NoticeBanner(text: issue, tone: .warn)
                    }
                    FlowLayout(spacing: 8) {
                        Button("Open card") { open(card) }.buttonStyle(.tonal)
                        if card.hasPositionConflict {
                            Button("Review feeder positions") { page = .pair(card.id) }.buttonStyle(.tonal)
                        } else if store.canPrepareRescan(card) {
                            Button("Prepare rescan") { prepare(card) }.buttonStyle(.primary)
                                .disabled(store.isScanLaneBusy)
                        }
                    }
                }
            }
        } else {
            Text("This card is no longer available.").font(.reading)
        }
    }
}

extension Card {
    var rescanTitle: String { CardLogic.displayTitle(self) + (cardNumber.isEmpty ? "" : " #\(cardNumber)") }

    private var storageTitle: String {
        location?.title ?? [batch, CardLogic.placeText(self)].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    var physicalLocation: String {
        [storageTitle, copyLabel, cardId].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    var boxLocation: String {
        [storageTitle, cardId].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    func scanSummary(in cards: [Card]) -> String {
        if hasPositionConflict { return "Review feeder positions · grading paused" }
        if hasGradingConflict { return "Check PSA history" }
        var facts = [String]()
        if !ownGrade.isEmpty { facts.append("Your grade \(ownGrade)") }
        if aiGradingPaused {
            facts.append("AI grading paused")
        } else {
            if hasAIGrade { facts.append("AI estimate \(aiGrade)") }
            facts.append(scanGrade.isEmpty ? "No scan limit" : "Scan limit \(scanGrade)")
        }
        if !hasLinkedScans(in: cards) && !isProtected && gradeReview?.action != "verify" {
            if !cornersSeen.isEmpty { facts.append("\(cornersSeen)/4 front corners") }
            if let back = gradeReview?.backCorners { facts.append("\(back)/4 back corners") }
        }
        return facts.joined(separator: " · ")
    }
}

struct RescanThumb: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    var open: ((Card) -> Void)?

    var body: some View {
        let path = card.frontFile.isEmpty ? card.backFile : card.frontFile
        let thumbnail = CachedCardImage(relativePath: path, width: 180, version: store.imageVersions[card.cardId] ?? 0)
            .frame(width: 65, height: 91).clipShape(RoundedRectangle(cornerRadius: 6))
        if let open {
            Button { open(card) } label: { thumbnail }.buttonStyle(.plain).accessibilityLabel("Open \(card.rescanTitle)")
        } else {
            thumbnail
        }
    }
}

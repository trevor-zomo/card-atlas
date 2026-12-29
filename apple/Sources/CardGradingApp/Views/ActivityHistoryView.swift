import CardGradingKit
import SwiftUI

/// Toast actions are scoped to the library that issued the receipt.
struct LibraryToast: View {
    @EnvironmentObject private var store: AppStore
    @State private var undoing = false

    var body: some View {
        if let text = store.toastMessage {
            HStack(spacing: 12) {
                Text(text).font(.reading.weight(.semibold)).foregroundStyle(AppColors.pageBackground)
                    .fixedSize(horizontal: false, vertical: true)
                if let id = store.toastUndoID {
                    Button("Undo") {
                        undoing = true
                        Task {
                            defer { undoing = false }
                            do { try await store.undoChange(id) }
                            catch { store.showToast(error.localizedDescription) }
                        }
                    }
                    .buttonStyle(.plain).font(.reading.bold())
                    .padding(.vertical, 7).padding(.horizontal, 12)
                    .foregroundStyle(AppColors.ink)
                    .background(AppColors.panelBackground, in: RoundedRectangle(cornerRadius: 9))
                    .disabled(undoing || !store.connectionStatus.isOnline)
                }
            }
            .padding(.horizontal, 16).padding(.vertical, 10)
            .background(AppColors.ink, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .shadow(color: .black.opacity(0.18), radius: 14, y: 6)
            .padding(.horizontal, 12)
            .transition(.move(edge: .bottom).combined(with: .opacity))
        }
    }
}

enum CollectionPage: Hashable, Identifiable, View {
    case history(cardID: String? = nil, change: String? = nil, deleted: Bool = false)
    case inbox(InboxPage)
    case quick(String)
    case grading(String? = nil)
    case submissionQueue
    case storage(StoragePage)
    case cleanup
    case repairs(cardID: String? = nil, kind: String? = nil)
    case identity(kind: String? = nil, cardID: String? = nil)
    case rescan(RescanPage)
    case card(String, [String])
    nonisolated var id: Self { self }

    @ViewBuilder var body: some View {
        switch self {
        case .history(let cardID, let change, let deleted):
            ActivityHistoryView(cardID: cardID, change: change, deleted: deleted)
        case .submissionQueue:
            SubmissionQueueView()
        case .grading(let cardID):
            GradingCenterView(cardID: cardID)
        case .quick(let scope):
            QuickReviewView(scope: scope)
        case .inbox(let page):
            InboxView(initial: page)
        case .storage(let page):
            StorageView(initial: page)
        case .cleanup:
            CleanupView()
        case .repairs(let cardID, let kind):
            ScanRepairView(cardID: cardID, kind: kind)
        case .identity(let kind, let id):
            IdentityReviewView(kind: kind, cardID: id)
        case .rescan(let target):
            RescanCenterView(initial: target)
        case .card(let id, let ids):
            CardDetailView(initialCardId: id, cardIds: ids)
        }
    }
}

/// Shared header keeps the title and Done visible while comparing long lists or large scans.
struct CollectionHeader: View {
    let title: String
    var closeTitle = "Done"
    var saving = false
    var closeAction: (() -> Void)?
    @Environment(\.dismiss) private var dismiss
    var body: some View {
        HStack {
            Text(title).font(.title2.bold()).foregroundStyle(AppColors.ink)
            Spacer()
            if saving { ProgressView().controlSize(.small) }
            Button(closeTitle) { if let closeAction { closeAction() } else { dismiss() } }.buttonStyle(.tonal(.accent))
                .keyboardShortcut(.cancelAction).disabled(saving)
        }.padding(.horizontal, 16).padding(.vertical, 12).background(AppColors.panelBackground)
    }
}

private extension LibraryChange {
    var symbol: String {
        switch kind {
        case "delete": "trash"
        case "undo": "arrow.uturn.backward"
        case "grading": "checkmark.seal"
        case "identity": "person.crop.rectangle"
        case "link": "link"
        case "repair": "viewfinder"
        case "add": "rectangle.stack.badge.plus"
        case "measure": "ruler"
        case "prices": "tag"
        default: "pencil"
        }
    }
    var when: String {
        if let date = try? Date(created, strategy: .iso8601) {
            return date.formatted(date: .abbreviated, time: .shortened)
        }
        return CardLogic.shortScannedAt(created)
    }
    var subject: String {
        let who = player.isEmpty ? cardID : CardLogic.nice(player)
        if count == 1 { return who }
        if kind == "delete" || title == "Restored card" { return "\(who) and \(count - 1) related" }
        return Activity.cards(count)
    }
}

struct LibraryChangeRow: View {
    let event: LibraryChange
    let open: () -> Void
    var body: some View {
        Button(action: open) {
            HStack(spacing: 10) {
                Image(systemName: event.symbol).font(.body.weight(.medium)).foregroundStyle(AppColors.accent)
                    .frame(width: 36, height: 36).background(AppColors.accentSoft, in: RoundedRectangle(cornerRadius: 11))
                VStack(alignment: .leading, spacing: 4) {
                    Text(event.title).font(.item.weight(.semibold)).foregroundStyle(AppColors.ink)
                    Text([event.subject, event.when].filter { !$0.isEmpty }.joined(separator: " · "))
                        .font(.note).foregroundStyle(AppColors.muted)
                    if !event.status.isEmpty && !["measure", "undo", "add"].contains(event.kind) {
                        Text(event.status).font(.note.weight(.medium)).foregroundStyle(AppColors.muted)
                    }
                }.multilineTextAlignment(.leading)
                Spacer(minLength: 4)
                Image(systemName: "chevron.right").font(.note).foregroundStyle(AppColors.muted)
            }.padding(.vertical, 6).contentShape(Rectangle())
        }.buttonStyle(.plain)
    }
}

struct ActivityHistoryView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    private enum Scope: Hashable { case all, card, deleted }
    private struct Query: Equatable {
        let scope: Scope
        let id: String?
        let attempt: Int
    }
    private let cardID: String?
    @State private var scope: Scope
    @State private var changeID: String?
    @State private var items: [LibraryChange] = []
    @State private var more = false
    @State private var detail: ChangeDetail?
    @State private var loading = false
    @State private var saving = false
    @State private var attempt = 0
    @State private var error: String?
    @State private var notice: String?
    @State private var page: CollectionPage?

    init(cardID: String?, change: String?, deleted: Bool) {
        self.cardID = cardID
        _scope = State(initialValue: deleted ? .deleted : cardID != nil ? .card : .all)
        _changeID = State(initialValue: change)
    }
    private var query: Query { Query(scope: scope, id: changeID, attempt: attempt) }

    var body: some View {
        VStack(spacing: 0) {
            CollectionHeader(title: scope == .card ? "Card history" : "Activity", saving: saving)
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    if changeID != nil {
                        Button("Back to list") { changeID = nil; notice = nil }.buttonStyle(.tonal)
                    } else {
                        Picker("Activity", selection: $scope) {
                            Text("All changes").tag(Scope.all)
                            if cardID != nil { Text("This card").tag(Scope.card) }
                            Text("Deleted cards").tag(Scope.deleted)
                        }.labelsHidden().pickerStyle(.segmented)
                    }
                    if scope == .card, changeID == nil, let cardID,
                       let card = store.card(withId: cardID), card.specimenID != nil {
                        let key = store.historyKey(card)
                        GradingHistoryPanel(card: card, key: key, saving: $saving) { attempt += 1 }
                            .id(key)
                    }
                    if let notice { NoticeBanner(text: notice, tone: .accent) }
                    if let error {
                        NoticeBanner(text: error, tone: .alert)
                        Button("Reload") { attempt += 1 }.buttonStyle(.tonal)
                    }
                    if let detail, detail.id == changeID {
                        details(detail)
                    } else if changeID == nil {
                        if !items.isEmpty {
                            LazyVStack(spacing: 5) {
                                ForEach(items) { event in
                                    LibraryChangeRow(event: event) { notice = nil; changeID = event.id }
                                }
                            }.padding(12).panelSurface()
                            if more && !loading {
                                Button("Show older changes") { Task { await load(query, before: items.last?.seq) } }
                                    .buttonStyle(.tonal)
                            }
                        } else if !loading && error == nil {
                            ContentUnavailableView(scope == .deleted ? "No deleted cards" : "No changes yet",
                                systemImage: "clock.arrow.circlepath",
                                description: Text(scope == .deleted ? "Cards you delete can be recovered here." :
                                    "New changes will appear here."))
                        }
                    }
                    if loading { ProgressView().frame(maxWidth: .infinity) }
                }.frame(maxWidth: 700).frame(maxWidth: .infinity).padding(16)
                    .disabled(saving)
            }.id(changeID ?? "list")
        }
        .task(id: query) { await load(query) }
        .interactiveDismissDisabled(saving)
        .background(AppColors.pageBackground)
        .sheet(item: $page, onDismiss: { attempt += 1 }) { $0 }
        .onChange(of: store.collectionSource) { _, _ in dismiss() }
        .onChange(of: scope) { _, _ in notice = nil }
        #if os(macOS)
        .frame(minWidth: 570, idealWidth: 700, minHeight: 500, idealHeight: 740)
        #endif
    }

    private func load(_ request: Query, before: Int? = nil) async {
        guard let client = store.client else { error = "Connect to your library to see its history."; return }
        loading = true
        error = nil
        if before == nil { items = []; detail = nil }
        defer { if query == request { loading = false } }
        do {
            if let id = request.id {
                let value = try await client.changeDetail(id)
                guard request == query, !Task.isCancelled else { return }
                detail = value
            } else {
                let value = try await client.changes(cardID: request.scope == .card ? cardID : nil,
                    deleted: request.scope == .deleted, before: before)
                guard request == query, !Task.isCancelled else { return }
                items.append(contentsOf: value.items)
                more = value.more
            }
        } catch {
            if request == query && !Task.isCancelled { self.error = error.localizedDescription }
        }
    }

    @ViewBuilder private func details(_ detail: ChangeDetail) -> some View {
        let event = detail.event
        SectionCard {
            Text(event.title).font(.sectionTitle)
            Text("\(event.when) · \(Activity.cards(event.count))").font(.note).foregroundStyle(AppColors.muted)
            if event.canUndo {
                if event.kind == "delete" {
                    Text("Restore the scans, details and previous review decisions.").font(.reading)
                }
                if event.count > 1 {
                    Text("Undo applies to all of these cards together.").font(.reading)
                }
                Button(event.kind == "delete" ? (event.count == 1 ? "Restore card" : "Restore cards") : "Undo change") { undo(event) }
                    .buttonStyle(.primary).disabled(!store.connectionStatus.isOnline || saving)
            } else if event.kind == "measure", !event.runID.isEmpty {
                Button("Review measurements") { page = .rescan(.run(event.runID)) }.buttonStyle(.tonal)
            } else if !event.status.isEmpty {
                Text(event.status == "Newer changes" ? "Undo the later changes to these cards first." : event.status)
                    .font(.note).foregroundStyle(AppColors.muted)
            }
        }
        ForEach(detail.cards) { group in
            SectionCard {
                if let card = store.card(withId: group.cardID) {
                    Button {
                        page = .card(group.cardID, detail.cards.map(\.cardID).filter { store.card(withId: $0) != nil })
                    } label: {
                        Label(card.player.isEmpty ? card.cardId : "\(CardLogic.nice(card.player)) · \(card.cardId)",
                              systemImage: "rectangle.portrait")
                    }.buttonStyle(.tonal(.accent))
                } else { Text(group.cardID).font(.heading) }
                ForEach(group.changes) { field in
                    VStack(alignment: .leading, spacing: 5) {
                        Text(field.label).font(.note).foregroundStyle(AppColors.muted)
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(value(field.before, field.field)).frame(maxWidth: .infinity, alignment: .leading)
                            Image(systemName: "arrow.right").font(.note).foregroundStyle(AppColors.muted)
                            Text(value(field.after, field.field)).fontWeight(.semibold)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }.font(.reading).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
    }

    private func value(_ text: String, _ field: String) -> String {
        if text.isEmpty { return "—" }
        if ["player", "team", "brand", "front_reading", "back_reading"].contains(field) { return CardLogic.nice(text) }
        if (field.hasPrefix("price_") || field == "value"), let amount = Double(text) {
            return CardLogic.formatMoney(amount)
        }
        return text
    }

    private func undo(_ event: LibraryChange) {
        guard !saving else { return }
        saving = true
        Task {
            defer { saving = false }
            do {
                let result = try await store.undoChange(event.id)
                notice = result.restored ? "Deleted cards and scans restored." : "Change undone."
                changeID = nil
            } catch { self.error = error.localizedDescription }
        }
    }
}

private extension AppStore {
    func historyKey(_ card: Card) -> [String] {
        card.gradingHistoryKey(source: collectionSource, imageVersion: imageVersions[card.cardId] ?? 0,
                               online: connectionStatus.isOnline)
    }
}

private struct GradingHistoryPanel: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    let key: [String]
    @Binding var saving: Bool
    @State private var pending = UUID()
    let onSaved: () -> Void
    private enum Edit { case submit, returned, void }
    @State private var edit: Edit?
    @State private var history: GradingHistory?
    @State private var reference = ""
    @State private var date = Date()
    @State private var certificate = ""
    @State private var grade = ""
    @State private var evidence = "PSA holder"
    @State private var confirmed = false
    @State private var error: String?
    private let grades = ["10", "9", "8.5", "8", "7.5", "7", "6.5", "6", "5.5", "5", "4.5", "4",
                          "3.5", "3", "2.5", "2", "1.5", "1"]

    private var current: Bool {
        guard let live = store.card(withId: card.cardId) else { return false }
        return store.historyKey(live) == key
    }

    var body: some View {
        SectionCard {
            Text(CardLogic.displayTitle(card)).font(.item.bold())
            Text(CardLogic.displaySubtitle(card)).font(.note).foregroundStyle(AppColors.muted)
            if let history, let access = history.access(for: card), current {
                let n = history.captures.count
                Text("Recorded copy \(history.specimenID.prefix(8)) · \(n) \(n == 1 ? "scan" : "scans")")
                    .font(.note).foregroundStyle(AppColors.muted)
                if !access.warning.isEmpty { NoticeBanner(text: access.warning, tone: .warn) }
                if let edit {
                    editor(edit, history)
                } else {
                    if access.canReturn {
                        Button("Record returned grade") { begin(.returned) }.buttonStyle(.primary)
                    } else if access.canSubmit {
                        Button(history.latest == nil ? "Record PSA submission" : "Record another submission") {
                            begin(.submit)
                        }.buttonStyle(.primary)
                    }
                    if access.canVoid {
                        Button("Correct a mistaken record") { begin(.void) }.buttonStyle(.tonal)
                    }
                }
                ForEach(history.records) { item in
                    VStack(alignment: .leading, spacing: 5) {
                        Text(item.submittedIdentity).font(.item.weight(.semibold)).foregroundStyle(AppColors.ink)
                        Text(["Submitted " + item.submitted, item.reference].filter { !$0.isEmpty }.joined(separator: " · "))
                        DisclosureGroup(item.historicalTitle) {
                            VStack(alignment: .leading, spacing: 5) {
                                Text("These details belong to the original submission above.")
                                if let grade = item.grade, !grade.isEmpty {
                                    Text("Grade recorded for that submission · PSA " + grade)
                                } else if item.status == "returned" {
                                    Text("The returned grade is unavailable.")
                                }
                                if let cert = item.certificate, !cert.isEmpty {
                                    Text(["Historical certificate " + cert, item.evidence, item.verifiedDate]
                                        .compactMap { $0 }.joined(separator: " · ")).textSelection(.enabled)
                                }
                                Text(item.aiGrade.isEmpty ? "No AI estimate at submission" :
                                    "AI estimate at submission " + item.aiGrade + (item.difference.map { " · Difference " + $0 } ?? ""))
                            }.frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }.font(.note).foregroundStyle(AppColors.muted)
                }
            } else if error == nil { ProgressView() }
            if let error {
                NoticeBanner(text: error, tone: .alert)
                Button("Reload grading history") { Task { await load() } }.buttonStyle(.tonal)
            }
        }
        .task { await load() }
        .onDisappear {
            pending = UUID()
            confirmed = false
            edit = nil
            history = nil
        }
    }

    private func begin(_ kind: Edit) {
        edit = kind
        error = nil
        confirmed = false
        certificate = ""
        grade = ""
        reference = ""
        evidence = "PSA holder"
        date = Date()
    }

    @ViewBuilder private func editor(_ mode: Edit, _ value: GradingHistory) -> some View {
        if mode != .void {
            if mode == .submit {
                Text("Record a card you already sent and keep its current estimate. This does not contact PSA.")
                    .font(.note).foregroundStyle(AppColors.muted)
            }
            DatePicker(mode == .submit ? "Submitted on" : "Checked on", selection: $date, in: ...Date(),
                       displayedComponents: .date)
        }
        switch mode {
        case .submit:
            TextField("Order reference (optional)", text: $reference).textFieldStyle(.roundedBorder)
        case .returned:
            TextField("PSA certificate", text: $certificate).textFieldStyle(.roundedBorder)
                #if os(iOS)
                .keyboardType(.numberPad)
                #endif
            Picker("Returned grade", selection: $grade) {
                Text("Choose grade").tag("")
                ForEach(grades, id: \.self) { Text($0).tag($0) }
            }
            Picker("Checked against", selection: $evidence) {
                Text("PSA holder").tag("PSA holder")
                Text("PSA grade report").tag("PSA grade report")
            }
            Toggle("I checked this exact copy, certificate and grade.", isOn: $confirmed)
        case .void:
            if let item = value.latest {
                Text(item.submittedIdentity).font(.item.weight(.semibold))
                Text("Submission ID " + item.id).font(.note).textSelection(.enabled)
                Text(["Submitted " + item.submitted, item.reference].filter { !$0.isEmpty }.joined(separator: " · "))
                    .font(.note)
            }
            NoticeBanner(text: "Void only an entry you recorded by mistake. This excludes the result from evaluation and keeps the record in history. If the scans changed, check the original submission first.", tone: .warn)
            Toggle("I checked this original submission and confirm the entry was a mistake.", isOn: $confirmed)
        }
        HStack {
            Button(mode == .submit ? "Save submission" : mode == .returned ? "Save grade" : "Confirm void") {
                Task { await save(mode, value) }
            }.buttonStyle(.primary)
                .disabled((mode != .submit && !confirmed) || (mode == .returned && (grade.isEmpty || certificate.isEmpty)))
            Button("Cancel") { edit = nil; confirmed = false; error = nil }.buttonStyle(.tonal)
        }.disabled(saving)
    }

    private func load() async {
        let request = UUID()
        pending = request
        history = nil
        edit = nil
        confirmed = false
        error = nil
        guard let client = store.client, store.connectionStatus.isOnline, current else {
            error = "Connect to this library to see PSA records."
            return
        }
        do {
            let response = try await client.gradingHistory(card.cardId)
            guard request == pending, current, !Task.isCancelled else { return }
            guard response.access(for: card) != nil else {
                error = "PSA history could not be matched to this copy. Refresh the library and check the original submission."
                return
            }
            history = response
        } catch {
            if request == pending && current && !Task.isCancelled { self.error = error.localizedDescription }
        }
    }

    private func save(_ mode: Edit, _ value: GradingHistory) async {
        guard !saving, current, edit == mode, history?.version == value.version,
              let client = store.client, store.connectionStatus.isOnline,
              let access = value.access(for: card) else { return }
        let action: GradingAction
        let day = date.formatted(Date.ISO8601FormatStyle(timeZone: .current).year().month().day())
        switch mode {
        case .submit:
            guard access.canSubmit else { return }
            action = .submit(day: day, reference: reference)
        case .returned:
            guard access.canReturn, confirmed else { return }
            action = .returned(day: day, certificate: certificate, grade: grade, evidence: evidence, confirmed: confirmed)
        case .void:
            guard access.canVoid, confirmed else { return }
            action = .void(confirmed: confirmed)
        }
        let source = store.collectionSource
        saving = true
        defer { saving = false }
        do {
            _ = try await client.recordGrading(value, action: action)
            guard source == store.collectionSource else { return }
            edit = nil
            confirmed = false
            history = nil
            await store.refresh()
            guard source == store.collectionSource else { return }
            onSaved()
            if current { await load() }
        } catch {
            guard current else { return }
            edit = nil
            confirmed = false
            history = nil
            self.error = error.localizedDescription + " Reload PSA history and check the record before trying again."
        }
    }
}

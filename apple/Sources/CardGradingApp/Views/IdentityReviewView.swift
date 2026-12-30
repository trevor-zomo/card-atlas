import CardGradingKit
import SwiftUI

struct IdentityReviewLink: View {
    @EnvironmentObject private var store: AppStore
    @State private var presented = false

    var body: some View {
        let items = store.state.identityQueue?.items ?? []
        let waiting = items.filter { $0.status == .waiting }.count
        let check = items.filter { $0.status == .review && $0.checkPair != true }.count
        let suffix = waiting > 0 ? "\(waiting) unread" : check > 0 ? "Check details on \(check)" : "Compare both sides"
        SectionCard(padding: 16) {
            Button { presented = true } label: {
                HStack(spacing: 12) {
                    Image(systemName: "text.viewfinder").font(.title2).foregroundStyle(AppColors.accent)
                        .frame(width: 42, height: 42).background(AppColors.accentSoft, in: RoundedRectangle(cornerRadius: 12))
                    VStack(alignment: .leading, spacing: 3) {
                        Text("Identify cards").font(.heading).foregroundStyle(AppColors.ink)
                        Text(items.isEmpty ? "All caught up" : "\(Activity.cards(items.count)) to review · \(suffix)")
                            .font(.note).foregroundStyle(AppColors.muted)
                    }
                    Spacer()
                    Image(systemName: "chevron.right").foregroundStyle(AppColors.muted)
                }.contentShape(Rectangle())
            }.buttonStyle(.plain)
        }.sheet(isPresented: $presented) { IdentityReviewView() }
    }
}

private enum ReviewList: String, CaseIterable {
    case active = "To review", waiting = "Unread", suggested = "Suggestions", review = "Check details"
    case pairs = "Conflicts", later = "Later"
    func includes(_ item: IdentityItem) -> Bool {
        switch self {
        case .active: item.status != .later
        case .waiting: item.status == .waiting && item.checkPair != true
        case .suggested: item.status == .suggested && item.checkPair != true
        case .review: item.status == .review && item.checkPair != true
        case .pairs: item.checkPair == true && item.status != .later
        case .later: item.status == .later
        }
    }
}

private struct IdentityLookup: Equatable {
    let library, cardID, version, query, storeHold: String
    let sharedImage: Bool
    let pageDispute: Bool
    let attempt: Int
}

struct IdentityReviewView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    @State private var selection = ""
    @State private var box = ""
    @State private var filter = ReviewList.active
    @State private var detail: IdentityDetail?
    @State private var search = ""
    @State private var choices: [IdentityCandidate] = []
    @State private var correction: IdentityFields?
    @State private var checkedVersion: String?
    @State private var notice = ""
    @State private var problem = ""
    @State private var macReadIssue: String?
    @State private var stoppingRead = false
    @State private var busy = false
    @State private var loading = false
    @State private var attempt = 0
    @FocusState private var searching: Bool

    private var queue: [IdentityItem] { store.state.identityQueue?.items ?? [] }
    @State private var started = false
    @State private var page: CollectionPage?
    @State private var undoReceipt: String?
    @State private var undoCardID = ""
    private let cleanup: CleanupReview?
    private let draft: CardEditDraft?
    private let onConfirm: ((IdentityFields) -> Void)?

    init(kind: String? = nil, cardID: String? = nil, cleanup: CleanupReview? = nil, draft: CardEditDraft? = nil,
         onConfirm: ((IdentityFields) -> Void)? = nil) {
        self.cleanup = cleanup
        self.draft = draft
        self.onConfirm = onConfirm
        let view: ReviewList = switch kind {
        case "suggested": .suggested
        case "waiting": .waiting
        case "review": .review
        case "later": .later
        case "pairs": .pairs
        default: .active
        }
        _filter = State(initialValue: view)
        _selection = State(initialValue: cardID ?? "")
    }
    private var boxesByID: [String: String] {
        Dictionary(store.state.cards.map { ($0.cardId, $0.batch) }, uniquingKeysWith: { first, _ in first })
    }
    private var scoped: [IdentityItem] {
        if box.isEmpty { return queue }
        let lookup = boxesByID
        return queue.filter { lookup[$0.cardID] == box }
    }
    private var items: [IdentityItem] {
        if let cleanup { return queue.filter { $0.cardID == cleanup.cardID } }
        if let draft { return queue.filter { $0.cardID == draft.card.id } }
        return scoped.filter(filter.includes)
    }
    private var current: IdentityItem? {
        let list = items
        return list.first { $0.cardID == selection } ?? list.first
    }
    private func isShared(_ item: IdentityItem) -> Bool {
        item.sharedImage == true || item.pageDispute == true || store.sharedImageIssue(for: item.cardID) != nil
    }
    private var lookup: IdentityLookup {
        let row = current
        return IdentityLookup(library: store.collectionSource, cardID: row?.cardID ?? "", version: row?.version ?? "",
                              query: search.trimmingCharacters(in: .whitespacesAndNewlines),
                              storeHold: row.flatMap { store.sharedImageIssue(for: $0.cardID) } ?? "",
                              sharedImage: row?.sharedImage == true, pageDispute: row?.pageDispute == true,
                              attempt: attempt)
    }
    private var editable: Bool {
        current?.canEdit(detail?.item) == true
            && current.map { !isShared($0) } == true
            && current.flatMap { store.card(withId: $0.id) }?.hasPositionConflict == false
    }
    private var canSave: Bool {
        store.connectionStatus.isOnline && !busy && !loading && editable && problem.isEmpty
    }
    private var shortcut: Bool { canSave && !searching && correction == nil }
    private var canConfirm: Bool {
        guard canSave, let item = detail?.item else { return false }
        return store.identityConfirmationIssue(for: item, checkedPair: item.version == checkedVersion) == nil
    }

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 0) {
                if draft == nil && cleanup == nil { header }
                #if os(macOS)
                if let cleanup { CollectionHeader(title: "Identify card", closeTitle: cleanup.backTitle, saving: busy) }
                #endif
                #if os(macOS)
                if draft != nil {
                    HStack {
                        Text("Review both scans").font(.title2.bold())
                        Spacer()
                        Button("Back to draft") { dismiss() }.buttonStyle(.tonal).disabled(busy)
                    }.padding()
                }
                #endif
                if !notice.isEmpty {
                    HStack {
                        Text(notice).font(.note.weight(.medium))
                        Spacer()
                        if let undoReceipt {
                            Button("Undo") { undo(undoReceipt) }.buttonStyle(.tonal(.accent))
                                .disabled(busy || !store.connectionStatus.isOnline)
                        }
                    }.padding(.horizontal).padding(.vertical, 8).background(AppColors.accentSoft)
                }
                if !problem.isEmpty || macReadIssue != nil {
                    HStack {
                        Text(macReadIssue ?? problem).font(.note).foregroundStyle(AppColors.muted)
                        Spacer()
                        Button(correction == nil ? "Reload" : "Discard edits and reload") {
                            Task {
                                await store.refresh()
                                if store.connectionStatus.isOnline { macReadIssue = nil; reset() }
                            }
                        }.buttonStyle(.tonal).disabled(busy)
                    }.padding(.horizontal).padding(.vertical, 8)
                }
                content
                if draft == nil && cleanup == nil, let current { navigation(current) }
            }
            .background(AppColors.pageBackground)
            .task(id: lookup) { await load(lookup) }
            .onAppear {
                guard !started else { return }
                started = true
                if selection.isEmpty { selection = store.resumedIdentityID }
                if !queue.isEmpty && items.isEmpty { filter = .later }
            }
            .sheet(item: $page) { page in
                if let cleanup, case .repairs(let id, let kind) = page {
                    ScanRepairView(cardID: id, kind: kind, cleanup: cleanup)
                } else { page }
            }
            .interactiveDismissDisabled(busy)
            .onChange(of: filter) { _, _ in reset(); selection = "" }
            .onChange(of: box) { _, _ in reset(); selection = ""; filter = .active }
            .onChange(of: store.serverURLString) { _, _ in dismiss() }
            .onChange(of: store.state.library) { _, _ in dismiss() }
            .onChange(of: store.state.home?.source.key) { _, _ in dismiss() }
            .onChange(of: store.jobs.work) { _, job in
                if let job, job.kind == "identities", !job.isRunning {
                    notice = [job.message, job.problem].filter { !$0.isEmpty }.joined(separator: " ")
                }
            }
            .onChange(of: store.isReadingOnDevice) { wasReading, isReading in
                if wasReading && !isReading { notice = store.toastMessage ?? "Reading complete." }
            }
            #if os(iOS)
            .navigationTitle(draft == nil ? "Identify cards" : "Review both scans")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button(cleanup?.backTitle ?? "Done") { dismiss() }.disabled(busy)
                }
            }
            #endif
        }
        #if os(macOS)
        .frame(minWidth: 770, idealWidth: 1020, minHeight: 540, idealHeight: 780)
        #endif
    }

    private var header: some View {
        let map = boxesByID
        let boxes = Set(queue.compactMap { map[$0.cardID] }).union(box.isEmpty ? [] : [box]).sorted()
        let set = scoped
        let waiting = set.filter { $0.status == .waiting }.count
        let local = store.state.identityQueue?.localReader == true
        let pending = Set(set.map(\.id))
        let saved = local ? store.state.cards.filter {
            (box.isEmpty || $0.batch == box) && !$0.cardCode.isEmpty && !CardLogic.isRescan($0) && !pending.contains($0.id)
        }.count : store.state.identityQueue?.confirmed ?? 0
        let left = local ? set.count : queue.count
        let plan = store.macIdentityRead(batch: box)
        return VStack(alignment: .leading, spacing: 10) {
            #if os(macOS)
            HStack {
                Text("Identify cards").font(.title2.bold())
                Spacer()
                Button("Done") { dismiss() }.buttonStyle(.tonal).keyboardShortcut(.cancelAction).disabled(busy)
            }
            #endif
            HStack {
                if let progress = store.deviceReadProgress {
                    Text("Reading \(progress.done) of \(progress.total)")
                    ProgressView(value: Double(progress.done), total: Double(max(progress.total, 1)))
                    Button("Stop") { store.cancelDeviceRead() }.buttonStyle(.tonal)
                } else if let job = store.jobs.work, job.kind == "identities", job.isRunning {
                    Text(job.total > 0 ? "Reading \(job.done) of \(job.total)" : "Reading cards…")
                    ProgressView(value: Double(job.done), total: Double(max(job.total, 1)))
                    if job.cancellable {
                        let source = store.collectionSource
                        Button(stoppingRead ? "Stopping…" : "Stop") {
                            stoppingRead = true
                            Task {
                                defer { stoppingRead = false }
                                do { try await store.stopIdentityRead(job, source: source) }
                                catch { macReadIssue = error.localizedDescription }
                            }
                        }.buttonStyle(.tonal).disabled(stoppingRead)
                    }
                } else {
                    Text("\(saved) \(local ? "identified" : "confirmed") · \(left) left")
                    ProgressView(value: Double(saved), total: Double(max(1, saved + left)))
                }
            }.font(.note.weight(.medium)).monospacedDigit().tint(AppColors.accent)
            FlowLayout(spacing: 8) {
                Picker("Box", selection: $box) {
                    Text("All boxes").tag("")
                    ForEach(boxes, id: \.self) { Text($0).tag($0) }
                }.pickerStyle(.menu).labelsHidden()
                Picker("List", selection: $filter) {
                    ForEach(ReviewList.allCases, id: \.self) { list in
                        Text("\(list.rawValue) (\(set.filter(list.includes).count))").tag(list)
                    }
                }.pickerStyle(.menu).labelsHidden()
                if let plan { macReadButton(plan) }
                if waiting > 0 { readerMenu("Read \(waiting) missing", cardID: nil) }
            }.disabled(busy || correction != nil)
            if plan != nil { macReadNote }
        }.padding(.horizontal, 16).padding(.vertical, 12).background(AppColors.panelBackground)
    }

    @ViewBuilder private var content: some View {
        if let correction, !editable {
            ScrollView {
                SectionCard(padding: 14) {
                    Text("Unsaved details").font(.heading)
                    NoticeBanner(text: current?.imageHoldMessage ?? current.flatMap { store.sharedImageIssue(for: $0.cardID) } ??
                        "The scan changed. Check both sides again before confirming.", tone: .warn)
                    Text([correction.year, correction.brand, correction.number, correction.player]
                        .filter { !$0.isEmpty }.joined(separator: " · "))
                        .font(.item).textSelection(.enabled)
                    Button("Cancel edit") { reset() }.buttonStyle(.tonal).disabled(busy)
                }.padding()
            }
        } else if let item = current, let card = store.card(withId: item.cardID) {
            if let issue = card.positionIssue {
                VStack(spacing: 14) {
                    NoticeBanner(text: issue, tone: .warn)
                    Button("Review feeder positions") { page = .rescan(.pair(card.id)) }.buttonStyle(.tonal)
                }.padding().frame(maxHeight: .infinity)
            } else if let detail, detail.item.cardID == item.cardID {
                GeometryReader { area in
                    if area.size.width >= 740 {
                        HStack(alignment: .top, spacing: 14) {
                            ScrollView { IdentityScans(card: card, detail: detail) }
                                .frame(width: (area.size.width - 46) * 0.51)
                            ScrollView { controls(detail) }
                        }.padding(16)
                    } else {
                        ScrollView {
                            VStack(spacing: 12) {
                                IdentityScans(card: card, detail: detail)
                                controls(detail)
                            }.padding(12)
                        }.scrollDismissesKeyboard(.interactively)
                    }
                }
                .id(item.cardID)
            } else {
                VStack { if problem.isEmpty { ProgressView("Loading \(item.cardID)…") } }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        } else {
            VStack(spacing: 16) {
                Image(systemName: "checkmark.circle").font(.largeTitle).foregroundStyle(AppColors.accent)
                Text(queue.isEmpty ? "All caught up" : "This list is clear").font(.heading)
                if let cleanup { Button(cleanup.backTitle) { dismiss() }.buttonStyle(.primary) }
                else if queue.isEmpty { Button("Done") { dismiss() }.buttonStyle(.primary) }
                else if scoped.contains(where: { $0.status == .later }) && filter != .later {
                    Button("Review set-aside cards") { filter = .later }.buttonStyle(.primary)
                } else {
                    Button("Show remaining cards") { box = ""; filter = .active }.buttonStyle(.primary)
                }
            }.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    @ViewBuilder private func controls(_ info: IdentityDetail) -> some View {
        let storeIssue = store.sharedImageIssue(for: info.item.cardID)
        let cardDispute = store.card(withId: info.item.cardID)?.pageDispute == true
        if info.item.sharedImage == true || current.map(isShared) == true || storeIssue != nil {
            SectionCard(padding: 14) {
                Text(info.item.pageDispute == true || current?.pageDispute == true || cardDispute
                     ? "Check the original pair" : "Shared scan").font(.heading)
                if let faces = info.sharedFaces ?? store.sharedFaces(for: info.item.cardID) {
                    Text(faces).font(.item.weight(.semibold)).textSelection(.enabled)
                }
                NoticeBanner(text: current?.matchesDetail(info.item) == true
                    ? info.imageHoldMessage ?? storeIssue ?? "Check the original images before editing."
                    : current?.imageHoldMessage ?? storeIssue ?? "Reload the current scan before editing.", tone: .warn)
                if store.state.scanRepairs != nil {
                    Button("Compare scans", systemImage: "viewfinder") {
                        page = .repairs(cardID: info.item.cardID)
                    }.buttonStyle(.tonal).disabled(busy || !store.connectionStatus.isOnline)
                }
                Text("Identity and grade are on hold. You can set this check aside in Inbox.")
                    .font(.note).foregroundStyle(AppColors.muted)
            }
        } else {
            reviewControls(info)
        }
    }

    private func reviewControls(_ info: IdentityDetail) -> some View {
        SectionCard(padding: 14) {
            HStack {
                Text(correction == nil ? "Checklist matches" : "Card details").font(.heading)
                Spacer()
                if correction == nil {
                    Button("Edit details") { correction = choices.first?.fields ?? info.fields }
                        .buttonStyle(.tonal).reviewKey("e", when: shortcut)
                }
            }
            if !info.warning.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text(info.warning).font(.note).fixedSize(horizontal: false, vertical: true)
                    if info.item.checkPair == true {
                        Toggle("I verified these scans belong to one card.", isOn: Binding(
                            get: { checkedVersion == info.item.version },
                            set: { checkedVersion = $0 ? info.item.version : nil }
                        )).font(.note.weight(.semibold)).tint(AppColors.accent)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(11).background(AppColors.accentSoft, in: RoundedRectangle(cornerRadius: 10))
            }
            if let fields = Binding($correction) {
                correctionForm(fields)
            } else {
                if store.state.scanRepairs != nil {
                    Button(info.item.checkPair == true ? "Compare and repair scans" : "Repair scans",
                           systemImage: "viewfinder") {
                        page = .repairs(cardID: info.item.cardID)
                    }.buttonStyle(.tonal).disabled(busy || !store.connectionStatus.isOnline)
                }
                TextField("Search player or #number", text: $search)
                    .textFieldStyle(.roundedBorder).autocorrectionDisabled().focused($searching)
                    .onSubmit { searching = false }
                if loading { ProgressView("Searching…").controlSize(.small) }
                else if choices.isEmpty { Text("Try a surname or #number, or enter the card details.").font(.note) }
                else {
                    ForEach(Array(choices.enumerated()), id: \.element.id) { index, candidate in
                        if index > 0 { Divider() }
                        choice(candidate, at: index)
                    }
                }
                if info.item.canRead && info.item.status != .later {
                    if draft == nil, let plan = store.macIdentityRead(batch: box, item: info.item) {
                        macReadButton(plan).disabled(!canSave)
                        if cleanup != nil { macReadNote }
                    }
                    readerMenu(info.item.read ? "Read again" : "Read this card", cardID: info.item.cardID)
                }
                #if os(macOS)
                Text(cleanup == nil ? "1–4 confirm · ← → move · E edit · L review later" : "1–4 confirm · E edit").font(.fine).foregroundStyle(AppColors.muted)
                #endif
            }
        }.disabled(busy)
    }

    private func choice(_ candidate: IdentityCandidate, at index: Int) -> some View {
        let fields = candidate.fields
        let name = CardLogic.nice(fields.player)
        let price = Double(candidate.ungraded).map { " · " + CardLogic.formatMoney($0) } ?? ""
        let reasons = candidate.reasons.filter { $0 != "Reader suggestion" || candidate.reasons.count == 1 }
        return HStack(alignment: .center, spacing: 8) {
            VStack(alignment: .leading, spacing: 5) {
                Text(name).font(.item.weight(.semibold))
                Text(fields.setAndNumber + price)
                    .font(.note.weight(.medium))
                Text(reasons.joined(separator: " · ")).foregroundStyle(AppColors.muted).font(.note)
            }.fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            VStack(spacing: 5) {
                Button("Confirm") { decide(.confirm(fields)) }
                    .reviewKey(KeyEquivalent(Character(String(min(9, index + 1)))), when: canConfirm && shortcut && index < 4)
                    .buttonStyle(index == 0 ? AppButtonStyle.primary : .tonal).disabled(!canConfirm)
                    .accessibilityLabel("Confirm \(name), \(fields.year) \(fields.brand) number \(fields.number)")
                Button("Edit") { correction = fields }.buttonStyle(.plain).foregroundStyle(AppColors.accent).padding(6)
            }.fixedSize(horizontal: true, vertical: false)
        }
    }

    private func correctionForm(_ fields: Binding<IdentityFields>) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            LabeledContent("Year") { TextField("Year", text: fields.year) }
            LabeledContent("Maker or set") { TextField("Maker or set", text: fields.brand) }
            LabeledContent("Number") { TextField("Card number", text: fields.number) }
            LabeledContent("Player or title") { TextField("Player or title", text: fields.player) }
            FlowLayout(spacing: 8) {
                Button(draft == nil && cleanup == nil ? "Save & continue" : "Confirm identity") { decide(.confirm(fields.wrappedValue)) }
                    .buttonStyle(.primary).disabled(!canConfirm)
                Button("Cancel") { correction = nil }.buttonStyle(.tonal)
            }
        }.textFieldStyle(.roundedBorder).autocorrectionDisabled()
    }

    private var macReadNote: some View {
        Text("Apple Vision reads both saved sides on the library Mac. Images stay there. Exact matches are saved and priced from the local guide. Uncertain reads go to review. No scanning or AI grading.")
            .font(.note).foregroundStyle(AppColors.muted).fixedSize(horizontal: false, vertical: true)
    }

    private func macReadButton(_ plan: MacIdentityRead) -> some View {
        Button(plan.label) {
            guard !busy, correction == nil, !plan.single || canSave else { return }
            busy = true
            notice = "Starting the read on the library Mac…"
            undoReceipt = nil
            Task {
                defer { busy = false }
                do {
                    try await store.readOnMac(plan, batch: box, item: plan.single ? detail?.item : nil)
                    if store.jobs.work?.isRunning == true {
                        notice = cleanup == nil ? "" : "Reading on the library Mac. Check Jobs for progress."
                    } else if store.jobs.work == nil {
                        notice = "Check the refreshed list and Jobs for the Mac read."
                    }
                } catch is CancellationError { notice = "" }
                catch { notice = ""; macReadIssue = error.localizedDescription }
            }
        }
        .buttonStyle(plan.single ? AppButtonStyle.tonal(.accent) : .primary)
        .disabled(!store.canRunTools || store.pollDisconnected || macReadIssue != nil)
        .accessibilityHint("Saves clear matches and prices from the local guide. Other cards stay in review.")
    }

    private func readerMenu(_ label: String, cardID: String?) -> some View {
        let local = store.state.identityQueue?.localReader == true
        return Menu(label) {
            Button("Read on \(store.deviceReaderName)\(local ? " for review" : "")") {
                store.stageDeviceIdentities(batch: box, cardID: cardID)
            }
            if store.state.identityQueue?.allowsExternalReader == true {
                Button(local ? "Use external model" : "Use library reader") {
                    Task {
                        do { try await store.readMissingIdentities(batch: box, cardID: cardID) }
                        catch { problem = error.localizedDescription }
                    }
                }
            }
        }.disabled(!store.canRunTools || busy)
    }

    private func navigation(_ item: IdentityItem) -> some View {
        let list = items
        let index = list.firstIndex(of: item) ?? 0
        let later = item.status == .later
        let itemShared = isShared(item)
        let moveKey = shortcut || (itemShared && !busy && correction == nil && !searching)
        return HStack(spacing: 8) {
            Button { move(to: list[index - 1]) } label: { Image(systemName: "chevron.left") }
                .accessibilityLabel("Previous card").reviewKey(.leftArrow, when: moveKey).disabled(index == 0)
            Text("\(index + 1) of \(list.count)").font(.note).monospacedDigit()
            Button { move(to: list[index + 1]) } label: { Image(systemName: "chevron.right") }
                .accessibilityLabel("Next card").reviewKey(.rightArrow, when: moveKey).disabled(index + 1 >= list.count)
            Spacer(minLength: 0)
            if busy { ProgressView().controlSize(.small) }
            if !itemShared {
                Button(later ? "Return to list" : "Review later") { decide(later ? .resume : .later) }
                    .reviewKey("l", when: shortcut).disabled(!canSave)
            }
        }.buttonStyle(.tonal).disabled(busy || correction != nil)
            .padding(.horizontal, 14).padding(.vertical, 11).background(AppColors.panelBackground)
    }

    private func reset() {
        undoReceipt = nil
        attempt += 1
        checkedVersion = nil
        detail = nil
        choices = []
        correction = nil
        search = ""
        searching = false
        notice = ""
        problem = ""
        loading = false
    }

    private func move(to item: IdentityItem) { reset(); selection = item.cardID }

    private func load(_ requested: IdentityLookup) async {
        guard !requested.cardID.isEmpty, let client = store.client else { return }
        if correction != nil && !editable {
            loading = false
            checkedVersion = nil
            problem = "The card changed. Check your unsaved details."
            return
        }
        loading = true
        choices = []
        defer { if lookup == requested { loading = false } }
        do {
            if !requested.query.isEmpty { try await Task.sleep(for: .milliseconds(180)) }
            try Task.checkCancellation()
            let result = try await client.identityDetail(requested.cardID, query: requested.query)
            guard !Task.isCancelled && lookup == requested else { return }
            guard requested.cardID == result.item.cardID, requested.version == result.item.version,
                  requested.sharedImage == (result.item.sharedImage == true),
                  requested.pageDispute == (result.item.pageDispute == true) else {
                problem = "The card changed. Reload it before confirming."
                return
            }
            if cleanup == nil { store.rememberIdentity(requested.cardID) }
            if !requested.sharedImage && requested.storeHold.isEmpty, detail == nil, let draft, draft.card.id == result.item.cardID {
                correction = draft.identity(over: result.fields)
            }
            if requested.query.isEmpty || detail == nil || requested.sharedImage != (detail?.item.sharedImage == true)
                || requested.pageDispute != (detail?.item.pageDispute == true) {
                checkedVersion = nil
                detail = result
            }
            choices = result.candidates
            problem = ""
        } catch {
            if !Task.isCancelled && lookup == requested { problem = error.localizedDescription }
        }
    }

    private func undo(_ receipt: String) {
        guard !busy else { return }
        busy = true
        Task {
            defer { busy = false }
            do {
                try await store.undoChange(receipt)
                reset()
                selection = undoCardID
                notice = "Decision undone. Previous details and prices restored."
            } catch { problem = error.localizedDescription }
        }
    }

    private func decide(_ decision: IdentityDecision) {
        guard canSave, let item = detail?.item, let client = store.client else { return }
        if case .confirm = decision, !canConfirm { return }
        let source = store.collectionSource
        let checkedPair = checkedVersion == item.version
        let list = items
        let index = list.firstIndex { $0.matchesDetail(item) } ?? 0
        let next = index + 1 < list.count ? list[index + 1].cardID : index > 0 ? list[index - 1].cardID : ""
        busy = true
        Task {
            defer { busy = false }
            do {
                guard source == store.collectionSource, store.isCurrent(client), !Task.isCancelled else { return }
                if let issue = store.card(withId: item.id)?.positionIssue { throw APIError.httpError(409, issue) }
                if let issue = store.sharedImageIssue(for: item.id) { throw APIError.httpError(409, issue) }
                let saved: IdentityResult
                if case .confirm(let fields) = decision {
                    saved = try await store.confirmIdentity(item, fields: fields, using: client, checkedPair: checkedPair)
                } else {
                    saved = try await client.decideIdentity(item, decision: decision, checkedPair: checkedPair)
                }
                guard source == store.collectionSource else { return }
                reset()
                selection = next
                await store.refresh()
                guard source == store.collectionSource else { return }
                undoCardID = item.cardID
                undoReceipt = saved.activityID
                switch decision {
                case .confirm(let fields):
                    if let onConfirm, draft?.card.id == item.cardID {
                        onConfirm(fields)
                        dismiss()
                        return
                    }
                    let money = Double(saved.price).map { " · " + CardLogic.formatMoney($0) } ?? " · No local price"
                    notice = CardLogic.nice(fields.player) + " confirmed" + money
                case .later: notice = "Saved for later."
                case .resume: notice = "Returned to the review list."
                case .stage: break
                }
                cleanup?.complete(notice, saved.activityID)
            } catch APIError.httpError(400, let message) {
                notice = message
            } catch { problem = error.localizedDescription }
        }
    }
}

private extension View {
    @ViewBuilder func reviewKey(_ key: KeyEquivalent, when enabled: Bool) -> some View {
        if enabled { self.keyboardShortcut(key, modifiers: []) } else { self }
    }
}
private struct IdentityScans: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    let detail: IdentityDetail
    @State private var enlargement: Face?
    #if os(macOS)
    @State private var expanded = true
    #else
    @State private var expanded = false
    #endif

    private enum Face: String, Identifiable {
        case front = "Front", back = "Back"
        var id: String { rawValue }
    }

    private func path(_ side: Face) -> String { side == .front ? card.frontFile : card.backFile }
    private func angle(_ side: Face) -> Int { side == .front ? detail.frontRotation : detail.backRotation }

    var body: some View {
        SectionCard(padding: 14, spacing: 10) {
            HStack {
                Text(card.cardId).font(.item.weight(.semibold)).textSelection(.enabled)
                Spacer()
                let whereFound = [CardLogic.placeText(card), ["standard", "mini"].contains(detail.size)
                    ? CardLogic.nice(detail.size) + " size" : ""].filter { !$0.isEmpty }
                Text(whereFound.joined(separator: " · ")).font(.note).foregroundStyle(AppColors.muted)
                    .multilineTextAlignment(.trailing)
            }
            HStack(spacing: 10) { photo(.front); photo(.back) }
            if detail.item.sharedImage != true && store.sharedImageIssue(for: card) == nil && (detail.boxHint != nil || !detail.facts.isEmpty) {
                DisclosureGroup(isExpanded: $expanded) {
                    VStack(alignment: .leading, spacing: 5) {
                        ForEach(detail.facts, id: \.self) { Text($0).font(.note.weight(.medium)) }
                        if let hint = detail.boxHint {
                            Text("\(hint.count) of \(hint.total) identified in \(card.batch) are \(SetInventory.title(year: hint.year, brand: hint.brand)).")
                                .font(.note).foregroundStyle(AppColors.muted)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(.top, 5)
                } label: {
                    Text(detail.source.isEmpty ? "Reading and set clues" : "\(detail.source) · Set clues")
                        .font(.note.weight(.medium))
                }.tint(AppColors.accent)
            }
        }
        .sheet(item: $enlargement) { side in
            ZoomableImageSheet(relativePath: path(side), title: "\(side.rawValue) · \(card.cardId)",
                               version: store.imageVersions[card.cardId] ?? 0, geometry: nil,
                               initialShowOverlay: false, rotation: angle(side))
        }
    }

    private func photo(_ side: Face) -> some View {
        let rotation = angle(side)
        let sideways = rotation % 180 != 0
        return VStack(spacing: 4) {
            Button { enlargement = side } label: {
                GeometryReader { area in
                    CachedCardImage(relativePath: path(side), width: 1080, version: store.imageVersions[card.cardId] ?? 0)
                        .id(path(side))
                        .frame(width: sideways ? area.size.height : area.size.width,
                               height: sideways ? area.size.width : area.size.height)
                        .rotationEffect(.degrees(Double(rotation)))
                        .position(x: area.size.width / 2, y: area.size.height / 2)
                }
                .aspectRatio(5.0 / 7.0, contentMode: .fit)
                .background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 9))
                .clipShape(RoundedRectangle(cornerRadius: 9))
            }.buttonStyle(.plain).accessibilityLabel("Enlarge \(side.rawValue)").disabled(path(side).isEmpty)
            Text(side.rawValue).font(.note).foregroundStyle(AppColors.muted)
        }
    }
}

import CardGradingKit
import SwiftUI
import UniformTypeIdentifiers
#if os(iOS)
import PhotosUI
#endif

struct ScanRepairView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    @State private var focus: String?
    @State private var kind: String?
    @State private var query = ""
    @State private var sequence = [String]()
    @State private var detail: RepairDetail?
    @State private var reminder: AppStore.QualityReminder?
    @State private var reminderFaces = AppStore.QualityReminder.Faces()
    @State private var reminderEpoch = 0
    @State private var loadedOwnershipIssues: [String: String?] = [:]
    @State private var proposal: Proposal?
    @State private var pendingPhoto: PendingPhoto?
    @State private var saved: RepairResult?
    @State private var verified = false
    @State private var checkedIDs = Set<String>()
    @State private var displayed = Set<String>()
    @State private var saving = false
    @State private var loading = false
    @State private var error: String?
    @State private var message: String?
    @State private var page: CollectionPage?
    @State private var generation = 0

    private struct PendingPhoto: Identifiable {
        let id = UUID()
        let request: RepairRequest
        let source: String
        let generation: Int
    }

    private struct Proposal {
        let request: RepairRequest
        let preview: RepairPreview
        let handling: ImageHandling?
        let source: String
    }

    private let cleanup: CleanupReview?

    init(cardID: String?, kind: String?, cleanup: CleanupReview? = nil) {
        self.cleanup = cleanup
        _focus = State(initialValue: cardID)
        _kind = State(initialValue: kind)
    }

    private var matching: [String] {
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if term.isEmpty { return store.repairs(kind: kind).map(\.id) }
        return store.keptCards.filter {
            [$0.cardId, $0.player, $0.cardNumber, $0.batch].joined(separator: " ").localizedCaseInsensitiveContains(term)
        }.map(\.cardId)
    }

    private var activeReminder: AppStore.QualityReminder? {
        guard let detail, let reminder, store.qualityReminder(for: detail) == reminder else { return nil }
        return reminder
    }

    var body: some View {
        VStack(spacing: 0) {
            CollectionHeader(title: proposal == nil ? "Scan repair" : "Preview repair",
                             closeTitle: cleanup?.backTitle ?? "Done", saving: saving)
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 14) {
                        if let error {
                            NoticeBanner(text: error, tone: .alert)
                            Button("Reload") {
                                Task {
                                    await store.refresh()
                                    select(focus)
                                }
                            }.buttonStyle(.tonal)
                        }
                        if let message { NoticeBanner(text: message, tone: .accent) }
                        if let saved { finished(saved) }
                        else if let focus, let card = store.card(withId: focus),
                                let issue = store.activePositionConflictIssue(for: card) {
                            if cleanup == nil { navigation }
                            NoticeBanner(text: issue, tone: .warn)
                            let targetID = store.activePositionConflictTargetID(for: card) ?? focus
                            Button("Review feeder positions") { page = .rescan(.pair(targetID)) }.buttonStyle(.tonal)
                        } else if let proposal { preview(proposal) }
                        else if let pendingPhoto { confirmPhoto(pendingPhoto) }
                        else if focus != nil {
                            if cleanup == nil { navigation }
                            if let detail { comparison(detail, proxy: proxy) }
                        } else { list }
                        if loading { ProgressView("Checking scans…").frame(maxWidth: .infinity) }
                    }
                    .frame(maxWidth: 840).frame(maxWidth: .infinity).padding(16)
                    .disabled(saving)
                }
                .id(pendingPhoto?.id.uuidString ?? (proposal != nil ? "preview" : saved != nil ? "saved" : focus ?? "list"))
            }
            if saving {
                HStack {
                    ProgressView().controlSize(.small)
                    Text(saved != nil ? "Undoing change…" :
                            proposal == nil ? "Saving your review…" : "Reading scans and checking measurements…")
                        .font(.reading)
                }.padding()
            }
        }
        .background(AppColors.pageBackground)
        .interactiveDismissDisabled(saving)
        .task {
            if sequence.isEmpty { sequence = matching }
            if let focus, detail == nil { await load(focus) }
        }
        .sheet(item: $page, onDismiss: { if saved == nil, let focus { select(focus) } }) { $0 }
        .onChange(of: activeReminder) { oldValue, newValue in
            guard oldValue != newValue else { return }
            if newValue == nil {
                reminderFaces.reset()
                if !saving && store.connectionStatus.isOnline && reminder != nil {
                    reminder = nil
                }
            }
        }
        .onChange(of: store.collectionSource) { _, _ in dismiss() }
        #if os(macOS)
        .frame(minWidth: 680, idealWidth: 860, minHeight: 590, idealHeight: 840)
        #endif
    }

    @ViewBuilder private var list: some View {
        let ids = matching
        let reasons = Dictionary(uniqueKeysWithValues: (store.state.scanRepairs ?? []).map { ($0.id, $0.reason) })
        TextField("Find any original by name or card ID", text: $query).textFieldStyle(.roundedBorder)
        Text("Compare both sides, exchange scans within one load or replace one photo.")
            .font(.reading).foregroundStyle(AppColors.muted)
        if ids.isEmpty {
            ContentUnavailableView(query.isEmpty ? "No scans waiting" : "No matching cards",
                systemImage: query.isEmpty ? "checkmark.circle" : "magnifyingglass",
                description: Text(query.isEmpty ? "Search for a card to replace a single side." : "Try a box name or card ID."))
        } else {
            ForEach(ids, id: \.self) { id in
                if let card = store.card(withId: id) {
                    Button {
                        sequence = ids
                        select(id)
                    } label: {
                        HStack(spacing: 12) {
                            CachedCardImage(relativePath: card.frontFile, width: 180, version: store.imageVersions[id] ?? 0)
                                .frame(width: 46, height: 64).clipShape(RoundedRectangle(cornerRadius: 4))
                            VStack(alignment: .leading, spacing: 3) {
                                Text(card.player.isEmpty ? id : CardLogic.nice(card.player)).font(.heading)
                                let why = reasons[id] ?? "Compare or replace a scan"
                                Text(card.player.isEmpty ? why : "\(id) · \(why)").font(.note).foregroundStyle(AppColors.muted)
                            }.multilineTextAlignment(.leading)
                            Spacer()
                            Image(systemName: "chevron.right").foregroundStyle(AppColors.muted)
                        }.padding(12).panelSurface().contentShape(Rectangle())
                    }.buttonStyle(.plain)
                }
            }
        }
    }

    private var navigation: some View {
        HStack(spacing: 10) {
            Button("All scans") { kind = nil; select(nil) }
            Spacer()
            if let focus, let index = sequence.firstIndex(of: focus), sequence.count > 1 {
                Button { select(sequence[index - 1]) } label: { Image(systemName: "chevron.left") }
                    .accessibilityLabel("Previous card").disabled(index == 0)
                Text("\(index + 1) of \(sequence.count)").font(.note.monospacedDigit())
                Button { select(sequence[index + 1]) } label: { Image(systemName: "chevron.right") }
                    .accessibilityLabel("Next card").disabled(index + 1 >= sequence.count)
            }
        }.buttonStyle(.tonal)
    }

    @ViewBuilder private func comparison(_ detail: RepairDetail, proxy: ScrollViewProxy) -> some View {
        let current = detail.card
        let source = store.collectionSource, ticket = generation
        let liveReminder = activeReminder
        let liveVersion = store.imageVersions[current.id] ?? 0
        SectionCard(padding: 14) {
            HStack {
                Text(current.id).font(.heading)
                Spacer()
                Text(current.stackPosition.map { "\($0.title) in load" } ?? StackPosition.unverified)
                    .font(.note).foregroundStyle(AppColors.muted)
            }
            HStack(alignment: .top, spacing: 10) {
                ForEach(RepairSide.allCases, id: \.self) { side in
                    VStack(spacing: 9) {
                        RepairFaceView(
                            scan: current,
                            side: side,
                            height: 255,
                            showReadAs: true,
                            requireCurrent: true,
                            availability: { ready in
                                guard let bound = liveReminder,
                                      self.reminder == bound,
                                      store.qualityReminder(for: detail) == bound else {
                                    if !ready { reminderFaces.reset() }
                                    return
                                }
                                reminderFaces.show(bound, side: side, available: ready)
                            }
                        )
                        .id("\(reminderEpoch)|\(current.id)|\(current.version)|\(current.imageRevision ?? "")|\(liveVersion)|\(side.rawValue)")
                        if current.canReplace(side) {
                            ReplaceOneFace(side: side, hasPhoto: hasPhoto(current, side)) { data in
                                stage(RepairRequest(card: current, side: side, source: .replacement(data)),
                                      source: source, ticket: ticket)
                            } failed: { error = $0 }
                        }
                    }
                }
            }
            if let faces = current.sharedFaces ?? (current.needsSeparateImages ? store.sharedFaces(for: current.id) : nil) {
                Text(faces).font(.item.weight(.semibold)).textSelection(.enabled)
            }
            if current.pageDispute == true && detail.issues.isEmpty {
                NoticeBanner(text: "An original image may belong to more than one pair. Compare both sides and check the original files.", tone: .warn)
            }
            CaptureIssuesView(issues: detail.issues)
            if let liveReminder {
                let imagesReady = reminderFaces.canDismiss(liveReminder)
                Text(imagesReady
                     ? "Happy with the photos? Dismiss the quality reminder. Pairing and missing-side checks stay open."
                     : "Wait for all current scan photos to load before dismissing the quality reminder.")
                    .font(.note).foregroundStyle(AppColors.muted)
                Button("Dismiss quality reminder") { dismissReminder(liveReminder) }
                    .buttonStyle(.tonal)
                    .disabled(!imagesReady || !store.connectionStatus.isOnline || saving || loading)
            }
            if current.manual {
                Text("Your manually saved identity will be kept.").font(.note).foregroundStyle(AppColors.muted)
            }
            if !current.needsSeparateImages { reviewIdentity(current.id) }
        }.disabled(loading)
        if let plan = detail.suggestion, !current.needsSeparateImages,
           !plan.moves.contains(where: { $0.target.needsSeparateImages }) {
            SectionCard(tone: .accent, padding: 14) {
                Text(plan.title).font(.heading)
                Text(plan.reason).font(.reading)
                if !plan.moves.isEmpty {
                    if plan.missingID.isEmpty {
                        Button("Preview repair") {
                            request(RepairRequest(card: current, side: .back, source: .suggested(plan, photo: nil)))
                        }.buttonStyle(.primary)
                    } else {
                        Text("Photograph the back of \(plan.missingID) before previewing the shift.").font(.reading)
                        ReplaceOneFace(side: .back, hasPhoto: false) { bytes in
                            stage(RepairRequest(card: current, side: .back, source: .suggested(plan, photo: bytes)),
                                  source: source, ticket: ticket)
                        } failed: { error = $0 }
                    }
                }
            }.disabled(loading || !store.connectionStatus.isOnline)
        }
        if !detail.neighbors.isEmpty {
            HStack {
                Text("Nearby scans").font(.heading)
                Spacer()
                if !detail.previous.isEmpty {
                    Button("Earlier") { browse(detail.previous, proxy: proxy) }
                }
                if !detail.next.isEmpty {
                    Button("Later") { browse(detail.next, proxy: proxy) }
                }
            }.buttonStyle(.tonal).disabled(loading).id("nearby")
            Text("Compare names and numbers with both physical cards. Select an image to enlarge it.")
                .font(.reading).foregroundStyle(AppColors.muted)
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 330), spacing: 12, alignment: .top)], spacing: 14) {
                ForEach(detail.neighbors) { other in
                    SectionCard(padding: 12) {
                        Text(other.stackPosition.map { "\(other.id) · \($0.place)" } ?? other.id).font(.item.bold())
                        HStack(alignment: .top, spacing: 8) {
                            ForEach(RepairSide.allCases, id: \.self) { side in
                                RepairFaceView(scan: other, side: side, height: 155)
                            }
                        }
                        HStack(spacing: 8) {
                            ForEach(RepairSide.allCases, id: \.self) { side in
                                Button {
                                    request(RepairRequest(card: current, side: side, source: .exchange(other)))
                                } label: {
                                    Text("Exchange \(side.rawValue)s").frame(maxWidth: .infinity)
                                }
                                .disabled(current.needsSeparateImages || other.needsSeparateImages ||
                                          !hasPhoto(other, side) || !hasPhoto(current, side))
                            }
                        }.buttonStyle(.tonal).controlSize(.small)
                    }
                }
            }.disabled(loading)
        }
    }

    private func stage(_ request: RepairRequest, source: String, ticket: Int) {
        guard !loading, !saving, pendingPhoto == nil, proposal == nil, saved == nil,
              source == store.collectionSource, ticket == generation, request.card == detail?.card,
              canRepair(request) else { return }
        guard let target = request.photoDestination, !target.id.isEmpty, !target.version.isEmpty else {
            error = "The replacement destination is unclear. Reload the scans and check the missing side."
            return
        }
        error = nil
        pendingPhoto = PendingPhoto(request: request, source: source, generation: ticket)
    }

    @ViewBuilder private func confirmPhoto(_ pending: PendingPhoto) -> some View {
        let change = pending.request
        if let data = change.replacement, let receiver = change.photoDestination {
            let warning = receiver.protectedCards == nil
                ? "The server hasn’t confirmed protection for \(receiver.id). Check Image protection on that card first, then return to Scan repair. If protection can’t be confirmed, add the image separately as protected."
                : "Open \(receiver.id) and mark Image protection as Sleeve or holder first. Then return to Scan repair, or add the image separately as protected."
            ReplacementHandlingView(
                photo: data, title: "New \(change.side.rawValue) for \(receiver.id)", action: "Preview repair",
                protectedReason: receiver.protectedCards == true ? nil : warning,
                accept: { choice in
                    guard pendingPhoto?.id == pending.id, pending.source == store.collectionSource,
                          pending.generation == generation, change.acceptsPhoto(choice) else { return }
                    pendingPhoto = nil
                    request(change, handling: choice)
                }, cancel: { pendingPhoto = nil }
            )
        }
    }

    private func hasPhoto(_ scan: RepairScan, _ side: RepairSide) -> Bool {
        !scan.path(side, fallback: store.card(withId: scan.id)).isEmpty
    }

    @ViewBuilder private func preview(_ proposal: Proposal) -> some View {
        let exchange = proposal.request.scans.count > 1
        Button("Back to scans") {
            self.proposal = nil
            error = nil
            verified = false
            checkedIDs.removeAll()
        }.buttonStyle(.tonal)
        if let target = proposal.request.photoDestination, target.protectedCards == true {
            Text("\(target.id) stays protected. Automatic grading stays paused.")
                .font(.note).foregroundStyle(AppColors.muted)
        }
        if let plan = proposal.request.suggestion {
            // Keep checked pairs mounted when a long repair scrolls offscreen.
            VStack(alignment: .leading, spacing: 14) { suggestedPreview(proposal, plan: plan) }
        } else {
            manualPreview(proposal, exchange: exchange)
        }
    }

    @ViewBuilder private func suggestedPreview(_ proposal: Proposal, plan: RepairSuggestion) -> some View {
        Text(plan.title).font(.heading)
        Text(plan.reason).font(.reading)
        if !plan.displacedID.isEmpty {
            NoticeBanner(text: "The current back at \(plan.displacedID) will leave this load. Its original will be kept for Undo.", tone: .warn)
        }
        ForEach(plan.moves) { move in
            let donor = proposal.request.original(for: move.target, side: .back)
            let check = proposal.preview.checks.first { $0.id == move.id }
            ProposedBack(move: move, donor: donor, replacement: donor == nil ? proposal.preview.thumbnail : nil,
                         issues: check?.issues ?? [], checkedIDs: $checkedIDs)
        }
        Text("The originals are kept. New measurements and identity suggestions will be prepared together. Undo restores the entire group.")
            .font(.reading).foregroundStyle(AppColors.muted)
        HStack {
            Text("\(checkedIDs.count) of \(plan.moves.count) checked").font(.item.monospacedDigit())
            Spacer()
            Button("Save \(plan.moves.count) pairs") { save(proposal) }
                .buttonStyle(.primary)
                .disabled(checkedIDs != Set(plan.moves.map(\.id)) || !store.connectionStatus.isOnline || saving)
        }
    }

    private func readyForCheck(_ request: RepairRequest) -> Bool {
        request.scans.allSatisfy { target in
            RepairSide.allCases.allSatisfy { side in
                // An empty, unchanged face is legitimate when adding one image to a partial entry.
                guard let original = request.original(for: target, side: side) else {
                    return request.replacement != nil
                }
                if !hasPhoto(original, side) { return side != request.side }
                return displayed.contains(target.id + "/" + side.rawValue)
            }
        }
    }

    @ViewBuilder private func manualPreview(_ proposal: Proposal, exchange: Bool) -> some View {
        let request = proposal.request, result = proposal.preview
        Text("After the repair").font(.heading)
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 335), spacing: 12, alignment: .top)], spacing: 14) {
            ForEach(request.scans) { target in
                SectionCard(padding: 14) {
                    Text(target.id).font(.heading)
                    HStack(alignment: .top, spacing: 12) {
                        ForEach(RepairSide.allCases, id: \.self) { side in
                            let original = request.original(for: target, side: side)
                            RepairFaceView(scan: original ?? target, side: side, height: 212,
                                photo: original == nil ? result.thumbnail : nil,
                                caption: side != request.side ? "Unchanged" :
                                    original.map { "From \($0.id)" } ?? "Replacement",
                                highlighted: side == request.side, availability: { ready in
                                    let key = target.id + "/" + side.rawValue
                                    if ready { displayed.insert(key) }
                                    else { displayed.remove(key); verified = false }
                                })
                        }
                    }
                    if let check = result.checks.first(where: { $0.id == target.id }) {
                        CaptureIssuesView(issues: check.issues)
                    }
                    if target.manual { Text("Your manual identity and prices will be kept.").font(.note) }
                }
            }
        }
        Text("Only highlighted scans will change. We’ll remeasure the cards and prepare new identity suggestions. You can undo the repair in Activity.")
            .font(.reading).foregroundStyle(AppColors.muted).fixedSize(horizontal: false, vertical: true)
        Toggle(exchange ? "I checked both pairs against the physical cards." :
               "I checked the replacement against the physical card.", isOn: $verified)
            .font(.item.weight(.medium)).tint(AppColors.accent).disabled(!readyForCheck(request))
        Button(exchange ? "Exchange \(request.side.rawValue)s" : "Replace \(request.side.rawValue)") {
            save(proposal)
        }.buttonStyle(.primary).disabled(!verified || !readyForCheck(request) || !store.connectionStatus.isOnline || saving)
    }

    private func finished(_ result: RepairResult) -> some View {
        SectionCard(spacing: 16) {
            Label(result.reviewed == true ? "Quality reminder dismissed" : "Repaired scans saved",
                  systemImage: "checkmark.circle").font(.heading)
            Text(result.cardIDs.joined(separator: " · ")).font(.item)
            if !result.manual.isEmpty { Text("Manually entered identities were kept.").font(.reading) }
            if let quotes = result.quotes, !quotes.isEmpty {
                let estimates = result.cardIDs.compactMap { key in
                    quotes[key].flatMap(Double.init).map { "\(key) \(CardLogic.formatMoney($0))" }
                }
                Text("Local estimates · \(estimates.joined(separator: " · ")). Confirm the identities to count them in the library.")
                    .font(.reading).foregroundStyle(AppColors.muted)
            }
            if !result.needsRead.isEmpty {
                Text("A fresh read is still needed. Open Identify cards to read the new scans.").font(.reading)
            }
            ForEach(result.cardIDs, id: \.self) { id in
                reviewIdentity(id, multiple: result.cardIDs.count > 1)
            }
            HStack {
                Button("Check scans") { select(focus) }
                Button(result.reviewed == true ? "Undo dismissal" : "Undo repair") { undo(result) }
                    .disabled(!store.connectionStatus.isOnline)
            }.buttonStyle(.tonal)
            if let focus, let index = sequence.firstIndex(of: focus),
               let next = sequence.dropFirst(index + 1).first(where: { !result.cardIDs.contains($0) }) {
                Button("Next scan") { select(next) }.buttonStyle(.primary)
            }
        }
    }

    @ViewBuilder private func reviewIdentity(_ id: String, multiple: Bool = false) -> some View {
        if cleanup == nil, let item = store.state.identityQueue?.items.first(where: { $0.id == id }),
           item.sharedImage != true, store.sharedImageIssue(for: id) == nil {
            Button(multiple ? "Review \(id)" : "Review identity") {
                page = .identity(kind: item.status == .later ? "later" : nil, cardID: id)
            }.buttonStyle(.tonal(.accent))
        }
    }

    private func select(_ card: String?) {
        error = nil
        message = nil
        verified = false
        detail = nil
        loadedOwnershipIssues = [:]
        reminder = nil
        reminderFaces.reset()
        reminderEpoch += 1
        saved = nil
        proposal = nil
        pendingPhoto = nil
        focus = card
        generation += 1
        loading = false
        if let card { Task { await load(card) } }
    }

    private func browse(_ around: String, proxy: ScrollViewProxy) {
        guard let focus else { return }
        Task {
            await load(focus, around: around)
            if focus == self.focus { proxy.scrollTo("nearby", anchor: .top) }
        }
    }

    private func load(_ id: String, around: String? = nil) async {
        guard id == focus else { return }
        guard let client = store.client else { error = "Reconnect to load the scans."; return }
        let source = store.collectionSource
        generation += 1
        let ticket = generation
        loading = true
        defer { if ticket == generation { loading = false } }
        do {
            let data = try await store.loadRepairDetail(id, around: around, using: client)
            guard !Task.isCancelled, ticket == generation, source == store.collectionSource,
                  store.isCurrent(client), data.card.id == id else { return }
            var issues = [String: String?]()
            let scans = [data.card] + data.neighbors + (data.suggestion?.moves.map(\.target) ?? [])
            for scan in scans {
                issues[scan.id] = store.sharedImageIssue(for: scan.id)
            }
            loadedOwnershipIssues = issues
            let nextReminder = store.qualityReminder(for: data)
            if nextReminder != reminder {
                reminderFaces.reset()
                reminderEpoch += 1
            }
            reminder = nextReminder
            detail = data
            error = nil
        } catch {
            guard !Task.isCancelled, ticket == generation, source == store.collectionSource,
                  store.isCurrent(client) else { return }
            reminder = nil
            reminderFaces.reset()
            reminderEpoch += 1
            loadedOwnershipIssues = [:]
            detail = nil
            self.error = error.localizedDescription
        }
    }

    private func canRepair(_ request: RepairRequest) -> Bool {
        if let held = request.scans.first(where: { store.activePositionConflictIssue(for: $0.id) != nil }) {
            error = store.activePositionConflictIssue(for: held.id)
                ?? "Review the feeder positions for \(held.id) before changing any of these scans."
            return false
        }
        guard request.isPermitted else {
            error = "Restore separate images before changing these scans."
            return false
        }
        for scan in request.scans {
            let currentIssue = store.sharedImageIssue(for: scan.id)
            if let loadedIssue = loadedOwnershipIssues[scan.id] {
                if currentIssue != loadedIssue {
                    error = currentIssue ?? "Scan ownership changed. Reload these scans before repairing."
                    return false
                }
            } else if let currentIssue {
                error = currentIssue
                return false
            }
        }
        return true
    }

    private func request(_ request: RepairRequest, handling: ImageHandling? = nil) {
        guard let client = store.client, !loading, request.card.id == focus, canRepair(request),
              request.replacement == nil || request.acceptsPhoto(handling) else { return }
        let source = store.collectionSource
        error = nil
        message = nil
        verified = false
        checkedIDs.removeAll()
        displayed.removeAll()
        generation += 1
        let ticket = generation
        loading = true
        Task {
            defer { if ticket == generation { loading = false } }
            do {
                guard ticket == generation, source == store.collectionSource, store.isCurrent(client) else { return }
                let result = try await client.previewRepair(request)
                guard ticket == generation, source == store.collectionSource, store.isCurrent(client) else { return }
                if request.replacement != nil, result.thumbnail.flatMap({ PlatformImage(data: $0) }) == nil {
                    error = "The replacement photo could not be displayed. Choose it again to preview."
                    return
                }
                proposal = Proposal(request: request, preview: result, handling: handling, source: source)
            } catch {
                if ticket == generation { self.error = error.localizedDescription }
            }
        }
    }

    private func dismissReminder(_ review: AppStore.QualityReminder) {
        guard !saving, !loading, let detail, let client = store.client,
              reminder == review, store.qualityReminder(for: detail) == review,
              let approval = reminderFaces.approval(for: review) else { return }
        saving = true
        error = nil
        let source = store.collectionSource
        let ticket = generation
        Task {
            defer { saving = false }
            do {
                guard ticket == generation, store.isCurrent(client),
                      self.reminder == review,
                      let currentDetail = self.detail, store.qualityReminder(for: currentDetail) == review,
                      reminderFaces.canDismiss(review) else { return }
                let result = try await store.dismissQualityReminder(approval)
                guard ticket == generation, store.isCurrent(client), source == store.collectionSource else { return }
                await store.refresh()
                guard ticket == generation, store.isCurrent(client), source == store.collectionSource else { return }
                finish(result)
            } catch {
                if ticket == generation, store.isCurrent(client) { self.error = error.localizedDescription }
            }
        }
    }

    private func save(_ proposal: Proposal) {
        let checked = checkedIDs
        let allowed = proposal.request.suggestion == nil ? verified && readyForCheck(proposal.request) :
            checked == Set(proposal.request.scans.map(\.id))
        guard allowed, !saving, proposal.source == store.collectionSource,
              proposal.request.replacement == nil || proposal.request.acceptsPhoto(proposal.handling) else { return }
        saving = true
        error = nil
        Task {
            defer { saving = false }
            do {
                guard proposal.source == store.collectionSource, canRepair(proposal.request) else { return }
                let result = try await store.repairScans(proposal.request, preview: proposal.preview,
                                                         verified: true, checkedIDs: checked)
                self.proposal = nil
                finish(result)
            } catch { self.error = error.localizedDescription }
        }
    }

    private func finish(_ result: RepairResult) {
        guard let cleanup else { saved = result; return }
        let note = result.reviewed == true ? "Reminder dismissed." :
            result.needsRead.isEmpty ? "Scans saved and remeasured." : "Scans saved. Check the new scans in Identify cards."
        cleanup.complete(note, result.activityID)
    }

    private func undo(_ result: RepairResult) {
        guard !saving else { return }
        saving = true
        error = nil
        Task {
            defer { saving = false }
            do {
                try await store.undoChange(result.activityID)
                select(focus)
                message = result.reviewed == true ? "Photo reminder restored." :
                    "Repair undone. Original scans and details restored."
            } catch { self.error = error.localizedDescription }
        }
    }
}

struct RepairFaceView: View {
    @EnvironmentObject private var store: AppStore
    let scan: RepairScan
    let side: RepairSide
    let height: CGFloat
    var photo: Data?
    var caption: String?
    var highlighted = false
    var showReadAs = false
    var labeledAbove = false
    var requireCurrent = true
    var availability: ((Bool) -> Void)?
    @State private var zoom = false
    private var liveCard: Card? {
        store.card(withId: scan.id)
    }
    private var path: String {
        scan.path(side, fallback: liveCard)
    }
    private var version: Int {
        store.imageVersions[scan.id] ?? 0
    }
    private var imageIdentity: String {
        "\(path)|\(scan.version)|\(scan.imageRevision ?? "")|\(liveCard?.editVersion ?? "")|\(liveCard?.scannedAt ?? "")|\(version)"
    }
    private var angle: Int { photo == nil ? (side == .front ? scan.frontRotation : scan.backRotation) : 0 }
    private var label: String { side == .front ? "Front" : "Back" }
    private var name: String {
        if photo != nil { return "New photo" }
        let value = CardLogic.nice(side == .front ? scan.frontName : scan.backName)
        return showReadAs && !value.isEmpty ? "Read as \(value)" : value
    }

    var body: some View {
        VStack(spacing: 6) {
            Button { zoom = true } label: {
                GeometryReader { area in
                    let sideways = angle % 180 != 0
                    picture.frame(width: sideways ? area.size.height : area.size.width,
                                  height: sideways ? area.size.width : area.size.height)
                        .rotationEffect(.degrees(Double(angle)))
                        .position(x: area.size.width / 2, y: area.size.height / 2)
                }
                .frame(maxWidth: .infinity).frame(height: height)
                .background(AppColors.raisedBackground).clipShape(RoundedRectangle(cornerRadius: 9))
                .overlay { if highlighted { RoundedRectangle(cornerRadius: 9).stroke(AppColors.accent, lineWidth: 3) } }
            }.buttonStyle(.plain).accessibilityLabel("Enlarge \(label) of \(scan.id)")
                .disabled(path.isEmpty && photo == nil)
            if !labeledAbove { Text(label).font(.note.bold()) }
            if !name.isEmpty { Text(name).font(.note).foregroundStyle(AppColors.muted).multilineTextAlignment(.center) }
            if let caption { Text(caption).font(.note).foregroundStyle(highlighted ? AppColors.accent : AppColors.muted) }
        }
        .sheet(isPresented: $zoom) {
            if photo != nil {
                VStack {
                    CollectionHeader(title: "Replacement \(side.rawValue)")
                    picture.padding()
                }
                #if os(macOS)
                .frame(minWidth: 500, minHeight: 620)
                #endif
            } else {
                ZoomableImageSheet(relativePath: path, title: "\(label) · \(scan.id)",
                    version: version, geometry: nil, initialShowOverlay: false, rotation: angle,
                    requireCurrent: requireCurrent)
            }
        }
    }

    @ViewBuilder private var picture: some View {
        if let photo, let image = PlatformImage(data: photo) {
            #if os(macOS)
            Image(nsImage: image).resizable().scaledToFit()
            #else
            Image(uiImage: image).resizable().scaledToFit()
            #endif
        } else if path.isEmpty {
            Text("No \(side.rawValue)").font(.note).foregroundStyle(AppColors.muted)
        } else {
            CachedCardImage(relativePath: path, width: labeledAbove ? 520 : (height < 180 ? 360 : 960),
                            version: version, requireCurrent: requireCurrent, onAvailability: availability)
                .id(imageIdentity)
        }
    }
}

struct ReplaceOneFace: View {
    let side: RepairSide
    let hasPhoto: Bool
    let receive: (Data) -> Void
    let failed: (String) -> Void
    @State private var choosing = false
    #if os(iOS)
    @State private var photo: PhotosPickerItem?
    @State private var camera = false
    #endif

    var body: some View {
        let label = (hasPhoto ? "Replace " : "Add ") + side.rawValue
        #if os(iOS)
        Menu {
            Button("Photograph \(side.rawValue)", systemImage: "camera") { camera = true }
            Button("Choose photo", systemImage: "photo") { choosing = true }
        } label: { Text(label) }
        .buttonStyle(.tonal)
        .photosPicker(isPresented: $choosing, selection: $photo, matching: .images)
        .onChange(of: photo) { _, item in
            guard let item else { return }
            Task {
                defer { photo = nil }
                let data = try? await item.loadTransferable(type: Data.self)
                let normalized = await Task.detached { data.flatMap(CardPhoto.jpeg) }.value
                guard let bytes = normalized else {
                    failed("Couldn’t open this photo. Choose another.")
                    return
                }
                receive(bytes)
            }
        }
        .fullScreenCover(isPresented: $camera) {
            GuidedPhotoCamera(side: side) { _, bytes in receive(bytes) }
        }
        #else
        Button(label) { choosing = true }.buttonStyle(.tonal)
            .fileImporter(isPresented: $choosing, allowedContentTypes: [.image]) { result in
                switch result {
                case .failure(let error): failed(error.localizedDescription)
                case .success(let url):
                    Task {
                        let data = await Task.detached(priority: .userInitiated) {
                            let scoped = url.startAccessingSecurityScopedResource()
                            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
                            return ScanFolder.jpegData(from: url)
                        }.value
                        if let data { receive(data) }
                        else { failed("Couldn’t read this photo. Choose another.") }
                    }
                }
            }
        #endif
    }
}

/// The check belongs to one displayed destination, even when a back comes from several positions away.
private struct ProposedBack: View {
    let move: RepairSuggestion.Move
    let donor: RepairScan?
    let replacement: Data?
    let issues: [CaptureIssue]
    @Binding var checkedIDs: Set<String>
    @State private var frontVisible = false
    @State private var beforeVisible = false
    @State private var afterVisible = false

    private var visible: Bool {
        frontVisible && (move.target.backFile?.isEmpty == true || beforeVisible)
            && (afterVisible || replacement.flatMap { PlatformImage(data: $0) } != nil)
    }

    var body: some View {
        SectionCard(padding: 12) {
            Text("\(CardLogic.nice(move.player)) · \(move.id)").font(.heading)
            let raw = Double(move.ungraded).map { " · \(CardLogic.formatMoney($0)) raw" } ?? ""
            Text("\(move.year) \(CardLogic.nice(move.brand)) · \(move.reason)\(raw)").font(.note)
                .foregroundStyle(AppColors.muted)
            HStack(alignment: .top, spacing: 8) {
                face("Front", scan: move.target, side: .front, available: $frontVisible)
                face("Current back", scan: move.target, side: .back, available: $beforeVisible)
                face("Proposed back", scan: donor ?? move.target, side: .back, available: $afterVisible, changed: true)
            }
            CaptureIssuesView(issues: issues)
            Toggle("I checked both sides of \(move.id) in hand.", isOn: Binding(
                get: { checkedIDs.contains(move.id) },
                set: { value in
                    if value { checkedIDs.insert(move.id) } else { checkedIDs.remove(move.id) }
                }
            )).font(.item.weight(.medium)).tint(AppColors.accent).disabled(!visible)
        }
        .onChange(of: visible) { _, ready in
            if !ready { checkedIDs.remove(move.id) }
        }
    }

    private func face(_ title: String, scan: RepairScan, side: RepairSide, available: Binding<Bool>,
                      changed: Bool = false) -> some View {
        VStack(spacing: 8) {
            Text(title).font(.note.weight(.semibold)).multilineTextAlignment(.center).lineLimit(2, reservesSpace: true)
            RepairFaceView(scan: scan, side: side, height: 178, photo: changed ? replacement : nil,
                           caption: changed ? donor.map { "From \($0.id)" } ?? "Replacement" : nil,
                           highlighted: changed, labeledAbove: true, availability: { available.wrappedValue = $0 })
        }.frame(maxWidth: .infinity)
    }
}

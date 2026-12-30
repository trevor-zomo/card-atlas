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

    private struct DetailKey: Equatable {
        let source: String
        let clientID: UUID?
        let online: Bool
        let item: ReviewItem
        let card: Card
        let identity: IdentityItem?
        let imageVersion: Int
        let sharedIssue: String?
        let positionIssue: String?
        let hasVerifyHold: Bool
        let pendingReadIssue: String?
        let reloadAttempt: Int
    }

    private struct LoadedEvidence {
        let detail: IdentityDetail
        let key: DetailKey
        let quick: AppStore.QuickIdentityConfirmation?
    }

    private struct EvidenceFailure: Equatable {
        let key: DetailKey
        let message: String
    }

    @State private var loadedEvidence: LoadedEvidence?
    @State private var quickFaces = AppStore.QuickIdentityConfirmation.Faces()
    @State private var chosen = ""
    @State private var evidenceFailure: EvidenceFailure?
    @State private var reloadAttempt = 0

    #if os(macOS)
    static let evidenceHeight: CGFloat = 326
    #else
    static let evidenceHeight: CGFloat = 220
    #endif

    private var identity: IdentityItem? { store.state.identityQueue?.items.first { $0.id == item.id } }
    private var sharedIssue: String? { store.sharedImageIssue(for: card) }
    private var positionIssue: String? { store.activePositionConflictIssue(for: card) }
    private var linkedPositionIssue: String? { card.hasPositionConflict ? nil : positionIssue }
    private var hasVerifyHold: Bool { store.hasVerifyHold(for: card) }
    private var pendingReadIssue: String? { store.pendingReadIssue(for: card.id) }

    private var detailKey: DetailKey {
        DetailKey(
            source: store.collectionSource,
            clientID: store.currentClientID,
            online: store.connectionStatus.isOnline,
            item: item,
            card: card,
            identity: identity,
            imageVersion: store.imageVersions[card.id] ?? 0,
            sharedIssue: sharedIssue,
            positionIssue: positionIssue,
            hasVerifyHold: hasVerifyHold,
            pendingReadIssue: pendingReadIssue,
            reloadAttempt: reloadAttempt
        )
    }

    private var currentDetail: IdentityDetail? {
        guard let loadedEvidence, loadedEvidence.key == detailKey else { return nil }
        return loadedEvidence.detail
    }

    private var currentEvidenceError: String? {
        guard let evidenceFailure, evidenceFailure.key == detailKey else { return nil }
        return evidenceFailure.message
    }

    private var shared: Bool {
        item.needsSeparateImages || card.hasSharedImage || sharedIssue != nil
            || identity?.sharedImage == true || identity?.pageDispute == true
            || currentDetail?.item.sharedImage == true || currentDetail?.item.pageDispute == true
    }
    private var match: RescanItem? { store.state.rescanCenter?.first { $0.id == item.id && $0.kind == .match } }
    private var comparing: Bool { item.kind == "duplicate" || item.kind == "match" }

    private var requiresCurrentPair: Bool {
        item.kind == "suggested" && !shared && positionIssue == nil && !hasVerifyHold
            && pendingReadIssue == nil && store.connectionStatus.isOnline
    }

    private var mediaBinding: AppStore.QuickIdentityConfirmation.MediaBinding? {
        guard requiresCurrentPair else { return nil }
        return store.quickMediaBinding(for: card)
    }

    private var pairIdentity: String {
        if let boundMedia = mediaBinding, requiresCurrentPair {
            return "live|\(boundMedia.cardID)|\(boundMedia.source)|\(boundMedia.clientID.uuidString)|\(boundMedia.frontFile)|\(boundMedia.backFile)|\(boundMedia.scannedAt)|\(boundMedia.imageRevision)|\(boundMedia.imageVersion)|\(boundMedia.editVersion ?? "")|\(reloadAttempt)"
        }
        return "fallback|\(card.id)|\(card.frontFile)|\(card.backFile)|\(store.imageVersions[card.id] ?? 0)"
    }

    private var activeQuick: AppStore.QuickIdentityConfirmation? {
        guard !shared,
              let loadedEvidence, loadedEvidence.key == detailKey,
              let captured = loadedEvidence.quick,
              let live = store.quickIdentityConfirmation(
                  for: item, displayedCard: card, detail: loadedEvidence.detail, loadedMedia: captured.media
              ),
              live == captured else { return nil }
        return live
    }

    private var choices: [Card] {
        guard let match else { return earlier.map { [$0] } ?? [] }
        let ids = [match.targetID] + match.candidates.filter { $0 != match.targetID }
        return ids.filter { !$0.isEmpty }.compactMap { store.card(withId: $0) }
    }

    private var original: Card? { choices.first(where: { $0.id == chosen }) ?? choices.first }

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
                    if let issue = card.positionIssue {
                        NoticeBanner(text: issue, tone: .warn)
                        CatalogPair(card: card)
                        Button("Review feeder positions") { presented = .rescan(.pair(card.id)) }.buttonStyle(.tonal)
                    } else if comparing { comparison }
                    else { evidence }
                }.frame(maxWidth: 690).frame(maxWidth: .infinity).padding(16)
            }
            CollectionFeedback(save: save)
            if store.connectionStatus.isOnline && !card.hasPositionConflict {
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
        .task(id: detailKey) { await loadDetail(for: detailKey) }
        .onChange(of: mediaBinding) { oldValue, newValue in
            if oldValue != newValue { quickFaces.reset() }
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
        if !shared, linkedPositionIssue == nil, pendingReadIssue == nil, !hasVerifyHold,
           let clue = currentDetail?.quick ?? currentDetail?.clue {
            VStack(alignment: .leading, spacing: 4) {
                Text(activeQuick != nil ? "Checklist match" : "Compare with the checklist")
                    .font(.note).foregroundStyle(AppColors.muted)
                Text("\(CardLogic.nice(clue.player)) · \(clue.setAndNumber)").font(.item.bold())
            }.frame(maxWidth: .infinity, alignment: .leading).padding(12)
                .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 12))
        }
        let boundMedia = mediaBinding
        let requireCurrent = requiresCurrentPair && boundMedia != nil
        CatalogPair(card: card, detail: currentDetail, height: Self.evidenceHeight,
                    requireCurrent: requireCurrent) { side, available in
            guard let boundMedia, requireCurrent,
                  requiresCurrentPair, store.quickMediaBinding(for: card) == boundMedia else {
                if !available { quickFaces.reset() }
                return
            }
            quickFaces.show(boundMedia, side: side, available: available)
        }
        .id(pairIdentity)
        if shared {
            if let faces = item.sharedFaces ?? card.sharedFaces ?? currentDetail?.sharedFaces ?? store.sharedFaces(for: card.id) {
                Text(faces).font(.item.weight(.semibold)).textSelection(.enabled)
            }
            NoticeBanner(text: identity?.imageHoldMessage ?? sharedIssue ??
                (item.pageDispute == true ? "An original image may belong to more than one pair. Compare both sides and check the original files." :
                 "Restore separate images before checking the identity or grade."), tone: .warn)
        } else if let linkedPositionIssue {
            NoticeBanner(text: linkedPositionIssue, tone: .warn)
            Button("Review feeder positions") {
                presented = .rescan(.pair(store.activePositionConflictTargetID(for: card) ?? card.id))
            }.buttonStyle(.tonal)
        } else if let pendingReadIssue {
            NoticeBanner(text: pendingReadIssue, tone: .warn)
        } else if let error = currentEvidenceError {
            NoticeBanner(text: error, tone: .warn)
            Button("Reload evidence") {
                Task {
                    let before = detailKey
                    await store.refresh()
                    if detailKey == before { reloadAttempt += 1 }
                }
            }.buttonStyle(.tonal)
        } else if let warning = currentDetail?.warning, !warning.isEmpty {
            Text(warning).font(.reading.weight(.medium))
        } else if hasVerifyHold {
            NoticeBanner(text: "Compare both faces before confirming this identity.", tone: .warn)
        } else if let activeQuick, !quickFaces.canConfirm(activeQuick) {
            Text("Both current scan images must load before confirming. Open Check details to inspect this card manually.")
                .font(.reading)
            Button("Reload scans") {
                quickFaces.reset()
                reloadAttempt += 1
            }.buttonStyle(.tonal)
        } else {
            Text(activeQuick != nil ? "The printed name and number match the local checklist." : FeederReview.displayAdvice(item.reason))
                .font(.reading)
        }
        if !shared, item.kind == "pair" {
            Text("Check that both sides belong to this physical card before confirming.")
                .font(.note).foregroundStyle(AppColors.muted)
        }
        if item.kind == "rescan", let active = store.state.rescanSession?.current, active.cardID != item.id {
            Text("Finish the rescan for \(active.cardID) first.").font(.note).foregroundStyle(AppColors.muted)
        }
    }

    @ViewBuilder private var comparison: some View {
        let macOutcome = item.kind == "match"
            ? store.visibleDirectedMacReadOutcome(scanID: card.id, originalID: original?.id)
            : nil
        let macBlocking = macOutcome.map { $0.needsReconciliation || $0.kind == .running } == true
        let hasUnsavedPair = store.hasUnsavedPairReview(for: card.id)
        let pendingRead = (hasUnsavedPair || macBlocking)
            ? nil
            : (store.pendingReadIssue(for: card.id)
               ?? (item.kind != "match" ? original.flatMap { store.pendingReadIssue(for: $0.id) } : nil))
        Text(item.title).font(.title2.bold())
        Text(FeederReview.displayAdvice(match?.reason ?? item.reason)).font(.reading)
        if let macOutcome {
            if macOutcome.kind == .running {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text(macOutcome.message).font(.note).foregroundStyle(AppColors.muted)
                    if let job = macOutcome.job, job.isRunning && job.cancellable {
                        Spacer()
                        Button("Stop") {
                            Task { await store.cancelJob(in: .work, matching: job) }
                        }.buttonStyle(.tonal)
                    }
                }
            } else {
                VStack(alignment: .leading, spacing: 8) {
                    NoticeBanner(text: macOutcome.message, tone: macOutcome.kind == .failed ? .alert : .warn)
                    if !macOutcome.detail.isEmpty {
                        Text(macOutcome.detail).font(.note).foregroundStyle(AppColors.muted)
                    }
                    if macOutcome.needsReconciliation {
                        Button("Check Jobs & refresh") {
                            Task { _ = await store.reconcileMacRescanRead(target: macOutcome.target) }
                        }
                        .buttonStyle(.tonal)
                        .disabled(save.busy || store.isReadingOnDevice)
                    }
                }
            }
        }
        if hasUnsavedPair {
            VStack(alignment: .leading, spacing: 8) {
                NoticeBanner(text: "Pair review not saved for \(card.id). Refresh and check both scans before continuing.", tone: .warn)
                FlowLayout(spacing: 8) {
                    Button("Refresh") { Task { await store.refresh() } }
                        .buttonStyle(.tonal)
                        .disabled(save.busy || store.readingSavedIdentities)
                    Button("Retry review from saved images") {
                        Task { await store.retryPairReview(card.id) }
                    }
                    .buttonStyle(.tonal)
                    .disabled(save.busy || store.isReadingOnDevice || store.isWorkLaneBusy
                              || store.deviceReadingCardIds.contains(card.id))
                }
            }
        } else if let pendingRead {
            NoticeBanner(text: pendingRead, tone: .warn)
        }
        let available = choices
        if available.count > 1 {
            Picker("Earlier copy", selection: Binding(get: { original?.id ?? "" }, set: { chosen = $0 })) {
                ForEach(available) { other in Text("\(other.copyLabel) · \(other.id)").tag(other.id) }
            }.pickerStyle(.menu).disabled(save.busy)
        }
        if let original {
            InboxComparison(earlier: original, scan: card) { approval in
                decide(other: original, approval: approval)
            }.disabled(save.busy)
        } else {
            if let issue = store.sharedImageIssue(for: item.id) {
                NoticeBanner(text: issue, tone: .warn)
            }
            CatalogPair(card: card)
            Text("No matching original is available. Check the card details.").font(.reading)
        }
    }

    @ViewBuilder private var actions: some View {
        if comparing {
            if let original, store.reviewableIdentity(for: original.id) != nil {
                Button("Verify earlier card") { editor = InboxEditor(id: original.id) }.buttonStyle(.primary)
            } else {
                Button("Check details") { presented = .card(item.id, [item.id]) }.buttonStyle(.tonal)
            }
            let separateBlocked = save.busy || store.readingSavedIdentities
                || store.positionConflictIssue(for: card) != nil
                || original.flatMap { store.positionConflictIssue(for: $0) } != nil
                || store.pendingReadIssue(for: card.id) != nil
                || (item.kind != "match" && (original == nil || original.flatMap { store.pendingReadIssue(for: $0.id) } != nil))
            Button("Separate copy") { decide(other: original, approval: nil) }.buttonStyle(.tonal(.accent))
                .disabled(separateBlocked)
        } else if shared {
            if card.canRepairScans {
                Button("Compare and repair") { editor = InboxEditor(id: item.id, repairKind: "pair") }
                    .buttonStyle(.primary)
            } else {
                Button("Check details") { presented = .card(item.id, [item.id]) }.buttonStyle(.tonal)
            }
        } else if item.kind == "rescan" {
            if card.gradeReview?.action == "verify" || !store.canPrepareRescan(card) {
                if card.canRepairScans {
                    Button("Compare and repair") { editor = InboxEditor(id: item.id, repairKind: "pair") }
                        .buttonStyle(.primary)
                } else {
                    Button("Check details") { presented = .card(item.id, [item.id]) }.buttonStyle(.tonal)
                }
            } else {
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
            }
        } else {
            if ["pair", "quality", "missing"].contains(item.kind) {
                Button(item.kind == "pair" ? "Compare and repair" : "Check scans") {
                    editor = InboxEditor(id: item.id, repairKind: item.kind)
                }.buttonStyle(.primary)
            } else if hasVerifyHold && card.canRepairScans {
                Button("Compare and repair") {
                    editor = InboxEditor(id: item.id, repairKind: "pair")
                }.buttonStyle(.tonal)
            }
            if let activeQuick {
                let approval = quickFaces.approval(for: activeQuick)
                Button("Confirm \(CardLogic.nice(activeQuick.fields.player))") {
                    guard let approval,
                          loadedEvidence?.key == detailKey,
                          loadedEvidence?.quick == activeQuick else {
                        save.problem = "The card or images changed. Check both images again."
                        return
                    }
                    save.perform(store) { client in
                        guard store.isCurrent(client),
                              loadedEvidence?.key == detailKey,
                              loadedEvidence?.quick == activeQuick,
                              quickFaces.canConfirm(activeQuick) else {
                            throw APIError.httpError(409, "The card changed. Check both images again.")
                        }
                        let reply = try await store.confirmQuickIdentity(approval, using: client)
                        let price = Double(reply.price).map(CardLogic.formatMoney) ?? "No local price"
                        return ("\(CardLogic.nice(activeQuick.fields.player)) confirmed · \(price)", reply.activityID)
                    }
                }.buttonStyle(.primary).disabled(approval == nil || save.busy)
            }
            if identity != nil {
                Button(item.kind == "pair" ? "Verify identity" : "Check details") { editor = InboxEditor(id: item.id) }
                    .buttonStyle(activeQuick != nil || item.kind == "pair" ? .tonal : .primary)
            }
        }
    }

    private func loadDetail(for key: DetailKey) async {
        loadedEvidence = nil
        evidenceFailure = nil
        guard !key.card.hasPositionConflict, key.item.kind != "duplicate", key.item.kind != "match",
              let identity = key.identity, key.online, let client = store.client, store.isCurrent(client),
              key.clientID == store.currentClientID else { return }
        guard key == detailKey else { return }
        let requestedMedia = mediaBinding
        do {
            let result = try await client.identityDetail(key.item.id)
            guard !Task.isCancelled, store.isCurrent(client), detailKey == key,
                  store.card(withId: key.item.id) == key.card else { return }
            guard result.item.id == key.item.id, identity.matchesDetail(result.item) else {
                if result.item.id == key.item.id,
                   result.item.sharedImage == true || result.item.pageDispute == true {
                    loadedEvidence = LoadedEvidence(detail: result, key: key, quick: nil)
                }
                evidenceFailure = EvidenceFailure(
                    key: key,
                    message: "This reading changed. Reload before checking the identity."
                )
                return
            }
            let quick = store.quickIdentityConfirmation(
                for: key.item, displayedCard: key.card, detail: result, loadedMedia: requestedMedia
            )
            loadedEvidence = LoadedEvidence(detail: result, key: key, quick: quick)
        } catch {
            if !Task.isCancelled, store.isCurrent(client), detailKey == key {
                evidenceFailure = EvidenceFailure(key: key, message: error.localizedDescription)
            }
        }
    }

    private func decide(other: Card?, approval: CopyReview.Approval?) {
        if item.kind != "match" {
            if let other { save.decideCopy(card, earlier: other, in: store, approval: approval) }
            return
        }
        if let issue = store.pendingReadIssue(for: card.id) {
            save.problem = issue
            return
        }
        save.perform(store) { client in
            guard store.isCurrent(client), store.card(withId: card.id) == card,
                  approval == nil || original == approval?.review.earlier else {
                throw APIError.httpError(409, "Check the current match again before saving.")
            }
            let result = try await store.resolveRescan(card, approval: approval, using: client)
            return (result.linked ? "Scans linked. Check measurement history for proposed changes." :
                        result.separateMessage, result.activityID)
        }
    }
}

extension CollectionSave {
    func decideCopy(_ scan: Card, earlier: Card, in store: AppStore, approval: CopyReview.Approval?) {
        if let issue = store.positionConflictIssue(for: scan) ?? store.positionConflictIssue(for: earlier)
            ?? store.pendingReadIssue(for: scan.id) ?? store.pendingReadIssue(for: earlier.id) {
            problem = issue
            return
        }
        guard let pair = store.copyReview(scan, earlier: earlier), approval == nil || approval?.review == pair else {
            problem = "These scans changed. Review both cards again before saving."
            return
        }
        perform(store) { client in
            if let issue = store.pendingReadIssue(for: scan.id) ?? store.pendingReadIssue(for: earlier.id) {
                throw APIError.httpError(409, issue)
            }
            try store.checkCopyReview(pair, using: client)
            let reply = try await client.compareDuplicate(scan, with: earlier, sameCopy: approval != nil,
                                                          approval: approval)
            let message = (reply.toConfirm ?? 0) > 0 ? "Choose the original in Rescan Center to finish." :
                approval == nil ? "Kept as a separate copy." :
                "Linked to \(earlier.id). Check measurement history for proposed changes."
            return (message, reply.activityID)
        }
    }
}

/// Shared by the card, inbox, in-hand review and Rescan Center. Never select an original by file similarity.
struct InboxComparison: View {
    @EnvironmentObject private var store: AppStore
    let earlier, scan: Card
    let confirm: (CopyReview.Approval) -> Void

    var body: some View {
        if let notice = scan.repeatedFileNotice { NoticeBanner(text: notice, tone: .warn) }
        if let review = store.copyReview(scan, earlier: earlier) {
            CopyComparison(review: review, confirm: confirm).id(review)
        } else {
            if let issue = store.sharedImageIssue(for: scan.id) ?? store.sharedImageIssue(for: earlier.id) {
                NoticeBanner(text: issue, tone: .warn)
            }
            Text("Earlier card · \(earlier.id)").font(.item.bold())
            CatalogPair(card: earlier)
            Text("New scan · \(scan.id)").font(.item.bold())
            CatalogPair(card: scan)
            Text("Reconnect and refresh before deciding.").font(.note).foregroundStyle(AppColors.muted)
        }
    }
}

private struct CopyComparison: View {
    @EnvironmentObject private var store: AppStore
    let review: CopyReview
    let confirm: (CopyReview.Approval) -> Void
    @State private var faces = CopyReview.Faces()
    @State private var turns: [String: Int] = [:]
    @State private var verified: CopyReview?
    @State private var proposed: CopyReview?

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Compare wear, edges and print marks. Identical artwork can belong to different copies.")
                .font(.reading)
            HStack(alignment: .top, spacing: 12) {
                heading(review.earlier, title: "Earlier card")
                heading(review.scan, title: "New scan")
            }
            ForEach(RepairSide.allCases, id: \.self) { side in
                Text(side == .front ? "Fronts" : "Backs").font(.item.bold())
                HStack(alignment: .top, spacing: 12) {
                    face(review.earlier, side: side)
                    face(review.scan, side: side)
                }
            }
            if let issue = review.linkIssue {
                NoticeBanner(text: issue, tone: .warn)
            } else if !faces.canConfirm(review) {
                Text("All four images must load before linking. Check the scans or keep separate copies.")
                    .font(.note).foregroundStyle(AppColors.muted)
            } else {
                Toggle("I checked both sides and tracked this exact physical card through both scans.",
                       isOn: Binding(get: { verified == review }, set: { verified = $0 ? review : nil }))
                    .font(.reading)
                Text("If unsure, keep separate copies.").font(.note).foregroundStyle(AppColors.muted)
                Button("Link as rescan…") { proposed = review }.buttonStyle(.tonal(.accent))
                    .disabled(verified != review)
            }
        }
        .confirmationDialog("Same physical card?", isPresented: Binding(
            get: { proposed != nil }, set: { if !$0 { proposed = nil } }
        ), titleVisibility: .visible, presenting: proposed) { pair in
            Button("Confirm rescan") {
                guard store.copyReview(pair.scan, earlier: pair.earlier) == pair,
                      let approval = faces.confirm(pair, physicallyVerified: verified == pair) else {
                    store.showToast("These scans changed. Review both cards again before linking.")
                    return
                }
                verified = nil
                confirm(approval)
            }
            Button("Cancel", role: .cancel) {}
        } message: { pair in
            Text("Confirm \(pair.scan.id) is another scan of \(pair.earlier.id). Both scans stay saved. Only \(pair.earlier.id) will count toward the collection.")
        }
    }

    private func heading(_ card: Card, title: String) -> some View {
        VStack(spacing: 5) {
            Text(title).font(.item.bold())
            Text(card.rescanTitle).font(.note)
            Text(card.id).font(.note.bold()).textSelection(.enabled)
            if let location = card.location { Text(location.title).font(.note) }
            Text(store.scanSummary(for: card)).font(.note).foregroundStyle(AppColors.muted)
        }.multilineTextAlignment(.center).frame(maxWidth: .infinity)
    }

    private func face(_ card: Card, side: RepairSide) -> some View {
        let key = card.id + side.rawValue
        return VStack(spacing: 6) {
            CatalogFace(card: card, side: side, angle: turns[key] ?? 0,
                        height: InboxCardView.evidenceHeight, requireCurrent: true) {
                if !$0 { verified = nil; proposed = nil }
                faces.show(review, cardID: card.id, side: side, available: $0)
            }
            Button("Rotate view") { turns[key] = ((turns[key] ?? 0) + 90) % 360 }
                .buttonStyle(.tonal).controlSize(.small)
                .accessibilityLabel("Rotate \(side.rawValue) of \(card.id)")
        }.frame(maxWidth: .infinity)
    }
}

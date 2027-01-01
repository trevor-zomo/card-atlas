import CardGradingKit
import SwiftUI

/// Limit a guided editor to the displayed card and keep Undo available when the next card appears.
struct CleanupReview {
    let cardID: String
    var backTitle = "Back to cleanup"
    let complete: (String, String?) -> Void
}

struct CleanupView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    private enum Editor: Identifiable {
        case identity(String), repair(String), rescan
        var id: String {
            switch self {
            case .identity(let id): "identity-" + id
            case .repair(let id): "repair-" + id
            case .rescan: "rescan"
            }
        }
    }

    @State private var editor: Editor?
    @State private var busy = false
    @State private var problem: String?
    @State private var notice: String?
    @State private var receipt: String?

    var body: some View {
        VStack(spacing: 0) {
            let pass = store.state.home?.cleanup
            CollectionHeader(title: "Guided cleanup", closeTitle: pass?.active == true && pass?.current != nil ? "Pause" : "Close",
                             saving: busy)
            if let pass {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        progress(pass)
                        if let step = pass.current { card(step) }
                        else { results(pass) }
                    }
                    .frame(maxWidth: 720).frame(maxWidth: .infinity)
                    .padding(16)
                }
                .id(pass.current?.cardID)
                status
                if !store.connectionStatus.isOnline {
                    HStack {
                        Text("Reconnect to continue cleanup.").font(.reading)
                        Spacer()
                        Button("Reconnect") { reload() }.buttonStyle(.tonal)
                    }.padding()
                } else if pass.total > 0 {
                    actions(pass)
                }
            } else {
                ContentUnavailableView("Cleanup unavailable", systemImage: "checklist")
            }
        }
        .background(AppColors.pageBackground)
        .disabled(busy)
        .interactiveDismissDisabled(busy)
        .onChange(of: store.collectionSource) { _, _ in editor = nil; dismiss() }
        .sheet(item: $editor) { route in
            switch route {
            case .identity(let id):
                IdentityReviewView(cardID: id, cleanup: CleanupReview(cardID: id, complete: complete))
            case .repair(let id):
                ScanRepairView(cardID: id, kind: "pair", cleanup: CleanupReview(cardID: id, complete: complete))
            case .rescan:
                RescanCenterView(initial: .session)
            }
        }
        #if os(macOS)
        .frame(minWidth: 580, idealWidth: 720, minHeight: 550, idealHeight: 830)
        #endif
    }

    @ViewBuilder private func progress(_ pass: CleanupPass) -> some View {
        if pass.active {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("\(pass.remaining) left of \(pass.total)").font(.item.bold())
                    Spacer()
                    if pass.skipped > 0 && pass.remaining > 0 && store.connectionStatus.isOnline {
                        Button("Revisit \(pass.skipped) skipped") { update(.revisit, pass) }
                            .buttonStyle(.tonal).controlSize(.small)
                    } else {
                        Text("\(pass.skipped) skipped").font(.note).foregroundStyle(AppColors.muted)
                    }
                }.monospacedDigit()
                ProgressView(value: Double(pass.total - pass.remaining), total: Double(max(1, pass.total)))
                    .tint(AppColors.accent)
                    .accessibilityLabel("Cards reached in this pass")
            }
        } else if pass.total > 0 {
            VStack(alignment: .leading, spacing: 7) {
                Text(pass.title).font(.title3.bold())
                Text(pass.summary).font(.item.weight(.medium)).foregroundStyle(AppColors.accent)
                Text("One card at a time. Your library saves your place across devices. Nothing changes until you decide.")
                    .font(.reading).foregroundStyle(AppColors.muted)
            }
        }
    }

    private func card(_ step: CleanupPass.Step) -> some View {
        let scan = step.scan
        let sharedIssue = store.sharedImageIssue(for: step.cardID)
        let shared = scan.needsSeparateImages || sharedIssue != nil
        let record = store.card(withId: step.cardID)
        let title = record.flatMap { $0.cardCode.isEmpty || $0.player.isEmpty ? nil : CardLogic.displayTitle($0) }
        let facts = [title == nil ? "" : step.title, record?.batch ?? "", scan.stackPosition?.title ?? StackPosition.unverified,
                     record?.copyLabel ?? "", step.cardID]
        return SectionCard(spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text(title ?? step.title).font(.heading)
                Text(facts.filter { !$0.isEmpty }.joined(separator: " · ")).font(.note).foregroundStyle(AppColors.muted)
            }
            if !shared, let clue = step.clue {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Compare with the checklist").font(.note).foregroundStyle(AppColors.muted)
                    Text("\(clue.setAndNumber) · \(CardLogic.nice(clue.player))")
                        .font(.item.weight(.semibold)).fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, alignment: .leading).padding(12)
                .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 12))
            }
            HStack(alignment: .top, spacing: 10) {
                ForEach(RepairSide.allCases, id: \.self) { side in
                    RepairFaceView(scan: scan, side: side, height: 255, showReadAs: true)
                }
            }
            Text(FeederReview.displayAdvice(step.reason)).font(.reading).fixedSize(horizontal: false, vertical: true)
            if shared {
                if let faces = scan.sharedFaces ?? store.sharedFaces(for: step.cardID) {
                    Text(faces).font(.item.weight(.semibold)).textSelection(.enabled)
                }
                Text(sharedIssue ?? (scan.pageDispute == true
                    ? "An original image may belong to more than one pair. Compare both sides and check the original files."
                    : "Restore separate images before checking the identity or grade."))
                    .font(.note).foregroundStyle(AppColors.muted)
            } else if step.kind == .pair {
                Text("Compare both sides with the physical card.")
                    .font(.note).foregroundStyle(AppColors.muted).fixedSize(horizontal: false, vertical: true)
            }
            if step.kind == .rescan, let current = store.state.rescanSession?.current, current.cardID != step.cardID {
                Text("Finish or end the current rescan for \(current.cardID) before starting this one.")
                    .font(.note).foregroundStyle(AppColors.warn)
            }
        }
    }

    private func results(_ pass: CleanupPass) -> some View {
        SectionCard(spacing: 10) {
            Label(pass.skipped == 0 ? "You’re caught up" : "End of this pass", systemImage: "checkmark.circle")
                .font(.heading)
            if pass.active { Text("\(Activity.cards(pass.offList)) off the list.").font(.reading) }
            Text(pass.summary).font(.reading).foregroundStyle(AppColors.muted)
            if pass.added > 0 { Text("\(Activity.cards(pass.added)) to check in your next pass.").font(.note) }
        }
    }

    @ViewBuilder private var status: some View {
        if let problem {
            HStack {
                Text(problem).font(.note).foregroundStyle(AppColors.warn)
                Spacer()
                Button("Reload") { reload() }.buttonStyle(.tonal)
            }.padding()
        } else if let notice {
            HStack {
                Text(notice).font(.note)
                Spacer()
                if let receipt {
                    Button("Undo") {
                        perform {
                            try await store.undoChange(receipt)
                            complete("Previous details restored.", nil)
                        }
                    }.buttonStyle(.tonal).disabled(!store.connectionStatus.isOnline)
                }
            }.padding().background(AppColors.accentSoft)
        }
    }

    private func actions(_ pass: CleanupPass) -> some View {
        VStack(spacing: 10) {
            if !pass.active {
                primary("Start cleanup") { update(.start, pass) }
            } else if let step = pass.current {
                let pending = store.state.identityQueue?.items.first { $0.id == step.cardID }
                let shared = step.scan.needsSeparateImages || store.sharedImageIssue(for: step.cardID) != nil
                let verifyBlock = step.kind == .rescan && store.card(withId: step.cardID)?.gradeReview?.action == "verify"
                switch (shared || verifyBlock) ? .pair : step.kind {
                case .pair:
                    primary("Compare and repair") { editor = .repair(step.cardID) }
                case .identity:
                    primary("Check details") { editor = .identity(step.cardID) }
                case .rescan:
                    let ongoing = store.state.rescanSession?.current != nil
                    primary(ongoing ? "Resume rescan" : "Start rescan") {
                        if ongoing { editor = .rescan }
                        else {
                            perform {
                                try await store.startCleanupRescan(pass)
                                if store.state.rescanSession?.current != nil { editor = .rescan }
                            }
                        }
                    }
                }
                FlowLayout(spacing: 10) {
                    if step.kind == .pair, !shared, pending != nil {
                        Button("Verify identity") { editor = .identity(step.cardID) }
                    }
                    Button("Skip for now") { update(.skip, pass) }
                }.buttonStyle(.tonal)
            } else if pass.skipped > 0 {
                primary("Revisit skipped") { update(.revisit, pass) }
                Button("Finish cleanup") { update(.finish, pass) }.buttonStyle(.tonal)
            } else {
                primary("Finish cleanup") { update(.finish, pass) }
            }
        }
        .controlSize(.large).padding(14).background(AppColors.panelBackground)
    }

    private func primary(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) { Text(title).frame(maxWidth: .infinity) }.buttonStyle(.primary)
    }

    private func complete(_ message: String, _ id: String?) {
        editor = nil
        notice = message
        receipt = id
        problem = nil
    }

    private func update(_ action: CleanupAction, _ pass: CleanupPass) {
        perform {
            try await store.changeCleanup(action, in: pass)
            switch action {
            case .finish: dismiss()
            case .skip: complete("Skipped for now. The card hasn’t changed.", nil)
            case .revisit: complete("Skipped cards returned to this pass.", nil)
            case .start: break
            }
        }
    }

    private func reload() {
        perform { await store.refresh() }
    }

    private func perform(_ operation: @escaping @MainActor () async throws -> Void) {
        guard !busy else { return }
        busy = true
        problem = nil
        Task {
            defer { busy = false }
            do { try await operation() }
            catch is CancellationError { problem = "Cleanup changed. Reload before continuing." }
            catch { problem = error.localizedDescription }
        }
    }
}

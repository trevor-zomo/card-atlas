import CardGradingKit
import SwiftUI

enum GradingPanel: String, CaseIterable {
    case cards = "Cards", draft = "Draft", returns = "Returns"
}

struct GradingInputs: Equatable {
    var checks: [String: String] = [:]
    var note = ""
    var budget = "", shipping = "", insurance = ""

    init(_ data: GradingCenter? = nil, id: String? = nil) {
        guard let data else { return }
        if let id, let item = data.decision(id) {
            checks = item.inspection.checks
            note = item.inspection.note
        } else {
            budget = data.plan.budget.map(Self.dollars) ?? ""
            shipping = Self.dollars(data.plan.shipping)
            insurance = Self.dollars(data.plan.insurance)
        }
    }

    private static func dollars(_ cents: Int) -> String {
        "\(cents / 100)." + String(format: "%02d", cents % 100)
    }
}

/// A form is always bound to the snapshot the collector saw, including the costs and copy IDs.
struct GradingCenterView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    @State private var data: GradingCenter?
    @State private var panel: GradingPanel
    @State private var focus: String?
    @State private var filter = "focus"
    @State private var query = ""
    @State private var inputs = GradingInputs()
    @State private var saving = false
    @State private var error: String?
    @State private var notice: String?
    @State private var undoID: String?
    @State private var presented: CollectionPage?
    @State private var pending: (() -> Void)?
    @State private var confirmation: GradingCenter?

    init(cardID: String? = nil, initial: GradingPanel = .cards) {
        _focus = State(initialValue: cardID)
        _panel = State(initialValue: initial)
    }

    private var dirty: Bool { inputs != GradingInputs(data, id: focus) }

    var body: some View {
        VStack(spacing: 0) {
            CollectionHeader(title: "Grading center", saving: saving, closeAction: { navigate { dismiss() } })
            if let data {
                navigation(data)
                if let error { problem(error) }
                else if let notice { feedback(notice) }
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 14) {
                            content(data, proxy: proxy)
                        }
                        .frame(maxWidth: 720).frame(maxWidth: .infinity).padding(16)
                    }
                    .id(focus ?? panel.rawValue)
                }
            } else if let error {
                problem(error)
                Spacer()
            } else {
                Spacer()
                ProgressView("Checking prices and measurements…")
                Spacer()
            }
        }
        .background(AppColors.pageBackground)
        .disabled(saving)
        .interactiveDismissDisabled(saving || dirty)
        .task { if data == nil { await update(.open) } }
        .sheet(item: $presented, onDismiss: { request(.open) }) { $0 }
        .onChange(of: store.collectionSource) { _, _ in presented = nil; dismiss() }
        .confirmationDialog("Discard unsaved changes?", isPresented: Binding(
            get: { pending != nil }, set: { if !$0 { pending = nil } }
        ), titleVisibility: .visible) {
            Button("Discard changes", role: .destructive) {
                let destination = pending
                pending = nil
                inputs = GradingInputs(data, id: focus)
                destination?()
            }
            Button("Keep editing", role: .cancel) {}
        } message: {
            Text(focus == nil ? "Save your costs to use them in this draft." : "Save the inspection to keep your checks and note.")
        }
        .confirmationDialog("Add these copies to your PSA queue?", isPresented: Binding(
            get: { confirmation != nil }, set: { if !$0 { confirmation = nil } }
        ), titleVisibility: .visible, presenting: confirmation) { shown in
            Button("Add to PSA queue") {
                guard shown.version == data?.version else { error = "Reload and check the draft again."; return }
                request(.queue(shown.plan.ids))
            }
            Button("Cancel", role: .cancel) {}
        } message: { shown in
            Text("\(shown.plan.ids.count) selected · \(gradeCash(shown.plan.total)) estimated cost. This only updates the local queue. Record submissions separately.")
        }
        #if os(macOS)
        .frame(minWidth: 565, idealWidth: 760, minHeight: 560, idealHeight: 850)
        #endif
    }

    @ViewBuilder private func navigation(_ data: GradingCenter) -> some View {
        HStack(spacing: 8) {
            if focus != nil {
                Button(panel == .draft ? "Back to draft" : "All decisions", systemImage: "chevron.left") {
                    show(panel)
                }.buttonStyle(.tonal)
                Spacer()
                if panel != .draft { Button(draftTitle(data)) { show(.draft) }.buttonStyle(.tonal) }
            } else {
                Picker("Grading", selection: Binding(get: { panel }, set: { show($0) })) {
                    ForEach(GradingPanel.allCases, id: \.self) { tab in
                        Text(tab == .draft ? draftTitle(data) : tab.rawValue).tag(tab)
                    }
                }.pickerStyle(.segmented).labelsHidden()
            }
        }.frame(maxWidth: .infinity).padding(.horizontal, 16).padding(.vertical, 12).background(AppColors.panelBackground)
    }

    private func draftTitle(_ data: GradingCenter) -> String {
        data.plan.ids.isEmpty ? "Draft" : "Draft (\(data.plan.ids.count))"
    }

    @ViewBuilder private func content(_ data: GradingCenter, proxy: ScrollViewProxy) -> some View {
        if let focus {
            if let card = store.card(withId: focus), let issue = store.positionConflictIssue(for: card) {
                NoticeBanner(text: issue, tone: .warn)
                let targetID = store.positionConflictTargetID(for: card) ?? focus
                Button("Review feeder positions") { present(.rescan(.pair(targetID))) }.buttonStyle(.primary)
                if data.plan.ids.contains(focus) {
                    Button("Remove from draft") { request(.remove(focus)) }.buttonStyle(.tonal)
                        .disabled(dirty || !store.connectionStatus.isOnline)
                }
            } else if let card = store.card(withId: focus), let issue = store.activeGradingConflictIssue(for: card) {
                NoticeBanner(text: issue, tone: .warn)
                Button("Check PSA history") { present(.history(cardID: focus)) }.buttonStyle(.primary)
                if data.plan.ids.contains(focus) {
                    Button("Remove from draft") { request(.remove(focus)) }.buttonStyle(.tonal)
                        .disabled(dirty || !store.connectionStatus.isOnline)
                }
            } else if let card = store.card(withId: focus), let issue = store.sharedImageIssue(for: card) {
                NoticeBanner(text: issue, tone: .warn)
                if card.canRepairScans && store.state.scanRepairs != nil {
                    Button("Compare and repair") { present(.repairs(cardID: focus)) }.buttonStyle(.primary)
                }
                if data.plan.ids.contains(focus) {
                    Button("Remove from draft") { request(.remove(focus)) }.buttonStyle(.tonal)
                        .disabled(dirty || !store.connectionStatus.isOnline)
                }
            } else if let item = data.decision(focus), let card = store.card(withId: focus),
               card.editVersion == item.editVersion {
                GradingDecisionView(data: data, item: item, card: card, inputs: $inputs, dirty: dirty,
                                    open: select, present: present, request: request,
                                    queue: openQueue, leave: { dismiss() }, inspect: {
                                        proxy.scrollTo("inspection", anchor: .top)
                                    })
            } else {
                NoticeBanner(text: "This copy changed or is no longer available. Reload before checking it.", tone: .warn)
                if dirty && !inputs.note.isEmpty { Text(inputs.note).textSelection(.enabled) }
                reloadButton
            }
        } else {
            switch panel {
            case .cards:
                GradingList(data: data, filter: $filter, query: $query, open: select, queue: openQueue)
            case .draft:
                GradingDraftView(data: data, inputs: $inputs, dirty: dirty, request: request,
                                 open: select, choose: { show(.cards) }, queue: openQueue,
                                 confirm: { confirmation = data })
            case .returns:
                GradingReturnsView(results: data.outcomes, present: present, queue: openQueue) {
                    filter = "all"; query = ""; show(.cards)
                }
            }
        }
    }

    private var reloadButton: some View {
        Button("Reload") { navigate { request(.open) } }.buttonStyle(.tonal)
    }

    private func problem(_ text: String) -> some View {
        HStack {
            Text(text).font(.note).foregroundStyle(AppColors.warn).textSelection(.enabled)
            Spacer()
            reloadButton
        }.padding(12).background(AppColors.panelBackground)
    }

    private func feedback(_ text: String) -> some View {
        HStack(spacing: 8) {
            Text(text).font(.note.weight(.medium))
            Spacer()
            if let undoID {
                Button("Undo") { navigate { Task { await undo(undoID) } } }.buttonStyle(.tonal(.accent))
            }
            Button("Dismiss", systemImage: "xmark") { notice = nil }.labelStyle(.iconOnly).buttonStyle(.tonal)
        }.padding(12).background(AppColors.panelBackground)
    }

    private func navigate(_ action: @escaping () -> Void) {
        if dirty { pending = action } else { action() }
    }

    private func select(_ id: String) {
        navigate { focus = id; inputs = GradingInputs(data, id: id) }
    }

    private func show(_ destination: GradingPanel) {
        navigate { panel = destination; focus = nil; inputs = GradingInputs(data) }
    }

    private func present(_ destination: CollectionPage) {
        navigate { presented = destination }
    }

    private func openQueue() {
        present(.submissionQueue)
    }

    private func request(_ action: GradingCenterAction) {
        Task { await update(action) }
    }

    private func update(_ action: GradingCenterAction) async {
        guard !saving else { return }
        if let reason = store.gradingBlockReason(for: action, proposed: data?.plan.proposed ?? []) {
            error = reason
            return
        }
        guard let client = store.client else { error = "Reconnect to review grading decisions."; return }
        saving = true
        error = nil
        defer { saving = false }
        do {
            let result = try await client.gradingCenter(action, shown: data)
            guard store.isCurrent(client), !Task.isCancelled else { return }
            if data == nil && !result.items.contains(where: { store.matchesDecision($0, group: "focus") }) { filter = "all" }
            data = result
            inputs = GradingInputs(result, id: focus)
            if case .open = action {
                if !store.connectionStatus.isOnline || result.items.count != store.keptCards.count ||
                    focus.map({ store.card(withId: $0)?.editVersion != result.decision($0)?.editVersion }) == true {
                    await store.refresh()
                }
            } else {
                notice = action.receiptText
                undoID = result.activityID.isEmpty ? nil : result.activityID
                await store.refresh()
                if !store.connectionStatus.isOnline { notice = "Saved. Reconnect to refresh the library." }
            }
        } catch {
            if store.isCurrent(client), !Task.isCancelled { self.error = error.localizedDescription }
        }
    }

    private func undo(_ id: String) async {
        guard !saving, let client = store.client else { return }
        saving = true
        do {
            _ = try await store.undoChange(id)
            guard store.isCurrent(client) else { saving = false; return }
            undoID = nil
            notice = "Change undone."
            saving = false
            await update(.open)
        } catch {
            saving = false
            if store.isCurrent(client) { self.error = error.localizedDescription }
        }
    }
}

private extension GradingCenterAction {
    var receiptText: String {
        switch self {
        case .open: ""
        case .inspect: "Inspection saved for this copy."
        case .add: "Added to the draft. Check the costs before queueing."
        case .remove: "Removed from the draft."
        case .propose: "Suggested copies added to the draft."
        case .costs: "Budget and costs saved."
        case .recheck: "Draft updated for this copy."
        case .queue: "Added to the PSA queue."
        }
    }
}

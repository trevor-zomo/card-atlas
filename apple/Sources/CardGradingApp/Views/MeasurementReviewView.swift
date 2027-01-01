import CardGradingKit
import SwiftUI

private extension MeasurementRun {
    var timestamp: String {
        if let date = try? Date(created, strategy: .iso8601) {
            return date.formatted(date: .abbreviated, time: .shortened)
        }
        return CardLogic.shortScannedAt(created)
    }
}

private struct PreviewProgress: View {
    @EnvironmentObject private var store: AppStore
    let job: JobStatus

    var body: some View {
        SectionCard {
            Text("Checking saved scans").font(.heading)
            if let count = job.counted {
                ProgressView(value: Double(count.done), total: Double(count.total)) {
                    Text("\(count.done) of \(count.total) checked")
                }
            } else {
                ProgressView("Starting preview…")
            }
            Text("Measurements stay unchanged while you preview. Close this window and return in History at any time.")
                .font(.note).foregroundStyle(AppColors.muted)
            if job.cancellable {
                Button("Stop preview") {
                    Task { await store.cancelJob(in: .work, matching: job) }
                }.buttonStyle(.tonal)
            }
        }
    }
}

struct MeasurementPreviewView: View {
    @EnvironmentObject private var store: AppStore
    let scope: MeasurementScope
    let navigate: (RescanPage) -> Void
    @State private var started = false
    @State private var previewJob: JobStatus?
    @State private var message: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let message {
                NoticeBanner(text: message, tone: .warn)
                Button("Measurement history") { navigate(.history) }.buttonStyle(.tonal)
            } else if let previewJob, let job = store.jobs.work, job.sameRun(as: previewJob) {
                PreviewProgress(job: job)
            } else {
                ProgressView("Starting preview…")
            }
        }
        .task {
            guard !started else { return }
            started = true
            do {
                let job = try await store.startMeasurementPreview(scope)
                guard !Task.isCancelled else { return }
                previewJob = job
                finish(job)
            } catch { message = error.localizedDescription }
        }
        .onChange(of: store.jobs.work) { _, job in
            guard let previewJob else { return }
            if let job, job.sameRun(as: previewJob) { finish(job) }
            else { navigate(.history) }
        }
    }

    private func finish(_ job: JobStatus) {
        guard !job.isRunning else { return }
        if let run = job.runID {
            navigate(.run(run))
            Task { await store.refresh() }
        } else {
            message = job.message.isEmpty ? "The preview stopped. No changes were saved." : job.message
        }
    }
}

struct MeasurementHistoryView: View {
    @EnvironmentObject private var store: AppStore
    let navigate: (RescanPage) -> Void
    @State private var runs: [MeasurementRun]?
    @State private var failure: String?

    var body: some View {
        Group {
            HStack(alignment: .top) {
                Text("Preview before saving. Undo restores scan measurements and leaves your own grades and prices in place.")
                    .font(.note).foregroundStyle(AppColors.muted)
                Spacer(minLength: 6)
                Button { Task { await load() } } label: { Image(systemName: "arrow.clockwise") }
                    .buttonStyle(.tonal).accessibilityLabel("Refresh history")
            }
            .task(id: store.jobs.work?.runID) { await load() }
            if let job = store.jobs.work, job.kind == "preview" && job.isRunning {
                PreviewProgress(job: job)
            }
            if let failure {
                NoticeBanner(text: failure, tone: .alert)
            } else if let runs {
                if runs.isEmpty { Text("No measurements reviewed yet.").font(.reading) }
                ForEach(runs) { run in
                    Button {
                        navigate(.run(run.id))
                    } label: {
                        SectionCard(padding: 16) {
                            HStack {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(run.label).font(.heading)
                                    Text(run.timestamp).font(.fine).foregroundStyle(AppColors.muted)
                                    Text(run.summary).font(.note)
                                }
                                Spacer()
                                Image(systemName: "chevron.right").foregroundStyle(AppColors.accent)
                            }
                        }
                    }
                    .buttonStyle(.plain)
                }
            } else {
                ProgressView("Loading history…")
            }
        }
    }

    private func load() async {
        guard let client = store.client else { failure = "Connect to your library to see its history."; return }
        do {
            let result = try await client.measurementHistory()
            guard !Task.isCancelled else { return }
            runs = result
            failure = nil
        } catch { if !Task.isCancelled { failure = error.localizedDescription } }
    }
}

struct MeasurementRunView: View {
    @EnvironmentObject private var store: AppStore
    let id: String
    let open: (Card) -> Void
    let prepare: (Card) -> Void
    let navigate: (RescanPage) -> Void
    @State private var data: MeasurementRun?
    @State private var status: MeasurementChange.Status?
    @State private var query = ""
    @State private var failure: String?
    @State private var message: String?
    @State private var saving = false
    @State private var batch: Decision?

    private struct Decision {
        let action: MeasurementDecision
        let ids: [String]
        var title: String {
            switch action {
            case .apply: "Apply changes to \(ids.count) cards"
            case .dismiss: "Keep \(ids.count) current measurements"
            case .undo: "Undo \(ids.count) saved measurements"
            }
        }
    }

    var body: some View {
        Group {
            HStack {
                Button("All reviews") { navigate(.history) }.buttonStyle(.tonal)
                Spacer()
                if saving { ProgressView().controlSize(.small) }
                Button { Task { await load() } } label: { Image(systemName: "arrow.clockwise") }
                    .buttonStyle(.tonal).accessibilityLabel("Refresh review").disabled(saving)
            }
            .task(id: id) { if data?.id != id { await load() } }
            .confirmationDialog("Update these scan measurements?", isPresented: Binding(
                get: { batch != nil }, set: { if !$0 { batch = nil } }
            ), titleVisibility: .visible, presenting: batch) { decision in
                Button(decision.title) { Task { await decide(decision) } }
                Button("Cancel", role: .cancel) {}
            } message: { _ in
                Text("Your own grades, prices and decisions stay the same.")
            }
            .onChange(of: batch.flatMap { store.measurementDecisionIssue($0.action, cardIDs: $0.ids) }) { _, issue in
                if let issue { batch = nil; failure = issue }
            }
            if let failure { NoticeBanner(text: failure, tone: .alert) }
            if let message { NoticeBanner(text: message, tone: .good) }
            if let data, data.id == id {
                results(data)
            } else if failure == nil {
                ProgressView("Loading review…")
            }
        }
    }

    @ViewBuilder private func results(_ run: MeasurementRun) -> some View {
        let changes = run.changes ?? []
        let held = Set(store.state.cards.filter {
            $0.hasPositionConflict || $0.gradeReview?.action == "verify" || store.sharedImageIssue(for: $0) != nil
        }.map(\.id))
        let search = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let filtered = changes.filter {
            (status == nil || $0.state == status) &&
            (search.isEmpty || [$0.player, $0.batch, $0.cardID, $0.reason, $0.previousReason].joined(separator: " ").localizedCaseInsensitiveContains(search))
        }
        VStack(alignment: .leading, spacing: 5) {
            Text(run.label).font(.heading)
            Text("\(run.timestamp) · \(run.summary)").font(.note).foregroundStyle(AppColors.muted)
            if run.protected > 0 {
                Text("Protected limits stay in place. The pull list shows what to check on the physical card.")
                    .font(.note).foregroundStyle(AppColors.muted)
            }
        }
        if changes.isEmpty {
            Text("No changes to save.").font(.reading)
        } else {
            if status == nil && search.isEmpty {
                FlowLayout(spacing: 8) {
                    if run.pending > 1 && !changes.contains(where: { $0.state == .pending && held.contains($0.id) }) {
                        if !changes.contains(where: { $0.state == .pending && !$0.canApply }) {
                            Button("Apply \(run.pending) changes") { request(.apply, changes, .pending) }.buttonStyle(.primary)
                        }
                        Button("Keep all current") { request(.dismiss, changes, .pending) }.buttonStyle(.tonal)
                    }
                    if run.saved > 1 && !changes.contains(where: { $0.state == .saved && held.contains($0.id) }) {
                        Button("Undo \(run.saved) saved") { request(.undo, changes, .saved) }.buttonStyle(.tonal)
                    }
                }.disabled(saving || !store.connectionStatus.isOnline)
            }
            if changes.count > 4 {
                TextField("Search this review", text: $query).textFieldStyle(.roundedBorder)
                Picker("Review status", selection: $status) {
                    Text("All results").tag(MeasurementChange.Status?.none)
                    ForEach(MeasurementChange.Status.allCases, id: \.self) { state in
                        let count = changes.filter { $0.state == state }.count
                        if count > 0 || status == state {
                            Text("\(state.title) (\(count))").tag(Optional(state))
                        }
                    }
                }.pickerStyle(.menu)
            }
            if filtered.isEmpty { Text("No changes match this filter.").font(.note) }
            ForEach(filtered) { change in
                changeRow(change)
            }
        }
    }

    private func changeRow(_ change: MeasurementChange) -> some View {
        let card = store.card(withId: change.cardID)
        let result = change.result
        return SectionCard(padding: 14) {
            HStack(alignment: .top, spacing: 12) {
                if let card { RescanThumb(card: card, open: open) }
                VStack(alignment: .leading, spacing: 5) {
                    Text(card?.rescanTitle ?? CardLogic.nice(change.player)).font(.item.weight(.semibold))
                    Text("\(change.cardID) · \(change.state.title)").font(.fine).foregroundStyle(AppColors.muted)
                    Text(change.limits).font(.item.weight(.semibold)).foregroundStyle(AppColors.accent)
                    if !result.reason.isEmpty { Text(FeederReview.displayAdvice(result.reason)).font(.note) }
                    Text(result.facts).font(.fine).foregroundStyle(AppColors.muted)
                    if !result.more.isEmpty {
                        DisclosureGroup(result.label) {
                            ForEach(result.more.indices, id: \.self) { index in
                                Text(FeederReview.displayAdvice(result.more[index])).font(.note)
                            }
                        }.font(.note)
                    }
                }.fixedSize(horizontal: false, vertical: true)
            }
            if let card, card.hasPositionConflict {
                Button("Review feeder positions") { navigate(.pair(card.id)) }.buttonStyle(.tonal)
            } else if let issue = card.flatMap({ store.sharedImageIssue(for: $0) }) ?? store.sharedImageIssue(for: change.cardID) {
                NoticeBanner(text: issue, tone: .warn)
                FlowLayout(spacing: 8) {
                    if change.state == .pending {
                        Button("Keep current") { request(.dismiss, [change], .pending) }.buttonStyle(.tonal)
                    }
                    if change.state == .saved {
                        Button("Undo") { request(.undo, [change], .saved) }.buttonStyle(.tonal)
                    }
                }.disabled(saving || !store.connectionStatus.isOnline)
            } else if let card, card.gradeReview?.action == "verify" {
                NoticeBanner(text: "Compare both faces in Scan repair before applying measurements.", tone: .warn)
                FlowLayout(spacing: 8) {
                    if change.state == .pending {
                        Button("Keep current") { request(.dismiss, [change], .pending) }.buttonStyle(.tonal)
                    }
                    if change.state == .saved {
                        Button("Undo") { request(.undo, [change], .saved) }.buttonStyle(.tonal)
                    }
                }.disabled(saving || !store.connectionStatus.isOnline)
            } else if change.state == .protected, let card, store.canPrepareRescan(card) {
                Button("Prepare rescan") { prepare(card) }.buttonStyle(.tonal)
                    .disabled(store.isScanLaneBusy)
            } else {
                FlowLayout(spacing: 8) {
                    if change.state == .pending {
                        if change.canApply {
                            Button("Apply") { request(.apply, [change], .pending) }.buttonStyle(.primary)
                        } else if change.keepOnly != true, let card, !CardLogic.isRescan(card),
                                  store.canMeasureCard(card) {
                            Button("Preview saved scans") { navigate(.preview(.card(card.id))) }.buttonStyle(.primary)
                        }
                        Button("Keep current") { request(.dismiss, [change], .pending) }.buttonStyle(.tonal)
                    }
                    if change.state == .saved {
                        Button("Undo") { request(.undo, [change], .saved) }.buttonStyle(.tonal)
                    }
                }.disabled(saving || !store.connectionStatus.isOnline)
            }
        }
    }

    private func request(_ action: MeasurementDecision, _ changes: [MeasurementChange], _ state: MeasurementChange.Status) {
        let decision = Decision(action: action, ids: changes.filter { $0.state == state }.map(\.cardID))
        if decision.ids.count > 1 { batch = decision }
        else { Task { await decide(decision) } }
    }

    private func decide(_ decision: Decision) async {
        guard !saving, let client = store.client else { return }
        saving = true
        defer { saving = false }
        failure = nil
        message = nil
        do {
            if let issue = store.measurementDecisionIssue(decision.action, cardIDs: decision.ids) {
                throw APIError.httpError(409, issue)
            }
            _ = try await client.decideMeasurements(decision.action, runID: id, cardIDs: decision.ids)
            await store.refresh()
            await load()
            if let status, data?.changes?.contains(where: { $0.state == status }) != true { self.status = nil }
            message = switch decision.action {
            case .apply: "Measurements saved."
            case .undo: "Earlier measurements restored."
            case .dismiss: "Earlier measurements kept."
            }
        } catch { failure = error.localizedDescription }
    }

    private func load() async {
        guard let client = store.client else { failure = "Connect to your library to see the review."; return }
        do {
            let result = try await client.measurementRun(id)
            guard !Task.isCancelled else { return }
            data = result
            failure = nil
        } catch { if !Task.isCancelled { failure = error.localizedDescription } }
    }
}

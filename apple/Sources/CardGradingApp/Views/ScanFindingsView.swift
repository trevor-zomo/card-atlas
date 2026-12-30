import CardGradingKit
import SwiftUI

struct FindingTarget: Identifiable {
    let id = UUID()
    let cardID: String
    let side: String
    let category: FindingCategory
}

private struct ReviewedFace {
    var report: ScanEvidence
    let image: CGImage
    let client: APIClient
    let snapshot: AppStore.FindingSnapshot

    static func load(snapshot: AppStore.FindingSnapshot, client: APIClient) async throws -> Self {
        let file = snapshot.side == "front" ? snapshot.frontFile : snapshot.backFile
        guard !file.isEmpty else {
            throw APIError.decodeError("This side has no scan image available.")
        }
        let report = try await client.fetchEvidence(snapshot.cardID, side: snapshot.side)
        try Task.checkCancellation()
        let data = try await client.fetchReviewedScan(relativePath: file, report: report)
        try Task.checkCancellation()
        guard let image = OnDeviceVisionEngine.decodeUprightCGImage(from: data),
              image.width == report.width, image.height == report.height else {
            throw APIError.decodeError("The scan dimensions changed. Reload the findings.")
        }
        return Self(report: report, image: image, client: client, snapshot: snapshot)
    }
}

struct ScanFindingsView: View {
    private struct FindingLoadKey: Equatable {
        let source: String
        let clientID: UUID?
        let cardID: String
        let side: String
        let snapshot: AppStore.FindingSnapshot?
        let retry: Int
    }

    private struct LoadFailure: Equatable {
        let key: FindingLoadKey
        let message: String
    }

    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    let card: Card
    @State private var side: String
    @State private var category: FindingCategory
    @State private var face: ReviewedFace?
    @State private var retry = 0
    @State private var loadFailure: LoadFailure?
    @State private var selection: Int?
    @State private var saving = false
    @State private var saveError: String?
    @State private var failedDecision: FindingDecision?
    @State private var status = ""

    init(card: Card, initialSide: String, category: FindingCategory) {
        self.card = card
        _side = State(initialValue: initialSide)
        _category = State(initialValue: category)
    }

    private var currentSnapshot: AppStore.FindingSnapshot? {
        store.findingSnapshot(for: card.cardId, side: side)
    }

    private var liveCard: Card {
        currentSnapshot?.card ?? store.card(withId: card.cardId) ?? card
    }

    private var holdIssue: String? {
        store.findingSaveIssue(for: card.cardId)
    }

    private var loadKey: FindingLoadKey {
        FindingLoadKey(
            source: store.collectionSource,
            clientID: store.currentClientID,
            cardID: card.cardId,
            side: side,
            snapshot: currentSnapshot,
            retry: retry
        )
    }

    var body: some View {
        NavigationStack {
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        Text(CardLogic.displayTitle(liveCard)).font(.heading).id("top")
                        if let holdIssue {
                            NoticeBanner(text: holdIssue, tone: .warn)
                        }
                        if let face, face.report.side == side, face.snapshot == currentSnapshot {
                            let items = face.report.visible(category)
                            if let selection, items.indices.contains(selection) {
                                magnifier(face, items: items, index: selection)
                            } else {
                                overview(face, items: items)
                            }
                        } else if let failure = loadFailure, failure.key == loadKey {
                            ContentUnavailableView {
                                Label("Findings unavailable", systemImage: "viewfinder")
                            } description: {
                                Text(failure.message)
                            } actions: {
                                Button("Retry") { retry += 1 }.buttonStyle(.tonal)
                                if currentSnapshot != nil, !liveCard.frontFile.isEmpty && !liveCard.backFile.isEmpty {
                                    Button("Check the \(otherSide)") { switchSide() }.buttonStyle(.tonal)
                                }
                            }
                        } else {
                            ProgressView("Checking the \(side) scan…")
                                .frame(maxWidth: .infinity, minHeight: 200)
                        }
                    }
                    .padding(16).frame(maxWidth: 670).frame(maxWidth: .infinity)
                }
                .onChange(of: selection) { _, _ in proxy.scrollTo("top", anchor: .top) }
                .onChange(of: side) { _, _ in proxy.scrollTo("top", anchor: .top) }
            }
            .background(AppColors.pageBackground)
            .navigationTitle(selection == nil ? "Scan findings" : "Inspect finding")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                if selection != nil {
                    ToolbarItem(placement: .navigation) {
                        Button { select(nil) } label: { Label("Findings", systemImage: "chevron.left") }
                            .disabled(saving)
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }.disabled(saving).keyboardShortcut(.cancelAction)
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 540, idealWidth: 620, minHeight: 650, idealHeight: 860)
        #endif
        .interactiveDismissDisabled(saving)
        .task(id: loadKey) { await loadFace() }
        .onChange(of: holdIssue) { _, issue in
            if issue != nil {
                status = ""
                failedDecision = nil
            }
        }
        .onChange(of: store.collectionSource) { _, _ in dismiss() }
    }

    private var otherSide: String { side == "front" ? "back" : "front" }

    private func select(_ index: Int?) {
        selection = index
        status = ""
        saveError = nil
        failedDecision = nil
    }

    private func switchSide() {
        select(nil)
        category = .all
        side = otherSide
    }

    private func loadFace() async {
        let key = loadKey
        select(nil)
        loadFailure = nil
        face = nil
        guard let client = store.client, store.connectionStatus.isOnline else {
            loadFailure = LoadFailure(
                key: key,
                message: "Connect to the library to inspect the original scan. You can still review saved measurements on the card screen."
            )
            return
        }
        guard let snapshot = key.snapshot, snapshot.clientID == store.currentClientID else {
            loadFailure = LoadFailure(
                key: key,
                message: "This card is no longer available. Reload before inspecting findings."
            )
            return
        }
        do {
            let result = try await ReviewedFace.load(snapshot: snapshot, client: client)
            guard !Task.isCancelled, loadKey == key, store.isCurrent(client),
                  store.findingSnapshotIsCurrent(snapshot) else { return }
            face = result
        } catch {
            guard !Task.isCancelled, loadKey == key else { return }
            if case APIError.httpError(404, _) = error {
                loadFailure = LoadFailure(
                    key: key,
                    message: "This library could not provide the scan findings. Check that the card is still available and the server is up to date."
                )
            } else {
                loadFailure = LoadFailure(key: key, message: error.localizedDescription)
            }
        }
    }

    private func save(_ decision: FindingDecision, on finding: ScanFinding) {
        guard let captured = face, store.isCurrent(captured.client), !saving else { return }
        guard captured.report.findings.contains(where: { $0.id == finding.id }),
              store.findingSnapshotIsCurrent(captured.snapshot) else {
            status = ""
            saveError = "The scan or card changed. Reload the findings before saving."
            failedDecision = nil
            return
        }
        if let holdIssue {
            status = ""
            saveError = holdIssue
            failedDecision = nil
            return
        }
        let key = loadKey
        saving = true
        status = "Saving…"
        saveError = nil
        failedDecision = nil
        Task {
            defer { saving = false }
            do {
                let updates = try await store.saveFinding(
                    captured.snapshot.cardID,
                    report: captured.report,
                    findingID: finding.id,
                    decision: decision,
                    snapshot: captured.snapshot
                )
                guard key == loadKey,
                      face?.snapshot == captured.snapshot,
                      face?.report.side == captured.report.side,
                      face?.report.imageSHA256 == captured.report.imageSHA256,
                      store.findingSnapshotIsCurrent(captured.snapshot) else { return }
                face?.report.apply(updates)
                status = decision == .unreviewed ? "Review cleared" : "Saved for this scan"
            } catch is CancellationError {
                return
            } catch {
                guard key == loadKey, face?.snapshot == captured.snapshot else { return }
                status = ""
                saveError = error.localizedDescription
                failedDecision = (holdIssue == nil && store.findingSnapshotIsCurrent(captured.snapshot)) ? decision : nil
            }
        }
    }

    @ViewBuilder private func overview(_ face: ReviewedFace, items: [ScanFinding]) -> some View {
        let current = face.snapshot.card
        let report = face.report
        let reviewed = report.findings.filter { report.decisions[$0.id] != nil }.count
        let savedCorners = report.side == "front" ? current.gradeReview?.frontCorners : current.gradeReview?.backCorners
        if !current.frontFile.isEmpty && !current.backFile.isEmpty {
            Picker("Scan side", selection: Binding(get: { side }, set: { if side != $0 { switchSide() } })) {
                Text("Front").tag("front")
                Text("Back").tag("back")
            }
            .pickerStyle(.segmented).labelsHidden()
        }
        RimReviewNotice(card: current, report: report)
        FindingMap(image: face.image, report: report, items: items, select: { select($0) })
        SectionCard(padding: 14, spacing: 10) {
            HStack {
                Text("\(side.capitalized) findings").font(.heading)
                Spacer()
                Text("\(reviewed) of \(report.findings.count) reviewed").font(.note).foregroundStyle(AppColors.muted)
            }
            Picker("Filter findings", selection: $category) {
                ForEach(FindingCategory.allCases, id: \.self) { kind in
                    Text(kind.rawValue.capitalized).tag(kind)
                }
            }
            .pickerStyle(.segmented).labelsHidden()
            Text(items.isEmpty ? emptyMessage(report) : "Choose a number to magnify the original pixels.")
                .font(.note).foregroundStyle(AppColors.muted).fixedSize(horizontal: false, vertical: true)
            if let note = report.comparisonNote(savedLimit: Int(current.scanGrade),
                                                needsMeasurement: current.gradeReview?.action == "measure",
                                                savedCorners: savedCorners,
                                                gradingPaused: current.aiGradingPaused || holdIssue != nil) {
                Text(note)
                    .font(.note).fixedSize(horizontal: false, vertical: true)
            }
            if report.centeringLimited {
                Text("Centering limits this grade. See the centering overlay on the card screen.")
                    .font(.note).fixedSize(horizontal: false, vertical: true)
            }
            if report.otherLimited && !current.frontFile.isEmpty && !current.backFile.isEmpty {
                Button("View limiting \(otherSide) scan") { switchSide() }.buttonStyle(.tonal)
            }
            ForEach(Array(items.enumerated()), id: \.element.id) { i, item in
                Divider()
                findingRow(item, index: i, decision: report.decisions[item.id])
            }
        }
    }

    private func emptyMessage(_ report: ScanEvidence) -> String {
        if !RimReview(card: liveCard, report: report).isEmpty {
            return "No numbered findings in this view. Check the listed locations separately."
        }
        if category == .surface {
            return report.side == "back" ? "Surface cues are checked on the front. Inspect the back in hand." :
                "No surface cue to magnify. Gloss and fine scratches need angled light."
        }
        if category == .corners && report.cornersSeen == 0 {
            return "No tips could be measured. Try a scan with more background."
        }
        if category == .edges && report.edgesSeen == 0 {
            return "No edge color measurements on this side. Check the cut edges in hand."
        }
        return "No marked areas here. A scan can miss subtle damage."
    }

    private func findingRow(_ finding: ScanFinding, index: Int, decision: FindingDecision?) -> some View {
        let label = decision?.label ?? (finding.limited ? "Limits grade" : finding.confidence == nil ? "Check in hand" : "Measured")
        return Button { select(index) } label: {
            HStack(spacing: 8) {
                Text("\(index + 1)").font(.note.bold().monospacedDigit())
                    .foregroundStyle(decision?.dismissed == true ? AppColors.muted : AppColors.accent)
                    .frame(width: 26, height: 26).background(AppColors.accentSoft, in: Circle())
                Text(finding.title).font(.item.weight(.medium)).multilineTextAlignment(.leading)
                Spacer(minLength: 2)
                Text(label).font(.note.weight(.medium)).multilineTextAlignment(.trailing)
                    .foregroundStyle(decision == nil && finding.limited ? AppColors.accent : AppColors.muted)
                Image(systemName: "chevron.right").font(.fine).foregroundStyle(AppColors.muted)
            }
            .frame(minHeight: 42).contentShape(Rectangle()).fixedSize(horizontal: false, vertical: true)
        }
        .buttonStyle(.plain)
    }

    @ViewBuilder private func magnifier(_ face: ReviewedFace, items: [ScanFinding], index: Int) -> some View {
        let finding = items[index]
        let decision = face.report.decisions[finding.id] ?? .unreviewed
        Text("\(side.capitalized) · \(index + 1) of \(items.count)").font(.note).foregroundStyle(AppColors.muted)
        Text(finding.title).font(.title2.bold())
        FindingMagnifier(image: face.image, finding: finding, index: index, count: items.count,
                         saving: saving, select: { select($0) })
            .id(finding.id)
        SectionCard(padding: 14) {
            Text(finding.confidence.map { "\($0.capitalized) measurement confidence" } ?? "Check in hand")
                .font(.item.weight(.semibold))
            Text(finding.detail).font(.reading).fixedSize(horizontal: false, vertical: true)
            Text(finding.impact).font(.reading).fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading).padding(12)
                .background(AppColors.accentSoft, in: RoundedRectangle(cornerRadius: 11))
            let canAssess = !saving && holdIssue == nil && store.connectionStatus.isOnline
                && store.findingSnapshotIsCurrent(face.snapshot)
            Picker("Your assessment", selection: Binding(get: { decision }, set: { save($0, on: finding) })) {
                ForEach(FindingDecision.allCases, id: \.self) { value in Text(value.label).tag(value) }
            }
            .pickerStyle(.menu).disabled(!canAssess)
            if let holdIssue {
                Text("Saving findings is paused while this card is on hold.")
                    .font(.note).foregroundStyle(AppColors.warn).fixedSize(horizontal: false, vertical: true)
                Text(holdIssue)
                    .font(.note).foregroundStyle(AppColors.muted).fixedSize(horizontal: false, vertical: true)
            } else if let saveError {
                Text(saveError).font(.note).foregroundStyle(AppColors.alert).fixedSize(horizontal: false, vertical: true)
                HStack {
                    if let failedDecision {
                        Button("Retry") { save(failedDecision, on: finding) }
                    }
                    Button("Reload findings") { retry += 1 }
                }
                .buttonStyle(.tonal).controlSize(.small)
            } else if !status.isEmpty || decision != .unreviewed {
                Text(status.isEmpty ? "Saved for this scan" : status)
                    .font(.note).foregroundStyle(AppColors.muted)
            }
            Text("This label stays with this scan. The measured limit and AI estimate stay separate. Use My own grade to change the value comparison.")
                .font(.note).foregroundStyle(AppColors.muted).fixedSize(horizontal: false, vertical: true)
        }
    }
}

struct FindingMap: View {
    let image: CGImage
    let report: ScanEvidence
    let items: [ScanFinding]
    let select: (Int) -> Void

    var body: some View {
        Image(decorative: image, scale: 1)
            .resizable().scaledToFit()
            .overlay {
                GeometryReader { geometry in
                    let pins = report.pins(for: items, in: geometry.size)
                    Canvas { context, size in
                        func scaled(_ point: CGPoint) -> CGPoint {
                            CGPoint(x: point.x * size.width / report.size.width,
                                    y: point.y * size.height / report.size.height)
                        }
                        for (i, pin) in pins.enumerated() {
                            let mark = items[i]
                            let target = scaled(mark.point)
                            var leader = Path()
                            leader.move(to: target)
                            leader.addLine(to: pin)
                            leader.addEllipse(in: CGRect(x: target.x - 4, y: target.y - 4, width: 8, height: 8))
                            context.stroke(leader, with: .color(.black.opacity(0.55)), lineWidth: 4)
                            context.stroke(leader, with: .color(.white), lineWidth: 2)
                            if !mark.path.isEmpty {
                                var trace = Path()
                                trace.addLines(mark.path.map(scaled))
                                context.stroke(trace, with: .color(.black.opacity(0.55)), lineWidth: 3)
                                context.stroke(trace, with: .color(.white), style: StrokeStyle(lineWidth: 1.5, dash: [4, 3]))
                            }
                        }
                    }
                    .allowsHitTesting(false)
                    ForEach(pins.indices, id: \.self) { index in
                        let mark = items[index]
                        let dismissed = report.decisions[mark.id]?.dismissed == true
                        Button { select(index) } label: {
                            Text("\(index + 1)").font(.note.bold().monospacedDigit())
                                .foregroundStyle(.white)
                                .frame(width: 32, height: 32)
                                .background(dismissed ? AppColors.stageElevated : AppColors.accentFill, in: Circle())
                                .overlay { Circle().strokeBorder(.white, lineWidth: 2) }
                                .shadow(color: .black.opacity(0.4), radius: 3)
                                .contentShape(Circle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Inspect \(index + 1). \(mark.title)")
                        .position(pins[index])
                    }
                }
            }
            .padding(10).frame(maxWidth: .infinity).frame(height: 340)
            .background(AppColors.stageBackground, in: RoundedRectangle(cornerRadius: 14))
    }
}

struct FindingMagnifier: View {
    let image: CGImage
    let finding: ScanFinding
    let index: Int
    let count: Int
    let saving: Bool
    let select: (Int) -> Void
    @State private var zoomed = false
    @State private var guide = true

    var body: some View {
        VStack(spacing: 10) {
            Canvas { context, size in
                let scan = CGSize(width: image.width, height: image.height)
                let region = finding.crop(in: scan, viewport: size, zoomed: zoomed)
                guard !region.isEmpty else { return }
                let source = region.integral.intersection(CGRect(origin: .zero, size: scan))
                guard !source.isEmpty, let crop = image.cropping(to: source) else { return }
                let scale = size.width / region.width
                func screen(_ pixel: CGPoint) -> CGPoint {
                    CGPoint(x: (pixel.x - region.minX) * scale, y: (pixel.y - region.minY) * scale)
                }
                let target = CGRect(origin: screen(source.origin),
                                    size: CGSize(width: source.width * scale, height: source.height * scale))
                context.draw(Image(decorative: crop, scale: 1).interpolation(zoomed ? .none : .high), in: target)
                if guide {
                    var path = Path()
                    if finding.path.isEmpty {
                        let center = screen(finding.point)
                        let radius = min(size.width, size.height) * 0.115
                        path.addEllipse(in: CGRect(x: center.x - radius, y: center.y - radius,
                                                   width: radius * 2, height: radius * 2))
                    } else {
                        path.addLines(finding.path.map(screen))
                    }
                    context.stroke(path, with: .color(.black.opacity(0.72)), lineWidth: 4)
                    context.stroke(path, with: .color(.white), style: StrokeStyle(lineWidth: 2, dash: [5, 3]))
                }
            }
            .frame(height: 235)
            .background(AppColors.stageBackground)
            .clipShape(RoundedRectangle(cornerRadius: 14))
            .accessibilityLabel("Magnified \(finding.title)")
            HStack(spacing: 6) {
                Button(guide ? "Hide guide" : "Show guide") { guide.toggle() }
                Button(zoomed ? "Zoom out" : "Zoom in") { zoomed.toggle() }
                Spacer(minLength: 0)
                Button { select(index - 1) } label: { Image(systemName: "arrow.left") }
                    .disabled(saving || index == 0).accessibilityLabel("Previous finding")
                Button { select(index + 1) } label: { Image(systemName: "arrow.right") }
                    .disabled(saving || index == count - 1).accessibilityLabel("Next finding")
            }
            .controlSize(.small).buttonStyle(.tonal)
        }
    }
}

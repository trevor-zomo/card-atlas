import CardGradingKit
import ImageIO
import SwiftUI

struct QuickReviewLink: View {
    let home: LibraryHome
    var scope = ""
    @Binding var page: CollectionPage?

    var body: some View {
        if let info = home.quickReview,
           scope.isEmpty || info.count == 0 || info.loadID == scope,
           info.count > 0 || home.reviewItems(loadID: scope).contains(where: { $0.kind == "suggested" && !$0.later }) {
            OrganizerLink(symbol: "checkmark.rectangle.stack",
                          title: info.count > 0 ? "Resume Quick Review" : "Quick Review",
                          subtitle: info.count > 0 ? "\(info.reviewed) of \(info.count) marked" :
                            "Check clear matches in groups of 10, 25 or 50") {
                page = .quick(scope)
            }
        }
    }
}

/// Decode only the versioned, upright JPEGs. Both the crop and the enlarged view use these exact pixels.
private struct PrintedFace: Sendable {
    let image: CGImage
    let outline: CGRect?
    let crop: CGImage?

    init(_ face: QuickScans.Face) throws {
        guard let source = CGImageSourceCreateWithData(face.jpeg as CFData, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
            throw APIError.decodeError("One of the scans could not be displayed.")
        }
        self.image = image
        guard let box = face.box else { outline = nil; crop = nil; return }
        let rect = CGRect(x: box.x, y: box.y, width: box.width, height: box.height)
        outline = rect
        let bounds = CGRect(x: 0, y: 0, width: image.width, height: image.height)
        let area = rect.applying(CGAffineTransform(scaleX: bounds.width, y: bounds.height))
        let padding = max(3, area.height * 0.2)
        crop = image.cropping(to: area.insetBy(dx: -padding, dy: -padding).integral.intersection(bounds))
    }
}

private struct QuickPair: Sendable {
    let front, back: PrintedFace

    init(_ scans: QuickScans) throws {
        front = try PrintedFace(scans.front)
        back = try PrintedFace(scans.back)
    }
}

private struct QuickFaceView: View {
    let face: PrintedFace
    let title, clue: String
    let height: CGFloat
    @State private var zoom = false
    @State private var scale: CGFloat = 1
    @GestureState private var pinch: CGFloat = 1

    private var image: Image { Image(decorative: face.image, scale: 1) }

    var body: some View {
        Button { scale = 1; zoom = true } label: {
            VStack(spacing: 5) {
                image.resizable().scaledToFit()
                    .overlay {
                        if let box = face.outline {
                            GeometryReader { proxy in
                                RoundedRectangle(cornerRadius: 3).stroke(AppColors.accent, lineWidth: 3)
                                    .background(RoundedRectangle(cornerRadius: 3).stroke(.white.opacity(0.7), lineWidth: 6))
                                    .frame(width: box.width * proxy.size.width, height: box.height * proxy.size.height)
                                    .position(x: box.midX * proxy.size.width, y: box.midY * proxy.size.height)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity).frame(height: height)
                    .background(AppColors.raisedBackground).clipShape(RoundedRectangle(cornerRadius: 10))
                Group {
                    if let crop = face.crop {
                        Image(decorative: crop, scale: 1).resizable().scaledToFit()
                            .clipShape(RoundedRectangle(cornerRadius: 5))
                    } else { Color.clear }
                }.frame(height: 34)
                Text(title).font(.note).foregroundStyle(AppColors.muted)
                Text(clue).font(.item.bold()).foregroundStyle(AppColors.ink).multilineTextAlignment(.center)
            }.contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Enlarge \(title), \(clue)")
        .sheet(isPresented: $zoom) {
            VStack(spacing: 0) {
                CollectionHeader(title: "\(title) · \(clue)")
                GeometryReader { proxy in
                    ScrollView([.horizontal, .vertical]) {
                        let multiplier = min(5, max(1, scale * pinch))
                        image.resizable().scaledToFit()
                            .frame(width: proxy.size.width * multiplier, height: proxy.size.height * multiplier)
                    }
                    .simultaneousGesture(MagnifyGesture().updating($pinch) { value, state, _ in
                        state = value.magnification
                    }.onEnded { scale = min(5, max(1, scale * $0.magnification)) })
                }
                HStack {
                    Button("Zoom out", systemImage: "minus.magnifyingglass") { scale = max(1, scale - 1) }
                    Button("Zoom in", systemImage: "plus.magnifyingglass") { scale = min(5, scale + 1) }
                }.buttonStyle(.tonal).padding()
            }
            #if os(macOS)
            .frame(minWidth: 525, idealWidth: 680, minHeight: 525, idealHeight: 740)
            #endif
        }
    }
}

struct QuickReviewView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    let scope: String
    private enum Page { case loading, start, scan, summary, receipt }
    @State private var page: Page = .loading
    @State private var session: QuickSession?
    @State private var index = 0
    @State private var images: QuickPair?
    @State private var cache: [String: Task<QuickPair, Error>] = [:]
    @State private var checkVersion = ""
    @State private var problem: String?
    @State private var notice: String?
    @State private var saving = false
    @State private var discard = false
    @State private var inbox = false
    @State private var activeScope = ""

    private var current: QuickCandidate? {
        guard page == .scan, let session, session.items.indices.contains(index) else { return nil }
        return session.items[index]
    }

    var body: some View {
        VStack(spacing: 0) {
            CollectionHeader(title: "Quick Review", closeTitle: session?.items.isEmpty == false ? "Pause" : "Done",
                             saving: saving, closeAction: { dismiss() })
            if let problem {
                HStack {
                    NoticeBanner(text: problem, tone: .warn)
                    Button("Reload") {
                        Task {
                            await store.refresh()
                            await update(.open)
                        }
                    }.buttonStyle(.tonal).disabled(saving)
                }.padding(.horizontal)
            }
            if let notice { NoticeBanner(text: notice, tone: .accent).padding(.horizontal) }
            Group {
                switch page {
                case .loading: ProgressView("Checking current suggestions…").frame(maxHeight: .infinity)
                case .start: start
                case .scan: if let session, let item = current { scan(session, item: item) }
                case .summary: if let session { review(session) }
                case .receipt: if let session { receipt(session) }
                }
            }
            .frame(maxWidth: 780, maxHeight: .infinity)
            .disabled(saving || !store.connectionStatus.isOnline)
        }
        .background(AppColors.pageBackground)
        .interactiveDismissDisabled(saving)
        .task(id: store.collectionSource) {
            resetCache()
            session = nil
            activeScope = scope
            page = .loading
            await store.refresh()
            await update(.open)
        }
        .onDisappear {
            resetCache()
            Task { await store.refresh() }
        }
        .confirmationDialog("Discard these marks on all devices?", isPresented: $discard) {
            Button("Discard marks", role: .destructive) { send(.discard) }
        } message: { Text("The cards will stay in the review inbox.") }
        .sheet(isPresented: $inbox, onDismiss: { send(.open) }) { InboxView(initial: .groups(activeScope)) }
        #if os(macOS)
        .frame(minWidth: 580, idealWidth: 770, minHeight: 570, idealHeight: 815)
        #endif
    }

    private var start: some View {
        ScrollView {
            SectionCard(spacing: 16) {
                Text("Choose a group size").font(.title2.bold())
                Text(store.state.home?.receipt(activeScope)?.title ?? "All imports").font(.note).foregroundStyle(AppColors.muted)
                Text("Check the printed name and number against both scans. Only clear matches from the local checklist appear here.")
                    .font(.reading)
                HStack {
                    ForEach([10, 25, 50], id: \.self) { size in
                        Button { send(.start(size: size, loadID: activeScope)) } label: {
                            Text("Up to \(size)").frame(maxWidth: .infinity)
                        }.buttonStyle(size == 25 ? AppButtonStyle.primary : AppButtonStyle.tonal)
                    }
                }
                Text("Each mark is saved. Confirm the group to update the library.").font(.note).foregroundStyle(AppColors.muted)
                OrganizerLink(symbol: "checklist", title: "Review inbox",
                              subtitle: "Check uncertain identities and scan conflicts separately") { inbox = true }
            }.padding(16)
        }
    }

    private func scan(_ session: QuickSession, item: QuickCandidate) -> some View {
        let marked = session.marked.count
        let issue = store.quickReviewConfirmIssue(for: item.id)
        return VStack(spacing: 0) {
            if let issue { NoticeBanner(text: issue, tone: .warn) }
            GeometryReader { proxy in
                let height = max(165, min(420, proxy.size.height - 285))
                ScrollView {
                    VStack(spacing: 12) {
                        HStack {
                            Text("\(marked) of \(session.items.count) marked").font(.item.bold()).monospacedDigit()
                            ProgressView(value: Double(marked), total: Double(session.items.count)).tint(AppColors.accent)
                                .accessibilityLabel("Group progress")
                        }
                        HStack {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(CardLogic.nice(item.player)).font(.title2.bold())
                                Text("\(item.year) · \(CardLogic.nice(item.brand)) · #\(item.number)")
                                    .font(.reading).foregroundStyle(AppColors.muted)
                            }
                            Spacer()
                            Text(Double(item.ungraded).map { CardLogic.formatMoney($0) + " raw" } ?? "No price")
                                .font(.item.bold()).monospacedDigit()
                        }
                        if let images {
                            HStack(alignment: .top, spacing: 10) {
                                QuickFaceView(face: images.front, title: "Front", clue: CardLogic.nice(item.frontName), height: height)
                                QuickFaceView(face: images.back, title: "Back",
                                              clue: item.printedNumber.hasPrefix("#") ? item.printedNumber : "#\(item.printedNumber)",
                                              height: height)
                            }
                            #if os(iOS)
                            .simultaneousGesture(DragGesture(minimumDistance: 24).onEnded { gesture in
                                let dx = gesture.translation.width
                                guard abs(dx) > 76, abs(dx) > 1.7 * abs(gesture.translation.height),
                                      item.id == current?.id else { return }
                                choose(dx > 0 ? .confirm : .later)
                            })
                            #endif
                        } else {
                            ProgressView("Loading both sides…").frame(height: height + 80)
                        }
                        HStack {
                            Button("Previous", systemImage: "chevron.left") { show(index - 1) }
                                .keyboardShortcut(.leftArrow, modifiers: []).disabled(index == 0)
                            Spacer()
                            Text("\(index + 1) / \(session.items.count) · \(item.id)")
                                .font(.note).monospacedDigit().foregroundStyle(AppColors.muted)
                            Spacer()
                            Button("Next", systemImage: "chevron.right") { show(index + 1) }
                                .keyboardShortcut(.rightArrow, modifiers: []).disabled(index + 1 == session.items.count)
                        }.buttonStyle(.tonal).labelStyle(.iconOnly)
                        if item.choice != .clear {
                            HStack {
                                Text(item.choice == .confirm ? "Marked as a match" : "Marked for later").font(.item)
                                Spacer()
                                Button("Clear mark") { choose(.clear) }.buttonStyle(.tonal)
                            }
                        }
                        #if os(iOS)
                        Text("Swipe right to mark, left for later. Tap a scan to enlarge.").font(.note).foregroundStyle(AppColors.muted)
                        #else
                        Text("M marks a match · L saves for later · ← → browse").font(.note).foregroundStyle(AppColors.muted)
                        #endif
                    }.padding(16)
                }.id(item.id)
            }
            HStack(spacing: 8) {
                Button("Review (\(marked))") { page = .summary }.buttonStyle(.tonal)
                Spacer(minLength: 0)
                Button("Later") { choose(.later) }.keyboardShortcut("l", modifiers: []).buttonStyle(.tonal)
                Button("Mark match") { choose(.confirm) }.keyboardShortcut("m", modifiers: [])
                    .buttonStyle(.primary).disabled(images == nil || problem != nil || issue != nil)
            }.padding(12).background(AppColors.panelBackground)
        }
        .task(id: item.version) { await loadImages(session, item) }
    }

    private func review(_ session: QuickSession) -> some View {
        let marked = session.marked.count, matches = session.items.filter { $0.choice == .confirm }.count
        let left = session.items.count - marked
        let finishIssue = store.quickReviewFinishIssue(for: session)
        return VStack(spacing: 0) {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 16) {
                    Text("\(matches) \(matches == 1 ? "match" : "matches") · \(marked - matches) for later").font(.heading)
                    Text("Select a card to check it again. " + (left > 0 ? "\(left) unmarked will stay in the inbox." :
                        "One confirmation will save these choices.")).font(.reading).foregroundStyle(AppColors.muted)
                    ForEach(Array(session.items.enumerated()), id: \.element.id) { offset, item in
                        let itemHeld = item.choice == .confirm && store.quickReviewConfirmIssue(for: item.id) != nil
                        let action = item.choice == .clear ? "Unmarked" : item.choice == .confirm ? (itemHeld ? "Match · on hold" : "Match") : "Later"
                        OrganizerLink(symbol: itemHeld ? "exclamationmark.triangle" : item.choice == .clear ? "magnifyingglass" : "checkmark.circle",
                                      title: "\(CardLogic.nice(item.player)) · #\(item.number)",
                                      subtitle: "\(item.id) · \(action)") { show(offset) }
                    }
                    if let finishIssue { NoticeBanner(text: finishIssue, tone: .warn) }
                    Button("Discard group…") { discard = true }.buttonStyle(.tonal(.alert))
                }.padding(16)
            }
            HStack {
                Button("Back to scans") { show(session.next(after: -1) ?? index) }.buttonStyle(.tonal)
                Spacer()
                if marked > 0 {
                    Button("Confirm \(marked) \(marked == 1 ? "choice" : "choices")") { send(.finish) }
                        .buttonStyle(.primary).disabled(problem != nil || finishIssue != nil)
                }
            }.padding(12).background(AppColors.panelBackground)
        }
    }

    private func receipt(_ result: QuickSession) -> some View {
        ScrollView {
            SectionCard(spacing: 16) {
                Label("\(result.confirmed?.count ?? 0) confirmed", systemImage: "checkmark.circle").font(.title2.bold())
                Text("\(result.priced ?? 0) priced · \(result.later ?? 0) saved for later · \(result.remaining ?? 0) unmarked")
                    .font(.reading)
                Text("These choices were saved together. You can undo the group in Activity.")
                    .font(.note).foregroundStyle(AppColors.muted)
                if let id = result.activityID {
                    Button("Undo this group") { undo(id) }.buttonStyle(.tonal)
                }
                HStack {
                    Button("Review inbox") { inbox = true }.buttonStyle(.tonal)
                    Spacer()
                    Button("Next group") { page = .start }.buttonStyle(.primary)
                }
            }.padding(16)
        }
    }

    private func resetCache() {
        for task in cache.values { task.cancel() }
        cache.removeAll()
        images = nil
        checkVersion = ""
    }

    private func show(_ position: Int) {
        guard !saving, session?.items.indices.contains(position) == true else { return }
        index = position
        images = nil
        checkVersion = ""
        page = .scan
    }

    private func loadImages(_ session: QuickSession, _ item: QuickCandidate) async {
        guard let client = store.client, current?.version == item.version else { return }
        let source = store.collectionSource
        checkVersion = item.version
        let wanted = Array(session.items[index...].prefix(4))
        let keep = Set(wanted.map(\.version))
        for key in Array(cache.keys) where !keep.contains(key) {
            cache.removeValue(forKey: key)?.cancel()
        }
        for candidate in wanted where cache[candidate.version] == nil {
            cache[candidate.version] = Task.detached(priority: candidate.id == item.id ? .userInitiated : .utility) {
                try Task.checkCancellation()
                return try await QuickPair(client.quickScans(candidate))
            }
        }
        do {
            let loaded = try await cache[item.version]?.value
            guard !Task.isCancelled, current?.version == item.version, checkVersion == item.version,
                  store.isCurrent(client), source == store.collectionSource else { return }
            images = loaded
        } catch {
            guard !Task.isCancelled, current?.version == item.version, store.isCurrent(client), source == store.collectionSource else { return }
            cache[item.version] = nil
            problem = error.localizedDescription
        }
    }

    private func choose(_ choice: QuickChoice) {
        guard let current, !saving, choice != .confirm || (images != nil && problem == nil) else { return }
        if choice == .confirm, let issue = store.quickReviewConfirmIssue(for: current.id) {
            problem = issue
            return
        }
        send(.mark(current.id, choice))
    }

    private func send(_ action: QuickAction) {
        Task { await update(action) }
    }

    private func update(_ action: QuickAction) async {
        guard !saving else { return }
        guard store.connectionStatus.isOnline, let client = store.client else {
            problem = "Reconnect to the library to continue."
            return
        }
        let source = store.collectionSource
        saving = true
        problem = nil
        notice = nil
        defer { saving = false }
        do {
            let result = try await store.quickReview(action, session: session)
            guard store.isCurrent(client), source == store.collectionSource else { return }
            session = result
            switch action {
            case .open, .start:
                resetCache()
                index = result.next(after: -1) ?? 0
                if result.items.isEmpty {
                    page = result.activityID != nil && result.loadID == activeScope ? .receipt : .start
                } else {
                    activeScope = result.loadID
                    page = result.marked.count == result.items.count ? .summary : .scan
                    if let current { await loadImages(result, current) }
                }
            case .mark(_, let choice):
                if choice == .clear { return }
                if let next = result.next(after: index) {
                    index = next
                    images = nil
                } else { page = .summary }
            case .finish:
                resetCache()
                page = .receipt
                await store.refresh()
            case .discard:
                resetCache()
                page = .start
                await store.refresh()
            }
        } catch is CancellationError {
            return
        } catch {
            if store.isCurrent(client), source == store.collectionSource { problem = error.localizedDescription }
        }
    }

    private func undo(_ id: String) {
        guard !saving, let client = store.client else { return }
        let source = store.collectionSource
        saving = true
        Task {
            defer { saving = false }
            do {
                _ = try await client.undoChange(id)
                guard store.isCurrent(client), source == store.collectionSource else { return }
                session = nil
                page = .start
                notice = "Group undone. The previous suggestions are back."
                await store.refresh()
            } catch {
                if store.isCurrent(client), source == store.collectionSource { problem = error.localizedDescription }
            }
        }
    }
}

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
    @State private var proposal: Proposal?
    @State private var saved: RepairResult?
    @State private var verified = false
    @State private var saving = false
    @State private var loading = false
    @State private var error: String?
    @State private var message: String?
    @State private var page: CollectionPage?
    @State private var generation = 0

    private struct Proposal {
        let request: RepairRequest
        let preview: RepairPreview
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

    var body: some View {
        VStack(spacing: 0) {
            CollectionHeader(title: proposal == nil ? "Scan repair" : "Preview repair",
                             closeTitle: cleanup == nil ? "Done" : "Back to cleanup", saving: saving)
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
                        else if let proposal { preview(proposal) }
                        else if focus != nil {
                            if cleanup == nil { navigation }
                            if let detail { comparison(detail, proxy: proxy) }
                        } else { list }
                        if loading { ProgressView("Checking scans…").frame(maxWidth: .infinity) }
                    }
                    .frame(maxWidth: 840).frame(maxWidth: .infinity).padding(16)
                    .disabled(saving)
                }
                .id(proposal != nil ? "preview" : saved != nil ? "saved" : focus ?? "list")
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
                            CachedCardImage(relativePath: card.frontFile, width: 180, version: 0)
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
        SectionCard(padding: 14) {
            HStack {
                Text(current.id).font(.heading)
                Spacer()
                Text("Card \(current.place) of \(current.total) in load").font(.note).foregroundStyle(AppColors.muted)
            }
            HStack(alignment: .top, spacing: 10) {
                ForEach(RepairSide.allCases, id: \.self) { side in
                    VStack(spacing: 9) {
                        RepairFaceView(scan: current, side: side, height: 255, showReadAs: true)
                        ReplaceOneFace(side: side, hasPhoto: hasPhoto(current, side)) { data in
                            request(RepairRequest(card: current, side: side, source: .replacement(data)))
                        } failed: { error = $0 }
                    }
                }
            }
            CaptureIssuesView(issues: detail.issues)
            if detail.canDismiss == true {
                Text("Happy with the photos? Dismiss the quality reminder. Pairing and missing-side checks stay open.")
                    .font(.note).foregroundStyle(AppColors.muted)
                Button("Dismiss quality reminder") { dismissReminder(current) }
                    .buttonStyle(.tonal).disabled(!store.connectionStatus.isOnline)
            }
            if current.manual {
                Text("Your manually saved identity will be kept.").font(.note).foregroundStyle(AppColors.muted)
            }
            reviewIdentity(current.id)
        }.disabled(loading)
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
                        Text("\(other.id) · \(other.place)").font(.item.bold())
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
                                .disabled(!hasPhoto(other, side) || !hasPhoto(current, side))
                            }
                        }.buttonStyle(.tonal).controlSize(.small)
                    }
                }
            }.disabled(loading)
        }
    }

    private func hasPhoto(_ scan: RepairScan, _ side: RepairSide) -> Bool {
        !scan.path(side, fallback: store.card(withId: scan.id)).isEmpty
    }

    @ViewBuilder private func preview(_ proposal: Proposal) -> some View {
        let request = proposal.request, result = proposal.preview
        let exchange = request.scans.count > 1
        Button("Back to scans") { self.proposal = nil; error = nil; verified = false }.buttonStyle(.tonal)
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
                                highlighted: side == request.side)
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
            .font(.item.weight(.medium)).tint(AppColors.accent)
        Button(exchange ? "Exchange \(request.side.rawValue)s" : "Replace \(request.side.rawValue)") {
            save(proposal)
        }.buttonStyle(.primary).disabled(!verified || !store.connectionStatus.isOnline || saving)
    }

    private func finished(_ result: RepairResult) -> some View {
        SectionCard(spacing: 16) {
            Label(result.reviewed == true ? "Quality reminder dismissed" : "Scans saved and remeasured",
                  systemImage: "checkmark.circle").font(.heading)
            Text(result.cardIDs.joined(separator: " · ")).font(.item)
            if !result.manual.isEmpty { Text("Manually entered identities were kept.").font(.reading) }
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
        if cleanup == nil, let item = store.state.identityQueue?.items.first(where: { $0.id == id }) {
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
        saved = nil
        proposal = nil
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
            let data = try await client.repairDetail(id, around: around)
            if data.card.frontFile == nil { await store.refresh() }
            guard !Task.isCancelled, ticket == generation, source == store.collectionSource else { return }
            detail = data
            error = nil
        } catch {
            if !Task.isCancelled && ticket == generation { self.error = error.localizedDescription }
        }
    }

    private func request(_ request: RepairRequest) {
        guard let client = store.client, !loading, request.card.id == focus else { return }
        error = nil
        message = nil
        verified = false
        generation += 1
        let ticket = generation
        loading = true
        Task {
            defer { if ticket == generation { loading = false } }
            do {
                let result = try await client.previewRepair(request)
                guard ticket == generation else { return }
                proposal = Proposal(request: request, preview: result)
            } catch {
                if ticket == generation { self.error = error.localizedDescription }
            }
        }
    }

    private func dismissReminder(_ card: RepairScan) {
        guard !saving, let client = store.client, store.connectionStatus.isOnline else { return }
        saving = true
        error = nil
        let source = store.collectionSource
        Task {
            defer { saving = false }
            do {
                let result = try await client.dismissQualityReminder(card)
                guard source == store.collectionSource else { return }
                await store.refresh()
                guard source == store.collectionSource else { return }
                finish(result)
            } catch { self.error = error.localizedDescription }
        }
    }

    private func save(_ proposal: Proposal) {
        guard verified && !saving else { return }
        saving = true
        error = nil
        Task {
            defer { saving = false }
            do {
                let result = try await store.repairScans(proposal.request, preview: proposal.preview, verified: true)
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
    @State private var zoom = false
    private var path: String {
        scan.path(side, fallback: store.card(withId: scan.id))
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
            Text(label).font(.note.bold())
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
                    version: 1, geometry: nil, initialShowOverlay: false, rotation: angle)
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
            CachedCardImage(relativePath: path, width: height < 180 ? 360 : 960, version: 1)
                .id(scan.version)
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

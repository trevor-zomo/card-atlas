import CardGradingKit
import SwiftUI
import UniformTypeIdentifiers

#if os(iOS)
import PhotosUI
import UIKit
#elseif os(macOS)
import AppKit
#endif

struct CardShowScannerView: View {
    @EnvironmentObject private var store: AppStore
    let engine: OnDeviceVisionEngine
    var onSelectOwnedCard: ((Card) -> Void)? = nil

    // Pin the destination before the camera or picker can suspend. A late back
    // may only attach to the front that requested it.
    private enum PhotoRequest {
        case front(CaptureDraft)
        case back(UUID)
        case savedPreview
    }
    @State private var draft: CaptureDraft?
    @State private var handling: ImageHandling?
    @State private var pickerRequest: PhotoRequest?

    @State private var indexStats: OnDeviceIndexStats = .empty
    @State private var indexingProgress: (done: Int, total: Int)?
    @State private var isScanning: Bool = false
    @State private var isUploadingNewCard: Bool = false
    @StateObject private var reviewer = PhotoCheckController()
    @State private var lastScannedImageData: Data?
    @State private var scanResult: OnDeviceCardScanResult?
    @State private var errorMessage: String?

    // What the set lists on the device say of the photographed card (see GuideMatcher)
    @State private var guideMatch: GuideMatch?
    @State private var chosenCandidateId: String?
    /// The photo of the back of the same card, when the owner added one, and the text read on it.
    @State private var backPhotoData: Data?
    @State private var backLines: [ReadLine] = []
    /// The next photo is the back of the card that was just photographed.
    @State private var isWaitingForBack: Bool = false
    /// Says that the card was kept to be added to the library.
    @State private var keptNote: String?

    #if os(iOS)
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var camera = CardCameraController()
    @State private var autoScanEnabled: Bool = false
    @State private var showPhotoPicker = false
    @State private var photoPickerItem: PhotosPickerItem?
    @State private var lockStartedAt: Date?
    @State private var lastAutoScanAt: Date = .distantPast
    #elseif os(macOS)
    @State private var showFileImporter: Bool = false
    @State private var isDropTargeted: Bool = false
    #endif

    private var needsIndexing: Bool {
        indexStats.totalCachedCount > 0 && indexStats.indexedCount < indexStats.totalCachedCount
    }

    private var isIndexingNow: Bool {
        indexStats.isIndexing || indexingProgress != nil
    }

    var body: some View {
        Group {
            #if os(iOS)
            iosScannerBody
            #else
            macOSTesterBody
            #endif
        }
        .photoChecks(reviewer)
        .task(id: "\(store.keptCards.count)|\(store.cacheStats.cachedImages)") {
            indexStats = await engine.stats(for: store.keptCards, cache: store.cache)
        }
        .onAppear {
            if store.scanBatch.isEmpty { store.scanBatch = store.batches.last ?? "box01" }
        }
    }

    // MARK: - iOS Full-Bleed Live Card-Show Viewfinder

    #if os(iOS)
    private var iosScannerBody: some View {
        ZStack {
            AppColors.stageBackground
                .ignoresSafeArea()

            if camera.cameraAvailable && !camera.permissionDenied {
                CardCameraPreview(camera: camera)
                    .ignoresSafeArea()
            } else if camera.starting {
                ProgressView("Starting camera…").foregroundStyle(.white).tint(.white)
            } else {
                unavailableStage
            }

            // Top & Bottom Floating Collector Overlays
            VStack(spacing: 12) {
                iosTopOverlayBar
                    .padding(.horizontal, 14)
                    .padding(.top, 10)

                if let errorMessage {
                    NoticeBanner(text: errorMessage, tone: .alert)
                        .padding(.horizontal, 14)
                }

                Spacer(minLength: 8)

                if camera.cameraAvailable && (scanResult == nil || isWaitingForBack) {
                    Text(camera.guide.hint.text)
                        .font(.subheadline.weight(.medium))
                        .multilineTextAlignment(.center)
                        .foregroundStyle(.white)
                        .padding(10)
                        .background(Color.black.opacity(0.72), in: RoundedRectangle(cornerRadius: 12))
                        .padding(.horizontal)
                }

                if let result = scanResult, !isWaitingForBack {
                    ViewThatFits(in: .vertical) {
                        resultCard(result).fixedSize(horizontal: false, vertical: true)
                        ScrollView {
                            resultCard(result)
                        }
                        .scrollDismissesKeyboard(.interactively)
                    }
                    .disabled(isScanning || isUploadingNewCard)
                    .padding(.horizontal, 12)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
                }

                iosBottomControlsBar
                    .disabled(isScanning || isUploadingNewCard)
                    .padding(.horizontal, 16)
                    .padding(.bottom, 16)
            }
            .animation(.spring(response: 0.30, dampingFraction: 0.84), value: scanResult)
        }
        .onAppear {
            camera.start()
        }
        .onDisappear {
            camera.stop()
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { camera.stop() }
            if phase == .active { camera.start() }
        }
        .onChange(of: camera.isCardLocked) { _, locked in
            handleCardLockTransition(locked: locked)
        }
        .onChange(of: autoScanEnabled) { _, _ in
            handleCardLockTransition(locked: camera.isCardLocked)
        }
        .photosPicker(isPresented: $showPhotoPicker, selection: $photoPickerItem, matching: .images)
        .onChange(of: photoPickerItem) { _, item in
            guard let item, let request = pickerRequest else { return }
            Task { await analyzePickedPhoto(item, for: request) }
        }
    }

    private var nextPhoto: PhotoRequest {
        if isWaitingForBack, let draft { return .back(draft.id) }
        return .front(store.captureDraft())
    }

    private var unavailableStage: some View {
        VStack(spacing: 16) {
            if let data = lastScannedImageData, let img = UIImage(data: data) {
                GeometryReader { geo in
                    ZStack {
                        Image(uiImage: img)
                            .resizable()
                            .aspectRatio(contentMode: .fit)
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                    .frame(width: geo.size.width, height: geo.size.height)
                }
                .padding(.top, 70)
                .padding(.bottom, scanResult == nil ? 110 : 280)
                .padding(.horizontal, 24)
            } else {
                VStack(spacing: 12) {
                    ZStack {
                        Circle()
                            .fill(Color.white.opacity(0.10))
                            .frame(width: 68, height: 68)
                        Image(systemName: "camera.badge.ellipsis")
                            .font(.title.weight(.semibold))
                            .foregroundStyle(AppColors.stageAccent)
                    }
                    Text(camera.permissionDenied
                         ? "Allow camera access"
                         : "Camera unavailable")
                        .font(.sectionTitle)
                        .foregroundStyle(.white)
                    Text(camera.permissionDenied
                         ? "Open Settings to allow camera access, or choose a photo below."
                         : "Choose a photo below to look for this card in your library and saved checklists.")
                        .font(.reading)
                        .foregroundStyle(.white.opacity(0.70))
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 32)
                }
            }
        }
    }

    private var iosTopOverlayBar: some View {
        VStack(spacing: 8) {
            HStack(spacing: 8) {
                if isWaitingForBack {
                    backPrompt
                } else {
                    neuralIndexPill
                    Spacer()
                }

                if camera.cameraAvailable {
                    Button {
                        camera.toggleTorch()
                    } label: {
                        Image(systemName: camera.torchOn ? "flashlight.on.fill" : "flashlight.off.fill")
                            .font(.item.weight(.semibold))
                            .foregroundStyle(camera.torchOn ? Color.black : Color.white)
                            .frame(width: 36, height: 36)
                            // (lit: the control turned round, white with a dark symbol)
                            .background(camera.torchOn ? Color.white : Color.clear, in: Circle())
                            .stageGlass(in: Circle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(camera.torchOn ? "Turn off light" : "Turn on light")
                }
            }

            if !isWaitingForBack {
                HStack(spacing: 8) {
                    lookingThroughMenu
                    Spacer(minLength: 0)
                }
            }

            if !isWaitingForBack && needsIndexing && !isIndexingNow {
                HStack(spacing: 8) {
                    StatusDot(tone: .warn)
                    Text("Prepare saved card photos for offline matching.")
                        .font(.fine.weight(.medium))
                        .foregroundStyle(.white.opacity(0.92))
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer()
                    Button("Prepare offline matches") {
                        Task { await runOfflineIndexing() }
                    }
                    .font(.fine.weight(.bold))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(Color.white, in: Capsule())
                    .foregroundStyle(.black)
                    .buttonStyle(.plain)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .stageGlass(in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            }
        }
    }

    /// Leave the viewfinder clear while taking the second side. Cancel returns to the same result.
    private var backPrompt: some View {
        HStack(spacing: 10) {
            if let data = lastScannedImageData, let front = UIImage(data: data) {
                Image(uiImage: front).resizable().scaledToFit()
                    .frame(width: 40, height: 56)
                    .accessibilityLabel("Front of this card")
            }
            Text(camera.cameraAvailable ? "Flip this card and photograph the back." : "Choose the back from Photos.")
                .font(.subheadline.weight(.medium)).fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            Button("Cancel") {
                lockStartedAt = nil
                errorMessage = nil
                isWaitingForBack = false
            }
            .frame(minHeight: 44).disabled(isScanning)
        }
        .foregroundStyle(.white)
        .padding(10)
        .background(Color.black.opacity(0.72), in: RoundedRectangle(cornerRadius: 12))
    }

    private var iosBottomControlsBar: some View {
        HStack(spacing: 18) {
            Button {
                lockStartedAt = nil
                pickerRequest = nextPhoto
                showPhotoPicker = true
            } label: {
                VStack(spacing: 4) {
                    Image(systemName: "photo.on.rectangle")
                        .font(.title3)
                    Text("Photos")
                        .font(.fine.weight(.semibold))
                }
                .foregroundStyle(.white)
                .frame(width: 62, height: 56)
                .stageGlass(in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            }

            Spacer()

            // Primary Shutter Button
            Button {
                let request = nextPhoto
                Task { await captureAndAnalyzeFromCamera(for: request) }
            } label: {
                ZStack {
                    // (the shutter is white; it is the accent once a card is held in the frame)
                    Circle()
                        .strokeBorder(camera.isCardLocked ? AppColors.stageAccent : Color.white, lineWidth: 4)
                        .frame(width: 72, height: 72)
                    Circle()
                        .fill(isScanning ? Color.white : (camera.isCardLocked ? Color(hex: 0x5863F2) : Color.white))
                        .frame(width: 58, height: 58)
                    if isScanning {
                        ProgressView()
                            .tint(.black)
                    } else {
                        Image(systemName: "viewfinder")
                            .font(.title2.weight(.bold))
                            .foregroundStyle(camera.isCardLocked ? .white : .black)
                    }
                }
                .shadow(color: .black.opacity(0.4), radius: 10, y: 4)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(isWaitingForBack ? "Photograph back" : "Photograph front")
            .disabled(!camera.cameraAvailable || isScanning)
            .opacity(camera.cameraAvailable ? 1.0 : 0.45)

            Spacer()

            // Auto-Scan Toggle
            Button {
                autoScanEnabled.toggle()
            } label: {
                VStack(spacing: 4) {
                    Image(systemName: autoScanEnabled ? "bolt.circle.fill" : "bolt.circle")
                        .font(.title3)
                    Text(autoScanEnabled ? "Auto On" : "Auto")
                        .font(.fine.weight(.semibold))
                }
                .foregroundStyle(autoScanEnabled ? Color.black : Color.white)
                .frame(width: 62, height: 56)
                .background(
                    autoScanEnabled ? Color.white : Color.clear,
                    in: RoundedRectangle(cornerRadius: 16, style: .continuous)
                )
                .stageGlass(in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            }
            .buttonStyle(.plain)
            .disabled(!camera.cameraAvailable)
        }
    }

    private func handleCardLockTransition(locked: Bool) {
        guard autoScanEnabled, locked, scanResult == nil || isWaitingForBack, !isScanning, !isUploadingNewCard,
              !showPhotoPicker, camera.cameraAvailable else {
            lockStartedAt = nil
            return
        }
        let now = Date()
        guard now.timeIntervalSince(lastAutoScanAt) >= 2.2 else { return }
        lockStartedAt = now
        let request = nextPhoto

        Task {
            try? await Task.sleep(for: .milliseconds(650))
            guard !Task.isCancelled,
                  autoScanEnabled,
                  camera.isCardLocked, scanResult == nil || isWaitingForBack,
                  !isScanning, !isUploadingNewCard, !showPhotoPicker,
                  lockStartedAt == now else {
                return
            }
            lastAutoScanAt = Date()
            await captureAndAnalyzeFromCamera(for: request)
        }
    }

    private func captureAndAnalyzeFromCamera(for request: PhotoRequest) async {
        guard !isScanning, !isUploadingNewCard else { return }
        isScanning = true
        errorMessage = nil
        defer { isScanning = false }

        guard let data = await camera.capturePhotoJPEG() else {
            errorMessage = "Could not capture frame. Try tapping again or pick a photo."
            return
        }
        await analyzeImageBytes(data, for: request)
    }

    private func analyzePickedPhoto(_ item: PhotosPickerItem, for request: PhotoRequest) async {
        defer { photoPickerItem = nil }
        guard !isScanning, !isUploadingNewCard else { return }
        isScanning = true
        errorMessage = nil
        defer { isScanning = false }

        guard let raw = try? await item.loadTransferable(type: Data.self) else {
            errorMessage = "Could not load selected photo."
            return
        }
        let normalized = await Task.detached { CardPhoto.jpeg(raw) }.value
        guard let jpeg = normalized else {
            errorMessage = "Couldn’t open that photo. Choose another image."
            return
        }
        await analyzeImageBytes(jpeg, for: request)
    }
    #endif

    // MARK: - macOS Offline Drag-and-Drop / Picker Tester

    #if os(macOS)
    private var macOSTesterBody: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                macHeaderBar
                    .disabled(isUploadingNewCard)
                macStageCard

                if let errorMessage {
                    NoticeBanner(text: errorMessage, tone: .alert)
                }

                if let result = scanResult {
                    resultCard(result)
                        .disabled(isScanning || isUploadingNewCard)
                }
            }
            .frame(maxWidth: 920)
            .frame(maxWidth: .infinity)
            .padding(18)
        }
        .background(AppColors.pageBackground)
        .fileImporter(isPresented: $showFileImporter, allowedContentTypes: [.image]) { result in
            switch result {
            case .success(let url):
                guard let request = pickerRequest else { return }
                Task { await analyzeMacFileURL(url, for: request) }
            case .failure(let error):
                errorMessage = error.localizedDescription
            }
        }
    }

    private var macHeaderBar: some View {
        SectionCard(spacing: 10) {
            HStack(alignment: .center, spacing: 12) {
                ZStack {
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .fill(AppColors.accentSoft)
                        .frame(width: 44, height: 44)
                    Image(systemName: "viewfinder")
                        .font(.title3.weight(.semibold))
                        .foregroundStyle(AppColors.accent)
                }

                VStack(alignment: .leading, spacing: 2) {
                    Text("Check a card photo")
                        .font(.sectionTitle)
                    Text("Choose the front and check the match. Add the back if you have it. Check whether the paper is loose or protected, then select Add to Library.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }

                Spacer(minLength: 8)

                neuralIndexPill
            }

            HStack(spacing: 10) {
                Button {
                    pickerRequest = .front(store.captureDraft())
                    showFileImporter = true
                } label: {
                    Label("Choose card photo\u{2026}", systemImage: "photo")
                }
                .buttonStyle(.primary)
                .disabled(isScanning)

                if needsIndexing {
                    Button {
                        Task { await runOfflineIndexing() }
                    } label: {
                        Label("Prepare offline matches", systemImage: "cpu")
                    }
                    .buttonStyle(.tonal)
                    .disabled(isIndexingNow)
                } else if indexStats.totalCachedCount > 0 {
                    Button {
                        Task { await runOfflineIndexing() }
                    } label: {
                        Label("Refresh matches", systemImage: "arrow.triangle.2.circlepath")
                    }
                    .buttonStyle(.tonal)
                    .disabled(isIndexingNow)
                }

                if store.keptCards.contains(where: { !$0.frontFile.isEmpty }) {
                    Button {
                        Task { await testCachedLibraryCard() }
                    } label: {
                        Label("Try a saved card", systemImage: "sparkles")
                    }
                    .buttonStyle(.tonal)
                    .disabled(isScanning || store.preparedTarget != nil)
                }

                lookingThroughMenu

                Spacer()

                if isScanning {
                    HStack(spacing: 6) {
                        ProgressView().controlSize(.small)
                        Text("Reading card\u{2026}")
                            .font(.note.weight(.medium))
                            .foregroundStyle(AppColors.muted)
                    }
                }
            }
        }
    }

    private var macStageCard: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(isDropTargeted ? AppColors.accentSoft : AppColors.panelBackground)
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .strokeBorder(
                    isDropTargeted ? AppColors.accent : AppColors.hairlineStrong,
                    style: StrokeStyle(lineWidth: isDropTargeted ? 2 : 1, dash: isDropTargeted ? [] : [5, 4])
                )

            if let data = lastScannedImageData, let img = NSImage(data: data) {
                HStack(spacing: 20) {
                    ZStack {
                        Image(nsImage: img)
                            .resizable()
                            .aspectRatio(contentMode: .fit)
                            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                            .overlay {
                                if let quad = scanResult?.detectedQuadNormalized, quad.count == 4 {
                                    GeometryReader { geo in
                                        MacQuadShape(points: quad, size: geo.size)
                                            .stroke(
                                                AppColors.stageAccent,
                                                style: StrokeStyle(lineWidth: 2.5, lineCap: .round, lineJoin: .round)
                                            )
                                    }
                                }
                            }
                    }
                    .frame(maxWidth: 220, maxHeight: 280)

                    VStack(alignment: .leading, spacing: 10) {
                        Text("Details found on this card")
                            .font(.heading)
                            .foregroundStyle(AppColors.ink)

                        if let result = scanResult {
                            FlowLayout(spacing: 6) {
                                PillBadge(text: "\(result.processingMs) ms", tone: .neutral, systemImage: "bolt.fill", compact: true)
                                if !result.extractedYear.isEmpty {
                                    PillBadge(text: result.extractedYear, tone: .neutral, compact: true)
                                }
                                if !result.extractedBrand.isEmpty {
                                    PillBadge(text: result.extractedBrand, tone: .neutral, compact: true)
                                }
                                if !result.extractedCardNumber.isEmpty {
                                    PillBadge(text: "#\(result.extractedCardNumber)", tone: .neutral, compact: true)
                                }
                                if result.detectedQuadNormalized != nil {
                                    PillBadge(text: "Edges found", tone: .good, systemImage: "viewfinder", compact: true)
                                }
                            }

                            if !result.extractedPlayer.isEmpty {
                                Text("Player \(result.extractedPlayer)")
                                    .font(.item.weight(.semibold))
                                    .foregroundStyle(AppColors.ink)
                            }

                            if !result.recognizedLines.isEmpty {
                                Text("Text found \(result.recognizedLines.prefix(6).joined(separator: " \u{00b7} "))")
                                    .font(.note)
                                    .foregroundStyle(AppColors.muted)
                                    .lineLimit(3)
                            }
                        }

                        Spacer(minLength: 4)

                        Text("Dropping a new front here replaces this preview.")
                            .font(.fine)
                            .foregroundStyle(AppColors.muted)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(20)
            } else {
                VStack(spacing: 12) {
                    Image(systemName: isDropTargeted ? "viewfinder.circle.fill" : "photo.badge.arrow.down")
                        .font(.largeTitle.weight(.medium))
                        .foregroundStyle(isDropTargeted ? AppColors.accent : AppColors.muted)
                    Text(isDropTargeted ? "Drop to check this card" : "Drop a photo of the front here")
                        .font(.heading)
                        .foregroundStyle(AppColors.ink)
                    Text("Keep all four corners visible. Your Mac checks the photo against the cards and checklists saved on this device.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                        .multilineTextAlignment(.center)
                        .frame(maxWidth: 460)
                }
                .padding(32)
            }
        }
        .frame(minHeight: 240)
        .dropDestination(for: URL.self) { urls, _ in
            guard !isScanning && !isUploadingNewCard else { return false }
            guard urls.count == 1, let url = urls.first, url.isFileURL else {
                errorMessage = "Drop one card photo at a time. Use Add cards to import a folder."
                return false
            }
            let request = PhotoRequest.front(store.captureDraft())
            Task { await analyzeMacFileURL(url, for: request) }
            return true
        } isTargeted: { isDropTargeted = $0 }
    }

    private func analyzeMacFileURL(_ url: URL, for request: PhotoRequest) async {
        guard !isScanning && !isUploadingNewCard else { return }
        isScanning = true
        errorMessage = nil
        defer { isScanning = false }

        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }

        guard let data = await Task.detached(priority: .userInitiated, operation: {
            ScanFolder.jpegData(from: url)
        }).value else {
            errorMessage = "Could not read image file \(url.lastPathComponent)."
            return
        }
        await analyzeImageBytes(data, for: request)
    }

    private func testCachedLibraryCard() async {
        guard !isScanning, !isUploadingNewCard, store.preparedTarget == nil else { return }
        isScanning = true
        errorMessage = nil
        defer { isScanning = false }

        for card in store.keptCards where !card.frontFile.isEmpty {
            if let data = await store.loadImageData(relativePath: card.frontFile, width: 360) {
                await analyzeImageBytes(data, for: .savedPreview)
                return
            }
        }
        errorMessage = "No cached card thumbnails available yet. Sync or browse cards first."
    }
    #endif

    // MARK: - The Set That the Owner Is Looking Through

    /// At a table with a box of one set, the owner says which: its cards then go first.
    private var lookingThroughMenu: some View {
        let sets = store.guideMatcher?.guide.sets ?? []
        let current = sets.first { $0.id == store.lookingThroughSet }

        return Menu {
            Button {
                store.lookingThroughSet = ""
            } label: {
                if current == nil { Label("Any set", systemImage: "checkmark") } else { Text("Any set") }
            }
            ForEach(sets) { set in
                Button {
                    store.lookingThroughSet = set.id
                } label: {
                    if set.id == current?.id { Label(set.title, systemImage: "checkmark") } else { Text(set.title) }
                }
            }
        } label: {
            HStack(spacing: 5) {
                Image(systemName: "books.vertical.fill")
                    .font(.fine)
                Text(sets.isEmpty
                    ? "No set lists on this device"
                    : (current.map { "Looking through \($0.title)" } ?? "Looking through: any set"))
                    .font(.note.weight(.semibold))
                    .lineLimit(1)
                if !sets.isEmpty {
                    Image(systemName: "chevron.down")
                        .font(.fine.weight(.bold))
                        .imageScale(.small)
                        .opacity(0.55)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            #if os(iOS)
            .foregroundStyle(.white)
            .stageGlass(in: Capsule())
            #else
            .foregroundStyle(AppColors.ink)
            .background(AppColors.chipBackground, in: Capsule())
            .contentShape(Capsule())
            #endif
        }
        .buttonStyle(.plain)
        #if os(macOS)
        .menuStyle(.button)
        .menuIndicator(.hidden)
        .fixedSize()
        #endif
        .disabled(sets.isEmpty)
        .onChange(of: store.lookingThroughSet) { _, _ in
            Task { await matchAgainstLists() }
        }
    }

    // MARK: - What the Set Lists Say

    /// The card as the set lists name and price it; without lists on the device (or when nothing
    /// of them fits) what is known of it from the owner's own cards.
    @ViewBuilder
    private func resultCard(_ result: OnDeviceCardScanResult) -> some View {
        if let match = guideMatch, !match.candidates.isEmpty {
            let chosen = match.candidates.first { $0.id == chosenCandidateId } ?? match.candidates[0]
            let ownership = GuideMatcher.ownership(of: chosen, cards: store.keptCards, sets: store.state.sets)
            // the colour says "yours" or "missing" only of a card that the photo or the owner settled on
            let settled = match.confidence == .sure || match.confidence == .likely
                || !match.answer.contains { $0.id == chosen.id }
            // (green: a card that is yours; gold: one that a set of yours is missing)
            let tone: BadgeTone? = switch ownership {
            case .owned where settled: .good
            case .missing where settled: .gold
            default: nil
            }
            SectionCard(tone: tone, padding: 16, spacing: 10) {
                GuideResultCard(
                    match: match,
                    chosenId: $chosenCandidateId,
                    onClose: { clearResult() },
                    onOpenCard: onSelectOwnedCard
                )
                addToLibraryRow(primary: ownership == .notInLibrary)
            }
        } else {
            collectorHUDCard(result)
        }
    }

    /// Keeps the photographed card to add it to the library: on the device first, and on the server
    /// as soon as it can take it.
    @ViewBuilder
    private func addToLibraryRow(primary: Bool) -> some View {
        if let keptNote {
            Label(keptNote, systemImage: "tray.and.arrow.down.fill")
                .font(.note.weight(.medium))
                .foregroundStyle(AppColors.good)
                .fixedSize(horizontal: false, vertical: true)
        } else if draft == nil {
            Label("Saved preview. Choose a new photo to add a card.", systemImage: "photo")
                .font(.note).foregroundStyle(AppColors.muted)
        } else if let fields = Binding($draft), lastScannedImageData != nil {
            let photo = fields.wrappedValue
            let declared = handling?.applying(to: photo)
            let conflict = store.captureConflict(declared ?? photo)
            VStack(spacing: 8) {
                if let target = photo.target {
                    Label("Rescanning \(target.cardID). Use photos of this physical copy.", systemImage: "viewfinder")
                        .font(.note.weight(.medium))
                        .fixedSize(horizontal: false, vertical: true)
                }
                CaptureConflictNotice(draft: fields)
                backControls
                    .disabled(conflict != nil)
                HStack {
                    Text("Box").font(.note.weight(.medium))
                    TextField("Box name", text: fields.batch)
                        .textFieldStyle(.roundedBorder)
                        .autocorrectionDisabled()
                        .accessibilityLabel("Box name")
                    if !store.batches.isEmpty {
                        Menu("Boxes") {
                            ForEach(store.batches, id: \.self) { box in
                                Button(box) { fields.batch.wrappedValue = box }
                            }
                        }
                        .fixedSize()
                    }
                }
                .disabled(photo.target != nil)
                BoxNameHelp(name: fields.batch).disabled(photo.target != nil)
                ImageHandlingPicker(selection: $handling, secondLook: photo.secondLook || photo.target != nil)
                addPhotoButton(primary: primary)
                    .disabled(declared == nil || conflict != nil || isWaitingForBack || CardLogic.boxNameError(photo.batch) != nil
                              || (photo.target?.step != nil && backPhotoData == nil))
            }
        }
    }

    // Adding a back is independent of how confident the reader is, or whether a guide is installed.
    @ViewBuilder private var backControls: some View {
        if let data = backPhotoData {
            HStack(spacing: 8) {
                #if os(macOS)
                if let image = NSImage(data: data) {
                    Image(nsImage: image).resizable().scaledToFit().frame(width: 44, height: 54)
                }
                #else
                if let image = UIImage(data: data) {
                    Image(uiImage: image).resizable().scaledToFit().frame(width: 44, height: 54)
                }
                #endif
                Text(backLines.isEmpty ? "Back attached. No text found." : "Back attached")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                Spacer(minLength: 0)
                Button("Remove back") {
                    handling = nil
                    backPhotoData = nil
                    backLines = []
                    Task { await matchAgainstLists() }
                }
                .buttonStyle(.tonal)
                .controlSize(.small)
            }
        } else if isWaitingForBack {
            HStack {
                Text("Photograph the back or choose it from Photos.").font(.note)
                Button("Cancel") { isWaitingForBack = false }.buttonStyle(.tonal)
            }
        } else {
            Button {
                #if os(macOS)
                guard let draft else { return }
                pickerRequest = .back(draft.id)
                showFileImporter = true
                #else
                lockStartedAt = nil
                errorMessage = nil
                isWaitingForBack = true
                #endif
            } label: {
                Label("Add a photo of the back", systemImage: "photo.badge.plus")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.tonal)
        }
    }

    private func addPhotoButton(primary: Bool) -> some View {
        Button {
            guard let original = draft, let handling, let draft = handling.applying(to: original),
                  let front = lastScannedImageData, !isUploadingNewCard, !isScanning, !isWaitingForBack,
                  draft.target?.step == nil || backPhotoData != nil else { return }
            let photo = CapturedCard(front: front, back: backPhotoData)
            isUploadingNewCard = true
            errorMessage = nil
            Task {
                defer { isUploadingNewCard = false }
                do {
                    let kept = try await store.keepCapture(draft, cards: [photo], singleSided: photo.back == nil) { cards, second, target in
                        await reviewer.review(cards, store: store, handling: handling, secondLook: second, target: target)
                    }
                    guard kept else { return }
                    if let destination = draft.destination {
                        keptNote = "Saved for \(draft.batch) in \(destination.label). Check uploads in Add cards."
                    } else {
                        keptNote = "Saved on this device. Choose a destination in Add cards → Check uploads."
                    }
                } catch {
                    if store.captureConflict(draft) == nil { errorMessage = error.localizedDescription }
                }
            }
        } label: {
            HStack(spacing: 6) {
                if isUploadingNewCard {
                    ProgressView().controlSize(.small)
                } else {
                    Image(systemName: "plus.circle.fill")
                }
                Text(isUploadingNewCard
                    ? "Saving\u{2026}"
                    : draft?.target != nil ? "Save rescan"
                    : (backPhotoData == nil ? "Add to Library" : "Add to Library (Front and Back)"))
            }
            .frame(maxWidth: .infinity)
        }
        .buttonStyle(primary ? AppButtonStyle.primary : AppButtonStyle.tonal)
    }

    private func clearResult() {
        draft = nil
        handling = nil
        lastScannedImageData = nil
        errorMessage = nil
        scanResult = nil
        guideMatch = nil
        chosenCandidateId = nil
        backPhotoData = nil
        backLines = []
        isWaitingForBack = false
        keptNote = nil
    }

    /// Holds what was read on the photo (and on the photo of the back, when there is one) against
    /// the set lists on the device.
    private func matchAgainstLists() async {
        guard let matcher = store.guideMatcher, let result = scanResult else {
            guideMatch = nil
            return
        }
        var sides = [result.lines]
        if !backLines.isEmpty { sides.append(backLines) }
        let hints = GuideHints(
            lookingThrough: store.lookingThroughSet.isEmpty ? nil : store.lookingThroughSet,
            likeness: result.setLikeness,
            ownedSets: Set(store.state.sets.map { GuideSet.id(year: $0.year, brand: $0.brand) })
        )
        let found = await Task.detached(priority: .userInitiated) {
            matcher.match(sides: sides, hints: hints)
        }.value
        guideMatch = found
        chosenCandidateId = nil
    }

    // MARK: - Shared Neural Index Status Pill

    private var neuralIndexPill: some View {
        Group {
            if let progress = indexingProgress {
                indexPill("Indexing \(progress.done)/\(progress.total)", tone: .accent)
            } else if indexStats.indexedCount > 0 && !needsIndexing {
                indexPill("Offline matching ready", tone: .good)
            } else if indexStats.totalCachedCount > 0 {
                indexPill("\(indexStats.indexedCount) of \(indexStats.totalCachedCount) ready offline", tone: .warn)
            } else {
                indexPill("Works offline", tone: .neutral)
            }
        }
    }

    /// How the offline index stands, as a dot and a few words: over the camera on the phone, in
    /// the header on the Mac.
    private func indexPill(_ text: String, tone: BadgeTone) -> some View {
        #if os(iOS)
        HStack(spacing: 6) {
            StatusDot(tone: tone)
            Text(text)
                .font(.fine.weight(.semibold).monospacedDigit())
                .foregroundStyle(.white)
                .lineLimit(1)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .stageGlass(in: Capsule())
        #else
        PillBadge(text: text, tone: tone, compact: true)
        #endif
    }

    // MARK: - Instant Floating Collector HUD Card

    private func collectorHUDCard(_ result: OnDeviceCardScanResult) -> some View {
        let topMatch = result.matches.first
        let resolvedOwnedCard: Card? = {
            if case .owned(_, let bestId) = result.ownershipStatus,
               let card = store.card(withId: bestId) {
                return card
            }
            return topMatch?.card
        }()

        let tone: BadgeTone? = switch result.ownershipStatus {
        case .owned: .good
        case .missingFromSet: .gold
        case .notInLibrary: nil
        }

        return SectionCard(tone: tone, padding: 16, spacing: 12) {
            // Top Status Row
            HStack(alignment: .center, spacing: 8) {
                ownershipBadge(result.ownershipStatus)
                Spacer(minLength: 4)
                PillBadge(
                    text: "\(result.processingMs) ms",
                    tone: .neutral,
                    systemImage: "bolt.fill",
                    compact: true
                )
                Button {
                    clearResult()
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.title3)
                        .foregroundStyle(AppColors.muted)
                }
                .buttonStyle(.plain)
            }

            // Missing-from-Set Want List Callout
            if case .missingFromSet(let setName, let cardNumber) = result.ownershipStatus {
                NoticeBanner(
                    text: "High-priority want-list hit! Missing #\(cardNumber) from \(setName).",
                    tone: .gold,
                    systemImage: "star.fill"
                )
            }

            // Top Match Body OR OCR Preview Body
            if let match = topMatch {
                matchedCardSection(match: match, result: result)
            } else {
                unmatchedOCRSection(result: result)
            }

            // Secondary Candidate Chips
            if result.matches.count > 1 {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        Text("Also similar:")
                            .font(.fine.weight(.semibold))
                            .foregroundStyle(AppColors.muted)
                        ForEach(result.matches.dropFirst().prefix(3)) { alt in
                            Button {
                                onSelectOwnedCard?(alt.card)
                            } label: {
                                PillBadge(
                                    text: "\(CardLogic.displayTitle(alt.card)) (\(Int((alt.score * 100).rounded()))%)",
                                    tone: .neutral,
                                    compact: true
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }

            VStack(spacing: 10) {
                if let ownedCard = resolvedOwnedCard, let onSelectOwnedCard {
                    Button {
                        onSelectOwnedCard(ownedCard)
                    } label: {
                        Label("Open Card", systemImage: "rectangle.portrait.and.arrow.right")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.primary)
                }

                addToLibraryRow(primary: resolvedOwnedCard == nil || onSelectOwnedCard == nil)
            }

            if store.guideMatcher == nil {
                Text("Offline matches use your saved cards. Connect in Tools to download set checklists.")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            } else if let note = guideMatch?.note, !note.isEmpty {
                Text(note)
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    @ViewBuilder
    private func ownershipBadge(_ status: OwnershipStatus) -> some View {
        switch status {
        case .owned(let count, _):
            PillBadge(
                text: "Owned (\(count) \(count == 1 ? "copy" : "copies"))",
                tone: .good,
                systemImage: "checkmark.circle.fill",
                solid: true
            )
        case .missingFromSet:
            PillBadge(
                text: "Missing from set!",
                tone: .gold,
                systemImage: "star.fill",
                solid: true
            )
        case .notInLibrary:
            PillBadge(
                text: "New to collection",
                tone: .neutral,
                systemImage: "sparkles"
            )
        }
    }

    private func matchedCardSection(match: OfflineCardMatch, result: OnDeviceCardScanResult) -> some View {
        let card = store.card(withId: match.card.cardId) ?? match.card
        let summary = store.matchSummary(for: card)

        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 12) {
                if !card.frontFile.isEmpty {
                    ZStack {
                        AppColors.raisedBackground
                        CachedCardImage(
                            relativePath: card.frontFile,
                            width: 120,
                            version: store.imageVersions[card.cardId] ?? 0,
                            contentMode: .fit
                        )
                        .padding(3)
                    }
                    .frame(width: 56, height: 78)
                    .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                }

                VStack(alignment: .leading, spacing: 4) {
                    Text(CardLogic.displayTitle(card))
                        .font(.heading)
                        .lineLimit(1)

                    Text(CardLogic.displaySubtitle(card))
                        .font(.item)
                        .foregroundStyle(AppColors.muted)
                        .lineLimit(1)

                    HStack(spacing: 6) {
                        PillBadge(
                            text: "\(Int((match.score * 100).rounded()))% match",
                            tone: match.score >= 0.75 ? .good : .neutral,
                            compact: true
                        )
                        Text(match.matchReason)
                            .font(.fine)
                            .foregroundStyle(AppColors.muted)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 0)
            }

            // Raw vs PSA 9 Price Strip + Stored Centring
            HStack(spacing: 8) {
                hudMetricPill(
                    title: summary.manualOnly ? "Raw \u{00b7} manual" : "Raw",
                    value: summary.rawPrice.map { CollectorStyle.compactMoney($0) } ?? "\u{2014}",
                    tint: summary.rawPrice != nil ? .primary : AppColors.muted
                )
                hudMetricPill(
                    title: summary.manualOnly ? "PSA 9 \u{00b7} manual" : "PSA 9",
                    value: summary.psa9Price.map { CollectorStyle.compactMoney($0) } ?? "\u{2014}",
                    tint: summary.psa9Price != nil ? AppColors.ink : AppColors.muted
                )
                if let centeringText = summary.centeringText {
                    hudMetricPill(
                        title: summary.centeringVerified ? "Saved centering" : "Earlier centering \u{00b7} unverified",
                        value: centeringText,
                        tint: AppColors.ink
                    )
                }
            }
            if summary.ownershipHeld {
                Text(store.activePositionConflictIssue(for: card) != nil
                    ? "Feeder positions need review. Guide prices and saved centering are withheld."
                    : (summary.manualOnly
                        ? "Manual prices only. Check both scans before relying on saved centering."
                        : "Check both scans. Guide prices and saved centering are withheld."))
                    .font(.fine)
                    .foregroundStyle(AppColors.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func unmatchedOCRSection(result: OnDeviceCardScanResult) -> some View {
        let subtitle = [
            result.extractedYear.isEmpty ? nil : result.extractedYear,
            result.extractedBrand.isEmpty ? nil : result.extractedBrand,
            result.extractedCardNumber.isEmpty ? nil : "#\(result.extractedCardNumber)",
        ].compactMap { $0 }.joined(separator: " ")

        return VStack(alignment: .leading, spacing: 8) {
            Text(result.extractedPlayer.isEmpty ? "Unidentified Card" : result.extractedPlayer)
                .font(.heading)

            if !subtitle.isEmpty {
                Text(subtitle)
                    .font(.item)
                    .foregroundStyle(AppColors.muted)
            } else if !result.recognizedLines.isEmpty {
                Text(result.recognizedLines.prefix(3).joined(separator: " \u{00b7} "))
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .lineLimit(2)
            } else {
                Text("No matching card in cached library. Align card clearly and rescan or add it to your library.")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
            }

            if handling == .loose, let lr = result.estimatedCenteringLR {
                let tbPart = result.estimatedCenteringTB.map { " \u{00b7} T/B \($0)" } ?? ""
                PillBadge(
                    text: "Photo estimate · L/R \(lr)\(tbPart)",
                    tone: .neutral,
                    systemImage: "ruler",
                    compact: true
                )
            }
        }
    }

    private func hudMetricPill(title: String, value: String, tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.fine.weight(.medium))
                .foregroundStyle(AppColors.muted)
            Text(value)
                .font(.item.weight(.bold).monospacedDigit())
                .foregroundStyle(tint)
                .lineLimit(1)
                .minimumScaleFactor(0.75)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    // MARK: - Engine Execution Helpers

    private func analyzeImageBytes(_ data: Data, for request: PhotoRequest) async {
        switch request {
        case .back(let id):
            guard draft?.id == id, scanResult != nil, keptNote == nil else { return }
            // the second photo of the same card: its back, where the card number is
            handling = nil
            backPhotoData = data
            backLines = await Task.detached(priority: .userInitiated) { @VisionActor in
                OnDeviceVisionEngine.readText(from: data)
            }.value
            isWaitingForBack = false
            keptNote = nil
            await matchAgainstLists()
            signalResult()
            return
        case .front(let selection):
            clearResult()
            draft = selection
        case .savedPreview:
            // A library thumbnail has no new original or handling declaration.
            clearResult()
        }
        lastScannedImageData = data
        let result = await engine.analyzeCardImage(
            data,
            cards: store.keptCards,
            sets: store.state.sets
        )
        scanResult = result
        await matchAgainstLists()
        signalResult()
    }

    /// A tap that tells, without a look at the screen, what kind of answer came.
    private func signalResult() {
        #if os(iOS)
        let generator = UINotificationFeedbackGenerator()
        if let match = guideMatch, let first = match.candidates.first {
            let certain = match.confidence == .sure || match.confidence == .likely
            switch GuideMatcher.ownership(of: first, cards: store.keptCards, sets: store.state.sets) {
            case .owned where certain:
                generator.notificationOccurred(.success)
            case .missing where certain:
                generator.notificationOccurred(.warning)
            default:
                UIImpactFeedbackGenerator(style: .light).impactOccurred()
            }
            return
        }
        guard let result = scanResult else { return }
        switch result.ownershipStatus {
        case .owned:
            generator.notificationOccurred(.success)
        case .missingFromSet:
            generator.notificationOccurred(.warning)
        case .notInLibrary:
            UIImpactFeedbackGenerator(style: .light).impactOccurred()
        }
        #endif
    }

    private func runOfflineIndexing() async {
        guard !isIndexingNow else { return }
        indexingProgress = (0, max(1, indexStats.totalCachedCount))
        let updated = await engine.indexThumbnails(
            for: store.keptCards,
            cache: store.cache
        ) { done, total in
            Task { @MainActor in
                indexingProgress = (done, total)
            }
        }
        indexStats = updated
        indexingProgress = nil
    }
}

// MARK: - Geometry Helpers & iOS Camera Pipeline

#if os(macOS)
private struct MacQuadShape: Shape {
    let points: [CGPoint]
    let size: CGSize

    func path(in rect: CGRect) -> Path {
        var path = Path()
        guard points.count == 4 else { return path }
        let mapped = points.map { CGPoint(x: $0.x * size.width, y: $0.y * size.height) }
        path.move(to: mapped[0])
        for pt in mapped.dropFirst() {
            path.addLine(to: pt)
        }
        path.closeSubpath()
        return path
    }
}
#endif

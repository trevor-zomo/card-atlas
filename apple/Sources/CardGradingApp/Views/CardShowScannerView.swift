import CardGradingKit
import SwiftUI
import UniformTypeIdentifiers

#if os(iOS)
@preconcurrency import AVFoundation
import PhotosUI
import UIKit
import Vision
#elseif os(macOS)
import AppKit
#endif

struct CardShowScannerView: View {
    @EnvironmentObject private var store: AppStore
    let engine: OnDeviceVisionEngine
    var onSelectOwnedCard: ((Card) -> Void)? = nil
    /// Keeps the photographed card (its front and, when one was taken, its back) to add it to the
    /// library; returns whether it was kept.
    var onUploadNewCard: ((Data, Data?) async -> Bool)? = nil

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
    @StateObject private var camera = CardShowCameraController()
    @State private var autoScanEnabled: Bool = false
    @State private var photoPickerItem: PhotosPickerItem?
    @State private var lockStartedAt: Date?
    @State private var lastAutoScanAt: Date = .distantPast
    #elseif os(macOS)
    @State private var showFileImporter: Bool = false
    @State private var showBackImporter = false
    @State private var isDropTargeted: Bool = false
    #endif

    init(
        engine: OnDeviceVisionEngine,
        onSelectOwnedCard: ((Card) -> Void)? = nil,
        onUploadNewCard: ((Data, Data?) async -> Bool)? = nil
    ) {
        self.engine = engine
        self.onSelectOwnedCard = onSelectOwnedCard
        self.onUploadNewCard = onUploadNewCard
    }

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

            // Live camera or Simulator fallback preview
            if camera.cameraAvailable && !camera.permissionDenied {
                CardShowCameraPreviewSurface(session: camera.session)
                    .ignoresSafeArea()

                GeometryReader { geo in
                    let activeQuad = camera.detectedQuad ?? scanResult?.detectedQuadNormalized
                    if let quad = activeQuad, quad.count == 4 {
                        CardShowQuadShape(points: quad, size: geo.size)
                            .stroke(
                                AppColors.stageAccent,
                                style: StrokeStyle(lineWidth: 3, lineCap: .round, lineJoin: .round)
                            )
                            .shadow(color: AppColors.stageAccent.opacity(0.6), radius: 8)
                    } else {
                        RoundedRectangle(cornerRadius: 18, style: .continuous)
                            .strokeBorder(
                                Color.white.opacity(0.32),
                                style: StrokeStyle(lineWidth: 1.5, dash: [10, 7])
                            )
                            .aspectRatio(2.5 / 3.5, contentMode: .fit)
                            .padding(.horizontal, 42)
                            .padding(.vertical, 96)
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                }
                .allowsHitTesting(false)
            } else {
                iosSimulatorFallbackStage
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

                if let result = scanResult {
                    ViewThatFits(in: .vertical) {
                        resultCard(result).fixedSize(horizontal: false, vertical: true)
                        ScrollView {
                            resultCard(result)
                        }
                        .scrollDismissesKeyboard(.interactively)
                    }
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
        .onChange(of: camera.isCardLocked) { _, locked in
            handleCardLockTransition(locked: locked)
        }
        .onChange(of: photoPickerItem) { _, item in
            guard let item else { return }
            Task { await analyzePickedPhoto(item) }
        }
    }

    private var iosSimulatorFallbackStage: some View {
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
                        Image(systemName: camera.permissionDenied ? "camera.badge.ellipsis" : "cpu.fill")
                            .font(.title.weight(.semibold))
                            .foregroundStyle(AppColors.stageAccent)
                    }
                    Text(camera.permissionDenied
                         ? "Camera Permission Required"
                         : "100% Offline Card-Show Scanner")
                        .font(.sectionTitle)
                        .foregroundStyle(.white)
                    Text(camera.permissionDenied
                         ? "Enable camera access in Settings, or pick a card photo below to test on-device Vision matching."
                         : "Live camera unavailable on Simulator. Pick any card photo below to test Apple Neural Engine FeaturePrint & OCR matching.")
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
                neuralIndexPill

                Spacer()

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
                }
            }

            HStack(spacing: 8) {
                lookingThroughMenu
                Spacer(minLength: 0)
            }

            if needsIndexing && !isIndexingNow {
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

    private var iosBottomControlsBar: some View {
        HStack(spacing: 18) {
            PhotosPicker(selection: $photoPickerItem, matching: .images) {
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
                Task { await captureAndAnalyzeFromCamera() }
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
        guard autoScanEnabled, locked, !isScanning, !isUploadingNewCard, camera.cameraAvailable else {
            lockStartedAt = nil
            return
        }
        let now = Date()
        guard now.timeIntervalSince(lastAutoScanAt) >= 2.2 else { return }
        lockStartedAt = now

        Task {
            try? await Task.sleep(for: .milliseconds(650))
            guard !Task.isCancelled,
                  autoScanEnabled,
                  camera.isCardLocked,
                  !isScanning, !isUploadingNewCard,
                  lockStartedAt == now else {
                return
            }
            lastAutoScanAt = Date()
            await captureAndAnalyzeFromCamera()
        }
    }

    private func captureAndAnalyzeFromCamera() async {
        guard !isScanning else { return }
        isScanning = true
        errorMessage = nil
        defer { isScanning = false }

        guard let data = await camera.capturePhotoJPEG() else {
            errorMessage = "Could not capture frame. Try tapping again or pick a photo."
            return
        }
        await analyzeImageBytes(data)
    }

    private func analyzePickedPhoto(_ item: PhotosPickerItem) async {
        defer { photoPickerItem = nil }
        isScanning = true
        errorMessage = nil
        defer { isScanning = false }

        guard let raw = try? await item.loadTransferable(type: Data.self) else {
            errorMessage = "Could not load selected photo."
            return
        }
        guard let jpeg = UIImage(data: raw)?.jpegData(compressionQuality: 0.90) else {
            errorMessage = "Couldn’t open that photo. Choose another image."
            return
        }
        await analyzeImageBytes(jpeg)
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
                }
            }
            .frame(maxWidth: 920)
            .frame(maxWidth: .infinity)
            .padding(18)
        }
        .background(AppColors.pageBackground)
        .fileImporter(
            isPresented: $showFileImporter,
            allowedContentTypes: [.image],
            allowsMultipleSelection: false
        ) { result in
            switch result {
            case .success(let urls):
                if let url = urls.first {
                    Task { await analyzeMacFileURL(url) }
                }
            case .failure(let error):
                errorMessage = error.localizedDescription
            }
        }
        .fileImporter(isPresented: $showBackImporter, allowedContentTypes: [.image]) { result in
            switch result {
            case .success(let url):
                Task { await analyzeMacFileURL(url, asBack: true) }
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
                    Text("Choose the front of a card. Check the match, add the back if you have it, then select Add to Library.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }

                Spacer(minLength: 8)

                neuralIndexPill
            }

            HStack(spacing: 10) {
                Button {
                    showFileImporter = true
                } label: {
                    Label("Choose card photo\u{2026}", systemImage: "photo.badge.magnifyingglass")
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
                    .disabled(isScanning)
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
            Task { await analyzeMacFileURL(url) }
            return true
        } isTargeted: { isDropTargeted = $0 }
    }

    private func analyzeMacFileURL(_ url: URL, asBack: Bool = false) async {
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
        isWaitingForBack = asBack
        await analyzeImageBytes(data)
    }

    private func testCachedLibraryCard() async {
        isScanning = true
        errorMessage = nil
        defer { isScanning = false }

        for card in store.keptCards where !card.frontFile.isEmpty {
            if let data = await store.loadImageData(relativePath: card.frontFile, width: 360) {
                await analyzeImageBytes(data)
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
        } else if let imageData = lastScannedImageData, let onUploadNewCard {
            VStack(spacing: 8) {
                if let target = store.preparedTarget {
                    Label("Rescanning \(target.cardID). Use photos of this physical copy.", systemImage: "viewfinder")
                        .font(.note.weight(.medium))
                        .fixedSize(horizontal: false, vertical: true)
                }
                backControls
                HStack {
                    Text("Box").font(.note.weight(.medium))
                    TextField("Box name", text: $store.scanBatch)
                        .textFieldStyle(.roundedBorder)
                        .autocorrectionDisabled()
                        .accessibilityLabel("Box name")
                    if !store.batches.isEmpty {
                        Menu("Boxes") {
                            ForEach(store.batches, id: \.self) { box in
                                Button(box) { store.scanBatch = box }
                            }
                        }
                        .fixedSize()
                    }
                }
                .disabled(store.preparedTarget != nil)
                BoxNameHelp(name: $store.scanBatch)
                addPhotoButton(imageData, primary: primary, upload: onUploadNewCard)
                    .disabled(isWaitingForBack || CardLogic.boxNameError(store.scanBatch) != nil)
            }
            .disabled(isUploadingNewCard || isScanning)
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
                showBackImporter = true
                #else
                isWaitingForBack = true
                #endif
            } label: {
                Label("Add a photo of the back", systemImage: "photo.badge.plus")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.tonal)
        }
    }

    private func addPhotoButton(_ imageData: Data, primary: Bool, upload: @escaping (Data, Data?) async -> Bool) -> some View {
        Button {
            Task {
                isUploadingNewCard = true
                defer { isUploadingNewCard = false }
                let target = store.preparedTarget, source = store.collectionSource, batch = store.scanBatch
                let photo = CapturedCard(front: imageData, back: backPhotoData)
                guard let checked = await reviewer.review([photo], store: store)?.first else { return }
                guard target == store.preparedTarget, source == store.collectionSource, batch == store.scanBatch else {
                    errorMessage = "The destination or selected copy changed. Review the photos again."
                    return
                }
                if await upload(checked.front, checked.back) {
                    if let destination = store.captureDestination {
                        keptNote = "Saved for \(batch) in \(destination.label). Check uploads in Add cards."
                    } else {
                        keptNote = "Saved on this device. Choose a destination in Add cards → Check uploads."
                    }
                } else {
                    errorMessage = store.toastMessage ?? "Couldn’t save this card. Check the box name in Add cards and try again."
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
                    : store.preparedTarget != nil ? "Save rescan"
                    : (backPhotoData == nil ? "Add to Library" : "Add to Library (Front and Back)"))
            }
            .frame(maxWidth: .infinity)
        }
        .buttonStyle(primary ? AppButtonStyle.primary : AppButtonStyle.tonal)
    }

    private func clearResult() {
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
        let card = match.card
        let rawPrice = card.worthAmount
        let psa9Price = Double(card.pricePsa9) ?? 0
        // A card that is in the library shows the centring the server measured on its scan.
        let storedLR = card.centeringLeftRight.isEmpty ? nil : card.centeringLeftRight
        let storedTB = card.centeringTopBottom.isEmpty ? nil : card.centeringTopBottom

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
                    title: "Raw",
                    value: rawPrice > 0 ? CollectorStyle.compactMoney(rawPrice) : "\u{2014}",
                    tint: .primary
                )
                hudMetricPill(
                    title: "PSA 9",
                    value: psa9Price > 0 ? CollectorStyle.compactMoney(psa9Price) : "\u{2014}",
                    tint: psa9Price > 0 ? AppColors.ink : AppColors.muted
                )
                if let lr = storedLR {
                    let centeringText = storedTB.map { "\(lr) \u{00b7} \($0)" } ?? lr
                    hudMetricPill(
                        title: "Centering",
                        value: centeringText,
                        tint: AppColors.ink
                    )
                }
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

            if let lr = result.estimatedCenteringLR {
                let tbPart = result.estimatedCenteringTB.map { " \u{00b7} T/B \($0)" } ?? ""
                PillBadge(
                    text: "Live Centering: L/R \(lr)\(tbPart)",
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

    private func analyzeImageBytes(_ data: Data) async {
        if isWaitingForBack, scanResult != nil {
            // the second photo of the same card: its back, where the card number is
            backPhotoData = data
            backLines = await Task.detached(priority: .userInitiated) {
                OnDeviceVisionEngine.readText(from: data)
            }.value
            isWaitingForBack = false
            keptNote = nil
            await matchAgainstLists()
            signalResult()
            return
        }

        clearResult()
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

#if os(iOS)
private struct CardShowQuadShape: Shape {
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

private struct CardShowCameraPreviewSurface: UIViewRepresentable {
    let session: AVCaptureSession

    func makeUIView(context: Context) -> PreviewHostView {
        let view = PreviewHostView()
        view.previewLayer.session = session
        view.previewLayer.videoGravity = .resizeAspectFill
        return view
    }

    func updateUIView(_ uiView: PreviewHostView, context: Context) {
        if uiView.previewLayer.session !== session {
            uiView.previewLayer.session = session
        }
    }

    final class PreviewHostView: UIView {
        override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
        var previewLayer: AVCaptureVideoPreviewLayer { layer as! AVCaptureVideoPreviewLayer }
    }
}

@MainActor
private final class CardShowCameraController: ObservableObject {
    @Published var cameraAvailable: Bool = false
    @Published var permissionDenied: Bool = false
    @Published var torchOn: Bool = false
    @Published var detectedQuad: [CGPoint]?
    @Published var isCardLocked: Bool = false

    let session: AVCaptureSession
    private let pipeline: CardShowCameraPipeline

    init() {
        let pipeline = CardShowCameraPipeline()
        self.pipeline = pipeline
        self.session = pipeline.session

        pipeline.setQuadHandler { [weak self] points in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.detectedQuad = points
                self.isCardLocked = (points != nil)
            }
        }
    }

    func start() {
        Task { await startCameraIfAuthorized() }
    }

    func stop() {
        pipeline.stop()
        torchOn = false
    }

    func toggleTorch() {
        let target = !torchOn
        pipeline.setTorch(enabled: target) { [weak self] actual in
            Task { @MainActor [weak self] in
                self?.torchOn = actual
            }
        }
    }

    func capturePhotoJPEG() async -> Data? {
        await pipeline.capturePhotoJPEG()
    }

    private func startCameraIfAuthorized() async {
        guard AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back) != nil else {
            cameraAvailable = false
            return
        }

        let status = AVCaptureDevice.authorizationStatus(for: .video)
        let granted: Bool
        switch status {
        case .authorized:
            granted = true
        case .notDetermined:
            granted = await AVCaptureDevice.requestAccess(for: .video)
        default:
            granted = false
        }

        guard granted else {
            permissionDenied = true
            cameraAvailable = false
            return
        }

        permissionDenied = false
        cameraAvailable = await pipeline.configureAndStart()
    }
}

private final class CardShowCameraPipeline: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate, AVCapturePhotoCaptureDelegate, @unchecked Sendable {
    let session = AVCaptureSession()
    private let queue = DispatchQueue(label: "cardgrading.cardshow.camera")
    private let photoOutput = AVCapturePhotoOutput()
    private let videoOutput = AVCaptureVideoDataOutput()
    private var videoDevice: AVCaptureDevice?
    private var isConfigured = false
    private var lastVisionTime: CFAbsoluteTime = 0
    private var onQuadDetected: (@Sendable ([CGPoint]?) -> Void)?
    private var photoContinuation: CheckedContinuation<Data?, Never>?

    func setQuadHandler(_ handler: @escaping @Sendable ([CGPoint]?) -> Void) {
        queue.async {
            self.onQuadDetected = handler
        }
    }

    func configureAndStart() async -> Bool {
        await withCheckedContinuation { continuation in
            queue.async {
                if !self.isConfigured {
                    guard let device = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back),
                          let input = try? AVCaptureDeviceInput(device: device) else {
                        continuation.resume(returning: false)
                        return
                    }

                    self.session.beginConfiguration()
                    self.session.sessionPreset = .photo
                    if self.session.canAddInput(input) {
                        self.session.addInput(input)
                    }
                    self.videoOutput.alwaysDiscardsLateVideoFrames = true
                    self.videoOutput.setSampleBufferDelegate(self, queue: self.queue)
                    if self.session.canAddOutput(self.videoOutput) {
                        self.session.addOutput(self.videoOutput)
                    }
                    if let conn = self.videoOutput.connection(with: .video),
                       conn.isVideoRotationAngleSupported(90) {
                        conn.videoRotationAngle = 90
                    }
                    if self.session.canAddOutput(self.photoOutput) {
                        self.session.addOutput(self.photoOutput)
                    }
                    self.session.commitConfiguration()
                    self.videoDevice = device
                    self.isConfigured = true
                }

                if !self.session.isRunning {
                    self.session.startRunning()
                }
                continuation.resume(returning: self.session.isRunning)
            }
        }
    }

    func stop() {
        queue.async {
            self.applyTorchOnQueue(false)
            if self.session.isRunning {
                self.session.stopRunning()
            }
            if let pending = self.photoContinuation {
                self.photoContinuation = nil
                pending.resume(returning: nil)
            }
        }
    }

    func setTorch(enabled: Bool, completion: @escaping @Sendable (Bool) -> Void) {
        queue.async {
            let actual = self.applyTorchOnQueue(enabled)
            completion(actual)
        }
    }

    @discardableResult
    private func applyTorchOnQueue(_ enabled: Bool) -> Bool {
        guard let device = videoDevice, device.hasTorch else { return false }
        do {
            try device.lockForConfiguration()
            if enabled {
                try device.setTorchModeOn(level: 0.70)
            } else {
                device.torchMode = .off
            }
            device.unlockForConfiguration()
            return device.torchMode == .on
        } catch {
            return false
        }
    }

    func capturePhotoJPEG() async -> Data? {
        await withCheckedContinuation { continuation in
            queue.async {
                guard self.session.isRunning, self.photoContinuation == nil else {
                    continuation.resume(returning: nil)
                    return
                }
                self.photoContinuation = continuation
                let settings = AVCapturePhotoSettings(format: [AVVideoCodecKey: AVVideoCodecType.jpeg])
                self.photoOutput.capturePhoto(with: settings, delegate: self)
            }
        }
    }

    func captureOutput(
        _ output: AVCaptureOutput,
        didOutput sampleBuffer: CMSampleBuffer,
        from connection: AVCaptureConnection
    ) {
        let now = CFAbsoluteTimeGetCurrent()
        guard now - lastVisionTime >= 0.14 else { return }
        lastVisionTime = now

        guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let req = VNDetectRectanglesRequest()
        req.minimumAspectRatio = 0.62
        req.maximumAspectRatio = 0.82
        req.minimumSize = 0.22
        req.minimumConfidence = 0.58
        req.maximumObservations = 1

        let handler = VNImageRequestHandler(cvPixelBuffer: pixelBuffer, orientation: .up, options: [:])
        try? handler.perform([req])

        let points: [CGPoint]? = (req.results?.first as? VNRectangleObservation).map { obs in
            [
                CGPoint(x: obs.topLeft.x, y: 1.0 - obs.topLeft.y),
                CGPoint(x: obs.topRight.x, y: 1.0 - obs.topRight.y),
                CGPoint(x: obs.bottomRight.x, y: 1.0 - obs.bottomRight.y),
                CGPoint(x: obs.bottomLeft.x, y: 1.0 - obs.bottomLeft.y),
            ]
        }
        onQuadDetected?(points)
    }

    func photoOutput(
        _ output: AVCapturePhotoOutput,
        didFinishProcessingPhoto photo: AVCapturePhoto,
        error: Error?
    ) {
        queue.async {
            let data = (error == nil) ? photo.fileDataRepresentation() : nil
            let cont = self.photoContinuation
            self.photoContinuation = nil
            cont?.resume(returning: data)
        }
    }
}
#endif

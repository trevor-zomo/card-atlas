import CardGradingKit
import SwiftUI
import UniformTypeIdentifiers

#if os(iOS)
@preconcurrency import AVFoundation
import CoreMotion
import PhotosUI
import UIKit
import Vision
#elseif os(macOS)
import AppKit
#endif

// MARK: - Photometric Raking-Light Outcome Model

struct RakingLightSweepOutcome: Sendable, Equatable {
    var surfaceScore: Double
    var glossUniformity: Double
    var scratchIndex: Double
    var creaseIndex: Double
    var summary: String
    var defects: [String]
    var reliefImageData: Data?

    init(
        surfaceScore: Double,
        glossUniformity: Double,
        scratchIndex: Double,
        creaseIndex: Double,
        summary: String,
        defects: [String],
        reliefImageData: Data? = nil
    ) {
        self.surfaceScore = surfaceScore
        self.glossUniformity = glossUniformity
        self.scratchIndex = scratchIndex
        self.creaseIndex = creaseIndex
        self.summary = summary
        self.defects = defects
        self.reliefImageData = reliefImageData
    }
}

// MARK: - Capture Slots & Tilt Targets

private enum RakingAngleSlot: Int, CaseIterable, Identifiable {
    case leftTilt = 0
    case flat = 1
    case rightTilt = 2

    var id: Int { rawValue }

    var label: String {
        switch self {
        case .leftTilt: "-15\u{00b0} Left Tilt"
        case .flat: "0\u{00b0} Flat"
        case .rightTilt: "+15\u{00b0} Right Tilt"
        }
    }

    var shortLabel: String {
        switch self {
        case .leftTilt: "-15\u{00b0} Left"
        case .flat: "0\u{00b0} Flat"
        case .rightTilt: "+15\u{00b0} Right"
        }
    }

    var targetDegrees: Double {
        switch self {
        case .leftTilt: -15.0
        case .flat: 0.0
        case .rightTilt: 15.0
        }
    }

    var toleranceDegrees: Double {
        switch self {
        case .flat: 4.5
        case .leftTilt, .rightTilt: 6.0
        }
    }

    func matches(rollDegrees: Double) -> Bool {
        abs(rollDegrees - targetDegrees) <= toleranceDegrees
    }
}

private struct CapturedRakingFrame: Identifiable {
    let id = UUID()
    let data: Data
    let label: String
    let slot: RakingAngleSlot?
    let rollDegrees: Double?
}

// MARK: - Main View

struct RakingLightScannerView: View {
    @Environment(\.dismiss) private var dismiss

    let card: Card
    let onSubmitFrames: @Sendable ([Data]) async throws -> RakingLightSweepOutcome

    @State private var frames: [CapturedRakingFrame] = []
    @State private var outcome: RakingLightSweepOutcome?
    @State private var isAnalyzing: Bool = false
    @State private var errorMessage: String?

    #if os(iOS)
    @StateObject private var controller = RakingLightCameraController()
    @State private var autoCaptureEnabled: Bool = true
    @State private var photoPickerItems: [PhotosPickerItem] = []
    @State private var isCapturingShutter: Bool = false
    @State private var dwellSlot: RakingAngleSlot?
    @State private var dwellStartedAt: Date?
    @State private var lastAutoCaptureAt: Date = .distantPast
    #elseif os(macOS)
    @State private var showFileImporter: Bool = false
    @State private var isDropTargeted: Bool = false
    #endif

    private let maxFrames = 5

    init(
        card: Card,
        onSubmitFrames: @escaping @Sendable ([Data]) async throws -> RakingLightSweepOutcome
    ) {
        self.card = card
        self.onSubmitFrames = onSubmitFrames
    }

    private var nextMissingSlot: RakingAngleSlot? {
        RakingAngleSlot.allCases.first { slot in
            !frames.contains(where: { $0.slot == slot })
        }
    }

    private var canAnalyze: Bool {
        frames.count >= 2 && !isAnalyzing
    }

    var body: some View {
        NavigationStack {
            Group {
                if let outcome {
                    resultScrollView(outcome)
                } else {
                    #if os(iOS)
                    iosCaptureBody
                    #else
                    macOSCaptureBody
                    #endif
                }
            }
            .background(AppColors.pageBackground)
            .navigationTitle("Raking-Light Surface Sweep")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(outcome == nil ? "Cancel" : "Close") {
                        #if os(iOS)
                        controller.stop()
                        #endif
                        dismiss()
                    }
                    .keyboardShortcut(.escape, modifiers: [])
                }

                if outcome != nil {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Retake Sweep") {
                            resetSweep()
                        }
                    }
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 700, idealWidth: 800, minHeight: 620, idealHeight: 740)
        #endif
    }

    // MARK: - iOS Live Camera + Tilt Horizon Capture

    #if os(iOS)
    private var iosCaptureBody: some View {
        ScrollView {
            VStack(spacing: 14) {
                cardContextHeader
                iosStageView
                tiltHorizonPanel
                iosActionRow
                frameStripSection
                errorBannerIfNeeded
                analyzeButton
            }
            .padding(16)
        }
        .onAppear {
            controller.start()
        }
        .onDisappear {
            controller.stop()
        }
        .onChange(of: controller.rollDegrees) { _, newRoll in
            evaluateAutoCapture(rollDegrees: newRoll)
        }
        .onChange(of: photoPickerItems) { _, items in
            guard !items.isEmpty else { return }
            Task { await importPickedPhotos(items) }
        }
    }

    private var iosStageView: some View {
        ZStack {
            AppColors.stageBackground

            if controller.cameraAvailable && !controller.permissionDenied {
                RakingCameraPreviewSurface(session: controller.session)
                    .clipped()

                // Vision card rectangle overlay
                GeometryReader { geo in
                    if let quad = controller.detectedQuad, quad.count == 4 {
                        RakingQuadPath(points: quad, size: geo.size)
                            .stroke(
                                AppColors.accent,
                                style: StrokeStyle(lineWidth: 2.5, lineCap: .round, lineJoin: .round)
                            )
                            .shadow(color: AppColors.accent.opacity(0.65), radius: 8)
                    } else {
                        RoundedRectangle(cornerRadius: 14, style: .continuous)
                            .strokeBorder(
                                Color.white.opacity(0.32),
                                style: StrokeStyle(lineWidth: 1.5, dash: [8, 6])
                            )
                            .padding(.horizontal, 44)
                            .padding(.vertical, 24)
                    }
                }
                .allowsHitTesting(false)
            } else {
                VStack(spacing: 10) {
                    Image(systemName: controller.permissionDenied ? "camera.badge.ellipsis" : "camera.metering.spot")
                        .font(.system(size: 36))
                        .foregroundStyle(AppColors.gold)
                    Text(controller.permissionDenied
                         ? "Camera access is disabled"
                         : "Live camera unavailable on this device")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.white)
                    Text("Use Pick 2\u{2013}5 Angled Photos below to inspect gloss, hairline scratches, and surface creases.")
                        .font(.caption)
                        .foregroundStyle(.white.opacity(0.68))
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 24)
                }
                .padding(.vertical, 36)
            }

            // Top floating controls inside dark stage
            VStack {
                HStack(spacing: 8) {
                    FloatingGradePill(
                        text: controller.isCardLocked ? "Card Locked" : "Align Card",
                        tone: controller.isCardLocked ? .good : .neutral,
                        systemImage: controller.isCardLocked ? "viewfinder.circle.fill" : "viewfinder"
                    )

                    if let target = nextMissingSlot {
                        FloatingGradePill(
                            text: "Next: \(target.shortLabel)",
                            tone: .gold,
                            systemImage: "angle"
                        )
                    } else {
                        FloatingGradePill(
                            text: "3 Angles Ready",
                            tone: .good,
                            systemImage: "checkmark.circle.fill"
                        )
                    }

                    Spacer()

                    if controller.cameraAvailable {
                        Button {
                            controller.toggleTorch()
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: controller.torchOn ? "flashlight.on.fill" : "flashlight.off.fill")
                                Text(controller.torchOn ? "LED On" : "LED")
                            }
                            .font(.caption2.weight(.bold))
                            .foregroundStyle(controller.torchOn ? Color.black : Color.white)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(
                                controller.torchOn ? AppColors.gold : Color.black.opacity(0.72),
                                in: Capsule()
                            )
                            .overlay {
                                Capsule().strokeBorder(Color.white.opacity(0.2), lineWidth: 0.75)
                            }
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(12)

                Spacer()

                // Live angle readout at bottom of viewfinder
                if controller.motionAvailable {
                    HStack(spacing: 12) {
                        Text(String(format: "Roll %+.1f\u{00b0}", controller.rollDegrees))
                        Text("\u{00b7}")
                            .foregroundStyle(.white.opacity(0.4))
                        Text(String(format: "Pitch %+.1f\u{00b0}", controller.pitchDegrees))
                    }
                    .font(.system(.caption2, design: .rounded).weight(.semibold).monospacedDigit())
                    .foregroundStyle(.white.opacity(0.92))
                    .padding(.horizontal, 12)
                    .padding(.vertical, 5)
                    .background(Color.black.opacity(0.68), in: Capsule())
                    .padding(.bottom, 10)
                }
            }
        }
        .frame(height: 310)
        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .strokeBorder(AppColors.stageBorder, lineWidth: 1)
        }
        .shadow(color: .black.opacity(0.20), radius: 12, y: 4)
    }

    private var tiltHorizonPanel: some View {
        SectionCard(spacing: 12) {
            HStack {
                Label("Tilt Horizon Gauge", systemImage: "level")
                    .font(.subheadline.weight(.bold))
                Spacer()
                Toggle("Auto-Capture", isOn: $autoCaptureEnabled)
                    .labelsHidden()
                    .tint(AppColors.accent)
                Text(autoCaptureEnabled ? "Auto" : "Manual")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(autoCaptureEnabled ? AppColors.accent : .secondary)
            }

            // Horizon track (-25° to +25°)
            GeometryReader { geo in
                let clamped = max(-25.0, min(25.0, controller.rollDegrees))
                let normalized = (clamped + 25.0) / 50.0
                let indicatorX = normalized * geo.size.width

                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(AppColors.stageBackground)
                        .frame(height: 14)

                    // Target zone markers (-15°, 0°, +15°)
                    ForEach(RakingAngleSlot.allCases) { slot in
                        let slotNorm = (slot.targetDegrees + 25.0) / 50.0
                        let captured = frames.contains(where: { $0.slot == slot })
                        let isActive = slot.matches(rollDegrees: controller.rollDegrees)

                        Circle()
                            .fill(captured ? AppColors.accent : (isActive ? AppColors.gold : Color.white.opacity(0.35)))
                            .frame(width: captured ? 10 : 8, height: captured ? 10 : 8)
                            .position(x: slotNorm * geo.size.width, y: 7)
                    }

                    // Live device tilt bubble
                    if controller.motionAvailable {
                        Circle()
                            .fill(AppColors.gold)
                            .frame(width: 18, height: 18)
                            .overlay {
                                Circle().strokeBorder(Color.white, lineWidth: 2)
                            }
                            .shadow(color: AppColors.gold.opacity(0.6), radius: 5)
                            .position(x: max(9, min(geo.size.width - 9, indicatorX)), y: 7)
                            .animation(.interactiveSpring(response: 0.16, dampingFraction: 0.8), value: controller.rollDegrees)
                    }
                }
            }
            .frame(height: 20)

            // Three target slot pills
            HStack(spacing: 8) {
                ForEach(RakingAngleSlot.allCases) { slot in
                    let isCaptured = frames.contains(where: { $0.slot == slot })
                    let isMatching = controller.motionAvailable && slot.matches(rollDegrees: controller.rollDegrees)

                    VStack(spacing: 3) {
                        Image(systemName: isCaptured ? "checkmark.circle.fill" : (isMatching ? "scope" : "circle.dashed"))
                            .font(.caption.weight(.bold))
                            .foregroundStyle(isCaptured ? AppColors.accent : (isMatching ? AppColors.gold : .secondary))
                        Text(slot.shortLabel)
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(isCaptured ? AppColors.accent : .primary)
                            .lineLimit(1)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 8)
                    .background(
                        isCaptured
                            ? AppColors.accent.opacity(0.14)
                            : (isMatching ? AppColors.gold.opacity(0.14) : AppColors.chipBackground),
                        in: RoundedRectangle(cornerRadius: 10, style: .continuous)
                    )
                    .overlay {
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .strokeBorder(
                                isCaptured
                                    ? AppColors.accent.opacity(0.35)
                                    : (isMatching ? AppColors.gold.opacity(0.45) : AppColors.hairline),
                                lineWidth: 0.75
                            )
                    }
                }
            }
        }
    }

    private var iosActionRow: some View {
        HStack(spacing: 10) {
            Button {
                Task { await captureManualAngle() }
            } label: {
                HStack(spacing: 6) {
                    if isCapturingShutter {
                        ProgressView().controlSize(.small).tint(.white)
                    } else {
                        Image(systemName: "camera.shutter.button.fill")
                    }
                    Text("Capture Angle")
                        .font(.subheadline.weight(.semibold))
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 12)
                .background(
                    (!controller.cameraAvailable || frames.count >= maxFrames || isCapturingShutter)
                        ? AppColors.accent.opacity(0.35)
                        : AppColors.accent,
                    in: RoundedRectangle(cornerRadius: 12, style: .continuous)
                )
                .foregroundStyle(.white)
            }
            .buttonStyle(.plain)
            .disabled(!controller.cameraAvailable || frames.count >= maxFrames || isCapturingShutter)

            PhotosPicker(
                selection: $photoPickerItems,
                maxSelectionCount: max(1, maxFrames - frames.count),
                matching: .images
            ) {
                Label("Pick 2\u{2013}5 Photos", systemImage: "photo.stack")
                    .font(.subheadline.weight(.semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 12)
                    .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .foregroundStyle(.primary)
                    .overlay {
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .strokeBorder(AppColors.hairline, lineWidth: 0.75)
                    }
            }
            .disabled(frames.count >= maxFrames)
        }
    }

    private func evaluateAutoCapture(rollDegrees: Double) {
        guard autoCaptureEnabled,
              controller.cameraAvailable,
              controller.motionAvailable,
              !isCapturingShutter,
              !isAnalyzing,
              outcome == nil,
              frames.count < maxFrames else {
            dwellSlot = nil
            dwellStartedAt = nil
            return
        }

        guard let matchingSlot = RakingAngleSlot.allCases.first(where: { slot in
            !frames.contains(where: { $0.slot == slot }) && slot.matches(rollDegrees: rollDegrees)
        }) else {
            dwellSlot = nil
            dwellStartedAt = nil
            return
        }

        let now = Date()
        guard now.timeIntervalSince(lastAutoCaptureAt) >= 1.1 else { return }

        if dwellSlot != matchingSlot {
            dwellSlot = matchingSlot
            dwellStartedAt = now
            return
        }

        if let started = dwellStartedAt, now.timeIntervalSince(started) >= 0.45 {
            dwellSlot = nil
            dwellStartedAt = nil
            lastAutoCaptureAt = now
            Task { await captureFrameForSlot(matchingSlot) }
        }
    }

    private func captureManualAngle() async {
        let matchedSlot = nextMissingSlot
        await captureFrameForSlot(matchedSlot)
    }

    private func captureFrameForSlot(_ slot: RakingAngleSlot?) async {
        guard !isCapturingShutter, frames.count < maxFrames else { return }
        isCapturingShutter = true
        defer { isCapturingShutter = false }

        guard let data = await controller.capturePhotoJPEG() else {
            errorMessage = "Could not capture camera frame. Try again or pick angled photos from your library."
            return
        }
        errorMessage = nil

        let generator = UIImpactFeedbackGenerator(style: .medium)
        generator.impactOccurred()

        let label = slot?.shortLabel ?? "Angle \(frames.count + 1)"
        frames.append(CapturedRakingFrame(
            data: data,
            label: label,
            slot: slot,
            rollDegrees: controller.motionAvailable ? controller.rollDegrees : nil
        ))
    }

    private func importPickedPhotos(_ items: [PhotosPickerItem]) async {
        defer { photoPickerItems = [] }
        errorMessage = nil
        for item in items {
            guard frames.count < maxFrames else { break }
            if let raw = try? await item.loadTransferable(type: Data.self) {
                let jpeg = UIImage(data: raw)?.jpegData(compressionQuality: 0.90) ?? raw
                let slot = nextMissingSlot
                let label = slot?.shortLabel ?? "Photo \(frames.count + 1)"
                frames.append(CapturedRakingFrame(
                    data: jpeg,
                    label: label,
                    slot: slot,
                    rollDegrees: nil
                ))
            }
        }
    }
    #endif

    // MARK: - macOS Multi-Photo Drop & Picker Capture

    #if os(macOS)
    private var macOSCaptureBody: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                cardContextHeader
                macDropStage
                frameStripSection
                errorBannerIfNeeded
                analyzeButton
            }
            .padding(20)
        }
        .fileImporter(
            isPresented: $showFileImporter,
            allowedContentTypes: [.image],
            allowsMultipleSelection: true
        ) { result in
            switch result {
            case .success(let urls):
                importMacImageURLs(urls)
            case .failure(let error):
                errorMessage = error.localizedDescription
            }
        }
    }

    private var macDropStage: some View {
        VStack(spacing: 14) {
            ZStack {
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(AppColors.stageBackground)
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .strokeBorder(
                        isDropTargeted ? AppColors.accent : AppColors.stageBorder,
                        style: StrokeStyle(lineWidth: isDropTargeted ? 2 : 1, dash: isDropTargeted ? [] : [8, 6])
                    )

                VStack(spacing: 12) {
                    ZStack {
                        Circle()
                            .fill((isDropTargeted ? AppColors.accent : AppColors.gold).opacity(0.16))
                            .frame(width: 58, height: 58)
                        Image(systemName: isDropTargeted ? "sparkles.rectangle.stack" : "sun.max.trianglebadge.exclamationmark")
                            .font(.system(size: 24, weight: .semibold))
                            .foregroundStyle(isDropTargeted ? AppColors.accent : AppColors.gold)
                    }

                    VStack(spacing: 4) {
                        Text(isDropTargeted
                             ? "Drop 2\u{2013}5 angled photos to queue sweep"
                             : "Drop 2\u{2013}5 Angled Card Photos")
                            .font(.headline)
                            .foregroundStyle(.white)
                        Text("Shoot the card under raking side light at -15\u{00b0} left, 0\u{00b0} flat, and +15\u{00b0} right to reveal hairline scratches, gloss scuffs, and creases.")
                            .font(.caption)
                            .foregroundStyle(.white.opacity(0.68))
                            .multilineTextAlignment(.center)
                            .frame(maxWidth: 460)
                    }

                    HStack(spacing: 8) {
                        ForEach(RakingAngleSlot.allCases) { slot in
                            let done = frames.contains(where: { $0.slot == slot })
                            FloatingGradePill(
                                text: slot.shortLabel,
                                tone: done ? .good : .gold,
                                systemImage: done ? "checkmark.circle.fill" : "angle"
                            )
                        }
                    }

                    Button {
                        showFileImporter = true
                    } label: {
                        Label("Choose Angled Photos\u{2026}", systemImage: "photo.on.rectangle.angled")
                            .font(.subheadline.weight(.semibold))
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(AppColors.accent)
                    .disabled(frames.count >= maxFrames)
                }
                .padding(24)
            }
            .frame(minHeight: 230)
            .onDrop(of: [.fileURL], isTargeted: $isDropTargeted) { providers in
                handleMacDrop(providers)
            }
        }
    }

    private func handleMacDrop(_ providers: [NSItemProvider]) -> Bool {
        let matching = providers.filter { $0.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) }
        guard !matching.isEmpty else { return false }

        for provider in matching {
            provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                let url: URL?
                if let data = item as? Data {
                    url = URL(dataRepresentation: data, relativeTo: nil)
                } else if let direct = item as? URL {
                    url = direct
                } else {
                    url = nil
                }
                guard let url else { return }
                Task { @MainActor in
                    importMacImageURLs([url])
                }
            }
        }
        return true
    }

    private func importMacImageURLs(_ urls: [URL]) {
        errorMessage = nil
        for url in urls {
            guard frames.count < maxFrames else { break }
            let accessed = url.startAccessingSecurityScopedResource()
            defer { if accessed { url.stopAccessingSecurityScopedResource() } }
            guard let data = try? Data(contentsOf: url),
                  PlatformImage(data: data) != nil else {
                continue
            }
            let slot = nextMissingSlot
            let label = slot?.shortLabel ?? "Angle \(frames.count + 1)"
            frames.append(CapturedRakingFrame(
                data: data,
                label: label,
                slot: slot,
                rollDegrees: nil
            ))
        }
    }
    #endif

    // MARK: - Shared Header, Frame Strip & Submit CTA

    private var cardContextHeader: some View {
        SectionCard(padding: 14, spacing: 8) {
            HStack(spacing: 12) {
                ZStack {
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(AppColors.gold.opacity(0.14))
                        .frame(width: 40, height: 40)
                    Image(systemName: "rays")
                        .font(.body.weight(.semibold))
                        .foregroundStyle(AppColors.gold)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(CardLogic.displayTitle(card))
                        .font(.headline)
                        .lineLimit(1)
                    Text(CardLogic.displaySubtitle(card))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                Spacer()
                PillBadge(
                    text: "\(frames.count)/\(maxFrames) frames",
                    tone: frames.count >= 2 ? .good : .neutral,
                    systemImage: "camera.filters",
                    compact: true
                )
            }
        }
    }

    private var frameStripSection: some View {
        SectionCard(spacing: 10) {
            HStack {
                Text("Captured Raking Frames")
                    .font(.subheadline.weight(.semibold))
                Spacer()
                if !frames.isEmpty {
                    Button("Clear All", role: .destructive) {
                        frames.removeAll()
                        errorMessage = nil
                    }
                    .font(.caption.weight(.semibold))
                    .buttonStyle(.plain)
                    .foregroundStyle(AppColors.alert)
                }
            }

            if frames.isEmpty {
                Text("Capture or pick at least 2 angled photos (3 recommended: -15\u{00b0} Left, 0\u{00b0} Flat, +15\u{00b0} Right) for photometric surface relief analysis.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 10) {
                        ForEach(frames) { frame in
                            VStack(spacing: 5) {
                                ZStack(alignment: .topTrailing) {
                                    ZStack {
                                        AppColors.stageBackground
                                        if let img = PlatformImage(data: frame.data) {
                                            #if os(macOS)
                                            Image(nsImage: img)
                                                .resizable()
                                                .aspectRatio(contentMode: .fill)
                                            #else
                                            Image(uiImage: img)
                                                .resizable()
                                                .aspectRatio(contentMode: .fill)
                                            #endif
                                        }
                                    }
                                    .frame(width: 78, height: 108)
                                    .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                                    .overlay {
                                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                                            .strokeBorder(AppColors.stageBorder, lineWidth: 1)
                                    }

                                    Button {
                                        frames.removeAll { $0.id == frame.id }
                                    } label: {
                                        Image(systemName: "xmark.circle.fill")
                                            .font(.callout)
                                            .foregroundStyle(.white, Color.black.opacity(0.75))
                                    }
                                    .buttonStyle(.plain)
                                    .offset(x: 4, y: -4)
                                }

                                Text(frame.label)
                                    .font(.caption2.weight(.semibold))
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                            }
                        }
                    }
                    .padding(.vertical, 4)
                }
            }
        }
    }

    @ViewBuilder
    private var errorBannerIfNeeded: some View {
        if let errorMessage {
            NoticeBanner(text: errorMessage, tone: .alert)
        }
    }

    private var analyzeButton: some View {
        Button {
            Task { await submitSweep() }
        } label: {
            HStack(spacing: 8) {
                if isAnalyzing {
                    ProgressView()
                        .controlSize(.small)
                        .tint(.white)
                    Text("Building Photometric Relief Map\u{2026}")
                } else {
                    Image(systemName: "waveform.path.ecg.rectangle")
                    Text("Analyze Surface Relief (\(frames.count) \(frames.count == 1 ? "frame" : "frames"))")
                }
            }
            .font(.headline)
            .frame(maxWidth: .infinity)
            .padding(.vertical, 13)
            .background(
                canAnalyze ? AppColors.accent : AppColors.accent.opacity(0.35),
                in: RoundedRectangle(cornerRadius: 14, style: .continuous)
            )
            .foregroundStyle(.white)
        }
        .buttonStyle(.plain)
        .disabled(!canAnalyze)
    }

    // MARK: - Photometric Result Dashboard

    private func resultScrollView(_ result: RakingLightSweepOutcome) -> some View {
        let scoreTone: BadgeTone = normalizedScore(result.surfaceScore) >= 0.85
            ? .good
            : (normalizedScore(result.surfaceScore) >= 0.65 ? .gold : .alert)

        return ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                cardContextHeader

                // Surface Relief Map Stage
                if let reliefData = result.reliefImageData,
                   let reliefImg = PlatformImage(data: reliefData) {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Label("Photometric Surface Relief Map", systemImage: "square.3.layers.3d.top.filled")
                                .font(.subheadline.weight(.bold))
                            Spacer()
                            FloatingGradePill(
                                text: "Surface \(formattedSurfaceScore(result.surfaceScore))",
                                tone: scoreTone,
                                systemImage: "sparkles"
                            )
                        }

                        ZStack {
                            AppColors.stageBackground
                            #if os(macOS)
                            Image(nsImage: reliefImg)
                                .resizable()
                                .aspectRatio(contentMode: .fit)
                                .padding(12)
                            #else
                            Image(uiImage: reliefImg)
                                .resizable()
                                .aspectRatio(contentMode: .fit)
                                .padding(12)
                            #endif
                        }
                        .frame(maxWidth: .infinity)
                        .frame(height: 300)
                        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                        .overlay {
                            RoundedRectangle(cornerRadius: 16, style: .continuous)
                                .strokeBorder(AppColors.stageBorder, lineWidth: 1)
                        }
                    }
                    .padding(16)
                    .background(AppColors.panelBackground, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                    .overlay {
                        RoundedRectangle(cornerRadius: 16, style: .continuous)
                            .strokeBorder(AppColors.hairline, lineWidth: 0.75)
                    }
                }

                // Metrics Grid
                SectionCard(spacing: 14) {
                    HStack(spacing: 16) {
                        ZStack {
                            ProgressRing(
                                progress: normalizedScore(result.surfaceScore),
                                lineWidth: 6,
                                tint: scoreTone.tint
                            )
                            .frame(width: 66, height: 66)
                            Text(formattedSurfaceScore(result.surfaceScore))
                                .font(.system(.subheadline, design: .rounded).weight(.bold).monospacedDigit())
                        }

                        VStack(alignment: .leading, spacing: 4) {
                            Text("Surface Inspection Score")
                                .font(.headline)
                            Text(result.summary.isEmpty ? "Photometric sweep completed across \(frames.count) raking angles." : result.summary)
                                .font(.callout)
                                .foregroundStyle(.secondary)
                        }
                    }

                    Divider()

                    HStack(spacing: 10) {
                        metricTile(
                            title: "Gloss Uniformity",
                            value: formattedMetric(result.glossUniformity),
                            tone: normalizedMetric(result.glossUniformity) >= 0.80 ? .good : .warn
                        )
                        metricTile(
                            title: "Scratch Index",
                            value: formattedMetric(result.scratchIndex),
                            tone: normalizedMetric(result.scratchIndex) <= 0.15 ? .good : .warn
                        )
                        metricTile(
                            title: "Crease Index",
                            value: formattedMetric(result.creaseIndex),
                            tone: normalizedMetric(result.creaseIndex) <= 0.10 ? .good : .alert
                        )
                    }
                }

                // Detected Defects
                SectionCard(spacing: 10) {
                    Label("Detected Surface Features", systemImage: "magnifyingglass.circle.fill")
                        .font(.subheadline.weight(.bold))

                    if result.defects.isEmpty {
                        NoticeBanner(
                            text: "No hairline scratches, dimples, or gloss creases detected across raking angles.",
                            tone: .good
                        )
                    } else {
                        FlowLayout(spacing: 8) {
                            ForEach(result.defects, id: \.self) { defect in
                                PillBadge(
                                    text: defect,
                                    tone: defect.localizedCaseInsensitiveContains("crease") ? .alert : .warn,
                                    systemImage: "exclamationmark.triangle.fill"
                                )
                            }
                        }
                    }
                }

                Button {
                    dismiss()
                } label: {
                    Text("Done")
                        .font(.headline)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                        .background(AppColors.accent, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                        .foregroundStyle(.white)
                }
                .buttonStyle(.plain)
            }
            .padding(16)
        }
    }

    private func metricTile(title: String, value: String, tone: BadgeTone) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(.secondary)
                .lineLimit(1)
            Text(value)
                .font(.system(.headline, design: .rounded).weight(.bold).monospacedDigit())
                .foregroundStyle(tone.foreground)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(tone.background, in: RoundedRectangle(cornerRadius: 11, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 11, style: .continuous)
                .strokeBorder(tone.borderColor, lineWidth: 0.75)
        }
    }

    private func normalizedScore(_ score: Double) -> Double {
        if score <= 1.0 { return max(0, min(1, score)) }
        if score <= 10.0 { return max(0, min(1, score / 10.0)) }
        return max(0, min(1, score / 100.0))
    }

    private func formattedSurfaceScore(_ score: Double) -> String {
        if score <= 10.0 && score > 1.0 {
            return String(format: "%.1f", score)
        }
        let pct = Int((normalizedScore(score) * 100.0).rounded())
        return "\(pct)%"
    }

    private func normalizedMetric(_ value: Double) -> Double {
        if value <= 1.0 { return max(0, min(1, value)) }
        return max(0, min(1, value / 100.0))
    }

    private func formattedMetric(_ value: Double) -> String {
        if value <= 1.0 {
            return "\(Int((max(0, value) * 100.0).rounded()))%"
        }
        return String(format: "%.1f", value)
    }

    // MARK: - Actions

    private func submitSweep() async {
        guard canAnalyze else { return }
        isAnalyzing = true
        errorMessage = nil
        defer { isAnalyzing = false }

        #if os(iOS)
        controller.stop()
        #endif

        let payload = frames.map(\.data)
        do {
            let result = try await onSubmitFrames(payload)
            outcome = result
            #if os(iOS)
            UINotificationFeedbackGenerator().notificationOccurred(.success)
            #endif
        } catch {
            errorMessage = error.localizedDescription
            #if os(iOS)
            controller.start()
            #endif
        }
    }

    private func resetSweep() {
        outcome = nil
        frames.removeAll()
        errorMessage = nil
        #if os(iOS)
        controller.start()
        #endif
    }
}

// MARK: - iOS Camera & Motion Infrastructure

#if os(iOS)
private struct RakingQuadPath: Shape {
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

private struct RakingCameraPreviewSurface: UIViewRepresentable {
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
private final class RakingLightCameraController: ObservableObject {
    @Published var cameraAvailable: Bool = false
    @Published var permissionDenied: Bool = false
    @Published var torchOn: Bool = false
    @Published var rollDegrees: Double = 0
    @Published var pitchDegrees: Double = 0
    @Published var motionAvailable: Bool = false
    @Published var detectedQuad: [CGPoint]?
    @Published var isCardLocked: Bool = false

    let session: AVCaptureSession
    private let pipeline: RakingCameraPipeline
    private let motionManager = CMMotionManager()
    private let motionQueue = OperationQueue()

    init() {
        let pipeline = RakingCameraPipeline()
        self.pipeline = pipeline
        self.session = pipeline.session
        self.motionQueue.name = "cardgrading.raking.motion"
        self.motionQueue.maxConcurrentOperationCount = 1

        pipeline.setQuadHandler { [weak self] points in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.detectedQuad = points
                self.isCardLocked = (points != nil)
            }
        }
    }

    func start() {
        startMotionUpdates()
        Task { await startCameraIfAuthorized() }
    }

    func stop() {
        motionManager.stopDeviceMotionUpdates()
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

    private func startMotionUpdates() {
        guard motionManager.isDeviceMotionAvailable else {
            motionAvailable = false
            return
        }
        motionAvailable = true
        motionManager.deviceMotionUpdateInterval = 1.0 / 30.0
        motionManager.startDeviceMotionUpdates(to: motionQueue) { [weak self] motion, _ in
            guard let motion else { return }
            let roll = motion.attitude.roll * 180.0 / .pi
            let pitch = motion.attitude.pitch * 180.0 / .pi
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.rollDegrees = roll
                self.pitchDegrees = pitch
            }
        }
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
        let started = await pipeline.configureAndStart()
        cameraAvailable = started
    }
}

private final class RakingCameraPipeline: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate, AVCapturePhotoCaptureDelegate, @unchecked Sendable {
    let session = AVCaptureSession()
    private let queue = DispatchQueue(label: "cardgrading.raking.camera")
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
                try device.setTorchModeOn(level: 0.85)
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
        guard now - lastVisionTime >= 0.16 else { return }
        lastVisionTime = now

        guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let req = VNDetectRectanglesRequest()
        req.minimumAspectRatio = 0.60
        req.maximumAspectRatio = 0.84
        req.minimumSize = 0.22
        req.minimumConfidence = 0.60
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

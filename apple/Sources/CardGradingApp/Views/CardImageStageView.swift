import CardGradingKit
import SwiftUI

// MARK: - Card Showcase Stage

struct CardImageStageView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card
    let inspectGeometry: CardInspectGeometry?
    let overlayNotice: String?
    @Binding var activeStageSide: String
    @Binding var stageMode: StageOverlayMode
    let onZoomSide: (String) -> Void
    let onFindings: () -> Void

    var body: some View {
        let hasBack = !card.backFile.isEmpty
        let hasMeasuredGeometry = inspectGeometry?.measured == true
            && (inspectGeometry?.width ?? 0) > 0
            && (inspectGeometry?.height ?? 0) > 0

        VStack(spacing: 12) {
            // Keep the side, overlay and original scan together.
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 10) {
                    if hasBack && !card.frontFile.isEmpty {
                        Picker("Side", selection: $activeStageSide) {
                            Text("Front").tag("front")
                            Text("Back").tag("back")
                        }
                        .pickerStyle(.segmented)
                        .labelsHidden()
                        .frame(maxWidth: 152)
                        .environment(\.colorScheme, .dark)
                        .onChange(of: activeStageSide) { _, side in
                            if side == "back" { stageMode = .card }
                        }
                    } else {
                        Text(hasBack ? "Back scan" : card.frontFile.isEmpty ? "No scan available" : "Front scan")
                            .font(.note.weight(.semibold))
                            .foregroundStyle(.white.opacity(0.64))
                    }

                    Spacer(minLength: 6)

                    if stageMode == .centering, let geom = inspectGeometry, geom.measured {
                        centeringMethodBadge(geom)
                    }
                }

                if !card.isProtected {
                    // Stage Overlay Mode Picker
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(StageOverlayMode.allCases) { mode in
                                let isSelected = (stageMode == mode)
                                let isDisabled = (mode == .centering && !hasMeasuredGeometry)
                                Button {
                                    withAnimation(.easeInOut(duration: 0.2)) {
                                        if mode == .centering { activeStageSide = "front" }
                                        stageMode = mode
                                    }
                                } label: {
                                    HStack(spacing: 5) {
                                        Image(systemName: mode.systemImage)
                                            .font(.fine.weight(.semibold))
                                        Text(mode.label)
                                            .font(.note.weight(.semibold))
                                            .lineLimit(1)
                                    }
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 6)
                                    // (the chosen one is the stage turned round: light, with dark words)
                                    .background(
                                        isSelected ? Color.white.opacity(0.92) : Color.white.opacity(0.09),
                                        in: Capsule()
                                    )
                                    .foregroundStyle(
                                        isSelected
                                            ? AppColors.stageBackground
                                            : (isDisabled ? Color.white.opacity(0.32) : Color.white.opacity(0.74))
                                    )
                                    .contentShape(Capsule())
                                }
                                .buttonStyle(.plain)
                                .disabled(isDisabled)
                                .help(isDisabled ? overlayNotice ?? "Centering guides unavailable" : "Switch stage view to \(mode.label)")
                            }
                            Button(action: onFindings) {
                                Label("Findings", systemImage: "scope")
                                    .font(.note.weight(.semibold))
                                    .foregroundStyle(.white)
                                    .padding(.horizontal, 12).padding(.vertical, 6)
                                    .background(Color.white.opacity(0.1), in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .disabled(card.frontFile.isEmpty && !hasBack)
                        }
                    }
                    if let overlayNotice, activeStageSide == "front" {
                        Text(overlayNotice)
                            .font(.note)
                            .foregroundStyle(.white.opacity(0.85))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }

            // Stage artwork presentation
            let shownSide = hasBack && card.frontFile.isEmpty ? "back" : hasBack ? activeStageSide : "front"
            let shownPath = shownSide == "front" ? card.frontFile : card.backFile
            stageImagePanel(
                side: shownSide,
                path: shownPath,
                geometry: (shownSide == "front" && stageMode == .centering) ? inspectGeometry : nil,
                maxHeight: stageHeight
            )

            HStack {
                Button { onZoomSide(shownSide) } label: {
                    Label("Full resolution", systemImage: "plus.magnifyingglass")
                        .font(.note.weight(.medium))
                        .foregroundStyle(.white.opacity(0.88))
                }
                .buttonStyle(.plain)
                .disabled(shownPath.isEmpty)
                Spacer()
                if !card.dpi.isEmpty {
                    Text("\(card.dpi) dpi")
                        .font(.fine.monospacedDigit().weight(.medium))
                        .foregroundStyle(.white.opacity(0.55))
                }
            }
        }
        .padding(14)
        .background(AppColors.stageBackground, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(AppColors.stageBorder, lineWidth: 1)
        }
    }

    private var stageHeight: CGFloat {
        #if os(macOS)
        415
        #else
        290
        #endif
    }

    @ViewBuilder
    private func centeringMethodBadge(_ geom: CardInspectGeometry) -> some View {
        let methodLabel = geom.methodDisplayLabel ?? "Measured"
        let confSuffix = (geom.confidence > 0 && geom.confidence < 0.995)
            ? " \u{00b7} \(Int((geom.confidence * 100).rounded()))%"
            : ""
        let icon = switch geom.method.lowercased() {
        case "universal_frame": "square.dashed"
        case "reference_aligned": "checkmark.shield"
        default: "ruler"
        }
        // (how the centring was measured, said quietly on the stage)
        Label(methodLabel + confSuffix, systemImage: icon)
            .font(.fine.weight(.semibold).monospacedDigit())
            .lineLimit(1)
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            .foregroundStyle(.white.opacity(0.88))
            .background(Color.white.opacity(0.12), in: Capsule())
    }

    private func stageImagePanel(
        side: String,
        path: String,
        geometry: CardInspectGeometry?,
        maxHeight: CGFloat
    ) -> some View {
        let ratio: CGFloat? = {
            guard let g = geometry, g.measured, g.width > 0, g.height > 0 else { return nil }
            return CGFloat(g.width) / CGFloat(g.height)
        }()

        return ZStack {
            Group {
                if let ratio, let g = geometry, g.measured {
                    CachedCardImage(
                        relativePath: path,
                        width: 960,
                        version: store.imageVersions[card.cardId] ?? 0,
                        contentMode: .fit,
                        darkStage: true
                    )
                    .aspectRatio(ratio, contentMode: .fit)
                    .overlay {
                        CenteringOverlayShape(geometry: g)
                    }
                } else {
                    CachedCardImage(
                        relativePath: path,
                        width: 960,
                        version: store.imageVersions[card.cardId] ?? 0,
                        contentMode: .fit,
                        darkStage: true
                    )
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 5, style: .continuous))
            .shadow(color: .black.opacity(0.55), radius: 14, x: 0, y: 8)
        }
        .frame(maxWidth: .infinity)
        .frame(height: maxHeight)
        .contentShape(Rectangle())
        .onTapGesture {
            if !path.isEmpty { onZoomSide(side) }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Enlarge \(side) scan")
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { if !path.isEmpty { onZoomSide(side) } }
        .overlay(alignment: .bottomLeading) {
            Text(side.capitalized)
                .font(.fine.weight(.semibold))
                .foregroundStyle(.white.opacity(0.8))
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Color.black.opacity(0.52), in: Capsule())
                .padding(6)
        }
    }
}

// MARK: - 4-Corner Loupe Grid

struct CardCornerLoupeSectionView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card
    @Binding var loupeSide: String
    let onZoomCorner: (CornerPosition) -> Void

    var body: some View {
        let hasBack = !card.backFile.isEmpty
        let effectiveSide = hasBack && (loupeSide == "back" || card.frontFile.isEmpty) ? "back" : "front"
        let corners: [CornerPosition] = [.tl, .tr, .bl, .br]
        let version = store.imageVersions[card.cardId] ?? 0

        SectionCard {
            #if os(macOS)
            let header = AnyLayout(HStackLayout(alignment: .center, spacing: 10))
            let columns = 4
            #else
            let header = AnyLayout(VStackLayout(alignment: .leading, spacing: 8))
            let columns = 2
            #endif
            header {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Corners, up close")
                        .font(.heading)
                    let stats = [
                        card.cornerWear.isEmpty ? nil : "Worst corner \(card.cornerWear) mm",
                        card.borderShare.map { "Border marks \($0)" },
                    ].compactMap { $0 }.joined(separator: " \u{00b7} ")
                    Text(stats.isEmpty ? "Tap any corner to magnify" : stats)
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }

                #if os(macOS)
                Spacer()
                #endif

                // How much of the front's corners a scan showed, as the server counted them.
                if let seenText = CardLogic.cornersSeenText(card) {
                    PillBadge(
                        text: seenText,
                        tone: card.cornersSeen == "4" ? .good : .warn,
                        systemImage: card.cornersSeen == "4" ? "checkmark.circle.fill" : "exclamationmark.triangle.fill",
                        compact: true
                    )
                }

                if hasBack && !card.frontFile.isEmpty {
                    Picker("Side", selection: $loupeSide) {
                        Text("Front").tag("front")
                        Text("Back").tag("back")
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .frame(width: 140)
                }
            }

            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 10), count: columns), spacing: 10) {
                ForEach(Array(corners.enumerated()), id: \.offset) { _, pos in
                    Button {
                        onZoomCorner(pos)
                    } label: {
                        ZStack {
                            AppColors.stageBackground
                            CachedCornerImage(
                                cardId: card.cardId,
                                side: effectiveSide,
                                corner: pos,
                                version: version,
                                contentMode: .fill
                            )
                        }
                        .aspectRatio(1.0, contentMode: .fit)
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .overlay(alignment: cornerLabelAlignment(pos)) {
                            Text(pos.shortLabel)
                                .font(.fine.weight(.bold))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background(Color.black.opacity(0.66), in: Capsule())
                                .padding(8)
                        }
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Magnify \(effectiveSide) \(pos.label)")
                    .help("Magnify \(pos.label)")
                }
            }
        }
    }

    private func cornerLabelAlignment(_ pos: CornerPosition) -> Alignment {
        switch pos {
        case .tl: .topLeading
        case .tr: .topTrailing
        case .bl: .bottomLeading
        case .br: .bottomTrailing
        }
    }
}

// MARK: - Centring Border Overlay View

struct CenteringOverlayShape: View {
    let geometry: CardInspectGeometry

    var body: some View {
        GeometryReader { proxy in
            let w = proxy.size.width
            let h = proxy.size.height
            let imgW = CGFloat(max(1, geometry.width))
            let imgH = CGFloat(max(1, geometry.height))

            let pw = geometry.paperWidth, ph = geometry.paperHeight
            let x1 = geometry.left, x2 = pw - geometry.right
            let y1 = geometry.top, y2 = ph - geometry.bottom
            let point: (Int, Int) -> CGPoint = { x, y in
                let src = geometry.sourcePoint(x: x, y: y)
                return CGPoint(x: src.x / imgW * w, y: src.y / imgH * h)
            }
            // (the green of what is well, as it is in the dark: the lines are drawn on a scan, on the dark stage)
            let lineColor = Color(hex: 0x40D69D)

            ZStack {
                // Full-width & full-height subtle guide axes
                Path { path in
                    for x in [x1, x2] {
                        path.move(to: point(x, 0))
                        path.addLine(to: point(x, ph))
                    }
                    for y in [y1, y2] {
                        path.move(to: point(0, y))
                        path.addLine(to: point(pw, y))
                    }
                }
                .stroke(lineColor.opacity(0.45), style: StrokeStyle(lineWidth: 1, dash: [4, 3]))

                // Inner artwork rectangle
                Path { path in
                    path.move(to: point(x1, y1))
                    path.addLine(to: point(x2, y1))
                    path.addLine(to: point(x2, y2))
                    path.addLine(to: point(x1, y2))
                    path.closeSubpath()
                }.stroke(lineColor, lineWidth: 1.75)

                // L/R and T/B ratio badge at top-center
                // The checked overlay is already in percent, including small genuine margins.
                let lPct = Int(geometry.leftRatio.rounded())
                let rPct = max(0, 100 - lPct)
                let tPct = Int(geometry.topRatio.rounded())
                let bPct = max(0, 100 - tPct)

                Text("L/R \(lPct)/\(rPct)  \u{00b7}  T/B \(tPct)/\(bPct)")
                    .font(.fine.weight(.bold).monospacedDigit())
                    .foregroundStyle(.white)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(Color.black.opacity(0.72), in: Capsule())
                    .position(x: w / 2, y: max(16, min(h - 16, point(pw / 2, y1).y + 18)))
            }
        }
        .allowsHitTesting(false)
    }
}

// MARK: - Full-Resolution Lightbox & Corner Zoom Sheets

struct ZoomTarget: Identifiable {
    let side: String
    var id: String { side }
}

struct CornerZoomTarget: Identifiable {
    let corner: CornerPosition
    var id: String { corner.shortLabel }
}

struct ZoomableImageSheet: View {
    @Environment(\.dismiss) private var dismiss
    let relativePath: String
    let title: String
    let version: Int
    let geometry: CardInspectGeometry?
    let initialShowOverlay: Bool
    let rotation: Int

    @State private var scale: CGFloat = 1.0
    @State private var baseScale: CGFloat = 1.0
    @State private var showOverlay: Bool

    init(
        relativePath: String,
        title: String,
        version: Int,
        geometry: CardInspectGeometry?,
        initialShowOverlay: Bool,
        rotation: Int = 0
    ) {
        self.relativePath = relativePath
        self.title = title
        self.version = version
        self.geometry = geometry
        self.initialShowOverlay = initialShowOverlay
        self.rotation = rotation
        _showOverlay = State(initialValue: initialShowOverlay)
    }

    var body: some View {
        let hasGeom = geometry?.measured == true && (geometry?.width ?? 0) > 0 && (geometry?.height ?? 0) > 0

        NavigationStack {
            ScrollView([.horizontal, .vertical]) {
                Group {
                    if showOverlay, let g = geometry, hasGeom {
                        CachedCardImage(
                            relativePath: relativePath,
                            width: nil,
                            version: version,
                            contentMode: .fit,
                            darkStage: true
                        )
                        .aspectRatio(CGFloat(g.width) / CGFloat(g.height), contentMode: .fit)
                        .overlay { CenteringOverlayShape(geometry: g) }
                    } else {
                        CachedCardImage(
                            relativePath: relativePath,
                            width: nil,
                            version: version,
                            contentMode: .fit,
                            darkStage: true
                        )
                    }
                }
                .rotationEffect(.degrees(Double(rotation)))
                .scaleEffect(scale)
                .gesture(
                    MagnifyGesture()
                        .onChanged { value in
                            scale = max(1.0, min(6.0, baseScale * value.magnification))
                        }
                        .onEnded { _ in
                            baseScale = scale
                        }
                )
                .onTapGesture(count: 2) {
                    withAnimation(.spring(duration: 0.25)) {
                        scale = scale > 1.2 ? 1.0 : 2.5
                        baseScale = scale
                    }
                }
                .padding(24)
            }
            .background(AppColors.stageBackground)
            .navigationTitle(title)
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItemGroup(placement: .automatic) {
                    if hasGeom {
                        Button {
                            showOverlay.toggle()
                        } label: {
                            Image(systemName: showOverlay ? "viewfinder.circle.fill" : "viewfinder.circle")
                        }
                        .help("Toggle Centring Lines")
                    }
                    Button("100%") { withAnimation { scale = 1.0; baseScale = 1.0 } }
                    Button("200%") { withAnimation { scale = 2.0; baseScale = 2.0 } }
                    Button("400%") { withAnimation { scale = 4.0; baseScale = 4.0 } }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Close") { dismiss() }
                        .keyboardShortcut(.escape, modifiers: [])
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 780, idealWidth: 960, minHeight: 740, idealHeight: 900)
        #endif
    }
}

struct CornerZoomSheet: View {
    @Environment(\.dismiss) private var dismiss

    let cardId: String
    let title: String
    let side: String
    let corner: CornerPosition
    let version: Int

    @State private var scale: CGFloat = 1.0
    @State private var baseScale: CGFloat = 1.0

    var body: some View {
        NavigationStack {
            ScrollView([.horizontal, .vertical]) {
                CachedCornerImage(
                    cardId: cardId,
                    side: side,
                    corner: corner,
                    version: version,
                    contentMode: .fit
                )
                .frame(minWidth: 320, minHeight: 320)
                .scaleEffect(scale)
                .gesture(
                    MagnifyGesture()
                        .onChanged { value in
                            scale = max(1.0, min(5.0, baseScale * value.magnification))
                        }
                        .onEnded { _ in
                            baseScale = scale
                        }
                )
                .onTapGesture(count: 2) {
                    withAnimation(.spring(duration: 0.25)) {
                        scale = scale > 1.2 ? 1.0 : 2.5
                        baseScale = scale
                    }
                }
                .padding(24)
            }
            .background(AppColors.stageBackground)
            .navigationTitle(title)
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Close") { dismiss() }
                        .keyboardShortcut(.escape, modifiers: [])
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 540, idealWidth: 640, minHeight: 540, idealHeight: 640)
        #endif
    }
}

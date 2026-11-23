import CardGradingKit
import SwiftUI

#if os(macOS)
import AppKit
#else
import UIKit
#endif

// MARK: - Colours

/// The colours of the app. They are the web page's (`:root` in `app_static/index.html`), so that
/// the page, the Mac and the phone look like one thing: neutral surfaces, one accent, and a few
/// colours that each say something. A colour that changes here should change there too.
enum AppColors {
    // ---- surfaces
    /// What everything lies on.
    static let pageBackground = Color.adaptive(light: 0xF5F5F7, dark: 0x0A0A0C)
    /// A panel, a card tile, a row of the activity strip.
    static let panelBackground = Color.adaptive(light: 0xFFFFFF, dark: 0x141417)
    /// What is set into a panel or raised from it: a field, a well of numbers, the surface under a card's picture.
    static let raisedBackground = Color.adaptive(light: 0xF2F2F5, dark: 0x1C1C21)
    /// A chip, and a button that is not the main one.
    static let chipBackground = Color.adaptive(light: 0x0E0E13, 0.055, dark: 0xFFFFFF, 0.07)
    /// The same under the pointer or a finger.
    static let chipPressed = Color.adaptive(light: 0x0E0E13, 0.095, dark: 0xFFFFFF, 0.12)
    static let hairline = Color.adaptive(light: 0x0E0E13, 0.08, dark: 0xFFFFFF, 0.075)
    static let hairlineStrong = Color.adaptive(light: 0x0E0E13, 0.15, dark: 0xFFFFFF, 0.15)
    /// The shadow under a panel: a very soft one in the light, none in the dark, where it would not show.
    static let panelShadow = Color.adaptive(light: 0x0E0E13, 0.06, dark: 0x000000, 0)

    // ---- text
    static let ink = Color.adaptive(light: 0x0E0E13, dark: 0xF4F4F6)
    static let muted = Color.adaptive(light: 0x6C6C78, dark: 0x9A9AA7)

    // ---- the one colour of the app: what is selected, what is at work, links, the main button
    /// As text or an icon.
    static let accent = Color.adaptive(light: 0x4B57E3, dark: 0x949DFF)
    /// As a fill under white text.
    static let accentFill = Color.adaptive(light: 0x4B57E3, dark: 0x5863F2)
    static let accentSoft = Color.adaptive(light: 0x4B57E3, 0.10, dark: 0x7C87FF, 0.16)
    static let accentRing = Color.adaptive(light: 0x4B57E3, 0.28, dark: 0x949DFF, 0.38)

    // ---- what is well: a server that answers, a step done, a grade that holds, money earned
    static let good = Color.adaptive(light: 0x0A8A5B, dark: 0x40D69D)
    static let goodFill = Color.adaptive(light: 0x0F9D68, dark: 0x15A271)
    static let goodSoft = Color.adaptive(light: 0x0A8A5B, 0.11, dark: 0x40D69D, 0.13)
    static let goodRing = Color.adaptive(light: 0x0A8A5B, 0.26, dark: 0x40D69D, 0.30)

    // ---- my own grade, "evaluate", what a card may be worth a grade higher
    static let gold = Color.adaptive(light: 0x99640A, dark: 0xF0C067)
    static let goldFill = Color(hex: 0xD69A2D)
    /// Text on `goldFill`, which is too light for white.
    static let onGold = Color(hex: 0x1A1204)
    static let goldSoft = Color.adaptive(light: 0xD69A2D, 0.15, dark: 0xD69A2D, 0.18)
    static let goldRing = Color.adaptive(light: 0xD69A2D, 0.34, dark: 0xF0C067, 0.34)

    // ---- set aside, failed, delete
    static let alert = Color.adaptive(light: 0xD1323F, dark: 0xFF7B86)
    static let alertFill = Color.adaptive(light: 0xD1323F, dark: 0xE0424F)
    static let alertSoft = Color.adaptive(light: 0xD1323F, 0.09, dark: 0xFF5F6E, 0.14)
    static let alertRing = Color.adaptive(light: 0xD1323F, 0.26, dark: 0xFF7B86, 0.34)

    // ---- waiting, needs a look
    static let warn = Color.adaptive(light: 0xB05A0A, dark: 0xF3B25F)
    static let warnFill = Color(hex: 0xC9730F)
    static let warnSoft = Color.adaptive(light: 0xB05A0A, 0.10, dark: 0xF3B25F, 0.13)
    static let warnRing = Color.adaptive(light: 0xB05A0A, 0.26, dark: 0xF3B25F, 0.30)

    // ---- the dark stage behind the big scans of a card's own page, and behind the camera.
    // (It is dark in the light too: a scan is judged against black. A card in a list lies on
    // `raisedBackground` like everything else.)
    static let stageBackground = Color.adaptive(light: 0x111115, dark: 0x0D0D10)
    static let stageElevated = Color.adaptive(light: 0x1C1C21, dark: 0x17171B)
    static let stageBorder = Color.white.opacity(0.08)
    /// The accent as it is drawn on the stage and over the camera: the one of the dark, which reads on black.
    static let stageAccent = Color(hex: 0x949DFF)
}

extension Color {
    /// A colour by its six hex digits, as the web page writes it.
    init(hex: UInt32, opacity: Double = 1) {
        self.init(
            .sRGB,
            red: Double((hex >> 16) & 0xFF) / 255,
            green: Double((hex >> 8) & 0xFF) / 255,
            blue: Double(hex & 0xFF) / 255,
            opacity: opacity
        )
    }

    /// A colour that is one thing in the light and another in the dark.
    static func adaptive(light: UInt32, _ lightOpacity: Double = 1, dark: UInt32, _ darkOpacity: Double = 1) -> Color {
        func parts(_ hex: UInt32) -> (CGFloat, CGFloat, CGFloat) {
            (CGFloat((hex >> 16) & 0xFF) / 255, CGFloat((hex >> 8) & 0xFF) / 255, CGFloat(hex & 0xFF) / 255)
        }
        let l = parts(light), d = parts(dark)
        #if os(macOS)
        return Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            return isDark
                ? NSColor(srgbRed: d.0, green: d.1, blue: d.2, alpha: darkOpacity)
                : NSColor(srgbRed: l.0, green: l.1, blue: l.2, alpha: lightOpacity)
        })
        #else
        return Color(uiColor: UIColor { traits in
            traits.userInterfaceStyle == .dark
                ? UIColor(red: d.0, green: d.1, blue: d.2, alpha: darkOpacity)
                : UIColor(red: l.0, green: l.1, blue: l.2, alpha: lightOpacity)
        })
        #endif
    }
}

// MARK: - Type

/// The sizes of the app's text. On the phone they are the system's text styles, a step above its
/// smallest ones, and grow with the text size chosen in Settings. The Mac has no such setting and
/// its own small styles are 10 pt, so there each is a size of its own.
extension Font {
    /// The smallest text: what a badge or a count says.
    static var fine: Font {
        #if os(macOS)
        .system(size: 11)
        #else
        .caption
        #endif
    }

    /// A line under a title: a hint, what something is for.
    static var note: Font {
        #if os(macOS)
        .system(size: 12)
        #else
        .footnote
        #endif
    }

    /// The title of a row, the words of a button.
    static var item: Font {
        #if os(macOS)
        .system(size: 13)
        #else
        .subheadline
        #endif
    }

    /// Text that is read as a sentence: a notice, the name of a switch.
    static var reading: Font {
        #if os(macOS)
        .system(size: 13)
        #else
        .callout
        #endif
    }

    /// The title of a panel.
    static var heading: Font {
        #if os(macOS)
        .system(size: 15, weight: .semibold)
        #else
        .headline
        #endif
    }

    /// The title of a view, or of a group of panels.
    static var sectionTitle: Font {
        #if os(macOS)
        .system(size: 17, weight: .bold)
        #else
        .title3.weight(.bold)
        #endif
    }
}

// MARK: - Tones

/// What a colour says: nothing in particular, the app's own colour, well, gold (my own grade,
/// "evaluate", upside), waiting, or wrong.
enum BadgeTone {
    case neutral
    case accent
    case good
    case gold
    case warn
    case alert

    /// As text or an icon.
    var tint: Color {
        switch self {
        case .neutral: AppColors.muted
        case .accent: AppColors.accent
        case .good: AppColors.good
        case .gold: AppColors.gold
        case .warn: AppColors.warn
        case .alert: AppColors.alert
        }
    }

    /// As a fill that carries `onFill` text.
    var fill: Color {
        switch self {
        case .neutral: AppColors.ink
        case .accent: AppColors.accentFill
        case .good: AppColors.goodFill
        case .gold: AppColors.goldFill
        case .warn: AppColors.warnFill
        case .alert: AppColors.alertFill
        }
    }

    var onFill: Color {
        switch self {
        // (the neutral fill is the ink: what is on it is the page turned round)
        case .neutral: AppColors.pageBackground
        case .gold: AppColors.onGold
        case .accent, .good, .warn, .alert: .white
        }
    }

    /// As a soft tint behind text of the same tone.
    var soft: Color {
        switch self {
        case .neutral: AppColors.chipBackground
        case .accent: AppColors.accentSoft
        case .good: AppColors.goodSoft
        case .gold: AppColors.goldSoft
        case .warn: AppColors.warnSoft
        case .alert: AppColors.alertSoft
        }
    }

    /// As the outline of a tinted surface.
    var ring: Color {
        switch self {
        case .neutral: AppColors.hairline
        case .accent: AppColors.accentRing
        case .good: AppColors.goodRing
        case .gold: AppColors.goldRing
        case .warn: AppColors.warnRing
        case .alert: AppColors.alertRing
        }
    }

    /// The words of a badge on its `soft` tint: the tone's colour, and plain ink where the badge says nothing by its colour.
    var foreground: Color {
        self == .neutral ? AppColors.ink : tint
    }
}

enum CollectorStyle {
    static func triageTone(_ status: TriageStatus) -> BadgeTone {
        switch status {
        case .none: .neutral
        case .evaluate: .gold
        case .submit: .accent
        case .pass: .neutral
        }
    }

    /// Formats currency compactly for editorial cards (drops cents for values >= $100).
    static func compactMoney(_ amount: Double) -> String {
        let absVal = abs(amount)
        if absVal >= 100 {
            let rounded = Int(amount.rounded())
            return rounded < 0 ? "-$\(abs(rounded).formatted())" : "$\(rounded.formatted())"
        }
        return CardLogic.formatMoney(amount)
    }

    /// Formats net profit / loss with an explicit + or - sign.
    static func signedMoney(_ amount: Double, compact: Bool = false) -> String {
        let formatted = compact ? compactMoney(abs(amount)) : CardLogic.formatMoney(abs(amount))
        if amount > 0.005 { return "+\(formatted)" }
        if amount < -0.005 { return "-\(formatted)" }
        return formatted
    }
}

// MARK: - Pills & Badges

/// A few words in a capsule: a soft tint of its tone, or filled with it when `solid`.
struct PillBadge: View {
    let text: String
    var tone: BadgeTone = .neutral
    var systemImage: String? = nil
    var compact: Bool = false
    var solid: Bool = false

    var body: some View {
        HStack(spacing: 4) {
            if let systemImage {
                Image(systemName: systemImage)
                    .font(.fine.weight(.semibold))
            }
            Text(text)
                .font((compact ? Font.fine : Font.note).weight(.semibold))
                .lineLimit(1)
        }
        .padding(.horizontal, compact ? 8 : 10)
        .padding(.vertical, compact ? 3 : 4)
        .background(solid ? tone.fill : tone.soft, in: Capsule())
        .foregroundStyle(solid ? tone.onFill : tone.foreground)
    }
}

/// The grade of a card, on its picture. Its colour says whose grade it is: the AI grader's is
/// the accent, a top grade from the scan is green, my own is gold. Any other grade is plain, on a
/// little of the panel so that it reads on any card.
struct FloatingGradePill: View {
    let text: String
    var tone: BadgeTone = .neutral
    /// Said quietly: a card that has no grade from its scan.
    var quiet: Bool = false

    var body: some View {
        Text(text)
            .font(.fine.weight(quiet ? .medium : .bold).monospacedDigit())
            .lineLimit(1)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .foregroundStyle(tone == .neutral ? (quiet ? AppColors.muted : AppColors.ink) : tone.onFill)
            .background {
                if tone == .neutral {
                    Capsule().fill(AppColors.panelBackground.opacity(0.92))
                    Capsule().strokeBorder(AppColors.hairline, lineWidth: 1)
                } else {
                    Capsule().fill(tone.fill)
                }
            }
    }
}

/// A chip that filters a list: a tone of the surface, and the chosen one is the surface turned
/// round (ink, with the page's colour for its words) or filled with the colour of what it shows.
struct FilterChip: View {
    let text: String
    var systemImage: String? = nil
    var selected: Bool = false
    var tone: BadgeTone = .neutral
    /// A chip that opens a menu says so with a small chevron.
    var opensMenu: Bool = false

    var body: some View {
        HStack(spacing: 5) {
            if let systemImage {
                Image(systemName: systemImage)
                    .font(.fine.weight(.semibold))
            }
            Text(text)
                .font(.note.weight(.semibold))
                .lineLimit(1)
            if opensMenu {
                Image(systemName: "chevron.down")
                    .font(.fine.weight(.bold))
                    .imageScale(.small)
                    .opacity(0.55)
            }
        }
        .padding(.horizontal, 13)
        .padding(.vertical, 7)
        .background(selected ? tone.fill : AppColors.chipBackground, in: Capsule())
        .foregroundStyle(selected ? tone.onFill : AppColors.ink)
        .contentShape(Capsule())
    }
}

/// A small dot that says how something stands: green answers, red does not, amber waits.
struct StatusDot: View {
    var tone: BadgeTone
    var size: CGFloat = 8

    var body: some View {
        Circle()
            .fill(tone.tint)
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }
}

// MARK: - Surfaces

extension View {
    /// The surface of a panel: the panel's colour with a continuous corner, a hairline and, in
    /// the light, a very soft shadow. With a tone it is washed with it and outlined in it, for a
    /// panel whose colour is what it says (cards to set aside, scans that failed).
    func panelSurface(cornerRadius: CGFloat = 18, tone: BadgeTone? = nil) -> some View {
        let shape = RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
        return self
            .background {
                shape.fill(AppColors.panelBackground)
                if let tone {
                    shape.fill(tone.fill.opacity(0.055))
                }
            }
            .overlay {
                shape.strokeBorder(tone?.ring ?? AppColors.hairline, lineWidth: 1)
            }
            .shadow(color: AppColors.panelShadow, radius: 2, x: 0, y: 1)
    }

    /// The surface of a control that floats over the camera: the system's own material, always the dark one.
    /// (Not tied to the main actor: the label of a photo picker is built off it.)
    nonisolated func stageGlass<S: InsettableShape>(in shape: S) -> some View {
        self
            .background(.regularMaterial, in: shape)
            .environment(\.colorScheme, .dark)
    }

    /// A field as the app draws it: set into its panel, with the accent round it while it is typed in.
    func fieldSurface() -> some View {
        modifier(FieldSurface())
    }
}

private struct FieldSurface: ViewModifier {
    @FocusState private var focused: Bool

    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: 11, style: .continuous)
        content
            .textFieldStyle(.plain)
            .focused($focused)
            .padding(.horizontal, 12)
            #if os(macOS)
            .padding(.vertical, 7)
            #else
            .padding(.vertical, 10)
            #endif
            .background(AppColors.raisedBackground, in: shape)
            .overlay {
                shape.strokeBorder(focused ? AppColors.accent : AppColors.hairline, lineWidth: focused ? 1.5 : 1)
            }
    }
}

struct SectionCard<Content: View>: View {
    var tone: BadgeTone? = nil
    // (the Mac's window has room for more air round a panel's content than a phone has)
    #if os(macOS)
    var padding: CGFloat = 22
    #else
    var padding: CGFloat = 16
    #endif
    var spacing: CGFloat = 12
    @ViewBuilder var content: () -> Content

    var body: some View {
        VStack(alignment: .leading, spacing: spacing) {
            content()
        }
        .padding(padding)
        .frame(maxWidth: .infinity, alignment: .leading)
        .panelSurface(tone: tone)
    }
}

struct NoticeBanner: View {
    let text: String
    var tone: BadgeTone = .neutral
    var systemImage: String? = nil

    private var resolvedIcon: String {
        if let systemImage { return systemImage }
        switch tone {
        case .good: return "checkmark.circle.fill"
        case .gold: return "sparkles"
        case .warn: return "exclamationmark.triangle.fill"
        case .alert: return "exclamationmark.octagon.fill"
        case .accent: return "info.circle.fill"
        case .neutral: return "doc.text"
        }
    }

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: resolvedIcon)
                .font(.item.weight(.semibold))
                .foregroundStyle(tone.tint)
                .padding(.top, 1)

            Text(text)
                .font(.reading)
                .foregroundStyle(AppColors.ink)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .background(
            tone == .neutral ? AppColors.raisedBackground : tone.soft,
            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
        )
    }
}

// MARK: - Buttons

/// The buttons of the app. The one that matters most on a surface is `.primary`: filled with the
/// accent (or with another tone, where the colour is the meaning). Every other one is `.tonal`: a
/// tone of the surface that it is on, without a border. Their size follows `.controlSize`.
struct AppButtonStyle: ButtonStyle {
    enum Look {
        case primary
        case tonal
    }

    var look: Look
    var tone: BadgeTone

    func makeBody(configuration: Configuration) -> some View {
        AppButtonBody(configuration: configuration, look: look, tone: tone)
    }
}

extension ButtonStyle where Self == AppButtonStyle {
    static var primary: AppButtonStyle { AppButtonStyle(look: .primary, tone: .accent) }
    static func primary(_ tone: BadgeTone) -> AppButtonStyle { AppButtonStyle(look: .primary, tone: tone) }
    static var tonal: AppButtonStyle { AppButtonStyle(look: .tonal, tone: .neutral) }
    static func tonal(_ tone: BadgeTone) -> AppButtonStyle { AppButtonStyle(look: .tonal, tone: tone) }
}

private struct AppButtonBody: View {
    let configuration: ButtonStyle.Configuration
    let look: AppButtonStyle.Look
    let tone: BadgeTone

    @Environment(\.controlSize) private var controlSize
    @Environment(\.isEnabled) private var isEnabled
    @State private var hovering: Bool = false

    /// A button that deletes is red, whatever it was asked to be.
    private var resolvedTone: BadgeTone {
        configuration.role == .destructive ? .alert : tone
    }

    private var metrics: (font: Font, horizontal: CGFloat, vertical: CGFloat, radius: CGFloat) {
        #if os(macOS)
        switch controlSize {
        case .mini: (.fine.weight(.semibold), 8, 2.5, 7)
        case .small: (.note.weight(.semibold), 10, 4, 8)
        case .large, .extraLarge: (.heading, 20, 10, 12)
        default: (.item.weight(.semibold), 13, 6, 9)
        }
        #else
        // (a finger needs 44 points: the usual button is that tall, the large one a little more)
        switch controlSize {
        case .mini: (.fine.weight(.semibold), 10, 5, 8)
        case .small: (.note.weight(.semibold), 12, 7, 9)
        case .large, .extraLarge: (.item.weight(.semibold), 12, 15, 13)
        default: (.item.weight(.semibold), 15, 12, 11)
        }
        #endif
    }

    private var foreground: Color {
        switch look {
        case .primary: resolvedTone.onFill
        case .tonal: resolvedTone.foreground
        }
    }

    private var background: Color {
        let lifted = configuration.isPressed || hovering
        switch look {
        case .primary:
            return resolvedTone.fill
        case .tonal:
            if resolvedTone == .neutral {
                return lifted ? AppColors.chipPressed : AppColors.chipBackground
            }
            return resolvedTone.soft
        }
    }

    var body: some View {
        let m = metrics
        let shape = RoundedRectangle(cornerRadius: m.radius, style: .continuous)
        configuration.label
            .font(m.font)
            .multilineTextAlignment(.center)
            .padding(.horizontal, m.horizontal)
            .padding(.vertical, m.vertical)
            .foregroundStyle(foreground)
            .background(background, in: shape)
            // (a filled button, and a tinted one, show a press by getting a little darker or lighter)
            .overlay {
                if look == .primary || resolvedTone != .neutral {
                    shape.fill(Color.white.opacity(configuration.isPressed ? 0 : (hovering ? 0.10 : 0)))
                    shape.fill(Color.black.opacity(configuration.isPressed ? 0.14 : 0))
                }
            }
            .contentShape(shape)
            .opacity(isEnabled ? 1 : 0.45)
            .onHover { hovering = isEnabled && $0 }
            .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
            .animation(.easeOut(duration: 0.12), value: hovering)
    }
}

// MARK: - Progress

/// How far something is: a thin bar in the accent, as on the page.
struct ThinProgressBar: View {
    let fraction: Double
    var tint: Color = AppColors.accentFill

    var body: some View {
        GeometryReader { proxy in
            ZStack(alignment: .leading) {
                Capsule().fill(AppColors.chipBackground)
                Capsule()
                    .fill(tint)
                    .frame(width: max(5, proxy.size.width * min(1, max(0, fraction))))
            }
        }
        .frame(height: 5)
        .animation(.easeOut(duration: 0.3), value: fraction)
        .accessibilityElement()
        .accessibilityLabel("Progress")
        .accessibilityValue("\(Int((min(1, max(0, fraction)) * 100).rounded())) percent")
    }
}


struct ProgressRing: View {
    let progress: Double
    var lineWidth: CGFloat = 5
    var tint: Color = AppColors.accentFill

    private var clamped: Double {
        min(1, max(0, progress))
    }

    var body: some View {
        ZStack {
            Circle()
                .stroke(AppColors.chipBackground, lineWidth: lineWidth)
            Circle()
                .trim(from: 0, to: clamped)
                .stroke(tint, style: StrokeStyle(lineWidth: lineWidth, lineCap: .round))
                .rotationEffect(.degrees(-90))
        }
    }
}

// MARK: - Wrapping Pill Layout

/// Simple wrapping horizontal layout for pill badges and tag chips (macOS 14+ / iOS 17+).
struct FlowLayout: Layout {
    var spacing: CGFloat = 6
    var rowSpacing: CGFloat? = nil

    private var verticalSpacing: CGFloat { rowSpacing ?? spacing }

    private struct PlacedItem {
        let index: Int
        let x: CGFloat
        let y: CGFloat
        let size: CGSize
    }

    private func arrange(maxWidth: CGFloat, subviews: Subviews) -> (items: [PlacedItem], size: CGSize) {
        let itemProposal = ProposedViewSize(width: maxWidth.isFinite ? maxWidth : nil, height: nil)
        var items: [PlacedItem] = []
        items.reserveCapacity(subviews.count)

        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        var widestRow: CGFloat = 0

        for (index, subview) in subviews.enumerated() {
            let size = subview.sizeThatFits(itemProposal)
            if x > 0 && x + size.width > maxWidth {
                widestRow = max(widestRow, x - spacing)
                x = 0
                y += rowHeight + verticalSpacing
                rowHeight = 0
            }
            items.append(PlacedItem(index: index, x: x, y: y, size: size))
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
        widestRow = max(widestRow, max(0, x - spacing))
        return (items, CGSize(width: min(maxWidth, widestRow), height: y + rowHeight))
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        let arranged = arrange(maxWidth: maxWidth, subviews: subviews)
        // Ceil prevents 2x/3x display-scale rounding from shrinking `bounds.width` below `widestRow`,
        // which would otherwise cause `placeSubviews` to wrap onto an extra line outside our bounds.
        return CGSize(width: min(maxWidth, ceil(arranged.size.width)), height: ceil(arranged.size.height))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        // Arrange in local 0...bounds.width coordinates with a sub-pixel epsilon so IEEE-754 drift
        // from a non-zero `bounds.minX` never triggers a phantom wrap that `sizeThatFits` did not budget for.
        let arranged = arrange(maxWidth: bounds.width + 0.5, subviews: subviews)
        for item in arranged.items {
            let clampedWidth = min(item.size.width, bounds.width)
            subviews[item.index].place(
                at: CGPoint(x: bounds.minX + item.x, y: bounds.minY + item.y),
                proposal: ProposedViewSize(width: clampedWidth, height: item.size.height)
            )
        }
    }
}

import CardGradingKit
import SwiftUI

#if os(macOS)
import AppKit
#else
import UIKit
#endif

// MARK: - Colours (light and dark)
//
// Neutral greys for the page and its surfaces, and one colour of the app's own. The other colours each
// say one thing: green that something is well, gold the owner's own grade, red what is to be set aside
// or went wrong, amber what waits or needs a look. The web page has the same ones (the `:root` of
// `index.html`).

enum AppColors {
    /// The one colour of the app: what is chosen, what is at work, links. Indigo (#4B57E3; on dark #949DFF).
    static let accent = Color.adaptive(
        light: (0.294, 0.341, 0.890),
        dark: (0.580, 0.616, 1.0)
    )

    /// Text and icons on top of an accent fill (see `accentProminent`).
    static let onAccent = Color.white

    /// The accent as a fill under white text: buttons, the chosen one of several (#4B57E3; on dark #5863F2).
    static let accentProminent = Color.adaptive(
        light: (0.294, 0.341, 0.890),
        dark: (0.345, 0.388, 0.949)
    )

    /// What is well: a server that answers, a step that is done, a grade that holds, money that is earned
    /// (#0A8A5B; on dark #40D69D).
    static let good = Color.adaptive(
        light: (0.039, 0.541, 0.357),
        dark: (0.251, 0.839, 0.616)
    )

    /// Text and icons on top of a `good` fill.
    static let onGood = Color.adaptive(
        light: (1.0, 1.0, 1.0),
        dark: (0.020, 0.106, 0.075)
    )

    /// `good` and gold as they are on the dark stage behind a card's pictures, whatever the appearance.
    static let heroEmerald = Color(red: 0.251, green: 0.839, blue: 0.616)
    static let heroEmeraldInk = Color(red: 0.024, green: 0.118, blue: 0.082)
    static let heroGold = Color(red: 0.941, green: 0.753, blue: 0.404)

    /// The owner's own grade, what is marked to evaluate, the grade that a card may still reach
    /// (#99640A; on dark #F0C067).
    static let gold = Color.adaptive(
        light: (0.600, 0.392, 0.039),
        dark: (0.941, 0.753, 0.404)
    )

    /// Text and icons on top of a `gold` fill.
    static let onGold = Color.adaptive(
        light: (1.0, 1.0, 1.0),
        dark: (0.102, 0.071, 0.016)
    )

    /// What is to be set aside, what failed, what deletes (#D1323F; on dark #FF7B86).
    static let alert = Color.adaptive(
        light: (0.820, 0.196, 0.247),
        dark: (1.0, 0.482, 0.525)
    )

    /// Text and icons on top of an `alert` fill.
    static let onAlert = Color.adaptive(
        light: (1.0, 1.0, 1.0),
        dark: (0.141, 0.024, 0.031)
    )

    /// What waits, what needs a look (#B05A0A; on dark #F3B25F).
    static let warn = Color.adaptive(
        light: (0.690, 0.353, 0.039),
        dark: (0.953, 0.698, 0.373)
    )

    /// Text and icons on top of a `warn` fill.
    static let onWarn = Color.adaptive(
        light: (1.0, 1.0, 1.0),
        dark: (0.122, 0.067, 0.008)
    )

    /// What only informs. It is the app's own colour: there is no second blue.
    static let info = accent

    /// Text and icons on top of an `info` fill (see `BadgeTone.solidFill`).
    static let onInfo = Color.white

    /// The dark stage behind a card's pictures on its own page: dark in both appearances, so that the
    /// white, two-tone and black borders of the cards all stand out.
    static let stageBackground = Color.adaptive(
        light: (0.067, 0.067, 0.082),
        dark: (0.051, 0.051, 0.063)
    )
    static let stageElevated = Color.adaptive(
        light: (0.114, 0.114, 0.133),
        dark: (0.090, 0.090, 0.106)
    )
    static let stageBorder = Color.white.opacity(0.10)

    /// A surface: a panel, a tile (#FFFFFF; on dark #141417).
    static var panelBackground: Color {
        #if os(macOS)
        Color(nsColor: .controlBackgroundColor)
        #else
        Color.adaptive(
            light: (1.0, 1.0, 1.0),
            dark: (0.078, 0.078, 0.090)
        )
        #endif
    }

    /// The page (#F5F5F7; on dark #0A0A0C).
    static var pageBackground: Color {
        #if os(macOS)
        Color(nsColor: .windowBackgroundColor)
        #else
        Color.adaptive(
            light: (0.961, 0.961, 0.969),
            dark: (0.039, 0.039, 0.047)
        )
        #endif
    }

    /// What a card's picture lies on in a tile, and what is set into a surface (#F2F2F5; on dark #1C1C21).
    static let raisedBackground = Color.adaptive(
        light: (0.949, 0.949, 0.961),
        dark: (0.110, 0.110, 0.129)
    )

    /// A tone of the surface that it is on: fields, chips, buttons that are not the main one.
    static var chipBackground: Color {
        #if os(macOS)
        Color.primary.opacity(0.06)
        #else
        Color.adaptive(
            light: (0.055, 0.055, 0.075, 0.06),
            dark: (1.0, 1.0, 1.0, 0.08)
        )
        #endif
    }

    /// The line between two things.
    static var hairline: Color {
        #if os(macOS)
        Color.primary.opacity(0.09)
        #else
        Color.adaptive(
            light: (0.055, 0.055, 0.075, 0.09),
            dark: (1.0, 1.0, 1.0, 0.09)
        )
        #endif
    }
}

private extension Color {
    static func adaptive(light: (Double, Double, Double), dark: (Double, Double, Double)) -> Color {
        adaptive(light: (light.0, light.1, light.2, 1.0), dark: (dark.0, dark.1, dark.2, 1.0))
    }

    static func adaptive(
        light: (Double, Double, Double, Double),
        dark: (Double, Double, Double, Double)
    ) -> Color {
        #if os(macOS)
        Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            let c = isDark ? dark : light
            return NSColor(srgbRed: c.0, green: c.1, blue: c.2, alpha: c.3)
        })
        #else
        Color(uiColor: UIColor { traits in
            let c = traits.userInterfaceStyle == .dark ? dark : light
            return UIColor(red: c.0, green: c.1, blue: c.2, alpha: c.3)
        })
        #endif
    }
}

// MARK: - Tones & Triage Styling

enum BadgeTone {
    case neutral
    case good
    case gold
    case warn
    case alert
    case info

    var tint: Color {
        switch self {
        case .neutral: .secondary
        case .good: AppColors.good
        case .gold: AppColors.gold
        case .warn: AppColors.warn
        case .alert: AppColors.alert
        case .info: AppColors.info
        }
    }

    /// The tone as a fill under `onTint`: the accent has a deeper one for that than for text.
    var solidFill: Color {
        self == .info ? AppColors.accentProminent : tint
    }

    /// Text and icons on top of `solidFill`, legible in both appearances.
    var onTint: Color {
        switch self {
        case .neutral: Color.white
        case .good: AppColors.onGood
        case .gold: AppColors.onGold
        case .warn: AppColors.onWarn
        case .alert: AppColors.onAlert
        case .info: AppColors.onInfo
        }
    }

    var background: Color {
        switch self {
        case .neutral: AppColors.chipBackground
        case .good: AppColors.good.opacity(0.13)
        case .gold: AppColors.gold.opacity(0.13)
        case .warn: AppColors.warn.opacity(0.13)
        case .alert: AppColors.alert.opacity(0.13)
        case .info: AppColors.info.opacity(0.13)
        }
    }

    var foreground: Color {
        switch self {
        case .neutral: .secondary
        case .good: AppColors.good
        case .gold: AppColors.gold
        case .warn: AppColors.warn
        case .alert: AppColors.alert
        case .info: AppColors.info
        }
    }

    var borderColor: Color {
        switch self {
        case .neutral: AppColors.hairline
        case .good: AppColors.good.opacity(0.24)
        case .gold: AppColors.gold.opacity(0.26)
        case .warn: AppColors.warn.opacity(0.24)
        case .alert: AppColors.alert.opacity(0.24)
        case .info: AppColors.info.opacity(0.24)
        }
    }
}

enum CollectorStyle {
    static func triageTone(_ status: TriageStatus) -> BadgeTone {
        switch status {
        case .none: .neutral
        case .evaluate: .gold
        case .submit: .info
        case .pass: .neutral
        }
    }

    static func triageColor(_ status: TriageStatus) -> Color {
        switch status {
        case .none: .secondary
        case .evaluate: AppColors.gold
        case .submit: AppColors.accentProminent
        case .pass: .secondary
        }
    }

    static func triageOnColor(_ status: TriageStatus) -> Color {
        switch status {
        case .none: .white
        case .evaluate: AppColors.onGold
        case .submit: AppColors.onAccent
        case .pass: .white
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

// MARK: - Translucent Pills & Badges

struct PillBadge: View {
    let text: String
    var tone: BadgeTone = .neutral
    var systemImage: String? = nil
    var compact: Bool = false
    var solid: Bool = false

    var body: some View {
        HStack(spacing: compact ? 3 : 4) {
            if let systemImage {
                Image(systemName: systemImage)
                    .font(compact ? .system(size: 9, weight: .semibold) : .caption2.weight(.semibold))
            }
            Text(text)
                .font(compact ? .caption2.weight(.semibold) : .caption.weight(.semibold))
                .lineLimit(1)
        }
        .padding(.horizontal, compact ? 7 : 9)
        .padding(.vertical, compact ? 3 : 4)
        .background(
            solid ? tone.solidFill : tone.background,
            in: Capsule()
        )
        .foregroundStyle(solid ? tone.onTint : tone.foreground)
    }
}

/// The grade of a card, on its picture. Its colour says whose grade it is: the AI grader's is the app's
/// own colour, the owner's is gold, a top grade from the scan is green, and any other is plain.
struct FloatingGradePill: View {
    let text: String
    var tone: BadgeTone = .neutral
    var systemImage: String? = nil

    var body: some View {
        HStack(spacing: 4) {
            if let systemImage {
                Image(systemName: systemImage)
                    .font(.system(size: 9, weight: .bold))
            }
            Text(text)
                .font(.system(.caption2, design: .rounded).weight(.bold).monospacedDigit())
                .lineLimit(1)
        }
        .foregroundStyle(tone == .neutral ? AnyShapeStyle(.primary) : AnyShapeStyle(tone.onTint))
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .background {
            if tone == .neutral {
                Capsule().fill(.regularMaterial)
            } else {
                Capsule().fill(tone.solidFill)
            }
        }
        .overlay {
            if tone == .neutral {
                Capsule().strokeBorder(AppColors.hairline, lineWidth: 0.5)
            }
        }
        .shadow(color: .black.opacity(0.14), radius: 3, y: 1)
    }
}

// MARK: - Modern Layered Surfaces

struct SectionCard<Content: View>: View {
    var tint: Color? = nil
    var padding: CGFloat = 16
    var spacing: CGFloat = 12
    @ViewBuilder var content: () -> Content

    var body: some View {
        VStack(alignment: .leading, spacing: spacing) {
            content()
        }
        .padding(padding)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background {
            ZStack {
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(AppColors.panelBackground)
                // (a panel that is about something that is well, or waits, or went wrong has a breath of
                // that colour; the app's own colour needs none)
                if let tint, tint != AppColors.accent {
                    RoundedRectangle(cornerRadius: 18, style: .continuous)
                        .fill(tint.opacity(0.05))
                }
            }
        }
        .overlay {
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .strokeBorder(tint.map { $0 == AppColors.accent ? AppColors.hairline : $0.opacity(0.22) }
                              ?? AppColors.hairline, lineWidth: 0.75)
        }
        .shadow(color: Color.black.opacity(0.04), radius: 8, x: 0, y: 2)
    }
}

struct NoticeBanner: View {
    let text: String
    var tone: BadgeTone = .neutral
    var systemImage: String? = nil

    private var resolvedIcon: String {
        if let systemImage { return systemImage }
        switch tone {
        case .good: return "checkmark.seal.fill"
        case .gold: return "sparkles"
        case .warn: return "exclamationmark.triangle.fill"
        case .alert: return "exclamationmark.octagon.fill"
        case .info: return "info.circle.fill"
        case .neutral: return "doc.text"
        }
    }

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: resolvedIcon)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(tone == .neutral ? .secondary : tone.tint)
                .padding(.top, 1)

            Text(text)
                .font(.callout)
                .foregroundStyle(.primary)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(
            tone == .neutral ? AppColors.chipBackground : tone.tint.opacity(0.10),
            in: RoundedRectangle(cornerRadius: 13, style: .continuous)
        )
    }
}

// MARK: - Circular Progress Ring

struct ProgressRing: View {
    let progress: Double
    var lineWidth: CGFloat = 5
    var tint: Color = AppColors.accent

    private var clamped: Double {
        min(1, max(0, progress))
    }

    var body: some View {
        ZStack {
            Circle()
                .stroke(tint.opacity(0.16), lineWidth: lineWidth)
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

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        var widestRow: CGFloat = 0

        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if x > 0 && x + size.width > maxWidth {
                widestRow = max(widestRow, x - spacing)
                x = 0
                y += rowHeight + spacing
                rowHeight = 0
            }
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
        widestRow = max(widestRow, max(0, x - spacing))
        return CGSize(width: min(maxWidth, widestRow), height: y + rowHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var rowHeight: CGFloat = 0

        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if x > bounds.minX && x + size.width > bounds.maxX {
                x = bounds.minX
                y += rowHeight + spacing
                rowHeight = 0
            }
            subview.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
    }
}

import CardGradingKit
import SwiftUI

#if os(macOS)
import AppKit
#else
import UIKit
#endif

// MARK: - Archival Collector Color System (WCAG AA Audited Light & Dark)

enum AppColors {
    /// Archival forest-emerald in light mode (#165E46, 7.7:1 on white), luminous emerald in dark mode (#3AD29B, 10.7:1 on obsidian).
    static let accent = Color.adaptive(
        light: (0.086, 0.369, 0.275),
        dark: (0.227, 0.824, 0.608)
    )

    /// High-contrast text/icon color rendered ON TOP OF `accent` fills (white in light mode, deep forest ink in dark mode).
    static let onAccent = Color.adaptive(
        light: (1.0, 1.0, 1.0),
        dark: (0.020, 0.106, 0.075)
    )

    /// Rich emerald button tint specifically for `.borderedProminent` system buttons so white text stays >= 5.1:1 in both Light and Dark Mode.
    static let accentProminent = Color.adaptive(
        light: (0.086, 0.369, 0.275),
        dark: (0.098, 0.478, 0.345)
    )

    /// Rich dark forest accent for hero surfaces and prominent studio gradients.
    static let accentDeep = Color(red: 0.067, green: 0.216, blue: 0.165)

    /// Luminous emerald highlight strictly for dark studio/hero surfaces (always paired with dark hero background).
    static let heroEmerald = Color(red: 0.227, green: 0.824, blue: 0.608)
    static let heroEmeraldInk = Color(red: 0.024, green: 0.118, blue: 0.082)

    /// Champagne gold highlight strictly for dark studio/hero surfaces.
    static let heroGold = Color(red: 0.941, green: 0.757, blue: 0.353)

    /// Burnished antique bronze-gold in light mode (#94600C, 5.3:1 WCAG AA on white) / champagne gold in dark mode (#F0C15A).
    static let gold = Color.adaptive(
        light: (0.580, 0.376, 0.047),
        dark: (0.941, 0.757, 0.353)
    )

    /// High-contrast text/icon color rendered ON TOP OF `gold` fills.
    static let onGold = Color.adaptive(
        light: (1.0, 1.0, 1.0),
        dark: (0.122, 0.075, 0.008)
    )

    /// Archival crimson alert tint (#B8212C light, 6.1:1 / #F55D67 dark) for critical pull/set-aside and destructive states.
    static let alert = Color.adaptive(
        light: (0.722, 0.129, 0.173),
        dark: (0.961, 0.365, 0.404)
    )

    /// High-contrast text/icon color rendered ON TOP OF `alert` fills.
    static let onAlert = Color.adaptive(
        light: (1.0, 1.0, 1.0),
        dark: (0.141, 0.024, 0.031)
    )

    /// Deep burnt amber in light mode (#AD5208, 5.1:1) / warm amber in dark mode (#F5A542) for 600 dpi rescans & review.
    static let warn = Color.adaptive(
        light: (0.678, 0.322, 0.031),
        dark: (0.961, 0.647, 0.259)
    )

    /// High-contrast text/icon color rendered ON TOP OF `warn` fills.
    static let onWarn = Color.adaptive(
        light: (1.0, 1.0, 1.0),
        dark: (0.122, 0.067, 0.008)
    )

    /// Deep cobalt-slate in light mode (#255399, 7.5:1) / sky indigo in dark mode (#6BA5FA) for evaluate triage & info states.
    static let info = Color.adaptive(
        light: (0.145, 0.325, 0.600),
        dark: (0.420, 0.647, 0.980)
    )

    /// High-contrast text/icon color rendered ON TOP OF `info` fills.
    static let onInfo = Color.adaptive(
        light: (1.0, 1.0, 1.0),
        dark: (0.027, 0.086, 0.169)
    )

    /// Recessed deep obsidian studio stage that makes vintage white, two-tone, and black card borders pop in both modes.
    static let stageBackground = Color.adaptive(
        light: (0.082, 0.094, 0.110),
        dark: (0.039, 0.047, 0.055)
    )
    static let stageElevated = Color.adaptive(
        light: (0.122, 0.137, 0.161),
        dark: (0.075, 0.086, 0.098)
    )
    static let stageBorder = Color.white.opacity(0.10)

    /// Crisp pure-white elevated cards on warm alabaster (Light) / elevated slate-graphite on obsidian (Dark).
    static var panelBackground: Color {
        #if os(macOS)
        Color(nsColor: .controlBackgroundColor)
        #else
        Color.adaptive(
            light: (1.0, 1.0, 1.0),
            dark: (0.094, 0.110, 0.122)
        )
        #endif
    }

    /// Warm archival alabaster canvas (#F6F4EF) in Light Mode / velvet obsidian charcoal (#0B0D0E) in Dark Mode.
    static var pageBackground: Color {
        #if os(macOS)
        Color(nsColor: .windowBackgroundColor)
        #else
        Color.adaptive(
            light: (0.965, 0.957, 0.937),
            dark: (0.043, 0.051, 0.055)
        )
        #endif
    }

    /// Subtle warm-stone fill for inputs, metric wells, and neutral chips.
    static var chipBackground: Color {
        #if os(macOS)
        Color.primary.opacity(0.06)
        #else
        Color.adaptive(
            light: (0.925, 0.910, 0.875),
            dark: (0.141, 0.161, 0.176)
        )
        #endif
    }

    /// Refined warm-stone divider in Light Mode and delicate glass rim in Dark Mode.
    static var hairline: Color {
        #if os(macOS)
        Color.primary.opacity(0.09)
        #else
        Color.adaptive(
            light: (0.102, 0.086, 0.063, 0.10),
            dark: (1.0, 1.0, 1.0, 0.10)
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
        case .good: AppColors.accent
        case .gold: AppColors.gold
        case .warn: AppColors.warn
        case .alert: AppColors.alert
        case .info: AppColors.info
        }
    }

    /// Guaranteed WCAG-AA legible text/icon color on top of a solid `tint` fill in both Light and Dark Mode.
    var onTint: Color {
        switch self {
        case .neutral: Color.white
        case .good: AppColors.onAccent
        case .gold: AppColors.onGold
        case .warn: AppColors.onWarn
        case .alert: AppColors.onAlert
        case .info: AppColors.onInfo
        }
    }

    var background: Color {
        switch self {
        case .neutral: AppColors.chipBackground
        case .good: AppColors.accent.opacity(0.13)
        case .gold: AppColors.gold.opacity(0.13)
        case .warn: AppColors.warn.opacity(0.13)
        case .alert: AppColors.alert.opacity(0.13)
        case .info: AppColors.info.opacity(0.13)
        }
    }

    var foreground: Color {
        switch self {
        case .neutral: .secondary
        case .good: AppColors.accent
        case .gold: AppColors.gold
        case .warn: AppColors.warn
        case .alert: AppColors.alert
        case .info: AppColors.info
        }
    }

    var borderColor: Color {
        switch self {
        case .neutral: AppColors.hairline
        case .good: AppColors.accent.opacity(0.24)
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
        case .evaluate: .info
        case .rescan600: .warn
        case .submit: .good
        case .pass: .neutral
        }
    }

    static func triageColor(_ status: TriageStatus) -> Color {
        switch status {
        case .none: .secondary
        case .evaluate: AppColors.info
        case .rescan600: AppColors.warn
        case .submit: AppColors.accent
        case .pass: .secondary
        }
    }

    static func triageOnColor(_ status: TriageStatus) -> Color {
        switch status {
        case .none: .white
        case .evaluate: AppColors.onInfo
        case .rescan600: AppColors.onWarn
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
            solid ? tone.tint : tone.background,
            in: Capsule()
        )
        .foregroundStyle(solid ? tone.onTint : tone.foreground)
        .overlay {
            if !solid {
                Capsule()
                    .strokeBorder(tone.borderColor, lineWidth: 0.6)
            }
        }
    }
}

/// Crisp floating grade pill designed for dark-framed vintage card photography.
struct FloatingGradePill: View {
    let text: String
    var tone: BadgeTone = .neutral
    var systemImage: String? = nil

    var body: some View {
        HStack(spacing: 4) {
            if let systemImage {
                Image(systemName: systemImage)
                    .font(.system(size: 9, weight: .bold))
                    .foregroundStyle(indicatorColor)
            } else if tone != .neutral {
                Circle()
                    .fill(indicatorColor)
                    .frame(width: 6, height: 6)
            }
            Text(text)
                .font(.system(.caption2, design: .rounded).weight(.bold).monospacedDigit())
                .foregroundStyle(.white)
                .lineLimit(1)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .background(Color.black.opacity(0.76), in: Capsule())
        .overlay {
            Capsule()
                .strokeBorder(indicatorColor.opacity(0.42), lineWidth: 0.75)
        }
        .shadow(color: .black.opacity(0.40), radius: 4, y: 2)
    }

    private var indicatorColor: Color {
        switch tone {
        case .good: AppColors.heroEmerald
        case .gold: AppColors.heroGold
        case .warn: Color(red: 0.961, green: 0.647, blue: 0.259)
        case .alert: Color(red: 0.961, green: 0.365, blue: 0.404)
        case .info: Color(red: 0.420, green: 0.647, blue: 0.980)
        case .neutral: Color.white.opacity(0.72)
        }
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
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .fill(AppColors.panelBackground)
                if let tint {
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .fill(
                            LinearGradient(
                                colors: [tint.opacity(0.07), tint.opacity(0.015), .clear],
                                startPoint: .topLeading,
                                endPoint: .bottomTrailing
                            )
                        )
                }
            }
        }
        .overlay {
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(tint?.opacity(0.22) ?? AppColors.hairline, lineWidth: 0.75)
        }
        .shadow(color: Color.black.opacity(0.045), radius: 10, x: 0, y: 3)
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
            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
        )
        .overlay {
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(tone.borderColor, lineWidth: 0.75)
        }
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

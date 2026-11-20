import CardGradingKit
import SwiftUI

#if os(macOS)
import AppKit
#else
import UIKit
#endif

// MARK: - Adaptive Collector Color System

enum AppColors {
    /// Deep forest-emerald in light mode (#1F6F54), luminous emerald in dark mode (#3ECF9A).
    static let accent = Color.adaptive(
        light: (0.122, 0.435, 0.329),
        dark: (0.243, 0.812, 0.604)
    )

    /// Rich dark forest accent for hero surfaces and prominent gradients.
    static let accentDeep = Color(red: 0.08, green: 0.25, blue: 0.19)

    /// Warm antique gold (#C88A2B light / #E8B24E dark) for rare finds, HOF, SP, and upside value.
    static let gold = Color.adaptive(
        light: (0.784, 0.541, 0.169),
        dark: (0.910, 0.698, 0.306)
    )

    /// Refined crimson alert tint for critical pull/set-aside and destructive states.
    static let alert = Color.adaptive(
        light: (0.749, 0.161, 0.208),
        dark: (0.941, 0.345, 0.384)
    )

    /// Warm amber tint for 600 dpi rescans, review alerts, and duplicates.
    static let warn = Color.adaptive(
        light: (0.780, 0.392, 0.055),
        dark: (0.949, 0.616, 0.220)
    )

    /// Slate indigo tint for evaluate triage and informational states.
    static let info = Color.adaptive(
        light: (0.184, 0.400, 0.722),
        dark: (0.431, 0.643, 0.965)
    )

    /// Deep obsidian/slate studio stage that makes vintage white, two-tone, and black card borders pop.
    static let stageBackground = Color(red: 0.09, green: 0.10, blue: 0.12)
    static let stageElevated = Color(red: 0.13, green: 0.15, blue: 0.18)
    static let stageBorder = Color.white.opacity(0.09)

    static var panelBackground: Color {
        #if os(macOS)
        Color(nsColor: .controlBackgroundColor)
        #else
        Color(uiColor: .secondarySystemGroupedBackground)
        #endif
    }

    static var pageBackground: Color {
        #if os(macOS)
        Color(nsColor: .windowBackgroundColor)
        #else
        Color(uiColor: .systemGroupedBackground)
        #endif
    }

    static var chipBackground: Color {
        #if os(macOS)
        Color.primary.opacity(0.06)
        #else
        Color(uiColor: .tertiarySystemFill)
        #endif
    }

    static var hairline: Color {
        Color.primary.opacity(0.08)
    }
}

private extension Color {
    static func adaptive(light: (Double, Double, Double), dark: (Double, Double, Double)) -> Color {
        #if os(macOS)
        Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            let c = isDark ? dark : light
            return NSColor(srgbRed: c.0, green: c.1, blue: c.2, alpha: 1.0)
        })
        #else
        Color(uiColor: UIColor { traits in
            let c = traits.userInterfaceStyle == .dark ? dark : light
            return UIColor(red: c.0, green: c.1, blue: c.2, alpha: 1.0)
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

    var background: Color {
        switch self {
        case .neutral: AppColors.chipBackground
        case .good: AppColors.accent.opacity(0.14)
        case .gold: AppColors.gold.opacity(0.14)
        case .warn: AppColors.warn.opacity(0.14)
        case .alert: AppColors.alert.opacity(0.14)
        case .info: AppColors.info.opacity(0.14)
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
        case .neutral: Color.primary.opacity(0.07)
        case .good: AppColors.accent.opacity(0.22)
        case .gold: AppColors.gold.opacity(0.24)
        case .warn: AppColors.warn.opacity(0.22)
        case .alert: AppColors.alert.opacity(0.22)
        case .info: AppColors.info.opacity(0.22)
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
        .foregroundStyle(solid ? Color.white : tone.foreground)
        .overlay {
            if !solid {
                Capsule()
                    .strokeBorder(tone.borderColor, lineWidth: 0.5)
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
        .background(Color.black.opacity(0.72), in: Capsule())
        .overlay {
            Capsule()
                .strokeBorder(indicatorColor.opacity(0.45), lineWidth: 0.75)
        }
        .shadow(color: .black.opacity(0.35), radius: 4, y: 2)
    }

    private var indicatorColor: Color {
        switch tone {
        case .good: Color(red: 0.243, green: 0.812, blue: 0.604)
        case .gold: Color(red: 0.910, green: 0.698, blue: 0.306)
        case .warn: Color(red: 0.949, green: 0.616, blue: 0.220)
        case .alert: Color(red: 0.941, green: 0.345, blue: 0.384)
        case .info: Color(red: 0.431, green: 0.643, blue: 0.965)
        case .neutral: Color.white.opacity(0.7)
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
                                colors: [tint.opacity(0.08), tint.opacity(0.015), .clear],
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
        .shadow(color: Color.black.opacity(0.05), radius: 10, x: 0, y: 3)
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

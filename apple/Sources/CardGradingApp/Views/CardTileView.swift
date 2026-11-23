import CardGradingKit
import SwiftUI

struct CardTileView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card
    var compact: Bool = false

    private var floatingPill: (text: String, tone: BadgeTone, icon: String?) {
        if !card.ownGrade.isEmpty {
            return (card.ownGrade, .gold, nil)
        }
        if let n = Int(card.scanGrade) {
            let text = n >= 10 ? "9\u{2013}10" : "\(n)"
            return (text, n >= 9 ? .good : .neutral, nil)
        }
        // No scan grade from the server: the card says so instead of showing nothing.
        return (CardLogic.notMeasuredLabel, .neutral, nil)
    }

    private var statusIndicator: (text: String, tone: BadgeTone)? {
        let triage = CardLogic.triageStatus(of: card)
        if triage != .none {
            return (triage.shortLabel, CollectorStyle.triageTone(triage))
        }
        if CardLogic.isToSetAside(card) {
            return ("Set Aside", .alert)
        }
        if card.worthGrading {
            return ("Grade ROI", .good)
        }
        if CardLogic.isUndecidedDuplicate(card) {
            return ("Dup?", .warn)
        }
        if card.needsLook {
            return ("Review", .warn)
        }
        if !CardLogic.watchedAlert(card).isEmpty {
            return ("Watchlist", .alert)
        }
        return nil
    }

    @ViewBuilder
    private var aiGradePill: some View {
        if let grade = card.aiGradeNumber {
            FloatingGradePill(text: "AI \(grade)", tone: .info, systemImage: "rosette")
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("AI grade \(grade)")
        }
    }

    private var primaryPriceLabel: String? {
        let w = card.worthAmount
        if w > 0 {
            return CollectorStyle.compactMoney(w)
        }
        return nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // the card lies on the page's own surface, not in a dark box
            ZStack {
                AppColors.raisedBackground

                CachedCardImage(
                    relativePath: card.frontFile,
                    width: 360,
                    version: store.imageVersions[card.cardId] ?? 0,
                    contentMode: .fit
                )
                .shadow(color: .black.opacity(0.22), radius: compact ? 4 : 6, x: 0, y: 3)
                .padding(compact ? 7 : 11)
            }
            .frame(maxWidth: .infinity)
            .aspectRatio(5.0 / 7.0, contentMode: .fit)
            .clipped()
            .overlay(alignment: .topTrailing) {
                VStack(alignment: .trailing, spacing: 4) {
                    FloatingGradePill(text: floatingPill.text, tone: floatingPill.tone, systemImage: floatingPill.icon)
                    // (a small tile has no room for a pill in each corner: there it goes underneath)
                    if compact {
                        aiGradePill
                    }
                }
                .padding(compact ? 6 : 8)
            }
            // what the AI grader makes of it, in the other corner: it is neither what the scans
            // allow nor the owner's own grade
            .overlay(alignment: .topLeading) {
                if !compact {
                    aiGradePill
                        .padding(8)
                }
            }

            // Crisp 2-line title + 1 clean bottom row
            VStack(alignment: .leading, spacing: compact ? 3 : 5) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(CardLogic.displayTitle(card))
                        .font(compact ? .caption.weight(.semibold) : .subheadline.weight(.semibold))
                        .foregroundStyle(.primary)
                        .lineLimit(1)

                    Text(CardLogic.displaySubtitle(card))
                        .font(compact ? .caption2 : .caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }

                HStack(alignment: .center, spacing: 6) {
                    if let price = primaryPriceLabel {
                        Text(price)
                            .font(.system(compact ? .caption2 : .caption, design: .rounded).weight(.bold).monospacedDigit())
                            .foregroundStyle(.primary)
                            .lineLimit(1)
                    } else {
                        Text("\u{2014}")
                            .font(.caption2)
                            .foregroundStyle(.tertiary)
                    }

                    Spacer(minLength: 2)

                    if let indicator = statusIndicator {
                        PillBadge(text: indicator.text, tone: indicator.tone, compact: true)
                    }
                }
            }
            .padding(compact ? 7 : 10)
        }
        .background(AppColors.panelBackground, in: RoundedRectangle(cornerRadius: compact ? 13 : 16, style: .continuous))
        .clipShape(RoundedRectangle(cornerRadius: compact ? 13 : 16, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: compact ? 13 : 16, style: .continuous)
                .strokeBorder(AppColors.hairline, lineWidth: 0.75)
        }
        .shadow(color: Color.black.opacity(0.04), radius: 6, x: 0, y: 2)
        .contentShape(RoundedRectangle(cornerRadius: compact ? 13 : 16, style: .continuous))
    }
}

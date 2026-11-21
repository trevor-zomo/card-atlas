import CardGradingKit
import SwiftUI

struct CardTileView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card
    var compact: Bool = false

    private var floatingPill: (text: String, tone: BadgeTone, icon: String?)? {
        if !card.ownGrade.isEmpty {
            let n = Int(card.ownGrade) ?? 0
            return (card.ownGrade, n >= 9 ? .good : (n >= 7 ? .info : .warn), nil)
        }
        if let n = Int(card.scanGrade) {
            let text = n >= 10 ? "9\u{2013}10" : "\(n)"
            return (text, n >= 9 ? .good : .neutral, nil)
        }
        if card.opportunityScore >= 60 || !card.scarcityTags.isEmpty {
            return ("\u{2605}", .gold, nil)
        }
        return nil
    }

    private var statusIndicator: (text: String, tone: BadgeTone)? {
        let triage = CardLogic.triageStatus(of: card)
        if triage != .none {
            return (triage.shortLabel, CollectorStyle.triageTone(triage))
        }
        if let tag = card.scarcityTags.first, !tag.isEmpty {
            return (tag, .gold)
        }
        if CardLogic.isToSetAside(card) {
            return ("Set Aside", .alert)
        }
        if CardLogic.isWorthGrading(card, settings: store.state.settings) {
            return ("Grade ROI", .good)
        }
        if CardLogic.isUndecidedDuplicate(card) {
            return ("Dup?", .warn)
        }
        if CardLogic.needsLook(card) {
            return ("Review", .warn)
        }
        if !CardLogic.watchedAlert(card).isEmpty {
            return ("Watchlist", .alert)
        }
        return nil
    }

    private var primaryPriceLabel: String? {
        let w = CardLogic.worth(card)
        if w > 0 {
            return CollectorStyle.compactMoney(w)
        }
        if !card.upsideGrade.isEmpty, let up = Double(card.upsidePrice), up > 0 {
            return "PSA \(card.upsideGrade) \(CollectorStyle.compactMoney(up))"
        }
        return nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Dark-framed studio card art
            ZStack {
                AppColors.stageBackground

                CachedCardImage(
                    relativePath: card.frontFile,
                    width: 360,
                    version: store.imageVersions[card.cardId] ?? 0,
                    contentMode: .fit,
                    darkStage: true
                )
                .shadow(color: .black.opacity(0.50), radius: compact ? 5 : 8, x: 0, y: 4)
                .padding(compact ? 6 : 10)
            }
            .frame(maxWidth: .infinity)
            .aspectRatio(5.0 / 7.0, contentMode: .fit)
            .clipped()
            .overlay(alignment: .topTrailing) {
                if let pill = floatingPill {
                    FloatingGradePill(text: pill.text, tone: pill.tone, systemImage: pill.icon)
                        .padding(compact ? 6 : 8)
                }
            }

            Rectangle()
                .fill(AppColors.hairline)
                .frame(height: 0.75)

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
                            .foregroundStyle(CardLogic.worth(card) > 0 ? .primary : AppColors.gold)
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
        .background(AppColors.panelBackground, in: RoundedRectangle(cornerRadius: compact ? 12 : 14, style: .continuous))
        .clipShape(RoundedRectangle(cornerRadius: compact ? 12 : 14, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: compact ? 12 : 14, style: .continuous)
                .strokeBorder(AppColors.hairline, lineWidth: 0.75)
        }
        .shadow(color: Color.black.opacity(0.05), radius: 7, x: 0, y: 2)
        .contentShape(RoundedRectangle(cornerRadius: compact ? 12 : 14, style: .continuous))
    }
}

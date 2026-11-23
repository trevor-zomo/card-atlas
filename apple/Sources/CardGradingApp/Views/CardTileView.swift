import CardGradingKit
import SwiftUI

struct CardTileView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card
    var compact: Bool = false

    /// The grade on the picture, and by its colour whose it is: my own is gold, a top grade
    /// from the scan is green, any other one is plain.
    private var floatingPill: (text: String, tone: BadgeTone, quiet: Bool) {
        if !card.ownGrade.isEmpty {
            return (card.ownGrade, .gold, false)
        }
        if let n = Int(card.scanGrade) {
            let text = n >= 10 ? "9\u{2013}10" : "\(n)"
            return (text, n >= 9 ? .good : .neutral, false)
        }
        // No scan grade from the server: the card says so instead of showing nothing.
        return (CardLogic.notMeasuredLabel, .neutral, true)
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
            FloatingGradePill(text: "AI \(grade)", tone: .accent)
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
            // the card lies on the surface of the page, not in a dark box
            ZStack {
                AppColors.raisedBackground

                CachedCardImage(
                    relativePath: card.frontFile,
                    width: 360,
                    version: store.imageVersions[card.cardId] ?? 0,
                    contentMode: .fit
                )
                .clipShape(RoundedRectangle(cornerRadius: 3, style: .continuous))
                .shadow(color: .black.opacity(0.22), radius: compact ? 3 : 5, x: 0, y: compact ? 2 : 4)
                .padding(compact ? 7 : 12)
            }
            .frame(maxWidth: .infinity)
            .aspectRatio(5.0 / 7.0, contentMode: .fit)
            .clipped()
            .overlay(alignment: .topTrailing) {
                VStack(alignment: .trailing, spacing: 4) {
                    FloatingGradePill(text: floatingPill.text, tone: floatingPill.tone, quiet: floatingPill.quiet)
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

            // the name and what the card is, then one row: what it is worth, and what most needs saying
            VStack(alignment: .leading, spacing: compact ? 4 : 7) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(CardLogic.displayTitle(card))
                        .font((compact ? Font.note : Font.item).weight(.semibold))
                        .foregroundStyle(AppColors.ink)
                        .lineLimit(1)

                    Text(CardLogic.displaySubtitle(card))
                        .font(compact ? .fine : .note)
                        .foregroundStyle(AppColors.muted)
                        .lineLimit(1)
                }

                HStack(alignment: .center, spacing: 6) {
                    if let price = primaryPriceLabel {
                        Text(price)
                            .font((compact ? Font.fine : Font.note).weight(.bold).monospacedDigit())
                            .foregroundStyle(AppColors.ink)
                            .lineLimit(1)
                    } else {
                        Text("\u{2014}")
                            .font(.fine)
                            .foregroundStyle(AppColors.muted)
                    }

                    Spacer(minLength: 2)

                    if let indicator = statusIndicator {
                        PillBadge(text: indicator.text, tone: indicator.tone, compact: true)
                    }
                }
            }
            .padding(.horizontal, compact ? 8 : 12)
            .padding(.vertical, compact ? 8 : 11)
        }
        .clipShape(RoundedRectangle(cornerRadius: compact ? 12 : 16, style: .continuous))
        .panelSurface(cornerRadius: compact ? 12 : 16)
        .contentShape(RoundedRectangle(cornerRadius: compact ? 12 : 16, style: .continuous))
    }
}

import CardGradingKit
import SwiftUI

struct CardTileView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card
    var compact: Bool = false

    /// The card's single headline grade: my own grade (gold), else AI grade (indigo; green for 9+),
    /// else scan ceiling fallback only before AI grading has run.
    private var floatingPill: (text: String, tone: BadgeTone, quiet: Bool)? {
        if card.hasGradingConflict || card.hasPositionConflict { return nil }
        if !card.ownGrade.isEmpty {
            return ("My \(card.ownGrade)", .gold, false)
        }
        if card.isProtected { return ("Protected", .neutral, true) }
        if card.aiGradingPaused { return nil }
        let low = card.gradeReview?.level == "low"
        if let grade = card.aiGradeNumber {
            return ("AI \(grade)", low ? .warn : (grade >= 9 ? .good : .accent), false)
        }
        if let n = Int(card.scanGrade) {
            return ("Scan ≤\(n)", low ? .warn : (n >= 9 ? .good : .neutral), true)
        }
        return nil
    }

    private var statusIndicator: (text: String, tone: BadgeTone)? {
        if card.hasPositionConflict { return ("Check positions", .warn) }
        if card.hasGradingConflict { return ("Check PSA history", .warn) }
        if !card.edgeReview.isEmpty || !card.cornerTipReview.isEmpty { return ("Check scans", .warn) }
        let triage = CardLogic.triageStatus(of: card)
        if triage != .none {
            return (triage.shortLabel, CollectorStyle.triageTone(triage))
        }
        if card.hasUnconfirmedPrice { return ("Check identity", .warn) }
        if card.gradeReview?.edgeStatus == "sensitive" { return ("Check edges", .warn) }
        if card.gradeReview?.conflict == true { return ("Check grade", .warn) }
        if CardLogic.isToSetAside(card) {
            return ("Set aside", .alert)
        }
        if card.standaloneOwnerQuote { return ("Owner quote", .neutral) }
        if card.aiGradingPaused && !card.isProtected { return ("Check scans", .warn) }
        if card.meetsGradingTarget {
            return card.guideScenarioOnly ? ("Guide scenario", .neutral) : ("Grade ROI", .good)
        }
        if CardLogic.isUndecidedDuplicate(card) {
            return ("Duplicate?", .warn)
        }
        if card.needsLook {
            return ("Review", .warn)
        }
        if !CardLogic.watchedAlert(card).isEmpty {
            return ("Watchlist", .alert)
        }
        return nil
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
                if let pill = floatingPill {
                    FloatingGradePill(text: pill.text, tone: pill.tone, quiet: pill.quiet)
                        .padding(compact ? 6 : 8)
                }
            }

            // the name and what the card is, then one row: what it is worth, and what most needs saying
            VStack(alignment: .leading, spacing: compact ? 4 : 7) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(card.player.isEmpty ? (card.unread && store.state.settings.auto ? "Awaiting ID" : "Unidentified card") : CardLogic.displayTitle(card))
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

import CardGradingKit
import SwiftUI

struct CardTileView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card
    var compact: Bool = false

    private var presentation: AppStore.CardTilePresentation {
        store.tilePresentation(for: card)
    }

    /// The card's single headline grade: my own grade (gold), else AI grade (indigo; green for 9+),
    /// else scan ceiling fallback only before AI grading has run.
    private var floatingPill: (text: String, tone: BadgeTone, quiet: Bool)? {
        switch presentation.gradePill {
        case .own(let grade):
            ("My \(grade)", .gold, false)
        case .protected:
            ("Protected", .neutral, true)
        case .ai(let grade, let low):
            ("AI \(grade)", low ? .warn : (grade >= 9 ? .good : .accent), false)
        case .scan(let n, let low):
            ("Scan ≤\(n)", low ? .warn : (n >= 9 ? .good : .neutral), true)
        case nil:
            nil
        }
    }

    private var statusIndicator: (text: String, tone: BadgeTone)? {
        switch presentation.status {
        case .checkPositions: ("Check positions", .warn)
        case .checkPSAHistory: ("Check PSA history", .warn)
        case .checkScans: ("Check scans", .warn)
        case .triage(let triage): (triage.shortLabel, CollectorStyle.triageTone(triage))
        case .checkIdentity: ("Check identity", .warn)
        case .checkEdges: ("Check edges", .warn)
        case .checkGrade: ("Check grade", .warn)
        case .setAside: ("Set aside", .alert)
        case .ownerQuote: ("Owner quote", .neutral)
        case .gradeROI(let guideOnly): (guideOnly ? "Guide scenario" : "Grade ROI", guideOnly ? .neutral : .good)
        case .duplicate: ("Duplicate?", .warn)
        case .review: ("Review", .warn)
        case .watchlist: ("Watchlist", .alert)
        case nil: nil
        }
    }

    private var primaryPriceLabel: String? {
        switch presentation.price {
        case .verified(let amount): CollectorStyle.compactMoney(amount)
        case .manualOnly(let amount): "\(CollectorStyle.compactMoney(amount)) manual"
        case nil: nil
        }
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
                            .minimumScaleFactor(0.8)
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

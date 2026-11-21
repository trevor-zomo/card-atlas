import CardGradingKit
import SwiftUI

struct HomeView: View {
    @EnvironmentObject private var store: AppStore
    @Binding var selectedDetail: CardDetailContext?
    @Binding var showSubmissionQueue: Bool
    @Binding var showCardShowScanner: Bool

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                portfolioHeroCard
                opportunitiesSection
                gradingFunnelSection
                setsAndBoxesSection
            }
            .frame(maxWidth: 1100)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 16)
            .padding(.vertical, 16)
        }
        .background(AppColors.pageBackground)
        .refreshable {
            await store.refresh()
        }
    }

    // MARK: - Portfolio Hero Card

    private var portfolioHeroCard: some View {
        let totalValue = store.totalLibraryValue
        let cardCount = store.keptCards.count
        let oppCount = store.topOpportunities.count
        let summary = store.submissionSummary

        return VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("ESTIMATED COLLECTION VALUE")
                        .font(.system(size: 10, weight: .bold))
                        .tracking(1.1)
                        .foregroundStyle(Color.white.opacity(0.60))

                    Text(CardLogic.formatMoney(totalValue))
                        .font(.system(size: 34, weight: .bold, design: .rounded))
                        .monospacedDigit()
                        .foregroundStyle(.white)
                        .minimumScaleFactor(0.75)
                        .lineLimit(1)
                }

                Spacer(minLength: 8)

                HStack(spacing: 5) {
                    Circle()
                        .fill(store.connectionStatus.isOnline ? AppColors.heroEmerald : Color(red: 0.961, green: 0.647, blue: 0.259))
                        .frame(width: 6.5, height: 6.5)
                    Text(store.connectionStatus.isOnline ? "Live" : "Cached")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.white.opacity(0.88))
                }
                .padding(.horizontal, 9)
                .padding(.vertical, 4)
                .background(Color.white.opacity(0.09), in: Capsule())
                .overlay {
                    Capsule().strokeBorder(Color.white.opacity(0.10), lineWidth: 0.5)
                }
            }

            // Compact editorial metadata strip
            HStack(spacing: 8) {
                heroPill(
                    icon: "rectangle.stack.fill",
                    text: "\(cardCount.formatted()) \(cardCount == 1 ? "Card" : "Cards")",
                    tint: .white.opacity(0.82)
                )
                if oppCount > 0 {
                    heroPill(
                        icon: "sparkles",
                        text: "\(oppCount) Opportunities",
                        tint: AppColors.heroGold
                    )
                }
                if summary.count > 0 {
                    heroPill(
                        icon: "checkmark.seal.fill",
                        text: "\(summary.count) Queued",
                        tint: AppColors.heroEmerald
                    )
                }
                Spacer(minLength: 0)
            }

            VStack(spacing: 8) {
                HStack(spacing: 9) {
                    Button {
                        store.selectedTab = .scan
                    } label: {
                        Label("Scan Stack", systemImage: "scanner")
                            .font(.subheadline.weight(.semibold))
                            .padding(.horizontal, 14)
                            .padding(.vertical, 10)
                            .frame(maxWidth: .infinity)
                            .background(AppColors.heroEmerald, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                            .foregroundStyle(AppColors.heroEmeraldInk)
                    }
                    .buttonStyle(.plain)

                    Button {
                        showSubmissionQueue = true
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "tray.full.fill")
                            Text("PSA Queue")
                            if summary.count > 0 {
                                Text("\(summary.count)")
                                    .font(.caption2.weight(.bold).monospacedDigit())
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(Color.white.opacity(0.18), in: Capsule())
                            }
                        }
                        .font(.subheadline.weight(.semibold))
                        .padding(.horizontal, 12)
                        .padding(.vertical, 10)
                        .frame(maxWidth: .infinity)
                        .background(Color.white.opacity(0.10), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .foregroundStyle(.white)
                        .overlay {
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .strokeBorder(Color.white.opacity(0.14), lineWidth: 0.75)
                        }
                    }
                    .buttonStyle(.plain)
                }

                // 100% Offline Neural Engine Card Show Mode CTA (crisp dark-glass surface, zero muddy tint)
                Button {
                    showCardShowScanner = true
                } label: {
                    HStack(spacing: 10) {
                        ZStack {
                            Circle()
                                .fill(AppColors.heroGold.opacity(0.18))
                                .frame(width: 28, height: 28)
                            Image(systemName: "viewfinder")
                                .font(.caption.weight(.bold))
                                .foregroundStyle(AppColors.heroGold)
                        }
                        VStack(alignment: .leading, spacing: 1) {
                            Text("Card Show Mode")
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(.white)
                            Text(store.visionIndexStats.indexedCount > 0
                                 ? "Offline Neural Engine \u{00b7} \(store.visionIndexStats.indexedCount) prints ready"
                                 : "Offline Vision OCR & want-list match")
                                .font(.caption2)
                                .foregroundStyle(.white.opacity(0.68))
                                .lineLimit(1)
                        }
                        Spacer(minLength: 4)
                        Image(systemName: "chevron.right")
                            .font(.caption2.weight(.bold))
                            .foregroundStyle(AppColors.heroGold.opacity(0.90))
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.white.opacity(0.07), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay {
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .strokeBorder(AppColors.heroGold.opacity(0.32), lineWidth: 0.75)
                    }
                }
                .buttonStyle(.plain)
            }
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background {
            ZStack {
                LinearGradient(
                    colors: [
                        Color(red: 0.067, green: 0.212, blue: 0.165),
                        Color(red: 0.055, green: 0.114, blue: 0.106),
                        Color(red: 0.055, green: 0.067, blue: 0.078),
                    ],
                    startPoint: .topLeading,
                    endPoint: .bottomTrailing
                )
                RadialGradient(
                    colors: [
                        AppColors.heroEmerald.opacity(0.16),
                        .clear,
                    ],
                    center: .topTrailing,
                    startRadius: 8,
                    endRadius: 240
                )
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(Color.white.opacity(0.11), lineWidth: 1)
        }
        .shadow(color: Color.black.opacity(0.16), radius: 14, x: 0, y: 6)
    }

    private func heroPill(icon: String, text: String, tint: Color) -> some View {
        HStack(spacing: 4) {
            Image(systemName: icon)
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(tint)
            Text(text)
                .font(.caption2.weight(.semibold).monospacedDigit())
                .foregroundStyle(.white.opacity(0.92))
                .lineLimit(1)
        }
        .padding(.horizontal, 9)
        .padding(.vertical, 4)
        .background(Color.white.opacity(0.09), in: Capsule())
    }

    // MARK: - Top Opportunities Carousel

    private var opportunitiesSection: some View {
        let opportunities = store.topOpportunities
        let opportunityIds = opportunities.map(\.cardId)

        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 8) {
                Text("Top Opportunities")
                    .font(.title3.weight(.bold))
                    .lineLimit(1)
                if !opportunities.isEmpty {
                    PillBadge(text: "\(opportunities.count)", tone: .gold, compact: true)
                }
                Spacer(minLength: 8)
                if !opportunities.isEmpty {
                    Button {
                        store.showCards(filter: .opportunities, sort: .opportunity)
                    } label: {
                        HStack(spacing: 3) {
                            Text("See All")
                            Image(systemName: "chevron.right")
                                .font(.caption2.weight(.semibold))
                        }
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(AppColors.accent)
                    }
                    .buttonStyle(.plain)
                }
            }

            if opportunities.isEmpty {
                SectionCard {
                    HStack(spacing: 14) {
                        ZStack {
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .fill(AppColors.gold.opacity(0.14))
                                .frame(width: 44, height: 44)
                            Image(systemName: "sparkles")
                                .font(.title3)
                                .foregroundStyle(AppColors.gold)
                        }
                        VStack(alignment: .leading, spacing: 3) {
                            Text(store.keptCards.isEmpty ? "Ready for your first stack" : "No graded opportunities flagged yet")
                                .font(.subheadline.weight(.semibold))
                            Text(store.keptCards.isEmpty
                                 ? "Scan a stack of vintage cards to uncover rookies, Hall of Famers, high-series short prints, and PSA 9/10 upside."
                                 : "Run pricing or condition checks from Tools to rank your highest-upside vintage cards.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer(minLength: 0)
                    }
                }
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    LazyHStack(spacing: 14) {
                        ForEach(opportunities.prefix(20)) { card in
                            Button {
                                selectedDetail = CardDetailContext(initialCardId: card.cardId, cardIds: opportunityIds)
                            } label: {
                                OpportunityShowcaseTile(card: card)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.vertical, 4)
                    .padding(.horizontal, 2)
                }
            }
        }
    }

    // MARK: - Pro Grading Funnel Grid

    private var gradingFunnelSection: some View {
        let summary = store.submissionSummary
        #if os(macOS)
        let columns = [GridItem(.adaptive(minimum: 200), spacing: 12)]
        #else
        let columns = [
            GridItem(.flexible(), spacing: 12),
            GridItem(.flexible(), spacing: 12),
        ]
        #endif

        return VStack(alignment: .leading, spacing: 12) {
            Text("Grading Funnel")
                .font(.title3.weight(.bold))

            LazyVGrid(columns: columns, spacing: 12) {
                funnelTile(
                    title: "Set Aside (Pull)",
                    value: "\(store.setAsideCards.count)",
                    subtitle: store.setAsideCards.isEmpty ? "All caught up" : "Pull from stack",
                    systemImage: "tray.and.arrow.up.fill",
                    tint: AppColors.alert
                ) {
                    store.selectedTab = .scan
                }

                funnelTile(
                    title: "PSA Submission Queue",
                    value: "\(summary.count)",
                    subtitle: summary.count > 0
                        ? "\(CollectorStyle.signedMoney(summary.estimatedNetGain, compact: true)) est. net"
                        : "Queue grading picks",
                    systemImage: "checkmark.seal.fill",
                    tint: AppColors.accent
                ) {
                    showSubmissionQueue = true
                }

                funnelTile(
                    title: "600 dpi Rescan Queue",
                    value: "\(store.rescanQueueCards.count)",
                    subtitle: store.rescanQueueCards.isEmpty ? "No rescans queued" : "Sharp corner check",
                    systemImage: "scope",
                    tint: AppColors.warn
                ) {
                    store.showCards(filter: .rescanQueue)
                }

                funnelTile(
                    title: "Rare & SP Finds",
                    value: "\(store.rareFindsCards.count)",
                    subtitle: store.rareFindsCards.isEmpty ? "Scan to discover" : "SP, HOF & variations",
                    systemImage: "sparkles",
                    tint: AppColors.gold
                ) {
                    store.showCards(filter: .opportunities, sort: .opportunity)
                }
            }
        }
    }

    private func funnelTile(
        title: String,
        value: String,
        subtitle: String,
        systemImage: String,
        tint: Color,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    ZStack {
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(tint.opacity(0.14))
                            .frame(width: 34, height: 34)
                        Image(systemName: systemImage)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(tint)
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.tertiary)
                }

                VStack(alignment: .leading, spacing: 2) {
                    Text(value)
                        .font(.system(size: 28, weight: .bold, design: .rounded))
                        .monospacedDigit()
                        .foregroundStyle(.primary)
                    Text(title)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    Text(subtitle)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
            }
            .padding(14)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(AppColors.panelBackground, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .strokeBorder(AppColors.hairline, lineWidth: 0.75)
            }
            .shadow(color: Color.black.opacity(0.04), radius: 8, x: 0, y: 2)
        }
        .buttonStyle(.plain)
    }

    // MARK: - Sets & Boxes Overview

    @ViewBuilder
    private var setsAndBoxesSection: some View {
        if !store.state.sets.isEmpty || !store.batches.isEmpty {
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .firstTextBaseline) {
                    Text("Sets & Boxes")
                        .font(.title3.weight(.bold))
                    Spacer()
                    if !store.state.sets.isEmpty {
                        Button {
                            store.selectedTab = .sets
                        } label: {
                            HStack(spacing: 3) {
                                Text("All Sets")
                                Image(systemName: "chevron.right")
                                    .font(.caption2.weight(.semibold))
                            }
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(AppColors.accent)
                        }
                        .buttonStyle(.plain)
                    }
                }

                if !store.state.sets.isEmpty {
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 260), spacing: 12)], spacing: 12) {
                        ForEach(store.state.sets.prefix(6)) { set in
                            Button {
                                store.showCards(
                                    filter: .all,
                                    setFilter: ActiveSetFilter(year: set.year, brand: set.brand, name: set.displayTitle)
                                )
                            } label: {
                                setQuickCard(set)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }

                if !store.batches.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(store.batches, id: \.self) { batch in
                                let count = store.keptCards.filter { $0.batch == batch }.count
                                Button {
                                    store.showCards(filter: .all, batch: batch)
                                } label: {
                                    HStack(spacing: 6) {
                                        Image(systemName: "shippingbox.fill")
                                            .font(.caption2)
                                            .foregroundStyle(AppColors.accent)
                                        Text(batch)
                                            .font(.caption.weight(.semibold))
                                            .foregroundStyle(.primary)
                                        Text("\(count)")
                                            .font(.caption2.weight(.semibold).monospacedDigit())
                                            .foregroundStyle(.secondary)
                                    }
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 8)
                                    .background(AppColors.panelBackground, in: Capsule())
                                    .overlay {
                                        Capsule().strokeBorder(AppColors.hairline, lineWidth: 0.75)
                                    }
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.vertical, 2)
                    }
                }
            }
        }
    }

    private func setQuickCard(_ set: SetInventory) -> some View {
        let pct = set.have > 0 ? max(1, Int(floor(set.completionFraction * 100))) : 0

        return HStack(spacing: 14) {
            if set.cardsCount != nil {
                ZStack {
                    ProgressRing(progress: set.completionFraction, lineWidth: 4.5, tint: AppColors.accent)
                        .frame(width: 44, height: 44)
                    Text("\(pct)%")
                        .font(.system(size: 11, weight: .bold, design: .rounded))
                        .monospacedDigit()
                        .foregroundStyle(.primary)
                }
            } else {
                ZStack {
                    Circle()
                        .fill(AppColors.accent.opacity(0.12))
                        .frame(width: 44, height: 44)
                    Image(systemName: "books.vertical.fill")
                        .font(.subheadline)
                        .foregroundStyle(AppColors.accent)
                }
            }

            VStack(alignment: .leading, spacing: 4) {
                Text(set.displayTitle)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.primary)
                    .lineLimit(1)

                if let total = set.cardsCount {
                    Text("\(set.have) of \(total) cards \u{00b7} \(set.missing.count) missing")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                } else {
                    Text("\(set.have) unique \u{00b7} \(set.copies) total")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }

                if set.value > 0 {
                    Text(CollectorStyle.compactMoney(set.value))
                        .font(.system(.caption, design: .rounded).weight(.bold).monospacedDigit())
                        .foregroundStyle(AppColors.accent)
                }
            }

            Spacer(minLength: 0)

            Image(systemName: "chevron.right")
                .font(.caption2.weight(.semibold))
                .foregroundStyle(.tertiary)
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(AppColors.panelBackground, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(AppColors.hairline, lineWidth: 0.75)
        }
        .shadow(color: Color.black.opacity(0.04), radius: 8, x: 0, y: 2)
    }
}

// MARK: - Editorial Opportunity Showcase Tile

private struct OpportunityShowcaseTile: View {
    @EnvironmentObject private var store: AppStore
    let card: Card

    private var tileWidth: CGFloat {
        #if os(macOS)
        210
        #else
        186
        #endif
    }

    private var stageHeight: CGFloat {
        #if os(macOS)
        226
        #else
        186
        #endif
    }

    private var floatingGrade: (text: String, tone: BadgeTone)? {
        if !card.ownGrade.isEmpty {
            let n = Int(card.ownGrade) ?? 0
            return ("PSA \(card.ownGrade)", n >= 9 ? .good : (n >= 7 ? .info : .warn))
        }
        if let est = CardLogic.scanEstimateLabel(card) {
            let n = Int(card.scanGrade) ?? 0
            let titled = est.prefix(1).uppercased() + est.dropFirst()
            return (titled, n >= 9 ? .good : .neutral)
        }
        if card.opportunityScore > 0 {
            return ("Score \(card.opportunityScore)", .gold)
        }
        return nil
    }

    private var goldHighlightText: String? {
        if let tag = card.scarcityTags.first, !tag.isEmpty {
            return tag
        }
        if !card.upsideGrade.isEmpty, let up = Double(card.upsidePrice), up > 0 {
            return "PSA \(card.upsideGrade) \(CollectorStyle.compactMoney(up))"
        }
        if !card.judgedGrade.isEmpty, let jp = Double(card.judgedPrice), jp > 0 {
            return "PSA \(card.judgedGrade) \(CollectorStyle.compactMoney(jp))"
        }
        return nil
    }

    private var upsidePriceBadge: (text: String, isEV: Bool)? {
        if let ev = card.evNet, ev >= 15 {
            return ("EV +$\(Int(ev.rounded()).formatted())", true)
        }
        guard !card.scarcityTags.isEmpty,
              !card.upsideGrade.isEmpty,
              let up = Double(card.upsidePrice), up > 0 else {
            return nil
        }
        return ("PSA \(card.upsideGrade) \(CollectorStyle.compactMoney(up))", false)
    }

    var body: some View {
        let triage = CardLogic.triageStatus(of: card)

        VStack(alignment: .leading, spacing: 0) {
            ZStack {
                AppColors.stageBackground

                RadialGradient(
                    colors: [Color.white.opacity(0.05), .clear],
                    center: .center,
                    startRadius: 10,
                    endRadius: 120
                )

                CachedCardImage(
                    relativePath: card.frontFile,
                    width: 420,
                    version: store.imageVersions[card.cardId] ?? 0,
                    contentMode: .fit,
                    darkStage: true
                )
                .shadow(color: .black.opacity(0.55), radius: 10, x: 0, y: 5)
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
            }
            .frame(width: tileWidth, height: stageHeight)
            .clipped()
            .overlay(alignment: .topLeading) {
                if let badge = floatingGrade {
                    FloatingGradePill(text: badge.text, tone: badge.tone)
                        .padding(8)
                }
            }
            .overlay(alignment: .topTrailing) {
                if triage != .none {
                    Image(systemName: triage.systemImage)
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(CollectorStyle.triageOnColor(triage))
                        .padding(6)
                        .background(CollectorStyle.triageColor(triage), in: Circle())
                        .shadow(color: .black.opacity(0.35), radius: 4, y: 2)
                        .padding(8)
                }
            }

            Rectangle()
                .fill(AppColors.hairline)
                .frame(height: 0.75)

            VStack(alignment: .leading, spacing: 5) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(CardLogic.displayTitle(card))
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    Text(CardLogic.displaySubtitle(card))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }

                HStack(spacing: 6) {
                    if let goldText = goldHighlightText {
                        PillBadge(text: goldText, tone: .gold, compact: true)
                    }
                    Spacer(minLength: 0)
                    if let up = upsidePriceBadge {
                        Text(up.text)
                            .font(.system(.caption2, design: .rounded).weight(.bold).monospacedDigit())
                            .foregroundStyle(up.isEV ? AppColors.accent : AppColors.gold)
                            .lineLimit(1)
                    } else if CardLogic.worth(card) > 0 {
                        Text(CollectorStyle.compactMoney(CardLogic.worth(card)))
                            .font(.system(.caption2, design: .rounded).weight(.bold).monospacedDigit())
                            .foregroundStyle(.secondary)
                    }
                }

                if !card.opportunityReason.isEmpty {
                    Text(card.opportunityReason)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 10)
            .frame(width: tileWidth, alignment: .leading)
        }
        .frame(width: tileWidth)
        .background(AppColors.panelBackground, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(AppColors.hairline, lineWidth: 0.75)
        }
        .shadow(color: Color.black.opacity(0.06), radius: 10, x: 0, y: 4)
    }
}

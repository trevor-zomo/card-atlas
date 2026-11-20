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

        return VStack(alignment: .leading, spacing: 18) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("ESTIMATED COLLECTION VALUE")
                        .font(.caption2.weight(.bold))
                        .tracking(1.1)
                        .foregroundStyle(Color.white.opacity(0.62))

                    Text(CardLogic.formatMoney(totalValue))
                        .font(.system(size: 38, weight: .bold, design: .rounded))
                        .monospacedDigit()
                        .foregroundStyle(.white)
                        .minimumScaleFactor(0.7)
                        .lineLimit(1)
                }

                Spacer(minLength: 8)

                HStack(spacing: 6) {
                    Circle()
                        .fill(store.connectionStatus.isOnline
                              ? Color(red: 0.243, green: 0.812, blue: 0.604)
                              : Color(red: 0.949, green: 0.616, blue: 0.220))
                        .frame(width: 7, height: 7)
                    Text(store.connectionStatus.isOnline ? "Live" : "Cached")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.white.opacity(0.85))
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .background(Color.white.opacity(0.10), in: Capsule())
            }

            FlowLayout(spacing: 8) {
                heroPill(
                    icon: "rectangle.stack.fill",
                    text: "\(cardCount.formatted()) \(cardCount == 1 ? "Card" : "Cards")",
                    tint: .white.opacity(0.85)
                )
                if oppCount > 0 {
                    heroPill(
                        icon: "sparkles",
                        text: "\(oppCount) Top \(oppCount == 1 ? "Opportunity" : "Opportunities")",
                        tint: Color(red: 0.94, green: 0.75, blue: 0.36)
                    )
                }
                if store.worthGradingCount > 0 {
                    heroPill(
                        icon: "arrow.up.right.circle.fill",
                        text: "\(store.worthGradingCount) Worth Grading",
                        tint: Color(red: 0.28, green: 0.85, blue: 0.63)
                    )
                }
                if summary.count > 0 {
                    heroPill(
                        icon: "checkmark.seal.fill",
                        text: "PSA Queue \(CollectorStyle.signedMoney(summary.estimatedNetGain, compact: true))",
                        tint: Color(red: 0.28, green: 0.85, blue: 0.63)
                    )
                }
            }

            VStack(spacing: 10) {
                HStack(spacing: 10) {
                    Button {
                        store.selectedTab = .scan
                    } label: {
                        Label("Scan Stack", systemImage: "scanner")
                            .font(.subheadline.weight(.semibold))
                            .padding(.horizontal, 16)
                            .padding(.vertical, 10)
                            .frame(maxWidth: .infinity)
                            .background(Color(red: 0.243, green: 0.812, blue: 0.604), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                            .foregroundStyle(Color(red: 0.04, green: 0.14, blue: 0.10))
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
                        .padding(.horizontal, 14)
                        .padding(.vertical, 10)
                        .frame(maxWidth: .infinity)
                        .background(Color.white.opacity(0.12), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .foregroundStyle(.white)
                        .overlay {
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .strokeBorder(Color.white.opacity(0.16), lineWidth: 0.75)
                        }
                    }
                    .buttonStyle(.plain)
                }

                // 100% Offline Neural Engine Card Show Mode CTA
                Button {
                    showCardShowScanner = true
                } label: {
                    HStack(spacing: 10) {
                        Image(systemName: "viewfinder.circle.fill")
                            .font(.body.weight(.semibold))
                            .foregroundStyle(Color(red: 0.94, green: 0.75, blue: 0.36))
                        VStack(alignment: .leading, spacing: 1) {
                            Text("Card Show Mode")
                                .font(.subheadline.weight(.bold))
                                .foregroundStyle(.white)
                            Text(store.visionIndexStats.indexedCount > 0
                                 ? "100% offline Neural Engine scanner \u{00b7} \(store.visionIndexStats.indexedCount) prints ready"
                                 : "100% offline Apple Vision OCR & want-list lookup")
                                .font(.caption2)
                                .foregroundStyle(.white.opacity(0.72))
                                .lineLimit(1)
                        }
                        Spacer(minLength: 4)
                        Image(systemName: "chevron.right")
                            .font(.caption.weight(.bold))
                            .foregroundStyle(Color(red: 0.94, green: 0.75, blue: 0.36))
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        Color(red: 0.910, green: 0.698, blue: 0.306).opacity(0.16),
                        in: RoundedRectangle(cornerRadius: 12, style: .continuous)
                    )
                    .overlay {
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .strokeBorder(Color(red: 0.910, green: 0.698, blue: 0.306).opacity(0.38), lineWidth: 0.75)
                    }
                }
                .buttonStyle(.plain)
            }
        }
        .padding(20)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background {
            ZStack {
                LinearGradient(
                    colors: [
                        Color(red: 0.08, green: 0.23, blue: 0.18),
                        Color(red: 0.07, green: 0.12, blue: 0.13),
                        Color(red: 0.07, green: 0.08, blue: 0.10),
                    ],
                    startPoint: .topLeading,
                    endPoint: .bottomTrailing
                )
                RadialGradient(
                    colors: [
                        Color(red: 0.243, green: 0.812, blue: 0.604).opacity(0.18),
                        .clear,
                    ],
                    center: .topTrailing,
                    startRadius: 10,
                    endRadius: 260
                )
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(Color.white.opacity(0.10), lineWidth: 1)
        }
        .shadow(color: Color.black.opacity(0.16), radius: 16, x: 0, y: 6)
    }

    private func heroPill(icon: String, text: String, tint: Color) -> some View {
        HStack(spacing: 5) {
            Image(systemName: icon)
                .font(.caption2.weight(.semibold))
                .foregroundStyle(tint)
            Text(text)
                .font(.caption.weight(.medium).monospacedDigit())
                .foregroundStyle(.white.opacity(0.92))
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .background(Color.white.opacity(0.09), in: Capsule())
    }

    // MARK: - Top Opportunities Carousel

    private var opportunitiesSection: some View {
        let opportunities = store.topOpportunities
        let opportunityIds = opportunities.map(\.cardId)

        return VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline) {
                HStack(spacing: 8) {
                    Text("Top Opportunities to Evaluate")
                        .font(.title3.weight(.bold))
                    if !opportunities.isEmpty {
                        PillBadge(text: "\(opportunities.count)", tone: .gold, compact: true)
                    }
                }
                Spacer()
                if !opportunities.isEmpty {
                    Button {
                        store.showCards(filter: .opportunities, sort: .opportunity)
                    } label: {
                        HStack(spacing: 3) {
                            Text("See All")
                            Image(systemName: "chevron.right")
                                .font(.caption2.weight(.semibold))
                        }
                        .font(.subheadline.weight(.medium))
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
        190
        #endif
    }

    private var stageHeight: CGFloat {
        #if os(macOS)
        234
        #else
        210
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

    private var upsidePriceBadge: String? {
        guard !card.scarcityTags.isEmpty,
              !card.upsideGrade.isEmpty,
              let up = Double(card.upsidePrice), up > 0 else {
            return nil
        }
        return "PSA \(card.upsideGrade) \(CollectorStyle.compactMoney(up))"
    }

    var body: some View {
        let triage = CardLogic.triageStatus(of: card)

        VStack(alignment: .leading, spacing: 0) {
            ZStack {
                AppColors.stageBackground

                CachedCardImage(
                    relativePath: card.frontFile,
                    width: 420,
                    version: store.imageVersions[card.cardId] ?? 0,
                    contentMode: .fit,
                    darkStage: true
                )
                .shadow(color: .black.opacity(0.55), radius: 10, x: 0, y: 5)
                .padding(12)
            }
            .frame(width: tileWidth, height: stageHeight)
            .clipped()
            .overlay(alignment: .topTrailing) {
                if let badge = floatingGrade {
                    FloatingGradePill(text: badge.text, tone: badge.tone)
                        .padding(10)
                }
            }
            .overlay(alignment: .topLeading) {
                if triage != .none {
                    Image(systemName: triage.systemImage)
                        .font(.system(size: 11, weight: .bold))
                        .foregroundStyle(.white)
                        .padding(6)
                        .background(CollectorStyle.triageColor(triage).opacity(0.92), in: Circle())
                        .shadow(color: .black.opacity(0.35), radius: 4, y: 2)
                        .padding(10)
                }
            }

            VStack(alignment: .leading, spacing: 6) {
                VStack(alignment: .leading, spacing: 2) {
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
                    if let upText = upsidePriceBadge {
                        Text(upText)
                            .font(.system(.caption2, design: .rounded).weight(.bold).monospacedDigit())
                            .foregroundStyle(AppColors.gold)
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
            .padding(12)
            .frame(width: tileWidth, alignment: .leading)
        }
        .frame(width: tileWidth)
        .background(AppColors.panelBackground, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(AppColors.gold.opacity(0.24), lineWidth: 0.75)
        }
        .shadow(color: Color.black.opacity(0.08), radius: 12, x: 0, y: 4)
    }
}

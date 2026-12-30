import CardGradingKit
import SwiftUI

struct HomeView: View {
    @EnvironmentObject private var store: AppStore
    @Binding var showSubmissionQueue: Bool
    @Binding var showCardShowScanner: Bool

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                if let home = store.state.home {
                    CollectionHomeView(home: home, showQueue: { showSubmissionQueue = true },
                                       showScanner: { showCardShowScanner = true })
                }
                if store.state.cards.isEmpty {
                    firstCard
                } else if store.state.home?.inbox != nil {
                    setsAndBoxesSection
                } else {
                    portfolioHeroCard
                    if store.state.home == nil {
                        if store.state.rescanCenter?.isEmpty == false || store.state.rescanSession != nil { RescanCenterLink() }
                        if store.state.identityQueue?.items.isEmpty == false { IdentityReviewLink() }
                    }
                    gradingFunnelSection
                    setsAndBoxesSection
                }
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

    private var firstCard: some View {
        let waiting = store.waitingCardCount
        let title = store.hasLibrarySnapshot ? "Start your card library" : "Save photos on this device"
        let action = store.hasLibrarySnapshot ? "Add your first card" : "Add cards"
        return SectionCard(spacing: 16) {
            Image(systemName: waiting > 0 ? "tray.and.arrow.up" : "rectangle.stack.badge.plus")
                .font(.largeTitle)
                .foregroundStyle(AppColors.accent)
            Text(waiting > 0 ? "Cards waiting to upload" : title)
                .font(.title2.bold())
            Group {
                if waiting > 0 {
                    Text("\(waiting) \(waiting == 1 ? "card is" : "cards are") saved on this device. Check the upload before adding the same cards again.")
                } else if !store.connectionStatus.isOnline {
                    Text("You can save card photos on this device now. They’ll upload when you connect to your library.")
                } else {
                    Text("Start with one card. Choose a box, add a photo of the front and include the back if you have it. Open Cards to check the scans, centering and corners.")
                }
            }
            .font(.reading)
            .fixedSize(horizontal: false, vertical: true)
            .foregroundStyle(AppColors.muted)
            Button {
                store.selectedTab = .scan
            } label: {
                Label(waiting > 0 ? "Check uploads" : action, systemImage: waiting > 0 ? "tray" : "plus")
            }
            .buttonStyle(.primary)
            .controlSize(.large)
        }
    }

    // MARK: - Portfolio Hero Card

    private var portfolioHeroCard: some View {
        let valueSummary = store.libraryValueSummary
        let cardCount = store.libraryCardCount
        let valued = store.valuedCardCount
        let queue = store.submissionSummary
        let queuedCount = queue.cardCount

        let valueHeadline: String
        let valueSubtitle: String?
        switch valueSummary {
        case .amount(let total):
            valueHeadline = CardLogic.formatMoney(total)
            valueSubtitle = valued > 0 && valued < cardCount
                ? "Based on \(valued.formatted()) of \(cardCount.formatted()) cards with a value."
                : nil
        case .none:
            valueHeadline = "No prices yet"
            valueSubtitle = "Enter a value on a card or match it to a price guide."
        case .unavailable(let valuedCount, let held):
            valueHeadline = "Value unavailable"
            if held {
                valueSubtitle = valuedCount == 0
                    ? "Verify held scans before relying on guide prices."
                    : "\(valuedCount.formatted()) \(valuedCount == 1 ? "card has" : "cards have") a confirmed value. Verify held scans to update the total."
            } else {
                valueSubtitle = "\(valuedCount.formatted()) \(valuedCount == 1 ? "card has" : "cards have") a value. Refresh to update the total."
            }
        }

        return SectionCard(spacing: 16) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Estimated collection value")
                        .font(.note.weight(.semibold))
                        .foregroundStyle(AppColors.muted)

                    Text(valueHeadline)
                        .font(.largeTitle.weight(.bold))
                        .monospacedDigit()
                        .foregroundStyle(AppColors.ink)
                        .minimumScaleFactor(0.75)
                        .lineLimit(1)
                    if let valueSubtitle {
                        Text(valueSubtitle)
                            .font(.note)
                            .foregroundStyle(AppColors.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }

                Spacer(minLength: 8)

                HStack(spacing: 6) {
                    StatusDot(tone: store.connectionStatus.isOnline ? .good : .warn, size: 7)
                    Text(store.connectionStatus.isOnline ? "Live" : "Cached")
                        .font(.fine.weight(.semibold))
                        .foregroundStyle(AppColors.ink)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(AppColors.chipBackground, in: Capsule())
            }

            // what the library holds, in a word each
            HStack(spacing: 8) {
                PillBadge(
                    text: "\(cardCount.formatted()) \(cardCount == 1 ? "card" : "cards")",
                    tone: .neutral,
                    systemImage: "rectangle.stack"
                )
                if queuedCount > 0 {
                    PillBadge(
                        text: "\(queuedCount) to send to PSA",
                        tone: .accent,
                        systemImage: "checkmark.seal"
                    )
                } else if queue.status == .reviewRequired {
                    PillBadge(
                        text: "Review PSA queue",
                        tone: .warn,
                        systemImage: "checkmark.seal"
                    )
                }
                Spacer(minLength: 0)
            }

            VStack(spacing: 8) {
                HStack(spacing: 8) {
                    Button {
                        store.selectedTab = .scan
                    } label: {
                        Label("Add cards", systemImage: "plus")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(store.state.home == nil ? AppButtonStyle.primary : .tonal)

                    Button {
                        showSubmissionQueue = true
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "tray.full")
                            Text("PSA queue")
                            if queuedCount > 0 {
                                Text("\(queuedCount)")
                                    .font(.fine.weight(.bold).monospacedDigit())
                                    .foregroundStyle(AppColors.muted)
                            }
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.tonal)
                }

                // Card Show Mode names and prices a card on the device, with or without the server
                Button {
                    showCardShowScanner = true
                } label: {
                    HStack(spacing: 10) {
                        Image(systemName: "viewfinder")
                            .font(.item.weight(.semibold))
                            .foregroundStyle(AppColors.accent)
                            .frame(width: 30, height: 30)
                            .background(AppColors.accentSoft, in: Circle())
                        VStack(alignment: .leading, spacing: 1) {
                            Text("Card Show Mode")
                                .font(.item.weight(.semibold))
                                .foregroundStyle(AppColors.ink)
                            Text(store.visionIndexStats.indexedCount > 0
                                 ? "Works offline \u{00b7} \(store.visionIndexStats.indexedCount.formatted()) of your cards ready"
                                 : "Check a card photo on this device")
                                .font(.note)
                                .foregroundStyle(AppColors.muted)
                                .lineLimit(1)
                        }
                        Spacer(minLength: 4)
                        Image(systemName: "chevron.right")
                            .font(.fine.weight(.semibold))
                            .foregroundStyle(AppColors.muted)
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 9)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                    .contentShape(RoundedRectangle(cornerRadius: 13, style: .continuous))
                }
                .buttonStyle(.plain)
            }
        }
    }

    // MARK: - Pro Grading Funnel Grid

    private var gradingFunnelSection: some View {
        let queue = store.submissionSummary
        let queuedCount = queue.cardCount
        let queueSubtitle: String = switch queue.status {
        case .verifiedNet(let net):
            "\(CollectorStyle.signedMoney(net, compact: true)) at selected grades"
        case .heldFeesOnly(let net):
            "Fees only \u{00b7} \(CollectorStyle.signedMoney(net, compact: true))"
        case .reviewRequired:
            "Review the queue"
        case nil:
            queuedCount > 0 ? "Ready to export" : "Nothing queued yet"
        }
        let closerLookCount = store.closerLookCards.count
        #if os(macOS)
        let columns = [GridItem(.adaptive(minimum: 200), spacing: 12)]
        #else
        let columns = [
            GridItem(.flexible(), spacing: 12),
            GridItem(.flexible(), spacing: 12),
        ]
        #endif

        return VStack(alignment: .leading, spacing: 12) {
            Text("Grading")
                .font(.sectionTitle)

            LazyVGrid(columns: columns, spacing: 12) {
                funnelTile(
                    title: "Set aside",
                    value: "\(store.setAsideCards.count)",
                    subtitle: store.setAsideCards.isEmpty ? "Nothing to pull" : "Pull from the stack",
                    systemImage: "tray.and.arrow.up.fill",
                    tint: AppColors.alert
                ) {
                    store.showCards(filter: .aside)
                }

                funnelTile(
                    title: "To send to PSA",
                    value: "\(queuedCount)",
                    subtitle: queueSubtitle,
                    systemImage: "checkmark.seal.fill",
                    tint: AppColors.accent
                ) {
                    showSubmissionQueue = true
                }

                funnelTile(
                    title: "Closer look",
                    value: "\(closerLookCount)",
                    subtitle: closerLookCount == 0 ? "Nothing to scan again" : "View cards to rescan",
                    systemImage: "scope",
                    tint: AppColors.warn
                ) {
                    store.showCards(filter: .closerLook)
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
                            .fill(tint.opacity(0.12))
                            .frame(width: 34, height: 34)
                        Image(systemName: systemImage)
                            .font(.item.weight(.semibold))
                            .foregroundStyle(tint)
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.fine.weight(.semibold))
                        .foregroundStyle(AppColors.muted)
                }

                VStack(alignment: .leading, spacing: 2) {
                    Text(value)
                        .font(.title.weight(.bold))
                        .monospacedDigit()
                        .foregroundStyle(AppColors.ink)
                    Text(title)
                        .font(.item.weight(.semibold))
                        .foregroundStyle(AppColors.ink)
                        .lineLimit(1)
                    Text(subtitle)
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                        .lineLimit(1)
                }
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .panelSurface(cornerRadius: 16)
            .contentShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        }
        .buttonStyle(.plain)
    }

    // MARK: - Sets & Boxes Overview

    @ViewBuilder
    private var setsAndBoxesSection: some View {
        if !store.state.sets.isEmpty || (store.state.home?.storage == nil && !store.batches.isEmpty) {
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .firstTextBaseline) {
                    Text(store.state.home?.storage == nil ? "Sets and boxes" : "Top sets")
                        .font(.sectionTitle)
                    Spacer()
                    if !store.state.sets.isEmpty {
                        Button {
                            store.selectedTab = .sets
                        } label: {
                            HStack(spacing: 3) {
                                Text("All sets")
                                Image(systemName: "chevron.right")
                                    .font(.fine.weight(.semibold))
                            }
                            .font(.item.weight(.medium))
                            .foregroundStyle(AppColors.accent)
                        }
                        .buttonStyle(.plain)
                    }
                }

                if !store.state.sets.isEmpty {
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 260), spacing: 12)], spacing: 12) {
                        ForEach(SetInventory.browse(store.state.sets).prefix(6)) { set in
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

                if store.state.home?.storage == nil, !store.batches.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(store.batches, id: \.self) { batch in
                                let count = store.keptCards.filter { $0.batch == batch }.count
                                Button {
                                    store.showCards(filter: .all, batch: batch)
                                } label: {
                                    HStack(spacing: 6) {
                                        Image(systemName: "shippingbox")
                                            .font(.fine)
                                            .foregroundStyle(AppColors.muted)
                                        Text(batch)
                                            .font(.note.weight(.semibold))
                                            .foregroundStyle(AppColors.ink)
                                        Text("\(count)")
                                            .font(.fine.monospacedDigit())
                                            .foregroundStyle(AppColors.muted)
                                    }
                                    .padding(.horizontal, 13)
                                    .padding(.vertical, 7)
                                    .background(AppColors.chipBackground, in: Capsule())
                                    .contentShape(Capsule())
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
                    ProgressRing(progress: set.completionFraction, lineWidth: 4.5)
                        .frame(width: 44, height: 44)
                    Text("\(pct)%")
                        .font(.fine.weight(.bold))
                        .monospacedDigit()
                        .foregroundStyle(AppColors.ink)
                }
            } else {
                ZStack {
                    Circle()
                        .fill(AppColors.chipBackground)
                        .frame(width: 44, height: 44)
                    Image(systemName: "books.vertical")
                        .font(.item)
                        .foregroundStyle(AppColors.muted)
                }
            }

            VStack(alignment: .leading, spacing: 4) {
                Text(set.displayTitle)
                    .font(.item.weight(.semibold))
                    .foregroundStyle(AppColors.ink)
                    .lineLimit(1)

                if let total = set.cardsCount {
                    Text("\(set.have) of \(total) cards \u{00b7} \(set.missing.count) missing")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                        .lineLimit(1)
                } else {
                    Text("\(set.have) unique \u{00b7} \(set.copies) total")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                        .lineLimit(1)
                }

                switch store.setValueSummary(for: set) {
                case .amount(let amount):
                    Text(CollectorStyle.compactMoney(amount))
                        .font(.note.weight(.semibold).monospacedDigit())
                        .foregroundStyle(AppColors.ink)
                case .unavailable:
                    Text("Value unavailable")
                        .font(.note.weight(.medium))
                        .foregroundStyle(AppColors.muted)
                case .none:
                    EmptyView()
                }
            }

            Spacer(minLength: 0)

            Image(systemName: "chevron.right")
                .font(.fine.weight(.semibold))
                .foregroundStyle(AppColors.muted)
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .panelSurface(cornerRadius: 16)
        .contentShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
    }
}

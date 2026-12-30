import CardGradingKit
import SwiftUI

extension ImportReceipt {
    var title: String {
        [batch.isEmpty ? "Import" : batch, CardLogic.shortScannedAt(scannedAt), firstCardID ?? cardIDs.first ?? ""]
            .filter { !$0.isEmpty }.joined(separator: " · ")
    }
}

struct OrganizerLink: View {
    let symbol, title, subtitle: String
    var action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 12) {
                Image(systemName: symbol).font(.title3).foregroundStyle(AppColors.accent).frame(width: 26)
                VStack(alignment: .leading, spacing: 3) {
                    Text(title).font(.item.weight(.semibold)).foregroundStyle(AppColors.ink)
                    if !subtitle.isEmpty {
                        Text(subtitle).font(.note).foregroundStyle(AppColors.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                Spacer(minLength: 4)
                Image(systemName: "chevron.right").font(.note).foregroundStyle(AppColors.muted)
            }
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

struct OrganizerHomeView: View {
    @EnvironmentObject private var store: AppStore
    let home: LibraryHome
    let inbox: ReviewInbox
    @Binding var page: CollectionPage?
    let showQueue, showScanner: () -> Void

    var body: some View {
        let opportunityCards = store.activeOpportunityCards(from: inbox.opportunities)
        VStack(alignment: .leading, spacing: 16) {
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 410, maximum: 720), spacing: 16, alignment: .top)],
                      alignment: .leading, spacing: 16) {
                nextReview
                portfolio
                if let load = home.loads?.first(where: { !$0.cardIDs.isEmpty }) { latest(load) }
                if let storage = home.storage { organize(storage) }
            }
            if !opportunityCards.isEmpty { opportunities(opportunityCards) }
            secondary
        }
    }

    private var nextReview: some View {
        let session = store.state.rescanSession?.current
        let resumed = home.receipt(inbox.resume)
        let next = inbox.items.first(where: { $0.id == inbox.resumeCard }) ??
            resumed.flatMap { home.reviewItems(loadID: $0.id).first } ?? inbox.items.first
        let group = inbox.resumeGroup.flatMap { $0.isEmpty ? nil : $0 }
        let bookmark = [resumed?.title, group.map(ReviewItem.groupName)].compactMap { $0 }.joined(separator: " · ")
        let card = (session?.cardID ?? next?.cardID).flatMap { store.card(withId: $0) }
        let count = inbox.items.count
        let title = session != nil ? "Rescan in progress" : next == nil ? "You’re caught up" :
            "\(count.formatted()) \(count == 1 ? "card" : "cards") \(inbox.items.first?.later == true ? "saved for later" : "to review")"
        return SectionCard(spacing: 14) {
            HStack {
                Text("Review inbox").font(.heading)
                Spacer()
                if count > 0 {
                    Button("See list") { page = .inbox(.groups()) }.buttonStyle(.tonal).controlSize(.small)
                }
            }
            HStack(spacing: 14) {
                if let card, !card.frontFile.isEmpty {
                    CachedCardImage(relativePath: card.frontFile, width: 280, version: store.imageVersions[card.id] ?? 0)
                        .frame(width: 68, height: 95).clipShape(RoundedRectangle(cornerRadius: 6))
                        .accessibilityHidden(true)
                } else {
                    Image(systemName: next == nil ? "checkmark.circle" : "rectangle.stack")
                        .font(.largeTitle).foregroundStyle(AppColors.accent)
                }
                VStack(alignment: .leading, spacing: 4) {
                    Text(title).font(.title2.bold()).monospacedDigit()
                    if let session {
                        Text(FeederReview.displayAdvice(session.message)).font(.reading)
                    } else if let next {
                        Text(next.title).font(.reading.weight(.medium))
                        Text(card?.location?.title ?? next.id).font(.note).foregroundStyle(AppColors.muted)
                    } else {
                        Text("No open inbox checks. Import summaries show corner coverage and backing separately.").font(.reading).foregroundStyle(AppColors.muted)
                    }
                }.fixedSize(horizontal: false, vertical: true)
            }
            if !bookmark.isEmpty, session == nil {
                Text("Resuming \(bookmark)").font(.note).foregroundStyle(AppColors.muted)
            }
            Button {
                if session != nil { page = .rescan(.session) }
                else if let next {
                    page = .inbox(.review(load: resumed?.id ?? "", group: group ?? (next.later ? "later" : ""),
                                          preferred: inbox.resumeCard ?? ""))
                }
                else { store.selectedTab = .scan }
            } label: {
                HStack {
                    Text(session != nil || next != nil ? "Continue reviewing" : "Add cards")
                    Image(systemName: "arrow.right")
                }.frame(maxWidth: .infinity)
            }.buttonStyle(.primary).controlSize(.large)
            if session == nil { QuickReviewLink(home: home, page: $page) }
        }
    }

    private var portfolio: some View {
        let summary = store.libraryValueSummary
        let priced = store.valuedCardCount
        let headline: String
        let subtitle: String
        switch summary {
        case .amount(let total):
            headline = CardLogic.formatMoney(total)
            subtitle = priced == 0
                ? "Server collection total."
                : "Estimated from \(priced.formatted()) \(priced == 1 ? "card" : "cards") with a value."
        case .none:
            headline = "No prices yet"
            subtitle = "Enter a value or match a card to the local guide."
        case .unavailable(let valuedCount, let held):
            headline = "Value unavailable"
            if held {
                subtitle = valuedCount == 0
                    ? "Verify held scans before relying on guide prices."
                    : "\(valuedCount.formatted()) \(valuedCount == 1 ? "card has" : "cards have") a confirmed value. Verify held scans to update the total."
            } else {
                subtitle = "\(valuedCount.formatted()) \(valuedCount == 1 ? "card has" : "cards have") a value. Refresh to update the total."
            }
        }
        return SectionCard(spacing: 14) {
            HStack {
                Text("Your collection").font(.heading)
                Spacer()
                Button("Browse cards") { store.showCards(filter: .all, sort: .scan) }
                    .buttonStyle(.tonal).controlSize(.small)
            }
            VStack(alignment: .leading, spacing: 4) {
                Text(headline)
                    .font(.largeTitle.bold()).monospacedDigit().lineLimit(1).minimumScaleFactor(0.7)
                Text(subtitle)
                    .font(.note).foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Text(store.libraryCountLabel).font(.item.weight(.semibold))
                Spacer()
                Text("\(inbox.identified.formatted()) identified").font(.note).foregroundStyle(AppColors.muted)
            }.monospacedDigit()
            ThinProgressBar(fraction: Double(inbox.identified) / Double(max(1, store.libraryCardCount)))
                .accessibilityLabel("Cards identified")
        }
    }

    private func latest(_ load: ImportReceipt) -> some View {
        SectionCard(spacing: 14) {
            HStack {
                Text("Latest import").font(.heading)
                Spacer()
                Button("All imports") { page = .inbox(.history) }.buttonStyle(.tonal).controlSize(.small)
            }
            RecentCardStrip(cards: load.cardIDs.prefix(6).compactMap { store.card(withId: $0) }) {
                page = .card($0.id, load.cardIDs)
            }
            OrganizerLink(symbol: "tray.and.arrow.down", title: load.title,
                          subtitle: load.summary(remaining: home.reviewItems(loadID: load.id).count)) {
                page = .inbox(.receipt(load.id))
            }
        }
    }

    private func organize(_ storage: CollectionStorage) -> some View {
        let waiting = storage.pulls.lazy.filter { $0.state == "waiting" }.count
        let out = storage.pulls.lazy.filter { $0.state == "pulled" }.count
        return SectionCard(spacing: 12) {
            HStack {
                Text("Find & organize").font(.heading)
                Spacer()
                Button("Add cards") { store.selectedTab = .scan }.buttonStyle(.tonal).controlSize(.small)
            }
            OrganizerLink(symbol: "magnifyingglass", title: "Find a card", subtitle: "Search by player, #number or location") {
                page = .storage(.find())
            }
            OrganizerLink(symbol: "shippingbox", title: "Boxes & binders", subtitle: "Move cards or print labels") {
                page = .storage(.boxes)
            }
            OrganizerLink(symbol: "checklist", title: "Pull list",
                          subtitle: "\(waiting.formatted()) to pull · \(out.formatted()) out") {
                page = .storage(.pulls())
            }
            if let draft = home.gradingCenter {
                OrganizerLink(symbol: "checkmark.seal", title: "Grading center",
                              subtitle: draft.count == 0 ? "Compare copies, costs and PSA returns" :
                                "\(draft.count) in draft · Review costs and returns") {
                    page = .grading()
                }
            }
        }
    }

    private func opportunities(_ cards: [Card]) -> some View {
        let opportunityIDs = cards.map(\.id)
        let ids = Set(opportunityIDs)
        let gains = cards.filter(\.meetsGradingTarget).count
        return SectionCard {
            HStack {
                Text("Grading opportunities").font(.heading)
                Spacer()
                Button("View \(ids.count.formatted())") {
                    if home.gradingCenter != nil { page = .grading() }
                    else {
                        store.showCards(filter: .all, sort: .gradingGain,
                            setFilter: ActiveSetFilter(year: "", brand: "", name: "Grading opportunities", cardIds: ids))
                    }
                }.buttonStyle(.tonal).controlSize(.small)
            }
            Text(gains > 0 ? "Optional · \(gains) meet your gain target. Check condition before submitting." :
                    "Optional · A higher grade could make these worth submitting. Check condition first.")
                .font(.reading).foregroundStyle(AppColors.muted)
            RecentCardStrip(cards: Array(cards.prefix(6))) {
                page = home.gradingCenter == nil ? .card($0.id, opportunityIDs) : .grading($0.id)
            }.frame(maxWidth: 620)
        }
    }

    private var secondary: some View {
        SectionCard {
            FlowLayout(spacing: 10) {
                Button("PSA queue · \(store.submissionSummary.cardCount)", systemImage: "checkmark.seal", action: showQueue)
                Button("Card Show Mode", systemImage: "viewfinder", action: showScanner)
                if home.cleanup?.active == true {
                    Button("Resume cleanup", systemImage: "checklist") { page = .cleanup }
                }
            }.buttonStyle(.tonal)
            if let activity = store.state.recentActivity, !activity.items.isEmpty {
                Text("Recent changes").font(.heading).padding(.top, 6)
                ForEach(activity.items.prefix(3)) { change in
                    LibraryChangeRow(event: change) { page = .history(change: change.id) }
                }
            }
            if let queue = store.queue {
                let status = queue.state == .paused ? "Paused" : queue.state == .waiting ? "Waiting for a model" :
                    queue.cards == 0 ? "Up to date" : "In progress"
                OrganizerLink(symbol: "gearshape", title: "Processing",
                              subtitle: "\(status) · \(queue.cards.formatted()) waiting") { store.selectedTab = .tools }
            }
        }
    }
}

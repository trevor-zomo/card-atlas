import CardGradingKit
import SwiftUI

struct GradingDraftView: View {
    @EnvironmentObject private var store: AppStore
    let data: GradingCenter
    @Binding var inputs: GradingInputs
    let dirty: Bool
    let request: (GradingCenterAction) -> Void
    let open: (String) -> Void
    let choose, queue, confirm: () -> Void

    private var plan: GradeDraft { data.plan }
    private var offline: Bool { !store.connectionStatus.isOnline }

    var body: some View {
        let selection = plan.ids.isEmpty ? plan.proposed : plan.ids
        let disputed = GradingCenterAction.queue(selection).blockedByGradingConflict(in: store.state.cards, proposed: [])
        SectionCard(padding: 16) {
            Text("Submission draft").font(.heading)
            GradeFacts([("Budget", gradeCash(plan.budget)), ("Total cost", gradeCash(plan.total)),
                        ((plan.remaining ?? 0) < 0 ? "Over budget" : "Remaining", gradeCash(plan.remaining.map(abs))),
                        ("Est. vs. raw", gradeCash(disputed ? nil : plan.gain, signed: true))])
            Text("\(plan.ids.count) × \(gradeCash(data.fee)) grading fee · \(gradeCash(plan.shipping)) shipping · \(gradeCash(plan.insurance)) insurance")
                .font(.reading).foregroundStyle(AppColors.muted)
            if disputed {
                NoticeBanner(text: "Check the original PSA submission before relying on this draft.", tone: .warn)
            }
            costs
        }
        if plan.ids.isEmpty { suggestions }
        else { selected }
        FlowLayout(spacing: 10) {
            Button("PSA queue", action: queue).buttonStyle(.tonal)
            if !plan.ids.isEmpty {
                Button("Review queue changes", action: confirm)
                    .buttonStyle(.primary).disabled(!plan.canQueue || dirty || offline || disputed)
            } else if !plan.proposed.isEmpty {
                Button("Use \(plan.proposed.count) suggested") { request(.propose) }
                    .buttonStyle(.primary).disabled(dirty || offline || disputed)
            }
            Button("Choose cards", action: choose).buttonStyle(.tonal)
        }
    }

    @ViewBuilder private var costs: some View {
        let budget = GradeDraft.cents(inputs.budget)
        let shipping = GradeDraft.cents(inputs.shipping)
        let insurance = GradeDraft.cents(inputs.insurance)
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 128), spacing: 12)], spacing: 12) {
            amount("Budget", $inputs.budget)
            amount("Shipping", $inputs.shipping)
            amount("Insurance", $inputs.insurance)
        }
        if dirty {
            if let budget, let shipping, let insurance {
                let total = plan.ids.isEmpty ? 0 : plan.fees + shipping + insurance
                let balance = budget - total
                Text("With changes · \(gradeCash(total)) total · \(gradeCash(abs(balance))) \(balance < 0 ? "over budget" : "left")")
                    .font(.reading.weight(.medium)).foregroundStyle(balance < 0 ? AppColors.warn : AppColors.accent)
            } else {
                Text("Enter all three amounts in dollars, with up to two decimal places. Use 0 for no cost.")
                    .font(.note).foregroundStyle(AppColors.warn)
            }
        }
        Button("Save budget & costs") {
            if let budget, let shipping, let insurance {
                request(.costs(budget: budget, shipping: shipping, insurance: insurance))
            }
        }.buttonStyle(.tonal(.accent)).disabled(!dirty || budget == nil || shipping == nil || insurance == nil || offline)
    }

    private func amount(_ title: String, _ binding: Binding<String>) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(title).font(.note.bold())
            HStack(spacing: 4) {
                Text("$").foregroundStyle(AppColors.muted)
                TextField("0.00", text: binding).textFieldStyle(.plain)
                    #if os(iOS)
                    .keyboardType(.decimalPad)
                    #endif
                    .accessibilityLabel("\(title) in dollars")
            }.fieldSurface()
        }
    }

    @ViewBuilder private var suggestions: some View {
        if plan.proposed.isEmpty {
            Text("Select copies to estimate costs. Suggestions need completed checks, supported prices and room in your budget.")
                .font(.reading).foregroundStyle(AppColors.muted)
        } else {
            Text("Suggested within budget").font(.heading)
            Text("Ranked by estimated gain over raw. Choose tied copies or incomplete comparisons yourself.")
                .font(.reading).foregroundStyle(AppColors.muted)
            ForEach(plan.proposed, id: \.self) { id in row(id) }
        }
    }

    @ViewBuilder private var selected: some View {
        ForEach(plan.blocked.indices, id: \.self) { index in
            NoticeBanner(text: plan.blocked[index], tone: .warn)
        }
        ForEach(plan.ids, id: \.self) { id in
            VStack(alignment: .leading, spacing: 8) {
                row(id)
                HStack {
                    if plan.changed.contains(id) {
                        Text("Check the updated copy.").font(.note).foregroundStyle(AppColors.warn)
                    }
                    Spacer()
                    Button("Remove") { request(.remove(id)) }
                        .buttonStyle(.tonal).disabled(offline || dirty).accessibilityLabel("Remove \(id)")
                }
            }
        }
        Text("Only these copies will be added to the local PSA queue. Record shipments and returns in PSA history.")
            .font(.reading).foregroundStyle(AppColors.muted)
    }

    @ViewBuilder private func row(_ id: String) -> some View {
        if let item = data.decision(id) {
            GradingRow(item: item, card: store.card(withId: id), open: open)
        } else {
            Text("\(id) · No longer available").font(.item.bold())
        }
    }
}

struct GradingReturnsView: View {
    let results: GradeOutcomes
    let present: (CollectionPage) -> Void
    let queue, find: () -> Void

    var body: some View {
        SectionCard(padding: 16) {
            Text("Historical PSA returns").font(.heading)
            GradeFacts([("Returned", results.comparisons.count.formatted()), ("AI exact", results.exact.formatted()),
                        ("AI too high", results.high.formatted()), ("AI too low", results.low.formatted())])
            Text("These comparisons belong to the original submissions. The current card or scans may have changed.")
                .font(.reading).foregroundStyle(AppColors.muted)
            if results.comparisons.isEmpty {
                Text("No returns yet. Open a card’s PSA history to log its submission and eventual grade.")
                    .font(.reading)
            }
            FlowLayout(spacing: 10) {
                Button("PSA queue", action: queue)
                Button("Find a card", action: find)
            }.buttonStyle(.tonal)
        }
        // Patterns and return rows share a lazy stack. Give them distinct identities.
        ForEach(results.recurring, id: \.self) { pattern in
            let direction = pattern.direction == "over" ? "too high" : "too low"
            NoticeBanner(text: "\(pattern.model) estimated \(direction) on \(pattern.count) cards.", tone: .warn)
        }
        ForEach(results.comparisons.indices, id: \.self) { i in
            let result = results.comparisons[i]
            let name = [CardLogic.nice(result.player), result.year, result.number.isEmpty ? "" : "#" + result.number,
                        result.cardID].filter { !$0.isEmpty }.joined(separator: " · ")
            let estimate = result.predicted.map { "AI \($0)" } ?? "No saved estimate"
            let difference = result.difference.map { "Difference " + ($0 > 0 ? "+" : "") + $0.formatted() } ?? ""
            let note = [result.date, result.model, estimate, "Historical PSA grade " + result.actual, difference]
                .filter { !$0.isEmpty }.joined(separator: " · ")
            SectionCard(padding: 14) {
                OrganizerLink(symbol: "clock.arrow.circlepath", title: name, subtitle: note) {
                    present(.history(cardID: result.cardID))
                }
            }
        }
    }
}

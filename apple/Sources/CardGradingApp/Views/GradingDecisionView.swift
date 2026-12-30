import CardGradingKit
import SwiftUI

func gradeCash(_ cents: Int?, signed: Bool = false) -> String {
    guard let cents else { return "—" }
    return (signed && cents > 0 ? "+" : "") + CardLogic.formatMoney(Double(cents) / 100)
}

struct GradeFacts: View {
    let facts: [(String, String)]
    init(_ values: [(String, String)]) { facts = values }

    var body: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), spacing: 10)], alignment: .leading, spacing: 10) {
            ForEach(facts.indices, id: \.self) { i in
                VStack(alignment: .leading, spacing: 4) {
                    Text(facts[i].0).font(.note).foregroundStyle(AppColors.muted)
                    Text(facts[i].1).font(.heading.monospacedDigit())
                }.frame(maxWidth: .infinity, alignment: .leading).padding(10)
                    .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 10))
                    .accessibilityElement(children: .combine)
            }
        }
    }
}

struct GradingList: View {
    @EnvironmentObject private var store: AppStore
    let data: GradingCenter
    @Binding var filter: String
    @Binding var query: String
    let open: (String) -> Void
    let queue: () -> Void

    var body: some View {
        let cards = Dictionary(uniqueKeysWithValues: store.keptCards.map { ($0.id, $0) })
        let search = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let rows = data.items.filter { item in
            guard item.matches(filter, card: cards[item.id], ownershipHeld: store.sharedImageIssue(for: item.id) != nil) else { return false }
            guard !search.isEmpty, let card = cards[item.id] else { return true }
            return [card.player, "#" + card.cardNumber, card.year, card.brand, card.physicalLocation]
                .joined(separator: " ").localizedCaseInsensitiveContains(search)
        }
        SectionCard(padding: 14) {
            Text("Check each copy against your \(gradeCash(data.target)) gain target. Draft costs include shipping and insurance.")
                .font(.reading)
            TextField("Player, #number, card ID or location", text: $query)
                .textFieldStyle(.plain).fieldSurface()
            FlowLayout(spacing: 8) {
                Picker("Decision", selection: $filter) {
                    ForEach(GradeDecision.groups, id: \.self) { key in
                        let count = data.items.lazy.filter {
                            $0.matches(key, card: cards[$0.id], ownershipHeld: store.sharedImageIssue(for: $0.id) != nil)
                        }.count
                        Text("\(GradeDecision.title(key)) (\(count.formatted()))").tag(key)
                    }
                }.pickerStyle(.menu).labelsHidden().accessibilityLabel("Decision")
                Button("PSA queue", action: queue).buttonStyle(.tonal)
            }
        }
        Text("\(rows.count.formatted()) \(rows.count == 1 ? "copy" : "copies") · \(GradeDecision.title(filter))")
            .font(.item.weight(.medium)).foregroundStyle(AppColors.muted)
        if rows.isEmpty {
            ContentUnavailableView("No matching copies", systemImage: "rectangle.stack",
                description: Text("Change the decision filter or search for a different name."))
            Button("Show all copies") { filter = "all"; query = "" }.buttonStyle(.tonal)
        }
        ForEach(rows) { item in
            GradingRow(item: item, card: cards[item.id], open: open)
        }
    }
}

struct GradingRow: View {
    @EnvironmentObject private var store: AppStore
    let item: GradeDecision
    let card: Card?
    let open: (String) -> Void

    private var ownershipIssue: String? {
        card.flatMap { store.sharedImageIssue(for: $0) } ?? store.sharedImageIssue(for: item.id)
    }
    private var held: Bool {
        card?.hasGradingConflict == true || ownershipIssue != nil || card?.gradeReview?.action == "verify"
    }

    private var reason: String {
        if let issue = card?.gradingIssue { return issue }
        if let ownershipIssue { return ownershipIssue }
        guard let card, card.editVersion == item.editVersion, item.group == "inspect",
              card.review.comparison?.aboveLimit == true, let detail = card.gradeReview?.limiter,
              !detail.isEmpty else { return item.reason }
        return detail
    }

    var body: some View {
        Button { open(item.id) } label: {
            HStack(spacing: 12) {
                if let card {
                    CachedCardImage(relativePath: card.frontFile, width: 180, version: store.imageVersions[card.id] ?? 0)
                        .frame(width: 52, height: 72).clipShape(RoundedRectangle(cornerRadius: 5))
                }
                VStack(alignment: .leading, spacing: 4) {
                    Text(card?.rescanTitle ?? item.id).font(.item.bold())
                    if let card {
                        Text([card.year, CardLogic.nice(card.brand), card.boxLocation].filter { !$0.isEmpty }.joined(separator: " · "))
                            .font(.note).foregroundStyle(AppColors.muted)
                    }
                    let group = held ? "hold" : item.group
                    Text(GradeDecision.title(group) + (item.queued ? " · Queued" : ""))
                        .font(.note.bold()).foregroundStyle(AppColors.accent)
                    if group != "ready" {
                        Text(FeederReview.displayAdvice(card?.currentEvidenceNote(reason) ?? reason)).font(.note).foregroundStyle(AppColors.muted).lineLimit(2)
                    }
                    if !held, let card, card.editVersion == item.editVersion,
                       !["hold", "rescan", "recorded"].contains(item.group),
                       let quote = card.review.comparison, let grade = quote.grade {
                        let label = card.review.source.title + " \(grade)"
                        let price = quote.aboveLimit ? "Scan limit " + card.scanGrade :
                            (quote.price == nil ? "No quote" : gradeCash(quote.price))
                        let gain = item.supportsProceeds(for: card) && !quote.aboveLimit && quote.gain != nil ?
                            " · \(gradeCash(quote.gain, signed: true)) vs. raw after fee" : ""
                        Text(label + " · " + price + gain).font(.note.monospacedDigit())
                    } else if !held, let card, item.supportsProceeds(for: card), let gain = item.gain {
                        Text("\(gradeCash(gain, signed: true)) vs. raw before shipping").font(.note.monospacedDigit())
                    }
                }
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.note).foregroundStyle(AppColors.muted)
            }.multilineTextAlignment(.leading).padding(12).panelSurface().contentShape(Rectangle())
        }.buttonStyle(.plain)
    }
}

struct GradingDecisionView: View {
    @EnvironmentObject private var store: AppStore
    let data: GradingCenter
    let item: GradeDecision
    let card: Card
    @Binding var inputs: GradingInputs
    let dirty: Bool
    let open: (String) -> Void
    let present: (CollectionPage) -> Void
    let request: (GradingCenterAction) -> Void
    let queue, leave, inspect: () -> Void

    private var included: Bool { data.plan.ids.contains(item.id) }
    private var sharedIssue: String? { store.sharedImageIssue(for: card) }
    private var ownershipHeld: Bool { sharedIssue != nil || card.gradeReview?.action == "verify" }
    private var paused: Bool { card.aiGradingPaused || sharedIssue != nil }

    var body: some View {
        SectionCard(padding: 16) {
            Text(GradeDecision.title(ownershipHeld ? "hold" : item.group)).font(.item.bold()).foregroundStyle(AppColors.accent)
            Text(CardLogic.displayTitle(card)).font(.title2.bold())
            Text(CardLogic.displaySubtitle(card) + " · " + card.physicalLocation)
                .font(.note).foregroundStyle(AppColors.muted)
            NoticeBanner(text: FeederReview.displayAdvice(sharedIssue ?? card.currentEvidenceNote(item.reason)),
                         tone: ownershipHeld ? .warn : .accent)
            let manualHeld = ownershipHeld && card.hasManualPrices && !card.hasUnconfirmedPrice
            let rawText: String = {
                if ownershipHeld {
                    guard manualHeld, let raw = item.raw else { return "—" }
                    return gradeCash(raw) + " (manual)"
                }
                return gradeCash(item.raw)
            }()
            GradeFacts([("Your grade", ownershipHeld ? "—" : (card.ownGrade.isEmpty ? "—" : card.ownGrade)),
                        ("AI estimate", paused ? "Paused" : card.gradeReview?.prediction.map(String.init) ?? "—"),
                        ("Scan limit", paused ? "—" : card.gradeReview?.ceiling.map(String.init) ?? "—"),
                        ("Raw price", rawText)])
            if !card.scanLimitReason.isEmpty {
                Text(card.scanLimitReason).font(.reading).foregroundStyle(AppColors.muted)
            }
            RimReviewNotice(card: card)
            actions
        }
        if let copies = item.copies { comparison(copies) }
        SectionCard(padding: 14) { CatalogPair(card: card, height: 230) }
        scenarios
        if item.group != "recorded" && !ownershipHeld {
            GradingInspection(item: item, inputs: $inputs, dirty: dirty, request: request).id("inspection")
        }
        FlowLayout(spacing: 10) {
            if !ownershipHeld && data.plan.changed.contains(item.id) && item.canAdd {
                Button("Accept updated copy") { request(.recheck(item.id)) }.buttonStyle(.primary)
            }
            if included {
                Button("Remove from draft") { request(.remove(item.id)) }.buttonStyle(.tonal)
            } else if item.queued {
                Button("PSA queue", action: queue).buttonStyle(.tonal)
            } else if !ownershipHeld && item.canAdd {
                Button("Add to draft") { request(.add(item.id)) }.buttonStyle(item.group == "ready" ? .primary : .tonal)
            }
        }.disabled(dirty || !store.connectionStatus.isOnline)
    }

    private var actions: some View {
        FlowLayout(spacing: 8) {
            if item.group != "recorded" && !ownershipHeld {
                Button("In-hand checks", action: inspect)
            }
            if card.gradeReview?.action == "measure", item.group != "hold", store.canMeasureCard(card) {
                Button("Measure scans") { present(.rescan(.preview(.card(card.id)))) }
            }
            if (["rescan", "hold"].contains(item.group) || ownershipHeld), card.canRepairScans {
                Button("Check scans") { present(.repairs(cardID: card.id)) }
            }
            if item.group == "rescan", store.canPrepareRescan(card) { PrepareCopyRescan(card: card, leave: leave).disabled(dirty) }
            if item.group == "hold" {
                Button("Review details") { present(.inbox(.review(preferred: card.id))) }
            }
            Button("PSA history") { present(.history(cardID: item.id)) }
            Button(item.group == "price" ? "Edit prices" : "Open card") { present(.card(card.id, [card.id])) }
            Button("Find this card") { present(.storage(.card(card.id))) }
        }.buttonStyle(.tonal)
    }

    private func comparison(_ copies: PhysicalCopies) -> some View {
        let leaders = store.comparableLeaders(copies)
        return SectionCard(padding: 16) {
            if let limit = copies.limit, !leaders.isEmpty {
                Text(leaders.count > 1 ? "Tied at \(limit)" : "Highest measured limit · \(limit)").font(.heading)
                Text(leaders.joined(separator: " · ")).font(.item.bold()).foregroundStyle(AppColors.accent)
            } else { Text("Compare copies").font(.heading) }
            Text("\(copies.measured) of \(copies.cardIDs.count) measured. A scan limit is a ceiling. Check the actual wear in hand.")
                .font(.reading).foregroundStyle(AppColors.muted)
            ForEach(copies.cardIDs, id: \.self) { id in
                if let other = store.card(withId: id) {
                    let best = leaders.contains(id)
                    let note = [other.location?.title, other.scanLimitReason].compactMap { $0 }.joined(separator: " · ")
                    if id == card.id {
                        VStack(alignment: .leading, spacing: 5) {
                            Text("\(id) · This copy").font(.item.bold())
                            Text(note).font(.note).foregroundStyle(AppColors.muted)
                        }.frame(maxWidth: .infinity, alignment: .leading).padding(12)
                            .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 10))
                    } else {
                        OrganizerLink(symbol: best ? "checkmark.seal" : "rectangle.stack", title: id, subtitle: note) {
                            open(id)
                        }
                    }
                }
            }
        }
    }

    private var scenarios: some View {
        SectionCard(padding: 16) {
            let supported = !ownershipHeld && item.supportsProceeds(for: card)
            let manualHeld = ownershipHeld && card.hasManualPrices && !card.hasUnconfirmedPrice
            Text("Grading vs. raw").font(.heading)
            Text(gradeCash(item.cost) + (included ? " including this copy’s share of shipping and insurance." :
                    " grading fee before shipping and insurance."))
                .font(.reading).foregroundStyle(AppColors.muted)
            ScrollView(.horizontal, showsIndicators: true) {
                Grid(alignment: .trailing, horizontalSpacing: 13, verticalSpacing: 11) {
                    GridRow {
                        Text("PSA")
                        Text(manualHeld ? "Manual price" : "Price")
                        Text("Net")
                        Text("Vs. raw")
                    }.font(.note.bold()).foregroundStyle(AppColors.muted)
                    ForEach(item.ladder) { row in
                        let above = ownershipHeld ? false : item.aboveLimit(row, for: card)
                        let shownPrice = ownershipHeld && !manualHeld ? nil : row.price
                        GridRow {
                            Text("\(row.grade)" + (above ? "*" : ""))
                            Text(gradeCash(shownPrice))
                            Text(gradeCash(supported && !above ? row.net : nil))
                            Text(gradeCash(supported && !above ? row.gain : nil, signed: true)).fontWeight(.semibold)
                        }.font(.item.monospacedDigit()).foregroundStyle(above ? AppColors.muted : AppColors.ink)
                          .accessibilityElement(children: .combine)
                    }
                }.fixedSize(horizontal: true, vertical: false).padding(.bottom, 4)
            }
            if supported {
                GradeFacts([("Break even", item.breakEven.map { "PSA \($0)" } ?? "—"),
                            ("Gain of \(gradeCash(data.target))", item.targetGrade.map { "PSA \($0)" } ?? "—")])
            } else if manualHeld {
                Text("Manual prices only. Confirm both faces before relying on a grading gain or target grade.")
                    .font(.reading).foregroundStyle(AppColors.muted)
            } else if ownershipHeld {
                Text("Prices and grading gains are paused until both faces are confirmed.")
                    .font(.reading).foregroundStyle(AppColors.muted)
            } else {
                Text("Guide prices only. The current evidence cannot support a grading gain or a target grade.")
                    .font(.reading).foregroundStyle(AppColors.muted)
            }
            Text("A dash means no supported value." +
                 (!ownershipHeld && item.ladder.contains { item.aboveLimit($0, for: card) } ? " * Above the measured limit." : ""))
                .font(.note).foregroundStyle(AppColors.muted)
        }
    }
}

private struct GradingInspection: View {
    @EnvironmentObject private var store: AppStore
    let item: GradeDecision
    @Binding var inputs: GradingInputs
    let dirty: Bool
    let request: (GradingCenterAction) -> Void

    var body: some View {
        SectionCard(padding: 16) {
            Text("In-hand inspection · \(inputs.checks.count) of 6").font(.heading)
            if let handling = item.inspection.handling {
                NoticeBanner(text: handling, tone: .warn)
            }
            if item.inspection.stale {
                NoticeBanner(text: "These scans or details changed. Check this copy again. Your previous note is below.", tone: .warn)
            }
            Text("Tilt both sides under a light. Check the corners and edges, then look for marks and uneven shine.")
                .font(.reading).foregroundStyle(AppColors.muted)
            ForEach(GradeDecision.Inspection.areas, id: \.self) { key in
                HStack {
                    Text(CardLogic.nice(key)).font(.item.weight(.medium))
                    Spacer()
                    option(key, "ok", "Clear")
                    option(key, "issue", "Issue")
                }.accessibilityElement(children: .contain)
            }
            TextField("Where did you see wear?", text: $inputs.note, axis: .vertical)
                .lineLimit(2...5).textFieldStyle(.plain).fieldSurface()
                .accessibilityLabel("Inspection notes")
            if inputs.note.count > 500 {
                Text("Shorten the note to 500 characters.").font(.note).foregroundStyle(AppColors.warn)
            }
            Button("Save inspection") {
                request(.inspect(item.id, checks: inputs.checks, note: inputs.note))
            }.buttonStyle(.primary).disabled(!dirty || inputs.note.count > 500 || !store.connectionStatus.isOnline)
        }
    }

    private func option(_ key: String, _ value: String, _ label: String) -> some View {
        let selected = inputs.checks[key] == value
        return Button { inputs.checks[key] = selected ? nil : value } label: {
            Text(label).frame(minWidth: 46)
        }.buttonStyle(selected ? .primary : .tonal)
            .accessibilityLabel("\(CardLogic.nice(key)) · \(label)")
            .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

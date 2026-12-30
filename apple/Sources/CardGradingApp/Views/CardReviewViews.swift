import CardGradingKit
import SwiftUI

private func quote(_ value: String) -> String {
    guard let amount = CardLogic.amount(value), amount > 0 else { return "—" }
    return CardLogic.formatMoney(amount)
}

struct BackingInspectionNotice: View {
    @EnvironmentObject private var store: AppStore
    let inspection: BackingInspection
    @State private var original: BackingInspection.Original?

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text("Saved across \(inspection.passes) linked scans · 8 corners measured · \(inspection.supported) backed")
                .fontWeight(.semibold)
            Text("Check in hand · \(inspection.held.joined(separator: ", "))")
                .foregroundStyle(AppColors.warn)
            Text("Positions follow the first scan (\(inspection.primary)). Match the artwork before checking the extra JPEG rows.")
                .foregroundStyle(AppColors.muted)
            if inspection.originals.isEmpty {
                Text("No matching original with extra rows is available.").foregroundStyle(AppColors.muted)
            } else {
                ForEach(inspection.originals) { page in
                    Button("Original \(page.side) · \(page.scanID) · \(page.extra) unverified \(page.extra == 1 ? "row" : "rows")") {
                        original = page
                    }
                    .buttonStyle(.tonal).controlSize(.small)
                }
            }
        }
        .font(.note).fixedSize(horizontal: false, vertical: true)
        .frame(maxWidth: .infinity, alignment: .leading)
        .sheet(item: $original) { page in
            ZoomableImageSheet(relativePath: page.id, title: "Original \(page.side) · \(page.scanID)",
                               version: store.imageVersions[page.scanID] ?? 0, geometry: nil, initialShowOverlay: false)
        }
    }
}

struct RimReviewNotice: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    var report: ScanEvidence?
    @State private var original: Original?

    private struct Original: Identifiable {
        let scanID, side: String
        var id: String { "original/\(scanID)/\(side)" }
    }

    var body: some View {
        if store.sharedImageIssue(for: card) == nil, let inspection = BackingInspection(card, in: store.state.cards) {
            BackingInspectionNotice(inspection: inspection)
        }
        let review = RimReview(card: card, report: report)
        if !review.isEmpty && !card.isProtected && card.gradeReview?.action != "verify" && store.sharedImageIssue(for: card) == nil {
            VStack(alignment: .leading, spacing: 7) {
                Label("Check in hand before grading", systemImage: "exclamationmark.triangle")
                    .font(.item.weight(.semibold)).foregroundStyle(AppColors.warn)
                locations(review.saved, orientation: "First scan orientation · \(card.firstScanID)")
                locations(review.current, orientation: "Current scan orientation · \(card.cardId)")
                Text("Match each original to the card by its artwork. Positions are approximate. Print or shadows can look like damage.")
                    .foregroundStyle(AppColors.muted)
                FlowLayout(spacing: 8) {
                    ForEach(review.sides, id: \.self) { side in
                        let scans = card.originals(for: side, in: store.state.cards).filter {
                            store.sharedImageIssue(for: $0) == nil
                        }
                        if scans.count > 1 {
                            Menu("Original \(side)") {
                                ForEach(scans) { scan in
                                    Button(scan.cardId) { original = Original(scanID: scan.cardId, side: side) }
                                }
                            }
                        } else if let scan = scans.first {
                            Button("Original \(side) · \(scan.cardId)") {
                                original = Original(scanID: scan.cardId, side: side)
                            }
                            .buttonStyle(.tonal)
                        } else {
                            Text("Original \(side) unavailable").foregroundStyle(AppColors.muted)
                        }
                    }
                }
                .controlSize(.small)
            }
            .font(.note).fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(12).background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 12))
            .sheet(item: $original) { page in
                ZoomableImageSheet(relativePath: page.id, title: "Original \(page.side) · \(page.scanID)",
                                   version: store.imageVersions[page.scanID] ?? 0, geometry: nil, initialShowOverlay: false)
            }
        }
    }

    @ViewBuilder private func locations(_ sites: [String], orientation: String) -> some View {
        if !sites.isEmpty {
            Text(orientation).fontWeight(.semibold)
            ForEach(sites, id: \.self) { site in Text("• \(site)") }
        }
    }
}

struct CardReviewOverview: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    let explain: () -> Void
    let showPrices: () -> Void
    let setCut: (String) -> Void
    let savingCut: Bool

    private var sharedIssue: String? { store.sharedImageIssue(for: card) }
    private var ownershipHeld: Bool { sharedIssue != nil || card.hasSharedImage || card.gradeReview?.action == "verify" }
    private var paused: Bool { card.aiGradingPaused || sharedIssue != nil }

    private var explanation: String {
        if ownershipHeld { return "Review both images before relying on a grade." }
        if card.isProtected { return card.ownGrade.isEmpty ? "Sleeve or holder" : "Your own grade" }
        if card.hasCutFlag { return "Standard grading and guide prices are paused for this copy." }
        if card.standaloneOwnerQuote { return "Your grade and prices. AI grading is paused." }
        if paused { return "Review both images before relying on a grade." }
        return switch card.review.source {
        case .owner: comparison == nil ? "Your recorded grade." : "Used for the price comparison."
        case .ai: card.review.interval?.label ?? "Grade probabilities unavailable."
        case .scan: "Highest grade the scan supports."
        case .none: "Start with a condition check."
        }
    }

    private var comparison: CardReviewSummary.Comparison? {
        guard !ownershipHeld else { return nil }
        if let scenario = card.personalGradeScenario { return scenario }
        guard !card.hasUnconfirmedPrice, !paused || card.standaloneOwnerQuote else { return nil }
        return card.review.comparison
    }

    private func amounts(_ quote: CardReviewSummary.Comparison) -> [(String, String)] {
        var facts = [("Raw", gradeCash(quote.raw))]
        if let grade = quote.grade { facts.append(("If grade \(grade)", gradeCash(quote.price))) }
        facts.append(("Grading fee", gradeCash(quote.fee)))
        if quote.grade != nil && !quote.aboveLimit {
            if quote.net != nil { facts.append(("After fee", gradeCash(quote.net))) }
            facts.append(("Gain vs. raw", gradeCash(quote.gain, signed: true)))
        }
        facts.append(("Break-even sale", gradeCash(quote.breakEven)))
        return facts
    }

    private func priceNote(hasQuotes: Bool, missing: Bool) -> String {
        if ownershipHeld {
            let manualValue = (CardLogic.amount(card.value) ?? 0) > 0 ? "Manual value \(quote(card.value))" : ""
            let manualPrices = card.hasManualPrices && !card.hasUnconfirmedPrice && hasQuotes ? "Manual prices only" : ""
            return [manualValue, manualPrices, "Confirm both faces before pricing"]
                .filter { !$0.isEmpty }.joined(separator: " · ")
        }
        let personal = (CardLogic.amount(card.value) ?? 0) > 0 ? "Your value \(quote(card.value))" : ""
        if card.hasUnconfirmedPrice {
            return [personal, "Confirm identity before using the guide"].filter { !$0.isEmpty }.joined(separator: " · ")
        }
        if comparison != nil {
            return [personal, "Before shipping and selling fees"].filter { !$0.isEmpty }.joined(separator: " · ")
        }
        if !personal.isEmpty { return personal }
        if card.hasCutFlag { return hasQuotes ? "Your prices" : "Check sales of similar miscuts" }
        return missing ? "— Price unavailable" : "Guide prices"
    }

    private var reference: String {
        guard !paused else { return "" }
        let source = card.review.source
        return [
            source == .owner && !card.aiGrade.isEmpty ? "AI estimate \(card.aiGrade)" : nil,
            source != .scan && !card.scanGrade.isEmpty ? "Scan limit \(card.scanGrade)" : nil
        ].compactMap { $0 }.joined(separator: " · ")
    }

    var body: some View {
        let summary = card.review(sharedIssue: sharedIssue)
        SectionCard(padding: 16, spacing: 13) {
            HStack(spacing: 12) {
                HStack(alignment: .firstTextBaseline, spacing: 3) {
                    Text(summary.grade.map(String.init) ?? "—")
                        .font(.largeTitle.bold())
                    if summary.grade != nil { Text("/ 10").font(.fine.weight(.semibold)) }
                }
                .monospacedDigit()
                .fixedSize()
                .foregroundStyle(summary.grade == nil ? AppColors.muted : AppColors.accent)
                .padding(.horizontal, 11).frame(minWidth: 63, minHeight: 60)
                .background(summary.grade == nil ? AppColors.raisedBackground : AppColors.accentSoft,
                            in: RoundedRectangle(cornerRadius: 14))
                VStack(alignment: .leading, spacing: 3) {
                    Text(summary.grade == nil && card.isProtected ? "Protected card" :
                         card.hasCutFlag && summary.grade == nil ? "Cut review" : summary.source.title).font(.heading)
                    Text(explanation).font(.note).foregroundStyle(AppColors.muted)
                    if !reference.isEmpty {
                        Text(reference).font(.note.weight(.medium))
                    }
                }
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                if !card.isProtected {
                    Button("Why?", action: explain)
                        .buttonStyle(.plain).font(.note.weight(.semibold))
                        .foregroundStyle(AppColors.accent)
                        .accessibilityLabel("Explain the grade")
                }
            }
            VStack(alignment: .leading, spacing: 4) {
                Text(summary.recommendation).font(.item.weight(.semibold))
                Text(FeederReview.displayAdvice(card.currentEvidenceNote(summary.reason))).font(.note).foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
                if card.hasCutFlag && !ownershipHeld {
                    FlowLayout(spacing: 8) {
                        if card.miscut == "review" {
                            Button("Mark as miscut") { setCut("marked") }.buttonStyle(.primary)
                        }
                        Button("Clear flag") { setCut("") }.buttonStyle(.tonal)
                    }
                    .disabled(savingCut)
                    .padding(.top, 6)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(12)
            .background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 12))
            RimReviewNotice(card: card)
            let values = [card.priceUngraded, card.pricePsa8, card.pricePsa9, card.pricePsa10].map(quote)
            let labels = ["Raw", "PSA 8", "PSA 9", "PSA 10"]
            let columns = values.contains(where: { $0.count > 7 }) ? 2 : 4
            let hasQuotes = values.contains { $0 != "—" }
            if let comparison {
                if card.personalGradeScenario != nil || card.guideScenarioOnly {
                    Text("Hypothetical comparison only. Excluded from submission estimates.")
                        .font(.note.weight(.semibold)).foregroundStyle(AppColors.muted)
                }
                GradeFacts(amounts(comparison))
            } else if ownershipHeld && card.hasManualPrices && !card.hasUnconfirmedPrice && hasQuotes {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Manual prices only")
                        .font(.fine.weight(.semibold))
                        .foregroundStyle(AppColors.muted)
                    LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 8, alignment: .leading), count: columns), spacing: 10) {
                        ForEach(values.indices, id: \.self) { i in
                            VStack(alignment: .leading, spacing: 3) {
                                Text(labels[i]).font(.fine.weight(.medium)).foregroundStyle(AppColors.muted)
                                Text(values[i]).font(.item.weight(.semibold)).monospacedDigit()
                                    .lineLimit(1).minimumScaleFactor(0.75)
                            }
                            .accessibilityElement(children: .ignore)
                            .accessibilityLabel(labels[i] + ", manual only, " + (values[i] == "—" ? "price unavailable" : values[i]))
                        }
                    }
                }
            } else if !ownershipHeld && (!card.hasCutFlag || hasQuotes) {
                LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 8, alignment: .leading), count: columns), spacing: 10) {
                    ForEach(values.indices, id: \.self) { i in
                        VStack(alignment: .leading, spacing: 3) {
                            Text(labels[i]).font(.fine.weight(.medium)).foregroundStyle(AppColors.muted)
                            Text(values[i]).font(.item.weight(.semibold)).monospacedDigit()
                                .lineLimit(1).minimumScaleFactor(0.75)
                        }
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel(labels[i] + ", " + (values[i] == "—" ? "price unavailable" : values[i]))
                    }
                }
            }
            HStack {
                Text(priceNote(hasQuotes: hasQuotes, missing: values.contains("—")))
                    .font(.fine).foregroundStyle(AppColors.muted)
                Spacer()
                Button("All prices", action: showPrices)
                    .buttonStyle(.plain).font(.note.weight(.semibold))
                    .foregroundStyle(AppColors.accent)
            }
        }
    }
}

struct ConditionOverview: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    let isMeasuring: Bool
    let perform: (GradeAction) -> Void
    let explain: () -> Void
    let centering: () -> Void
    let inspect: (FindingCategory) -> Void
    let ownGrade: () -> Void

    private var sharedIssue: String? { store.sharedImageIssue(for: card) }
    private var ownershipHeld: Bool { sharedIssue != nil || card.gradeReview?.action == "verify" }
    private var paused: Bool { card.aiGradingPaused || ownershipHeld }

    private var hasScan: Bool { !card.frontFile.isEmpty || !card.backFile.isEmpty }
    private var tips: String {
        if ownershipHeld { return "Paused" }
        guard !card.cornersSeen.isEmpty else { return "Check tips" }
        let canSize = !card.hasCutFlag && (card.gradeReview?.explanation == nil || card.gradeReview?.dpi != nil)
        return "\(card.cornersSeen)/4 front" + (card.cornerWear.isEmpty || !canSize ? "" : " · \(card.cornerWear) mm max")
    }
    private var reason: String {
        if let sharedIssue { return sharedIssue }
        let note = card.scanLimitReason
        return note.isEmpty ? "Measure both scans to check the corners, edges and centering." : note
    }

    private var ratios: String {
        if ownershipHeld { return "Paused" }
        return card.currentCentering?.label ?? (card.hasCompleteFaces ? "Check borders" : "Paused")
    }

    var body: some View {
        let confidence = paused ? "unrated" : card.gradeReview?.level ?? "unrated"
        SectionCard(padding: 16, spacing: 9) {
            HStack {
                Text("Condition").font(.heading)
                Spacer()
                Button(confidence == "unrated" ? "Not rated ›" : "\(confidence.capitalized) confidence ›", action: explain)
                    .buttonStyle(.plain).font(.note.weight(.medium)).foregroundStyle(AppColors.accent)
            }
            Text(reason)
                .font(.reading).fixedSize(horizontal: false, vertical: true)
            if !paused && card.gradeReview?.conflict == true && card.review.source == .owner {
                Text("The AI estimate exceeds the scan limit.").font(.note).foregroundStyle(AppColors.warn)
            }
            VStack(spacing: 0) {
                area("Centering", card.hasCutFlag ? "Paused" : ratios, action: centering)
                    .disabled(card.frontFile.isEmpty || card.hasCutFlag)
                rimArea(card.hasLinkedScans(in: store.state.cards) ? "Saved corners" : "Corners", tips, .corners)
                rimArea("Edges", ownershipHeld ? "Paused" : (card.borderShare.map { "\($0) max border marks" } ?? "Check edges"), .edges)
                area("Surface", "Check under light") { inspect(.surface) }
            }
            HStack(spacing: 8) {
                if ownershipHeld { secondaryAction }
                if hasScan {
                    Button { inspect(.all) } label: { Text("See findings").frame(maxWidth: .infinity) }
                        .buttonStyle(ownershipHeld ? AppButtonStyle.tonal : .primary)
                }
                if !ownershipHeld { secondaryAction }
            }
            .controlSize(.small)
            if !store.connectionStatus.isOnline {
                Text("Connect to the library to inspect the original pixels or save a review.")
                    .font(.note).foregroundStyle(AppColors.muted)
            }
        }
    }

    @ViewBuilder private var secondaryAction: some View {
        let canMeasure = !card.frontFile.isEmpty && store.connectionStatus.isOnline
        if let action = store.gradeAction(for: card, expanded: false) {
            GradeActionButton(action: action, isMeasuring: isMeasuring, perform: perform)
        } else if !store.macReaderOnly && canMeasure && store.canRequestAIGrade(for: card) && !card.hasAIGrade &&
                    store.state.grader != nil && store.state.grader?.reachable != false {
            let grading = store.aiGradingCardIds.contains(card.cardId)
            Button { Task { await store.aiGradeCard(card.cardId) } } label: {
                Text(grading ? "Grading…" : "Get AI grade").frame(maxWidth: .infinity)
            }
            .buttonStyle(.tonal).disabled(grading)
        } else if !paused {
            Button(action: ownGrade) { Text("Set my grade").frame(maxWidth: .infinity) }
                .buttonStyle(.tonal).disabled(!store.connectionStatus.isOnline)
        }
    }

    private func rimArea(_ name: String, _ detail: String, _ category: FindingCategory) -> some View {
        let side = card.rimSide(for: category) ?? ""
        let missing = !side.isEmpty && !card.hasImage(on: side)
        return area(name, missing ? "No \(side) scan" : detail) { inspect(category) }.disabled(missing)
    }

    private func area(_ name: String, _ detail: String, action: @escaping () -> Void) -> some View {
        VStack(spacing: 0) {
            Divider()
            Button(action: action) {
                HStack(spacing: 8) {
                    Text(name).font(.item.weight(.medium))
                    Spacer(minLength: 4)
                    Text(detail).font(.note.monospacedDigit()).foregroundStyle(AppColors.muted)
                        .multilineTextAlignment(.trailing).fixedSize(horizontal: false, vertical: true)
                    Image(systemName: "chevron.right").font(.fine.bold()).foregroundStyle(AppColors.accent)
                }
                .frame(minHeight: 41).contentShape(Rectangle())
            }
            .buttonStyle(.plain).disabled(!hasScan)
        }
    }
}

struct CompareCardsSheet: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    let card: Card
    @State private var query = ""
    @State private var otherID = ""
    @State private var zoom: Card?
    @State private var back = false

    private var matches: [Card] {
        let tokens = query.trimmingCharacters(in: .whitespacesAndNewlines)
        return store.state.cards.filter { $0.cardId != card.cardId && (tokens.isEmpty || $0.matchesComparison(tokens)) }
            .sorted { $0.comparisonRank(to: card) < $1.comparisonRank(to: card) }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    TextField("Player, #number, box…", text: $query)
                        .textFieldStyle(.roundedBorder)
                        .accessibilityLabel("Find a card to compare")
                    let options = matches
                    if let card = store.card(withId: card.cardId),
                       let other = options.first(where: { $0.cardId == otherID }) ?? options.first {
                        Picker("Compare with", selection: Binding(get: { other.cardId }, set: { otherID = $0 })) {
                            ForEach(options.prefix(100)) { c in
                                Text("\(CardLogic.displayTitle(c)) · \(CardLogic.displaySubtitle(c)) · \(c.cardId)")
                                    .tag(c.cardId)
                            }
                        }
                        .pickerStyle(.menu)
                        .labelsHidden()
                        .frame(maxWidth: .infinity, alignment: .leading)
                        if options.count > 100 {
                            Text("Showing the first 100 matches. Narrow your search to find another card.")
                                .font(.note).foregroundStyle(AppColors.muted)
                        }
                        let fronts = !card.frontFile.isEmpty || !other.frontFile.isEmpty
                        let backs = !card.backFile.isEmpty || !other.backFile.isEmpty
                        if fronts && backs {
                            Picker("Side", selection: $back) {
                                Text("Front").tag(false)
                                Text("Back").tag(true)
                            }
                            .pickerStyle(.segmented).labelsHidden()
                        } else if fronts || backs {
                            Text(backs ? "Back scans" : "Front scans").font(.note).foregroundStyle(AppColors.muted)
                        }
                        HStack(alignment: .top, spacing: 12) {
                            artwork(card)
                            artwork(other)
                        }
                        .onChange(of: [fronts, backs], initial: true) { _, _ in
                            if !fronts || !backs { back = backs }
                        }
                        let cardHeld = isHeld(card), otherHeld = isHeld(other)
                        SectionCard(padding: 14, spacing: 9) {
                            comparison("Card", card.cardId, other.cardId)
                            comparison("Your grade",
                                       card.hasGradingConflict ? "Check history" : cardHeld ? "Paused" : card.ownGrade,
                                       other.hasGradingConflict ? "Check history" : otherHeld ? "Paused" : other.ownGrade)
                            comparison("AI estimate", card.aiGradingPaused || cardHeld ? "Paused" : card.aiGrade,
                                       other.aiGradingPaused || otherHeld ? "Paused" : other.aiGrade)
                            comparison("Scan limit", card.aiGradingPaused || cardHeld ? "" : card.scanGrade,
                                       other.aiGradingPaused || otherHeld ? "" : other.scanGrade)
                            let first = cardHeld ? nil : card.currentCentering
                            let second = otherHeld ? nil : other.currentCentering
                            comparison("Front left / right", first?.leftRight ?? "", second?.leftRight ?? "")
                            comparison("Front top / bottom", first?.topBottom ?? "", second?.topBottom ?? "")
                            comparison("Wear (mm)", !cardHeld && card.hasCompleteFaces ? card.cornerWear : "",
                                       !otherHeld && other.hasCompleteFaces ? other.cornerWear : "")
                            if first == nil || second == nil {
                                Text("A dash means the current scan doesn’t establish that measurement.")
                                    .font(.note).foregroundStyle(AppColors.muted)
                            }
                            comparison("Raw", comparedPrice(card.priceUngraded, for: card, held: cardHeld),
                                       comparedPrice(other.priceUngraded, for: other, held: otherHeld))
                            comparison("PSA 8", comparedPrice(card.pricePsa8, for: card, held: cardHeld),
                                       comparedPrice(other.pricePsa8, for: other, held: otherHeld))
                            comparison("PSA 9", comparedPrice(card.pricePsa9, for: card, held: cardHeld),
                                       comparedPrice(other.pricePsa9, for: other, held: otherHeld))
                            comparison("PSA 10", comparedPrice(card.pricePsa10, for: card, held: cardHeld),
                                       comparedPrice(other.pricePsa10, for: other, held: otherHeld))
                        }
                    } else {
                        ContentUnavailableView("No other cards match", systemImage: "rectangle.on.rectangle",
                            description: Text("Try a different name, number or box."))
                    }
                }
                .padding(16)
            }
            .onChange(of: query) { _, _ in otherID = "" }
            .background(AppColors.pageBackground)
            .navigationTitle("Compare cards")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }.keyboardShortcut(.cancelAction)
                }
            }
            .sheet(item: $zoom) { c in
                ZoomableImageSheet(relativePath: back ? c.backFile : c.frontFile,
                    title: CardLogic.displayTitle(c), version: store.imageVersions[c.cardId] ?? 0,
                    geometry: nil, initialShowOverlay: false)
            }
        }
        #if os(macOS)
        .frame(minWidth: 570, idealWidth: 630, minHeight: 610, idealHeight: 820)
        #endif
    }

    private func artwork(_ item: Card) -> some View {
        let path = back ? item.backFile : item.frontFile
        return VStack(spacing: 5) {
            Button { zoom = item } label: {
                CachedCardImage(relativePath: path, width: 720, version: store.imageVersions[item.cardId] ?? 0,
                                contentMode: .fit, darkStage: true)
                    .frame(maxWidth: .infinity).frame(height: 220)
                    .padding(8).background(AppColors.stageBackground, in: RoundedRectangle(cornerRadius: 12))
            }
            .buttonStyle(.plain).disabled(path.isEmpty)
            .accessibilityLabel(path.isEmpty ? "Missing scan" :
                "Enlarge \(back ? "back" : "front") of \(CardLogic.displayTitle(item))")
            Text(CardLogic.displayTitle(item)).font(.item.weight(.semibold))
            Text(CardLogic.displaySubtitle(item)).font(.note).foregroundStyle(AppColors.muted)
        }
        .frame(maxWidth: .infinity)
    }

    private func isHeld(_ item: Card) -> Bool {
        store.sharedImageIssue(for: item) != nil || item.hasSharedImage
            || item.gradeReview?.action == "verify" || item.hasPositionConflict
    }

    private func comparedPrice(_ value: String, for item: Card, held: Bool) -> String {
        guard !item.hasUnconfirmedPrice else { return "—" }
        let formatted = quote(value)
        guard held else { return formatted }
        guard item.hasManualPrices, formatted != "—" else { return "—" }
        return "\(formatted) (manual)"
    }

    private func comparison(_ label: String, _ first: String, _ second: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text(label).fontWeight(.medium).frame(maxWidth: .infinity, alignment: .leading)
            Text(first.isEmpty ? "—" : first).frame(maxWidth: .infinity, alignment: .trailing)
            Text(second.isEmpty ? "—" : second).frame(maxWidth: .infinity, alignment: .trailing)
        }
        .font(.note.monospacedDigit())
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
    }
}

import CardGradingKit
import SwiftUI

struct GradeActionButton: View {
    @EnvironmentObject private var store: AppStore
    let action: GradeAction
    let isMeasuring: Bool
    let perform: (GradeAction) -> Void

    private var label: String {
        switch action {
        case .verify: "Check pair"
        case .measure: isMeasuring ? "Measuring…" : "Measure scans"
        case .rescan: "Prepare rescan"
        case .inspect: "See findings"
        }
    }

    var body: some View {
        Button(label) { perform(action) }
            .buttonStyle(action == .verify ? AppButtonStyle.primary : .tonal).controlSize(.small)
            .disabled(action == .rescan ? store.isScanLaneBusy :
                !store.connectionStatus.isOnline || (action == .measure && isMeasuring))
    }
}

struct CardGradeReviewSection: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    let review: GradeReview
    let isMeasuring: Bool
    let inspect: (GradeExplanation.Factor) -> Void
    let perform: (GradeAction) -> Void

    private var tone: BadgeTone {
        switch review.level {
        case "high": .good
        case "moderate": .accent
        case "low": .warn
        default: .neutral
        }
    }

    private var action: String {
        switch review.action {
        case "verify": "Check the scan pair"
        case "rescan": "Rescan recommended"
        case "optional": "Rescan optional"
        case "measure": "Check saved scans"
        default: "Inspect in hand"
        }
    }

    private func metric(_ label: String, _ value: Int?, total: Int? = nil) -> some View {
        VStack(spacing: 3) {
            Text(label).font(.fine).foregroundStyle(AppColors.muted)
            Text(value.map { n in total.map { "\(n)/\($0)" } ?? String(n) } ?? "—")
                .font(.item.weight(.semibold)).monospacedDigit()
        }
        .frame(maxWidth: .infinity)
        .accessibilityElement(children: .combine)
    }

    private func factorRow(_ item: GradeReviewPresentation.FactorDisplay) -> some View {
        let factor = item.factor
        let hasImage = card.hasImage(on: factor.area == "centering" ? "front" : factor.side)
        let available = !card.hasCutFlag && hasImage && store.connectionStatus.isOnline
        return Button {
            inspect(factor)
        } label: {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(factor.name).font(.item.weight(.semibold))
                        Spacer(minLength: 4)
                        Text(item.paused ? "Paused" : (factor.limit.map { "Up to \($0)" } ?? "Unknown"))
                            .font(.note.weight(.semibold)).monospacedDigit()
                    }
                    Text(item.detail)
                        .font(.note)
                    if item.isBinding {
                        Text("Sets the scan limit").font(.fine.weight(.semibold)).foregroundStyle(AppColors.accent)
                    }
                }
                .foregroundStyle(AppColors.ink)
                .multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
                if available {
                    Image(systemName: "chevron.right").font(.fine.bold()).foregroundStyle(AppColors.accent)
                }
            }
            .padding(12)
            .background(item.isBinding ? AppColors.accentSoft : AppColors.chipBackground,
                        in: RoundedRectangle(cornerRadius: 12))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain).disabled(!available)
        .accessibilityHint(available ? "Inspect this area of the scan" : "")
    }

    var body: some View {
        let presentation = store.gradeReviewPresentation(for: card, review: review)
        let paused = presentation.paused
        let visibleLimit = presentation.visibleEvidenceLimit
        SectionCard(spacing: 10) {
            HStack {
                Text(paused ? "Review scan evidence" :
                     review.prediction == nil ? "Scan confidence" : "Grade confidence").font(.heading)
                Spacer()
                if presentation.showScores { PillBadge(text: review.level.capitalized, tone: tone) }
            }
            if card.hasLinkedScans(in: store.state.cards) {
                Text("Saved measurements can include other linked scans.").font(.note).foregroundStyle(AppColors.muted)
            }
            if presentation.showScores || presentation.showTipCounts || presentation.backingCount != nil {
                HStack(alignment: .top, spacing: 6) {
                    if presentation.showScores {
                        metric("AI estimate", review.prediction)
                        metric("Scan limit", review.ceiling)
                    }
                    if presentation.showTipCounts {
                        metric("Front tips", review.frontCorners, total: 4)
                        metric("Back tips", review.backCorners, total: 4)
                    }
                    if let count = presentation.backingCount {
                        metric("Backing", count, total: 8)
                    }
                }
            }
            if paused {
                if let bound = visibleLimit {
                    Text("Visible evidence · upper bound \(bound)/10").font(.item.weight(.semibold))
                    Text("Grading stays paused. Wear outside the measured areas could lower this limit.")
                        .font(.note).foregroundStyle(AppColors.warn)
                }
                Text(presentation.advice).font(.reading)
                if visibleLimit != nil { warnings }
                ForEach(presentation.factors) { item in factorRow(item) }
            } else if let why = review.explanation {
                Text(card.currentEvidenceNote(why.support)).font(.note).foregroundStyle(AppColors.muted)
                Text(card.currentEvidenceNote(why.basis)).font(.reading)
                ForEach(presentation.factors) { item in factorRow(item) }
                Text("Would another scan help?").font(.item.weight(.semibold))
                Text(card.currentEvidenceNote(why.outlook)).font(.reading)
                if review.action == "rescan" || review.action == "optional" {
                    Text(FeederReview.displayAdvice(card.currentEvidenceNote(review.advice))).font(.note).foregroundStyle(AppColors.muted)
                }
            } else {
                Text(store.activeScanLimitReason(for: card)).font(.reading)
                warnings
                Divider()
                Text(action).font(.item.weight(.semibold))
                Text(FeederReview.displayAdvice(card.currentEvidenceNote(review.advice))).font(.note).foregroundStyle(AppColors.muted)
            }
            if let step = store.gradeAction(for: card, expanded: true) {
                GradeActionButton(action: step, isMeasuring: isMeasuring, perform: perform)
            }
            let dpiSuffix = presentation.showTipCounts
                ? (review.dpi.map { " · \($0.formatted(.number.precision(.fractionLength(0)))) dpi" } ?? "")
                : ""
            DisclosureGroup("How to read this" + dpiSuffix) {
                VStack(alignment: .leading, spacing: 8) {
                    if !paused && review.explanation != nil { warnings }
                    Text("Confidence depends on corner visibility, resolution and how much the result changes when a feed edge is excluded."
                        + (paused || review.prediction == nil ? "" : " It also accounts for how widely the model spreads its predictions."))
                    if !paused, let range = store.cardReview(for: card).interval {
                        Text(range.label + ". This is the narrowest range around the estimate containing at least 80% of the model’s probability. Actual grades can fall outside it.")
                    }
                }
                .foregroundStyle(AppColors.muted)
            }
            .font(.note)
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private var warnings: some View {
        ForEach(review.warnings.filter { $0 != review.advice }, id: \.self) { warning in
            Text(FeederReview.displayAdvice(card.currentEvidenceNote(warning))).font(.note).foregroundStyle(AppColors.warn)
        }
    }
}

// MARK: - Visual Centring Gauges

struct CardCenteringSectionView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card
    let inspectGeometry: CardInspectGeometry?
    let isMeasuring: Bool
    let onMeasure: () -> Void

    var body: some View {
        let holdReason = store.decisionHoldReason(for: card)
        let held = holdReason != nil
        let evidence = held ? nil : card.currentCentering
        let lrSplit = evidence.flatMap { CardLogic.parseCenteringSplit($0.leftRight) }
        let tbSplit = evidence.flatMap { CardLogic.parseCenteringSplit($0.topBottom) }
        // The gauges only show the split; the grade the centring allows is the server's.
        let gaugeTint: Color = {
            guard let g = Int(card.centringGrade), (1...10).contains(g) else { return AppColors.muted }
            return g >= 10 ? AppColors.goodFill : (g >= 9 ? AppColors.goldFill : AppColors.warnFill)
        }()

        SectionCard {
            HStack(alignment: .center) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Centring")
                        .font(.heading)
                    Text("Border widths measured on the front scan")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }
                Spacer()
                HStack(spacing: 6) {
                    if !held, let geom = inspectGeometry, geom.measured, let label = geom.methodDisplayLabel, geom.method != "classic" {
                        PillBadge(
                            text: label,
                            tone: .neutral,
                            systemImage: geom.method == "universal_frame" ? "square.dashed" : "checkmark.shield",
                            compact: true
                        )
                    }
                    if let worst = evidence?.worst {
                        PillBadge(
                            text: "\(worst)/\(100 - worst)",
                            tone: worst <= 55 ? .good : (worst <= 65 ? .neutral : .warn),
                            compact: true
                        )
                    }
                }
            }

            if lrSplit == nil && tbSplit == nil {
                HStack {
                    Text(holdReason.map(FeederReview.displayAdvice) ?? "No verified split is available. Check both faces and all eight corners. Review earlier runs in Measurement history.")
                        .font(.reading)
                        .foregroundStyle(AppColors.muted)
                    Spacer()
                    if !held && store.canMeasureCard(card) {
                        Button("Measure") {
                            onMeasure()
                        }
                        .buttonStyle(.tonal)
                        .controlSize(.small)
                        .disabled(isMeasuring || !store.connectionStatus.isOnline)
                    }
                }
            } else {
                VStack(spacing: 14) {
                    if let lr = lrSplit {
                        CenteringGaugeBar(
                            axisLabel: "Left / Right",
                            leadingTag: "L",
                            trailingTag: "R",
                            firstPercent: lr.0 * 100,
                            secondPercent: lr.1 * 100,
                            tint: gaugeTint
                        )
                    }
                    if let tb = tbSplit {
                        CenteringGaugeBar(
                            axisLabel: "Top / Bottom",
                            leadingTag: "T",
                            trailingTag: "B",
                            firstPercent: tb.0 * 100,
                            secondPercent: tb.1 * 100,
                            tint: gaugeTint
                        )
                    }
                }
            }

            Divider()
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "waveform.path.ecg")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .padding(.top, 2)
                let loupe = store.cornerLoupePresentation(for: card)
                let notes = (held || !loupe.measurementsAvailable) ? [] : [loupe.cornersSeenText, card.conditionNote.isEmpty ? nil : card.conditionNote]
                    .compactMap { $0 }
                Text(store.positionConflictIssue(for: card) != nil ? "Review feeder positions before using border measurements." :
                     held ? "Check both faces before using border measurements." :
                     notes.isEmpty ? "Physical border check from front scan" : "Scan notes: \(notes.joined(separator: " \u{00b7} "))")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
            }
        }
    }
}

private struct CenteringGaugeBar: View {
    let axisLabel: String
    let leadingTag: String
    let trailingTag: String
    let firstPercent: Double
    let secondPercent: Double
    /// Follows the centring grade the server allows. The bar shows the split and judges nothing.
    let tint: Color

    var body: some View {
        let clampedPos = min(0.95, max(0.05, firstPercent / 100.0))
        let firstRounded = CardInspectGeometry.roundHalfEven(firstPercent)
        let secondRounded = 100 - firstRounded

        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline) {
                Text(axisLabel)
                    .font(.note.weight(.semibold))
                    .foregroundStyle(AppColors.muted)
                Spacer()
                Text("\(firstRounded) / \(secondRounded)")
                    .font(.item.weight(.bold).monospacedDigit())
                    .foregroundStyle(AppColors.ink)
            }

            GeometryReader { proxy in
                let width = proxy.size.width
                let trackHeight: CGFloat = 10
                let indicatorX = width * clampedPos

                ZStack(alignment: .leading) {
                    // Full track
                    Capsule()
                        .fill(AppColors.chipBackground)
                        .frame(height: trackHeight)

                    // Center 50/50 hairline
                    Rectangle()
                        .fill(AppColors.hairlineStrong)
                        .frame(width: 1, height: 14)
                        .offset(x: width * 0.5)

                    // Measured indicator knob
                    Circle()
                        .fill(tint)
                        .frame(width: 16, height: 16)
                        .overlay {
                            Circle().strokeBorder(AppColors.panelBackground, lineWidth: 2)
                        }
                        .offset(x: max(0, min(width - 16, indicatorX - 8)))
                }
                .frame(height: 18)
            }
            .frame(height: 18)

            HStack {
                Text("\(leadingTag) \(firstRounded)%")
                    .font(.fine.monospacedDigit())
                    .foregroundStyle(AppColors.muted)
                Spacer()
                Text("\(trailingTag) \(secondRounded)%")
                    .font(.fine.monospacedDigit())
                    .foregroundStyle(AppColors.muted)
            }
        }
    }
}

// MARK: - AI Grade Section

/// What the AI grader makes of the card: the grade that it holds most likely, how likely it
/// holds each grade, and what sending the card in comes to by those likelihoods.
struct CardAIGradeSectionView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card

    var body: some View {
        let grading = store.aiGradingCardIds.contains(card.cardId)
        let noGrader = store.connectionStatus.isOnline && store.state.grader == nil
        let held = store.hasActiveMeasurementHold(for: card)
        let canGrade = store.connectionStatus.isOnline && !noGrader && !held && store.canRequestAIGrade(for: card)

        SectionCard {
            HStack(alignment: .top, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Image(systemName: "rosette")
                            .foregroundStyle(AppColors.accent)
                        Text("AI estimate")
                            .font(.heading)
                    }
                    Text("An estimate from your scans. PSA assigns its own grade after inspection.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                if grading {
                    ProgressView()
                        .controlSize(.small)
                }
                if !store.macReaderOnly {
                    Button(grading ? "Grading\u{2026}" : (card.hasAIGrade ? "Grade again" : "Grade this card")) {
                        Task { await store.aiGradeCard(card.cardId) }
                    }
                    .buttonStyle(.tonal)
                    .controlSize(.small)
                    .disabled(!canGrade || grading)
                }
            }

            if !held, let grade = card.aiGradeNumber {
                let probabilities = card.aiProbabilities
                let verified = card.supportedAIValue

                HStack(alignment: .center, spacing: 14) {
                    Text("\(grade)")
                        .font(.largeTitle.weight(.bold))
                        .monospacedDigit()
                        .foregroundStyle(AppColors.accent)
                        .frame(minWidth: 52)
                        .padding(.vertical, 6)
                        .padding(.horizontal, 8)
                        .background(AppColors.accentSoft, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    VStack(alignment: .leading, spacing: 3) {
                        Text("Most likely grade \(grade)")
                            .font(.item.weight(.semibold))
                        if let expected = card.aiExpectedGrade {
                            Text("Model average \(String(format: "%.2f", expected))")
                                .font(.note)
                                .foregroundStyle(AppColors.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        if let value = verified {
                            FlowLayout(spacing: 6) {
                                PillBadge(text: "\(percent(value.p8Plus)) an 8 or better", tone: .neutral, compact: true)
                                PillBadge(text: "\(percent(value.p9Plus)) a 9 or better", tone: .neutral, compact: true)
                            }
                        }
                    }
                    Spacer(minLength: 0)
                }
                .accessibilityElement(children: .combine)

                if probabilities.count == 10 {
                    AIGradeBars(probabilities: probabilities, likeliest: grade)
                }

                if card.modelAboveLimit {
                    NoticeBanner(text: "The model includes grades above the scan limit. Check the grade before estimating a gain.", tone: .warn)
                } else if let value = verified, let basis = card.modelPriceBasis {
                    NoticeBanner(
                        text: "The model’s hypothetical average gain is \(CollectorStyle.signedMoney(value.expectedNet)) after the \(CardLogic.formatMoney(value.fee)) fee "
                            + "against \(basis) of \(CardLogic.formatMoney(value.rawValue)). All possible grades have exact prices."
                            + " Estimated chance of profit is \(percent(value.pProfitable)).",
                        tone: .neutral,
                        systemImage: "function"
                    )
                } else if let coverage = card.exactModelCoverage, coverage < 1 {
                    NoticeBanner(text: "Exact prices cover \(percent(coverage)) of model outcomes. Check the missing prices before estimating a gain.", tone: .warn)
                } else if card.aiEV != nil {
                    NoticeBanner(text: "Check the fee, grades and prices before using this estimate.", tone: .warn)
                } else {
                    Text("Add raw and graded prices to estimate the gain after fees.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }

                if !card.aiModel.isEmpty {
                    Text("Graded by \(card.aiModel)")
                        .font(.fine)
                        .foregroundStyle(AppColors.muted)
                }
            } else if noGrader {
                Text("The AI grader is unavailable. You can inspect the scan and record your own grade.")
                    .font(.reading)
                    .foregroundStyle(AppColors.muted)
            } else {
                Text(card.frontFile.isEmpty
                     ? "The card has no scan of its front to grade."
                     : "No AI estimate yet. Request one when the grader is connected.")
                    .font(.reading)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func percent(_ share: Double) -> String {
        CardLogic.probabilityLabel(share)
    }
}

/// How likely the AI grader holds each grade from 1 to 10, as ten bars with the likeliest marked.
private struct AIGradeBars: View {
    let probabilities: [Double]
    let likeliest: Int

    private let barHeight: CGFloat = 76

    var body: some View {
        let tallest = max(probabilities.max() ?? 0, 0.0001)

        HStack(alignment: .bottom, spacing: 5) {
            ForEach(Array(probabilities.enumerated()), id: \.offset) { index, share in
                let grade = index + 1
                let isLikeliest = grade == likeliest
                VStack(spacing: 3) {
                    // (a share too small to read as a bar gets no figure)
                    Text(share >= 0.045 ? CardLogic.probabilityLabel(share) : " ")
                        .font(.fine.weight(.semibold).monospacedDigit())
                        .foregroundStyle(isLikeliest ? AppColors.accent : AppColors.muted)
                        .lineLimit(1)
                        .minimumScaleFactor(0.7)
                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                        .fill(isLikeliest
                            ? AppColors.accentFill
                            : (grade >= 9 ? AppColors.goldFill.opacity(0.78) : AppColors.hairlineStrong))
                        .frame(height: max(3, barHeight * share / tallest))
                    Text("\(grade)")
                        .font(.fine.weight(isLikeliest ? .bold : .medium).monospacedDigit())
                        .foregroundStyle(isLikeliest ? AppColors.accent : AppColors.muted)
                }
                .frame(maxWidth: .infinity)
            }
        }
        .frame(height: barHeight + 34, alignment: .bottom)
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("How likely each PSA grade is")
        .accessibilityValue(
            probabilities.enumerated()
                .filter { $0.element > 0 }
                .map { "PSA \($0.offset + 1): \(CardLogic.probabilityLabel($0.element))" }
                .joined(separator: ", ")
        )
    }
}

// MARK: - Value & ROI Ladder

struct CardValueLadderSectionView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card

    var body: some View {
        // Every row, its price, its net and its marks come from the server as they are.
        let positionIssue = store.activePositionConflictIssue(for: card)
        let sharedIssue = store.sharedImageIssue(for: card)
        let presentation = store.valueLadderPresentation(for: card)
        let paused = !presentation.showVerifiedEstimates
        let manualHeld = presentation.ownershipHeld && presentation.manualOnly
        let rows = presentation.rows
        let query = [card.year, card.brand, card.cardNumber.isEmpty ? nil : "#\(card.cardNumber)", card.player]
            .compactMap { ($0?.isEmpty == false) ? $0 : nil }
            .joined(separator: " ")

        SectionCard {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Price by grade")
                        .font(.heading)
                    Text(presentation.ownershipHeld ?
                         (presentation.manualOnly
                            ? (positionIssue != nil
                                ? "Manual prices only. Confirm feeder positions before relying on a grade or valuation."
                                : "Manual prices only. Confirm both faces before relying on a grade or valuation.")
                            : (positionIssue != nil
                                ? "Prices paused until feeder positions are confirmed. You can still record manual prices."
                                : "Prices paused until both faces are confirmed. You can still record manual prices.")) :
                         card.hasUnconfirmedPrice ? "Confirm the player and printing before using prices." :
                         !store.hasDecisionHold(for: card) && card.personalGradeScenario != nil ? "Your grade is hypothetical and excluded from submission estimates." :
                         paused ? (presentation.manualOnly ? "Manual prices only. Grading is paused." : "Guide prices only. Grading is paused.") :
                         "Hypothetical gain vs raw after \(CardLogic.formatMoney(store.state.settings.fee)) fee")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }
                Spacer()
            }

            if presentation.ownershipHeld, let personal = presentation.manualOwnerValue {
                Text("My own value (manual only): \(CardLogic.formatMoney(personal))")
                    .font(.note.weight(.medium))
                    .foregroundStyle(AppColors.muted)
            }

            if rows.isEmpty {
                Text(presentation.ownershipHeld ?
                     (positionIssue ?? sharedIssue ?? "Confirm both faces before using guide prices. Enter manual prices under Edit details if needed.") :
                     card.hasUnconfirmedPrice ? "Check the card identity and refresh the listing before using prices." :
                     "No prices for this card yet. Enter them under Edit details, or run Price in Tools.")
                    .font(.reading)
                    .foregroundStyle(AppColors.muted)
            } else {
                VStack(spacing: 6) {
                    ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                        valueLadderRow(row, paused: paused, manualHeld: manualHeld)
                    }
                }
            }

            if presentation.showVerifiedEstimates && card.reviewSummary == nil && !card.guideScenarioOnly {
                gradingVerdict(card)
            }

            if !query.isEmpty,
               let encoded = query.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed),
               let ebayURL = URL(string: "https://www.ebay.com/sch/i.html?LH_Sold=1&LH_Complete=1&_nkw=\(encoded)"),
               let psaURL = URL(string: "https://www.psacard.com/auctionprices/search?q=\(encoded)") {
                Divider()
                HStack(spacing: 14) {
                    Link(destination: ebayURL) {
                        Label("Sold on eBay", systemImage: "arrow.up.right.square")
                            .font(.note.weight(.medium))
                    }
                    Link(destination: psaURL) {
                        Label("PSA auction prices", systemImage: "chart.line.uptrend.xyaxis")
                            .font(.note.weight(.medium))
                    }
                    Spacer()
                }
                .foregroundStyle(AppColors.accent)
            }

            if !card.priceProduct.isEmpty && (!presentation.ownershipHeld || presentation.manualOnly) {
                Text(manualHeld
                     ? "Source: entered by hand (manual only)"
                     : "Source: \(card.priceProduct.replacingOccurrences(of: "price guide: ", with: ""))")
                    .font(.fine)
                    .foregroundStyle(AppColors.muted)
            }
        }
    }

    /// What the server concludes about grading this card, in its own figures.
    @ViewBuilder
    private func gradingVerdict(_ card: Card) -> some View {
        if card.meetsGradingTarget, let gain = card.submissionGainAmount {
            NoticeBanner(
                text: "Worth grading: \(CollectorStyle.signedMoney(gain)) after the fee"
                    + (card.judgedGrade.isEmpty ? "" : " at PSA \(card.judgedGrade)"),
                tone: .good
            )
        } else if card.meetsHigherTarget, let gain = card.longGainAmount {
            NoticeBanner(
                text: "Pays only in a top grade: \(CollectorStyle.signedMoney(gain)) after the fee"
                    + (card.longGrade.isEmpty ? "" : " at PSA \(card.longGrade)"),
                tone: .gold
            )
        } else if card.submissionGainAmount != nil && !card.gradingNote.isEmpty && card.ownGrade != "" {
            NoticeBanner(text: "Grading: \(card.gradingNote)", tone: .neutral)
        }
    }

    private func valueLadderRow(_ row: LadderRow, paused: Bool, manualHeld: Bool) -> some View {
        let source = paused ? nil : row.source(for: card)
        let above = paused ? false : row.aboveLimit(for: card)
        let highlight = !above && source != nil
        let price = row.isRaw ? card.rawQuoteAmount : CardLogic.amount(row.price).flatMap { $0.isFinite && $0 > 0 ? $0 : nil }
        let net = paused ? nil : row.scenarioGain(for: card)
        let amounts = Group {
            Text(price.map(CardLogic.formatMoney) ?? "\u{2014}")
                .font(.item.weight(.semibold).monospacedDigit())
                .foregroundStyle(above ? AppColors.muted : AppColors.ink)

            if let net {
                Text(CollectorStyle.signedMoney(net))
                    .font(.note.weight(highlight ? .bold : .semibold).monospacedDigit())
                    .foregroundStyle(above ? AppColors.muted : net >= 0 ? AppColors.good : AppColors.alert)
                    .frame(minWidth: 78, alignment: .trailing)
            } else {
                Text(manualHeld && price != nil ? "Manual only" : row.isRaw && price != nil ? "Baseline" : "\u{2014}")
                    .font(.fine.weight(.medium))
                    .foregroundStyle(AppColors.muted)
                    .frame(minWidth: 78, alignment: .trailing)
            }
        }

        return HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 4) {
                Text(row.label)
                    .font(.item.weight(highlight ? .bold : .semibold))
                    .foregroundStyle(above ? AppColors.muted : AppColors.ink)
                if let source {
                    PillBadge(text: source.title, tone: .accent, compact: true)
                } else if !paused && card.meetsHigherTarget && row.isLong && !above && !card.guideScenarioOnly {
                    PillBadge(text: "Long shot", tone: .neutral, compact: true)
                }
                if above {
                    PillBadge(text: "Above limit", tone: .neutral, compact: true)
                }
            }
            .layoutPriority(1)
            Spacer(minLength: 4)
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 10) { amounts }.fixedSize(horizontal: true, vertical: false)
                VStack(alignment: .trailing, spacing: 3) { amounts }
                    .lineLimit(1).minimumScaleFactor(0.7)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(
            highlight ? AppColors.accentSoft : AppColors.raisedBackground,
            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
        )
    }
}

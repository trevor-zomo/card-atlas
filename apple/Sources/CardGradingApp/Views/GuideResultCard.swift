import CardGradingKit
import SwiftUI

/// What the set lists on the device say of a photographed card: the card that fits best and how
/// far that can be trusted, what it sells for, whether the owner has it, and the other cards that
/// fit, for the owner to pick the right one.
struct GuideResultCard: View {
    @EnvironmentObject private var store: AppStore

    let match: GuideMatch
    /// The candidate that the owner picked; `nil` shows the first.
    @Binding var chosenId: String?
    var hasBackPhoto: Bool
    var isWaitingForBack: Bool
    var onClose: () -> Void
    var onAddBack: () -> Void
    var onCancelBack: () -> Void
    var onOpenCard: ((Card) -> Void)?

    private var chosen: GuideCandidate? {
        match.candidates.first { $0.id == chosenId } ?? match.candidates.first
    }

    /// The owner picked a card other than the answer: that is their word, not the photo's. (The
    /// same card in the other size is part of the answer.)
    private var pickedByOwner: Bool {
        guard let chosenId else { return false }
        return !match.answer.contains { $0.id == chosenId }
    }

    /// Whether the card that is shown can be spoken of as the card in hand: the photo says so
    /// (sure or likely), or the owner picked it. Otherwise it is one of several that fit.
    private var isFirm: Bool {
        pickedByOwner || match.confidence == .sure || match.confidence == .likely
    }

    var body: some View {
        if let chosen {
            let ownership = GuideMatcher.ownership(of: chosen, cards: store.keptCards, sets: store.state.sets)
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .center, spacing: 6) {
                    confidenceBadge
                    if isFirm { ownershipBadge(ownership) }
                    Spacer(minLength: 4)
                    Button(action: onClose) {
                        Image(systemName: "xmark.circle.fill")
                            .font(.title3)
                            .foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Close")
                }

                VStack(alignment: .leading, spacing: 3) {
                    Text(CardLogic.written(chosen.card.player))
                        .font(.headline)
                        .lineLimit(2)
                    Text("\(chosen.setTitle) \u{00b7} #\(chosen.card.number)")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    if !chosen.reasons.isEmpty {
                        Text(chosen.reasons.joined(separator: " \u{00b7} "))
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .lineLimit(2)
                    }
                }

                priceStrip(chosen.card)

                if !chosen.card.dearest.isEmpty, let amount = CardLogic.amount(chosen.card.dearest) {
                    Text("These are the prices of the cheapest variation. \(chosen.card.dearestName) sells for \(CollectorStyle.compactMoney(amount)) raw: look which one this is.")
                        .font(.caption)
                        .foregroundStyle(AppColors.gold)
                        .fixedSize(horizontal: false, vertical: true)
                }

                if let twin = twin(of: chosen) {
                    // the same card of the same year in the other size: always shown with it
                    VStack(alignment: .leading, spacing: 4) {
                        Text("The same card in the other size. A photo does not show which of the two this is:")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                        Button {
                            chosenId = twin.id
                        } label: {
                            candidateRow(twin)
                        }
                        .buttonStyle(.plain)
                    }
                }

                ownershipLine(ownership)

                if isWaitingForBack {
                    HStack(spacing: 8) {
                        Image(systemName: "arrow.triangle.2.circlepath.camera")
                            .foregroundStyle(AppColors.info)
                        Text("Turn the card over and photograph its back.")
                            .font(.callout.weight(.medium))
                        Spacer(minLength: 4)
                        Button("Cancel", action: onCancelBack)
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                    }
                } else if !match.note.isEmpty && !pickedByOwner && !(match.confidence == .sure && chosen.sizeTwin) {
                    // (a sure answer in two sizes has said so above)
                    Text(match.note)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                let others = match.candidates.filter { $0.id != chosen.id && $0.id != twin(of: chosen)?.id }
                if !others.isEmpty {
                    otherCandidates(others)
                }

                if !hasBackPhoto && !isWaitingForBack && match.confidence != .sure {
                    Button(action: onAddBack) {
                        Label("Add a photo of the back", systemImage: "arrow.triangle.2.circlepath.camera")
                            .font(.subheadline.weight(.semibold))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 3)
                    }
                    .buttonStyle(.bordered)
                    .tint(AppColors.info)
                }
            }
        }
    }

    // MARK: - Pieces

    private var confidenceBadge: some View {
        Group {
            if pickedByOwner {
                PillBadge(text: "YOUR PICK", tone: .info, systemImage: "hand.tap.fill", solid: true)
            } else {
                switch match.confidence {
                case .sure:
                    PillBadge(text: "SURE", tone: .good, systemImage: "checkmark.seal.fill", solid: true)
                case .likely:
                    PillBadge(text: "LIKELY", tone: .info, systemImage: "questionmark.circle.fill", solid: true)
                case .unsure, .none:
                    let sets = Set(match.candidates.map(\.setId)).count
                    PillBadge(
                        text: match.candidates.count == 1 ? "COULD BE" : "\(sets) SETS FIT",
                        tone: .warn,
                        systemImage: "rectangle.stack",
                        solid: true
                    )
                }
            }
        }
    }

    @ViewBuilder
    private func ownershipBadge(_ ownership: GuideOwnership) -> some View {
        switch ownership {
        case .owned(let count, _):
            PillBadge(text: count == 1 ? "YOU HAVE IT" : "YOU HAVE \(count)", tone: .good, systemImage: "checkmark")
        case .missing:
            PillBadge(text: "MISSING", tone: .gold, systemImage: "star.fill")
        case .notInLibrary:
            EmptyView()
        }
    }

    @ViewBuilder
    private func ownershipLine(_ ownership: GuideOwnership) -> some View {
        // of a card that is only one of several that fit, nothing is said as if it were the card in hand
        let unsure = !isFirm
        switch ownership {
        case .owned(let count, let bestCardId):
            HStack(spacing: 8) {
                Text((unsure ? "If it is this one, you" : "You")
                     + (count == 1 ? " have this card." : " have \(count) copies of this card."))
                    .font(isFirm ? .callout.weight(.medium) : .caption)
                    .foregroundStyle(isFirm ? Color.primary : Color.secondary)
                Spacer(minLength: 4)
                if let onOpenCard, let card = store.card(withId: bestCardId) {
                    Button(count == 1 ? "Open it" : "Open the best") { onOpenCard(card) }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                }
            }
        case .missing(let setTitle):
            if isFirm {
                NoticeBanner(
                    text: "On your missing list for \(setTitle).",
                    tone: .gold,
                    systemImage: "star.fill"
                )
            } else {
                Text("If it is this one, it is on your missing list for \(setTitle).")
                    .font(.caption)
                    .foregroundStyle(AppColors.gold)
            }
        case .notInLibrary:
            Text(store.state.cards.isEmpty
                ? "Your library is not on this device, so it cannot say whether you have this card."
                : (unsure
                    ? "If it is this one, it is not in your library, and on none of your missing lists."
                    : "Not in your library, and on none of your missing lists."))
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    private func priceStrip(_ card: GuideCard) -> some View {
        HStack(spacing: 6) {
            priceCell("Raw", card.ungraded)
            priceCell("PSA 8", card.psa8)
            priceCell("PSA 9", card.psa9)
            priceCell("PSA 10", card.psa10)
        }
    }

    private func priceCell(_ title: String, _ money: String) -> some View {
        let amount = CardLogic.amount(money)
        return VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(.secondary)
            Text(amount.map(CollectorStyle.compactMoney) ?? "\u{2014}")
                .font(.system(.subheadline, design: .rounded).weight(.bold).monospacedDigit())
                .foregroundStyle(amount == nil ? Color.secondary : Color.primary)
                .lineLimit(1)
                .minimumScaleFactor(0.7)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(AppColors.hairline, lineWidth: 0.75)
        }
    }

    /// The prices of a card in one line: "$1.07 raw, PSA 9 $31".
    private func priceLine(_ card: GuideCard) -> String {
        let parts: [String] = [
            CardLogic.amount(card.ungraded).map { "\(CollectorStyle.compactMoney($0)) raw" },
            CardLogic.amount(card.psa8).map { "PSA 8 \(CollectorStyle.compactMoney($0))" },
            CardLogic.amount(card.psa9).map { "PSA 9 \(CollectorStyle.compactMoney($0))" },
            CardLogic.amount(card.psa10).map { "PSA 10 \(CollectorStyle.compactMoney($0))" },
        ].compactMap { $0 }
        return parts.isEmpty ? "no prices" : parts.joined(separator: ", ")
    }

    /// The same card in the other size, when the lists have the set in two sizes.
    private func twin(of candidate: GuideCandidate) -> GuideCandidate? {
        guard candidate.sizeTwin else { return nil }
        let number = GuideSet.numberKey(candidate.card.number)
        return match.candidates.first {
            $0.sizeTwin && $0.id != candidate.id && $0.year == candidate.year
                && GuideSet.numberKey($0.card.number) == number
        }
    }

    private func otherCandidates(_ others: [GuideCandidate]) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(match.confidence == .sure && !pickedByOwner ? "Other cards of this name" : "Or one of these: tap the right one")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)

            ScrollView {
                VStack(spacing: 4) {
                    ForEach(others) { candidate in
                        Button {
                            chosenId = candidate.id
                        } label: {
                            candidateRow(candidate)
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            .frame(maxHeight: min(CGFloat(others.count) * 42, 132))
        }
    }

    private func candidateRow(_ candidate: GuideCandidate) -> some View {
        let ownership = GuideMatcher.ownership(of: candidate, cards: store.keptCards, sets: store.state.sets)
        return HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                Text("\(candidate.setTitle) #\(candidate.card.number)")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                Text(CardLogic.written(candidate.card.player) + " \u{00b7} " + priceLine(candidate.card))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            Spacer(minLength: 4)
            switch ownership {
            case .owned:
                PillBadge(text: "have", tone: .good, compact: true)
            case .missing:
                PillBadge(text: "missing", tone: .gold, compact: true)
            case .notInLibrary:
                EmptyView()
            }
            Image(systemName: "chevron.right")
                .font(.caption2.weight(.bold))
                .foregroundStyle(.tertiary)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 9, style: .continuous))
        .contentShape(Rectangle())
    }
}

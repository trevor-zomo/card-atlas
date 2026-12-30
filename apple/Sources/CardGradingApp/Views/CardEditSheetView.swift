import CardGradingKit
import SwiftUI

// MARK: - Quick 1–10 PSA Grade Strip

struct CardQuickGradeSectionView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card
    let onSaveGrade: (String) -> Void

    var body: some View {
        let live = store.card(withId: card.cardId) ?? card
        let sharedIssue = store.sharedImageIssue(for: live) ?? store.sharedImageIssue(for: card)
        let held = live.hasPositionConflict || live.hasGradingConflict
            || live.gradeReview?.action == "verify" || sharedIssue != nil
        let canClear = !live.ownGrade.isEmpty && !live.hasPositionConflict && store.connectionStatus.isOnline
        SectionCard(padding: 16) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("My own grade")
                        .font(.heading)
                    Text(held ? (sharedIssue ?? live.gradingIssue ?? live.positionIssue ?? "Check the scan pair before setting a grade.") :
                         live.aiGradingPaused ? "Your grade is a personal record. Automatic grading stays paused." :
                         "Your grade takes priority in the value comparison. Clear it to use the estimate again.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }
                Spacer()
                if !live.ownGrade.isEmpty {
                    Button("Clear") {
                        onSaveGrade("")
                    }
                    .buttonStyle(.tonal)
                    .controlSize(.mini)
                    .disabled(!canClear)
                }
            }

            #if os(iOS)
            let columns = 5
            #else
            let columns = 10
            #endif
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 6), count: columns), spacing: 6) {
                ForEach(1 ... 10, id: \.self) { g in
                    let str = String(g)
                    let active = live.ownGrade == str
                    Button {
                        onSaveGrade(active ? "" : str)
                    } label: {
                        Text(str)
                            .font(.item.weight(active ? .bold : .semibold).monospacedDigit())
                            .frame(maxWidth: .infinity)
                            .frame(minHeight: 42)
                            .lineLimit(1)
                            .minimumScaleFactor(0.75)
                            .background(
                                active ? AppColors.accentFill : AppColors.chipBackground,
                                in: RoundedRectangle(cornerRadius: 9, style: .continuous)
                            )
                            .foregroundStyle(active ? Color.white : AppColors.ink)
                            .contentShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("My grade \(g)")
                    .accessibilityAddTraits(active ? .isSelected : [])
                    .disabled(!store.connectionStatus.isOnline || held)
                }
            }
        }
    }
}

// MARK: - Edit Details Sheet

struct EditCardDetailsSheet: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    @State private var draft: CardEditDraft
    @State private var saveProblem: String?
    @State private var conflict: Card?
    @State private var review: IdentityItem?
    @State private var isSaving = false

    init(card: Card) {
        _draft = State(initialValue: CardEditDraft(card))
    }

    private var card: Card { draft.card }
    private var liveCard: Card? { store.card(withId: card.id) }
    private var sharedIssue: String? {
        liveCard.flatMap { store.sharedImageIssue(for: $0) } ?? store.sharedImageIssue(for: card)
    }
    private var holdWarning: String? {
        store.cardEditWarning(for: card.id, displayedCard: card)
    }
    private var pair: IdentityItem? {
        guard sharedIssue == nil, liveCard?.hasPositionConflict != true, !card.hasPositionConflict else { return nil }
        return store.state.identityQueue?.items.first {
            $0.cardID == card.id && $0.checkPair == true && $0.sharedImage != true && $0.pageDispute != true
        }
    }
    private var currentDiff: [String: String] {
        Dictionary(uniqueKeysWithValues: draft.edits.map { ($0.id, $0.draft) })
    }
    private var editBlockedReason: String? {
        let diff = currentDiff
        guard !diff.isEmpty else { return nil }
        if pair != nil && draft.needsPairReview && sharedIssue == nil { return nil }
        return store.cardEditBlockReason(for: card.cardId, changes: diff, displayedCard: card)
    }
    private var cardVersionChanged: Bool {
        guard let shown = card.editVersion, !shown.isEmpty,
              let latest = liveCard?.editVersion, !latest.isEmpty else { return false }
        return latest != shown
    }

    var body: some View {
        NavigationStack {
            if let conflict {
                compareChanges(with: conflict)
            } else {
                editor
            }
        }
        .interactiveDismissDisabled(isSaving)
        .sheet(item: $review) { item in
            IdentityReviewView(cardID: item.cardID, draft: draft) { fields in
                var latest = store.card(withId: card.id) ?? card
                if !store.connectionStatus.isOnline || pair != nil {
                    // The write succeeded but the snapshot still needs to catch up.
                    // Retain its old version so a further edit must pass conflict checking.
                    latest.year = fields.year
                    latest.brand = fields.brand
                    latest.cardNumber = fields.number
                    latest.player = fields.player
                }
                conflict = draft.confirmed(latest) ? latest : nil
                saveProblem = nil
            }
        }
        .onChange(of: store.collectionSource) { _, _ in dismiss() }
        #if os(macOS)
        .frame(minWidth: 500, idealWidth: 560, minHeight: 560, idealHeight: 680)
        #endif
    }

    private var editor: some View {
        Form {
            if let holdWarning {
                Section {
                    NoticeBanner(text: holdWarning, tone: .warn)
                    if sharedIssue != nil {
                        Text("Identity confirmation is paused until separate images are restored. Notes, protection, miscut flags and manual prices can still be saved.")
                            .font(.note).foregroundStyle(AppColors.muted)
                    }
                }
            } else if let pair {
                Section {
                    Text("The front and back may belong to different cards. Check both before saving the identity.")
                    Button("Review both scans") { review = pair }.disabled(!store.connectionStatus.isOnline)
                }
            }
            if cardVersionChanged {
                Section {
                    NoticeBanner(text: "This card updated while you were editing. Saving will compare your changes against the latest version.", tone: .neutral)
                }
            }
            Section("What the card is") {
                TextField("Player", text: $draft.values.player)
                TextField("Year", text: $draft.values.year)
                TextField("Card number", text: $draft.values.cardNumber)
                TextField("Maker", text: $draft.values.brand)
                TextField("Team", text: $draft.values.team)
                TextField("Position", text: $draft.values.playerPosition)
                Picker("Scan", selection: $draft.values.status) {
                    Text("OK").tag("ok")
                    Text("Needs a look").tag("needs_review")
                }
            }

            Section("Prices ($)") {
                priceRow("Ungraded", text: $draft.values.priceUngraded)
                priceRow("PSA 1", text: $draft.values.pricePsa1)
                priceRow("PSA 2", text: $draft.values.pricePsa2)
                priceRow("PSA 3", text: $draft.values.pricePsa3)
                priceRow("PSA 4", text: $draft.values.pricePsa4)
                priceRow("PSA 5", text: $draft.values.pricePsa5)
                priceRow("PSA 6", text: $draft.values.pricePsa6)
                priceRow("PSA 7", text: $draft.values.pricePsa7)
                priceRow("PSA 8", text: $draft.values.pricePsa8)
                priceRow("PSA 9", text: $draft.values.pricePsa9)
                priceRow("PSA 10", text: $draft.values.pricePsa10)
                priceRow("My own value", text: $draft.values.value)
            }

            Section("Labels and notes") {
                HStack {
                    TextField("Rarity", text: $draft.values.rarity)
                    Menu {
                        ForEach(store.availableRarities, id: \.self) { option in
                            Button(option) { draft.values.rarity = option }
                        }
                    } label: {
                        Image(systemName: "chevron.down.circle")
                            .foregroundStyle(AppColors.muted)
                    }
                }

                HStack {
                    TextField("Category", text: $draft.values.category)
                    Menu {
                        ForEach(store.availableCategories, id: \.self) { option in
                            Button(option) { draft.values.category = option }
                        }
                    } label: {
                        Image(systemName: "chevron.down.circle")
                            .foregroundStyle(AppColors.muted)
                    }
                }

                Picker("Physical cut", selection: $draft.values.miscut) {
                    Text("No miscut flagged").tag("")
                    Text("Possible miscut").tag("review")
                    Text("Miscut · error card").tag("marked")
                }

                Picker("Image protection", selection: $draft.values.protection) {
                    Text("Loose card").tag("")
                    Text("Sleeve or holder").tag("manual")
                    if card.protection == "detected" {
                        Text("Sleeve or holder detected").tag("detected")
                    }
                }
                Text("Marking a card as protected clears automatic grades. Choose Loose card only for images without plastic.")
                    .font(.note).foregroundStyle(AppColors.muted)

                TextField("Notes", text: $draft.values.note, axis: .vertical)
                    .lineLimit(3 ... 6)
            }
        }
        #if os(macOS)
        .formStyle(.grouped)
        #endif
        .navigationTitle("Edit details")
        .safeAreaInset(edge: .top, spacing: 0) {
            if let saveProblem {
                NoticeBanner(text: saveProblem, tone: .alert)
                    .padding(.horizontal, 16).padding(.vertical, 8)
            }
        }
        .disabled(isSaving)
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .toolbar {
            ToolbarItem(placement: .cancellationAction) {
                Button("Cancel") { dismiss() }.disabled(isSaving)
            }
            ToolbarItem(placement: .confirmationAction) {
                Button(isSaving ? "Saving…" : pair != nil && draft.needsPairReview ? "Review scans" : "Save") {
                    Task { await saveChanges() }
                }
                .disabled(isSaving || !store.connectionStatus.isOnline || editBlockedReason != nil)
            }
        }
    }

    private func priceRow(_ label: String, text: Binding<String>) -> some View {
        HStack {
            Text(label)
            Spacer()
            TextField("0.00", text: text)
                .multilineTextAlignment(.trailing)
                #if os(iOS)
                .keyboardType(.decimalPad)
                #endif
                .frame(maxWidth: 140)
        }
    }

    private func compareChanges(with current: Card) -> some View {
        let block = store.cardEditBlockReason(for: current.id, changes: currentDiff, displayedCard: current)
        return ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text("This card changed while you were editing.").font(.heading)
                Text(CardLogic.displayTitle(current) + " · " + current.cardId)
                    .font(.reading).foregroundStyle(AppColors.muted)
                if let holdWarning = store.cardEditWarning(for: current.id, displayedCard: current) {
                    NoticeBanner(text: holdWarning, tone: .warn)
                }
                if let saveProblem { NoticeBanner(text: saveProblem, tone: .alert) }
                else if let block { NoticeBanner(text: block, tone: .alert) }
                ForEach(draft.edits) { edit in
                    SectionCard(spacing: 8) {
                        Text(edit.label).font(.heading)
                        LabeledContent("Saved", value: edit.display(current[keyPath: edit.path]))
                        LabeledContent("Your draft", value: edit.display(edit.draft))
                    }
                }
                Button(isSaving ? "Saving…" : "Apply my edits") {
                    Task { await saveChanges(comparing: current) }
                }.buttonStyle(.primary).disabled(!store.connectionStatus.isOnline || block != nil)
                Button("Keep saved values") { dismiss() }.buttonStyle(.tonal)
            }.padding(16)
        }
        .background(AppColors.pageBackground).navigationTitle("Compare changes")
        .toolbar {
            ToolbarItem(placement: .cancellationAction) {
                Button("Back to draft") { conflict = nil; saveProblem = nil }.disabled(isSaving)
            }
        }
        .disabled(isSaving)
    }

    private func saveChanges(comparing latest: Card? = nil) async {
        guard !isSaving else { return }
        let diff = currentDiff
        guard !diff.isEmpty else {
            dismiss()
            return
        }
        if let pair, draft.needsPairReview, sharedIssue == nil {
            review = pair
            return
        }
        let shown = latest ?? card
        if let block = store.cardEditBlockReason(for: card.cardId, changes: diff, displayedCard: shown) {
            saveProblem = block
            return
        }
        saveProblem = nil
        isSaving = true
        let version = shown.editVersion
        let ok = await store.updateCard(card.cardId, changes: diff, version: version)
        isSaving = false
        if ok {
            if store.toastUndoID == nil { store.showToast("Card details saved") }
            dismiss()
        } else if let updated = store.card(withId: card.id),
                  store.cardEditBlockReason(for: card.cardId, changes: diff, displayedCard: updated) == nil,
                  let version, let newer = updated.editVersion,
                  newer != version, store.connectionStatus.isOnline {
            conflict = updated
        } else {
            saveProblem = store.toastMessage ?? "Couldn’t save this card. Check your connection and try again."
        }
    }
}

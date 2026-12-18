import CardGradingKit
import SwiftUI

// MARK: - Quick 1–10 PSA Grade Strip

struct CardQuickGradeSectionView: View {
    @EnvironmentObject private var store: AppStore

    let card: Card
    let onSaveGrade: (String) -> Void

    var body: some View {
        SectionCard(padding: 16) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("My own grade")
                        .font(.heading)
                    Text("Your grade takes priority in the value comparison. Clear it to use the estimate again.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }
                Spacer()
                if !card.ownGrade.isEmpty {
                    Button("Clear") {
                        onSaveGrade("")
                    }
                    .buttonStyle(.tonal)
                    .controlSize(.mini)
                    .disabled(!store.connectionStatus.isOnline)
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
                    let active = card.ownGrade == str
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
                    .disabled(!store.connectionStatus.isOnline)
                }
            }
        }
    }
}

// MARK: - Edit Details Sheet

struct EditCardDetailsSheet: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    // A refresh can replace the parent's Card while this editor is open. Compare and save
    // against the exact version used to populate the form, including all price fields.
    @State private var card: Card
    @State private var saveProblem: String?
    @State private var conflict: Card?

    @State private var player: String
    @State private var year: String
    @State private var cardNumber: String
    @State private var brand: String
    @State private var team: String
    @State private var playerPosition: String
    @State private var status: String
    @State private var note: String
    @State private var priceUngraded: String
    @State private var pricePsa6: String
    @State private var pricePsa7: String
    @State private var pricePsa8: String
    @State private var pricePsa9: String
    @State private var pricePsa10: String
    @State private var value: String
    @State private var rarity: String
    @State private var category: String
    @State private var isSaving: Bool = false

    init(card: Card) {
        _card = State(initialValue: card)
        _player = State(initialValue: card.player)
        _year = State(initialValue: card.year)
        _cardNumber = State(initialValue: card.cardNumber)
        _brand = State(initialValue: card.brand)
        _team = State(initialValue: card.team)
        _playerPosition = State(initialValue: card.playerPosition)
        _status = State(initialValue: card.status.isEmpty ? "ok" : card.status)
        _note = State(initialValue: card.note)
        _priceUngraded = State(initialValue: card.priceUngraded)
        _pricePsa6 = State(initialValue: card.pricePsa6)
        _pricePsa7 = State(initialValue: card.pricePsa7)
        _pricePsa8 = State(initialValue: card.pricePsa8)
        _pricePsa9 = State(initialValue: card.pricePsa9)
        _pricePsa10 = State(initialValue: card.pricePsa10)
        _value = State(initialValue: card.value)
        _rarity = State(initialValue: card.rarity)
        _category = State(initialValue: card.category)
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
        .onChange(of: store.collectionSource) { _, _ in dismiss() }
        #if os(macOS)
        .frame(minWidth: 500, idealWidth: 560, minHeight: 560, idealHeight: 680)
        #endif
    }

    private var editor: some View {
        Form {
            Section("What the card is") {
                TextField("Player", text: $player)
                TextField("Year", text: $year)
                TextField("Card number", text: $cardNumber)
                TextField("Maker", text: $brand)
                TextField("Team", text: $team)
                TextField("Position", text: $playerPosition)
                Picker("Scan", selection: $status) {
                    Text("OK").tag("ok")
                    Text("Needs a look").tag("needs_review")
                }
            }

            Section("Prices ($)") {
                priceRow("Ungraded", text: $priceUngraded)
                priceRow("PSA 6", text: $pricePsa6)
                priceRow("PSA 7", text: $pricePsa7)
                priceRow("PSA 8", text: $pricePsa8)
                priceRow("PSA 9", text: $pricePsa9)
                priceRow("PSA 10", text: $pricePsa10)
                priceRow("My own value", text: $value)
            }

            Section("Labels and notes") {
                HStack {
                    TextField("Rarity", text: $rarity)
                    Menu {
                        ForEach(store.availableRarities, id: \.self) { option in
                            Button(option) { rarity = option }
                        }
                    } label: {
                        Image(systemName: "chevron.down.circle")
                            .foregroundStyle(AppColors.muted)
                    }
                }

                HStack {
                    TextField("Category", text: $category)
                    Menu {
                        ForEach(store.availableCategories, id: \.self) { option in
                            Button(option) { category = option }
                        }
                    } label: {
                        Image(systemName: "chevron.down.circle")
                            .foregroundStyle(AppColors.muted)
                    }
                }

                TextField("Notes", text: $note, axis: .vertical)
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
                Button(isSaving ? "Saving..." : "Save") {
                    Task { await saveChanges() }
                }
                .disabled(isSaving || !store.connectionStatus.isOnline)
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

    private struct Edit: Identifiable {
        let id, label, draft: String
        let path: KeyPath<Card, String>

        func display(_ text: String) -> String {
            if text.isEmpty { return "—" }
            if id.hasPrefix("price_") || id == "value", let amount = Double(text) { return CardLogic.formatMoney(amount) }
            if ["player", "team", "brand"].contains(id) { return CardLogic.nice(text) }
            return text
        }
    }

    // Always compute the patch relative to the card that populated the form. Retrying
    // with a newer version must never write over fields the collector didn't touch.
    private var edits: [Edit] {
        let fields: [(String, String, String, KeyPath<Card, String>)] = [
            ("player", "Player", player, \.player),
            ("year", "Year", year, \.year),
            ("card_number", "Card number", cardNumber, \.cardNumber),
            ("brand", "Maker", brand, \.brand),
            ("team", "Team", team, \.team),
            ("player_position", "Position", playerPosition, \.playerPosition),
            ("status", "Scan", status, \.status),
            ("note", "Notes", note, \.note),
            ("price_ungraded", "Ungraded", priceUngraded, \.priceUngraded),
            ("price_psa6", "PSA 6", pricePsa6, \.pricePsa6),
            ("price_psa7", "PSA 7", pricePsa7, \.pricePsa7),
            ("price_psa8", "PSA 8", pricePsa8, \.pricePsa8),
            ("price_psa9", "PSA 9", pricePsa9, \.pricePsa9),
            ("price_psa10", "PSA 10", pricePsa10, \.pricePsa10),
            ("value", "My own value", value, \.value),
            ("rarity", "Rarity", rarity, \.rarity),
            ("category", "Category", category, \.category),
        ]
        return fields.compactMap { key, label, text, path in
            let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
            let original = key == "status" && card.status.isEmpty ? "ok" : card[keyPath: path]
            return trimmed == original ? nil : Edit(id: key, label: label, draft: trimmed, path: path)
        }
    }

    private func compareChanges(with current: Card) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text("This card changed while you were editing.").font(.heading)
                Text(CardLogic.displayTitle(current) + " · " + current.cardId)
                    .font(.reading).foregroundStyle(AppColors.muted)
                if let saveProblem { NoticeBanner(text: saveProblem, tone: .alert) }
                ForEach(edits) { edit in
                    SectionCard(spacing: 8) {
                        Text(edit.label).font(.heading)
                        LabeledContent("Saved", value: edit.display(current[keyPath: edit.path]))
                        LabeledContent("Your draft", value: edit.display(edit.draft))
                    }
                }
                Button(isSaving ? "Saving…" : "Apply my edits") {
                    Task { await saveChanges(comparing: current) }
                }.buttonStyle(.primary).disabled(!store.connectionStatus.isOnline)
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
        let diff = Dictionary(uniqueKeysWithValues: edits.map { ($0.id, $0.draft) })
        guard !diff.isEmpty else {
            dismiss()
            return
        }
        saveProblem = nil
        isSaving = true
        let version = (latest ?? card).editVersion
        let ok = await store.updateCard(card.cardId, changes: diff, version: version)
        isSaving = false
        if ok {
            if store.toastUndoID == nil { store.showToast("Card details saved") }
            dismiss()
        } else if let updated = store.card(withId: card.id), let version, let newer = updated.editVersion,
                  newer != version, store.connectionStatus.isOnline {
            conflict = updated
        } else {
            saveProblem = store.toastMessage ?? "Couldn’t save this card. Check your connection and try again."
        }
    }
}

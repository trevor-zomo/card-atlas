import CardGradingKit
import SwiftUI

struct CaptureIssuesView: View {
    let issues: [CaptureIssue]
    var body: some View {
        ForEach(Array(issues.enumerated()), id: \.offset) { _, issue in
            HStack(alignment: .top, spacing: 9) {
                Image(systemName: "exclamationmark.triangle").foregroundStyle(AppColors.accent)
                VStack(alignment: .leading, spacing: 3) {
                    Text([CardLogic.nice(issue.side), issue.title].filter { !$0.isEmpty }.joined(separator: " · "))
                        .font(.item.weight(.semibold))
                    Text(FeederReview.displayAdvice(issue.advice)).font(.reading).foregroundStyle(AppColors.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }
}

struct LoadReviewButton: View {
    @EnvironmentObject private var store: AppStore
    let review: LoadReview
    var guided = false
    @State private var presented = false

    var body: some View {
        Button("Review scans") { presented = true }
            .buttonStyle(.primary).disabled(!store.connectionStatus.isOnline)
            .onAppear {
                if guided || (store.selectedTab == .scan && store.state.rescanSession?.current == nil) {
                    presented = true
                }
            }
            .sheet(isPresented: $presented) { LoadReviewSheet(review: review) }
    }
}

private struct LoadReviewSheet: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    let review: LoadReview
    @State private var error: String?
    @State private var saving = false

    var body: some View {
        VStack(spacing: 0) {
            CollectionHeader(title: "Check scans", closeTitle: "Later", saving: saving)
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 14) {
                    Text("\(review.items.count) of \(Activity.cards(review.total)) flagged").font(.heading)
                    Text("This load is paused. Check the positions below against your stack.")
                    Text(store.jobs.scan?.kind == "scan" ? "If you stop, look for the pages in Saved scans. Process those files without reloading the feeder." :
                         "If you stop, your original files stay in place.")
                        .foregroundStyle(AppColors.muted)
                    ForEach(review.items) { item in
                        SectionCard(padding: 14) {
                            Text("Card \(item.index)").font(.heading)
                            CaptureIssuesView(issues: item.issues)
                        }
                    }
                }.font(.reading).padding(16)
            }
            if let error { NoticeBanner(text: error, tone: .alert).padding(.horizontal) }
            FlowLayout(spacing: 10) {
                Button("Stop before adding") { decide(false) }.buttonStyle(.tonal)
                Button("Add \(Activity.cards(review.total))") { decide(true) }.buttonStyle(.primary)
            }.padding(16).disabled(saving || !store.connectionStatus.isOnline)
        }
        .background(AppColors.pageBackground)
        .interactiveDismissDisabled(saving)
        .onChange(of: store.jobs.scan?.qualityReview?.id) { _, id in if review.id != id { dismiss() } }
        #if os(macOS)
        .frame(minWidth: 480, idealWidth: 560, minHeight: 430, idealHeight: 620)
        #endif
    }

    private func decide(_ keep: Bool) {
        guard !saving else { return }
        saving = true
        Task {
            defer { saving = false }
            do { try await store.decideLoad(review, keep: keep); dismiss() }
            catch { self.error = error.localizedDescription }
        }
    }
}

/// Present the exact destination that this tap would approve. A later library
/// or preparation change invalidates the button as well as the original draft.
struct CaptureConflictNotice: View {
    @EnvironmentObject private var store: AppStore
    @Binding var draft: CaptureDraft

    var body: some View {
        if let conflict = store.captureConflict(draft) {
            Text(conflict).font(.note).foregroundStyle(AppColors.warn)
                .fixedSize(horizontal: false, vertical: true)
            if let update = store.updatedCaptureDraft(for: draft) {
                let original = draft
                let action = update.target.map { "Confirm rescan for \($0.cardID)" }
                    ?? "Use \(update.destination?.label ?? "this device")"
                Button(action) {
                    guard draft == original, store.captureConflict(update) == nil else { return }
                    draft = update
                }.buttonStyle(.tonal)
            }
        }
    }
}

/// No preselected answer. Each new selection owns its own choice.
struct ImageHandlingPicker: View {
    @Binding var selection: ImageHandling?
    var group = false
    var secondLook = false

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(group ? "What do all these images show?" : "What do these images show?").font(.item.weight(.semibold))
            option(.loose, "Loose paper, no plastic")
            option(.protectedOrUnsure, "Sleeve, holder or unsure")
            if group {
                Text("Add loose and protected cards in separate groups.")
                    .font(.note).foregroundStyle(AppColors.muted)
            }
            if selection == .protectedOrUnsure && secondLook {
                Text("Protected images can’t be used for a rescan. Turn off Second look or cancel the rescan and add them separately.")
                    .font(.note).foregroundStyle(AppColors.warn)
            } else if selection == .protectedOrUnsure {
                Text("Keep the full images for identification and prices. Automatic grading stays paused.")
                    .font(.note).foregroundStyle(AppColors.muted)
            } else {
                Text("Choose loose paper only if you can see the paper itself without plastic. If you can’t tell, choose Sleeve, holder or unsure to pause automatic grading.")
                    .font(.note).foregroundStyle(AppColors.muted)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private func option(_ choice: ImageHandling, _ title: String) -> some View {
        Button {
            selection = choice
        } label: {
            HStack(spacing: 9) {
                Image(systemName: selection == choice ? "checkmark.circle.fill" : "circle")
                    .foregroundStyle(selection == choice ? AppColors.accent : AppColors.muted)
                    .accessibilityHidden(true)
                Text(title).font(.reading).multilineTextAlignment(.leading)
            }
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selection == choice ? .isSelected : [])
    }
}

/// Keep the replacement local until the collector checks this exact image and destination.
struct ReplacementHandlingView: View {
    let photo: Data
    let title: String
    let action: String
    let protectedReason: String?
    var looseReason: String?
    let accept: (ImageHandling) -> Void
    let cancel: () -> Void
    @State private var handling: ImageHandling?

    private var reason: String? {
        guard let handling else { return nil }
        return handling.protects ? protectedReason : looseReason
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(title).font(.heading)
            if let image = PlatformImage(data: photo) {
                #if os(macOS)
                Image(nsImage: image).resizable().scaledToFit().frame(height: 185)
                #else
                Image(uiImage: image).resizable().scaledToFit().frame(height: 185)
                #endif
                ImageHandlingPicker(selection: $handling)
                if let reason { NoticeBanner(text: reason, tone: .warn) }
                Button(action) {
                    guard let handling, reason == nil else { return }
                    accept(handling)
                }.buttonStyle(.primary).disabled(handling == nil || reason != nil)
            } else {
                Text("This photo couldn’t be displayed. Choose another image.").foregroundStyle(AppColors.warn)
            }
            Button("Cancel replacement", action: cancel).buttonStyle(.tonal)
        }
    }
}

/// A suspended add still belongs to its original view. Swiping down always returns to its unsaved photos.
@MainActor
final class PhotoCheckController: ObservableObject {
    struct Prompt: Identifiable {
        let id = UUID()
        let cards: [CapturedCard]
        let handling: ImageHandling
        let advice: CaptureAdvice
        let secondLook: Bool
        let target: RescanTarget?
        let source: String
    }
    @Published var prompt: Prompt?
    private var waiting: CheckedContinuation<[CapturedCard]?, Never>?
    private var accepted: [CapturedCard]?

    func review(_ cards: [CapturedCard], store: AppStore, handling: ImageHandling, secondLook: Bool = false,
                target: RescanTarget? = nil) async -> [CapturedCard]? {
        let source = store.collectionSource
        let advice = await store.captureAdvice(cards, secondLook: secondLook, target: target)
        guard !Task.isCancelled, waiting == nil, source == store.collectionSource else { return nil }
        if advice.report.flagged.isEmpty { return cards }
        let result = await withCheckedContinuation { continuation in
            waiting = continuation
            accepted = nil
            prompt = Prompt(cards: cards, handling: handling, advice: advice, secondLook: secondLook, target: target, source: source)
        }
        guard !Task.isCancelled, source == store.collectionSource else { return nil }
        return result
    }

    func close(_ cards: [CapturedCard]?) {
        accepted = cards
        prompt = nil
    }

    func dismissed() {
        let continuation = waiting, result = accepted
        waiting = nil
        accepted = nil
        continuation?.resume(returning: result)
    }
}

private struct PresentPhotoCheck: ViewModifier {
    @ObservedObject var reviewer: PhotoCheckController
    func body(content: Content) -> some View {
        content.sheet(item: $reviewer.prompt, onDismiss: reviewer.dismissed) { request in
            PhotoCheckSheet(prompt: request, finish: reviewer.close)
        }
    }
}

extension View {
    func photoChecks(_ reviewer: PhotoCheckController) -> some View {
        modifier(PresentPhotoCheck(reviewer: reviewer))
    }
}

private struct PhotoCheckSheet: View {
    @EnvironmentObject private var store: AppStore
    let prompt: PhotoCheckController.Prompt
    let finish: ([CapturedCard]?) -> Void
    @State private var cards: [CapturedCard]
    @State private var advice: CaptureAdvice
    @State private var checking = false
    private struct Replacement: Identifiable {
        let id = UUID()
        let index: Int
        let side: RepairSide
        let photo: Data
    }
    @State private var pending: Replacement?
    @State private var error: String?
    @State private var page: CollectionPage?

    init(prompt: PhotoCheckController.Prompt, finish: @escaping ([CapturedCard]?) -> Void) {
        self.prompt = prompt
        self.finish = finish
        _cards = State(initialValue: prompt.cards)
        _advice = State(initialValue: prompt.advice)
    }

    var body: some View {
        VStack(spacing: 0) {
            CollectionHeader(title: "Check before adding", closeTitle: "Back", saving: checking)
            if let pending {
                ScrollView {
                    let separate = "This photo doesn’t match the rest of the selection. Go back and add loose and protected images separately."
                    ReplacementHandlingView(
                        photo: pending.photo, title: "Card \(pending.index + 1) · \(pending.side.rawValue)",
                        action: "Check replacement", protectedReason: prompt.handling.protects ? nil : separate,
                        looseReason: prompt.handling.protects ? separate : nil,
                        accept: { use(pending, as: $0) }, cancel: { self.pending = nil }
                    ).id(pending.id).padding(16)
                }
            } else {
                checks
            }
        }
        .interactiveDismissDisabled(checking)
        .background(AppColors.pageBackground)
        .onChange(of: store.collectionSource) { _, _ in finish(nil) }
        .sheet(item: $page) { $0 }
        #if os(macOS)
        .frame(minWidth: 510, idealWidth: 620, minHeight: 500, idealHeight: 680)
        #endif
    }

    private var checks: some View {
        VStack(spacing: 0) {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 14) {
                    if !advice.checkedLibrary {
                        Text("Checked on this device. A comparison with your saved library is unavailable.")
                            .font(.note).foregroundStyle(AppColors.muted)
                    }
                    if advice.report.flagged.isEmpty {
                        Label("Photos checked", systemImage: "checkmark.circle").font(.heading)
                    } else {
                        Text("Replace a photo or keep the selection as it is.").font(.reading)
                    }
                    ForEach(advice.report.flagged) { item in
                        if cards.indices.contains(item.index - 1) { flagged(item) }
                    }
                }.padding(16).disabled(checking)
            }
            if let error { NoticeBanner(text: error, tone: .alert).padding(.horizontal) }
            HStack {
                Button("Back to selection") { finish(nil) }.buttonStyle(.tonal)
                Spacer()
                Button(advice.report.flagged.isEmpty ? "Add cards" : "Add anyway") { finish(cards) }
                    .buttonStyle(.primary)
            }.padding(16).disabled(checking)
        }
    }

    private func use(_ replacement: Replacement, as handling: ImageHandling) {
        guard !checking, pending?.id == replacement.id, handling == prompt.handling,
              store.collectionSource == prompt.source, cards.indices.contains(replacement.index) else { return }
        pending = nil
        checking = true
        error = nil
        if replacement.side == .front { cards[replacement.index].front = replacement.photo }
        else { cards[replacement.index].back = replacement.photo }
        Task {
            defer { checking = false }
            guard store.collectionSource == prompt.source else { return }
            advice = await store.captureAdvice(cards, secondLook: prompt.secondLook, target: prompt.target)
        }
    }

    private func flagged(_ item: CaptureReport.Item) -> some View {
        let index = item.index - 1
        let card = cards[index]
        return SectionCard(padding: 14) {
            Text("Card \(item.index)").font(.heading)
            HStack(spacing: 10) {
                thumbnail(card.front, side: .front, index: index)
                if let back = card.back { thumbnail(back, side: .back, index: index) }
            }
            CaptureIssuesView(issues: item.issues)
            if let known = item.issues.first(where: { !$0.cardID.isEmpty })?.cardID,
               store.card(withId: known) != nil {
                Button("View \(known)") { page = .card(known, [known]) }.buttonStyle(.tonal)
            }
        }
    }

    private func thumbnail(_ data: Data, side: RepairSide, index: Int) -> some View {
        VStack(spacing: 8) {
            if let image = PlatformImage(data: data) {
                #if os(macOS)
                Image(nsImage: image).resizable().scaledToFit().frame(height: 130)
                #else
                Image(uiImage: image).resizable().scaledToFit().frame(height: 130)
                #endif
            }
            ReplaceOneFace(side: side, hasPhoto: true) { replacement in
                guard !checking, pending == nil else { return }
                pending = Replacement(index: index, side: side, photo: replacement)
            } failed: { error = $0 }
        }.frame(maxWidth: .infinity)
    }
}

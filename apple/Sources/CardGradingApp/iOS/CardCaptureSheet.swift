#if os(iOS)
import CardGradingKit
import PhotosUI
import SwiftUI
import UIKit
import VisionKit

struct CardCaptureSheet: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    @State var draft: CaptureDraft
    private var target: RescanTarget? { draft.target }
    @State private var singleSided = false
    @State private var selection = PhotoSelection()
    private struct CameraRequest: Identifiable { let id = UUID() }
    @State private var cameraRequest: CameraRequest?
    @State private var showDocScanner = false
    @State private var frontPickerItems: [PhotosPickerItem] = []
    @State private var loading = false
    @State private var confirmDiscard = false
    @State private var confirmMissing = false
    @State private var saving = false
    @StateObject private var reviewer = PhotoCheckController()
    @State private var error: String?

    private var canSave: Bool {
        guard let checked = selection.approved(for: draft) else { return false }
        return CardLogic.boxNameError(checked.batch) == nil && !saving && !loading && store.captureConflict(checked) == nil
    }

    var body: some View {
        NavigationStack {
            Form {
                destination
                if let error { Text(error).foregroundStyle(AppColors.alert) }
                if target == nil || selection.pairs.isEmpty { intake }
                if !selection.pairs.isEmpty {
                    Section {
                        ImageHandlingPicker(selection: $selection.handling, group: selection.pairs.count > 1,
                                            secondLook: draft.secondLook || target != nil)
                    }
                    review
                }
                if target == nil { options }
            }
            .disabled(loading || saving)
            .interactiveDismissDisabled(!selection.pairs.isEmpty || loading || saving)
            .scrollContentBackground(.hidden)
            .background(AppColors.pageBackground)
            .navigationTitle(target == nil ? "Add cards" : "Rescan card")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { controls }
            .photoChecks(reviewer)
            .fullScreenCover(item: $cameraRequest) { request in
                GuidedPhotoCamera(side: .front, bothSides: !singleSided) { face, bytes in
                    selection.accept(bytes, side: face, id: request.id, new: face == .front)
                }
            }
            .sheet(isPresented: $showDocScanner) {
                DocumentCameraView { images in
                    showDocScanner = false
                    Task { await loadDocument(images) }
                } onCancel: { showDocScanner = false } onError: { err in
                    showDocScanner = false
                    error = err.localizedDescription
                }
                .ignoresSafeArea()
            }
        }
    }

    private var destination: some View {
        Section {
            if let target {
                Text("Rescan \(target.cardID) · \(target.batch)").font(.heading)
                Text("Photograph both sides of this copy only.").font(.note)
            } else {
                HStack {
                    Text("Box").foregroundStyle(AppColors.muted)
                    TextField("Box name", text: $draft.batch)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    if !store.batches.isEmpty {
                        Menu("Choose") {
                            ForEach(store.batches, id: \.self) { existing in
                                Button(existing) { draft.batch = existing }
                            }
                        }
                    }
                }
                BoxNameHelp(name: $draft.batch)
            }
            if store.captureConflict(draft) != nil {
                CaptureConflictNotice(draft: $draft)
            } else if let library = draft.destination {
                let online = store.connectionStatus.isOnline
                Label(online ? library.label : "Saved here first. Uploads to \(library.label) when reconnected.",
                      systemImage: online ? "books.vertical" : "tray.and.arrow.down")
                    .font(.note).foregroundStyle(AppColors.muted)
            } else {
                Label("Keep photos on this device. Choose a library in Waiting to upload when connected.",
                      systemImage: "tray.and.arrow.down")
                    .font(.note).foregroundStyle(AppColors.muted)
            }
        }
    }

    private var intake: some View {
        let pickerLabel = target == nil ? "Choose front photos" : "Choose front photo"
        return Section {
            Button {
                error = nil
                cameraRequest = CameraRequest()
            } label: {
                Label(singleSided ? "Photograph front" : "Photograph front and back", systemImage: "camera.viewfinder")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.primary)
            PhotosPicker(selection: $frontPickerItems, maxSelectionCount: target == nil ? 20 : 1,
                         selectionBehavior: .ordered, matching: .images) {
                Label(pickerLabel, systemImage: "photo.on.rectangle")
            }
            .onChange(of: frontPickerItems) { _, items in
                if !items.isEmpty { Task { await loadFronts(items) } }
            }
            if loading { ProgressView("Preparing photos…") }
            if target == nil && VNDocumentCameraViewController.isSupported {
                Button { showDocScanner = true } label: {
                    Label("Scan several pages", systemImage: "doc.viewfinder")
                }
                Text(singleSided ? "Each page is a separate front." :
                     "For a batch, scan front then back for every card. Check the order before saving.")
                    .font(.note).foregroundStyle(AppColors.muted)
            }
        }
    }

    private var options: some View {
        Section {
            Toggle("Fronts only", isOn: $singleSided).disabled(selection.hasBacks)
            if selection.hasBacks {
                Text("Remove the backs first to switch to fronts only.").font(.note).foregroundStyle(AppColors.muted)
            }
            Toggle("Second look at cards I own", isOn: $draft.secondLook)
                .disabled(selection.handling == .protectedOrUnsure && !draft.secondLook)
        }
        .tint(AppColors.accentFill)
    }

    private var review: some View {
        Section {
            if !singleSided && selection.missingBacks > 0 {
                Text(target?.step != nil ? "Add the back to continue this rescan." :
                    "Missing backs · \(selection.missingBacks). Check the pairs before saving.")
                    .font(.note).foregroundStyle(AppColors.warn)
            }
            ForEach(Array(selection.pairs.enumerated()), id: \.element.id) { index, pair in
                VStack(spacing: 12) {
                    HStack {
                        Text("Card \(index + 1)").font(.headline)
                        Spacer()
                        Menu("Edit") {
                            if pair.card.back != nil {
                                Button("Swap front and back") { selection.swapFaces(pair.id) }
                                Button("Remove back", role: .destructive) { selection.removeBack(pair.id) }
                            }
                            Button("Remove card", role: .destructive) { selection.remove(pair.id) }
                        }
                        .buttonStyle(.borderless)
                        .accessibilityLabel("Edit card \(index + 1)")
                    }
                    HStack(alignment: .top, spacing: 12) {
                        face(pair, .front)
                        if !singleSided { face(pair, .back) }
                    }
                }
                .padding(.vertical, 4)
            }
        } header: { Text("Review · \(selection.pairs.count)") }
    }

    private func face(_ pair: PhotoSelection.Pair, _ side: RepairSide) -> some View {
        let data = side == .front ? pair.card.front : pair.card.back
        return VStack(spacing: 6) {
            Group {
                if let data, let image = UIImage(data: data) {
                    Image(uiImage: image).resizable().scaledToFit()
                        .accessibilityLabel("Card \(side.rawValue)")
                } else {
                    Image(systemName: "photo.badge.plus").foregroundStyle(AppColors.muted)
                }
            }
            .frame(maxWidth: .infinity, minHeight: 126, maxHeight: 126)
            .background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 9))
            ReplaceOneFace(side: side, hasPhoto: data != nil) { bytes in
                selection.accept(bytes, side: side, id: pair.id)
                error = nil
            } failed: { error = $0 }
            .controlSize(.small)
        }
    }

    @ToolbarContentBuilder private var controls: some ToolbarContent {
        ToolbarItem(placement: .cancellationAction) {
            Button("Cancel") {
                if selection.pairs.isEmpty { dismiss() } else { confirmDiscard = true }
            }
            .disabled(loading || saving)
            .confirmationDialog("Discard these photos?", isPresented: $confirmDiscard, titleVisibility: .visible) {
                Button("Discard", role: .destructive) { dismiss() }
                Button("Keep editing", role: .cancel) {}
            }
        }
        ToolbarItem(placement: .confirmationAction) {
            Button(saving ? "Saving…" : "Save (\(selection.pairs.count))") {
                if !singleSided && selection.missingBacks > 0 { confirmMissing = true }
                else { save() }
            }
            .disabled(!canSave)
            .confirmationDialog("Save with missing backs?", isPresented: $confirmMissing, titleVisibility: .visible) {
                Button("Save as shown") { save() }
                Button("Review pairs", role: .cancel) {}
            } message: {
                Text("Missing backs · \(selection.missingBacks). If a page was skipped, later pairs may be out of order.")
            }
        }
    }

    private func loadDocument(_ images: [UIImage]) async {
        loading = true
        defer { loading = false }
        error = nil
        let pages = await Task.detached(priority: .userInitiated) {
            images.compactMap { $0.jpegData(compressionQuality: 0.94) }
        }.value
        guard pages.count == images.count else {
            error = "A page couldn’t be read. Scan the batch again so the pairs stay in order."
            return
        }
        selection.append(pages, frontsOnly: singleSided)
    }

    private func loadFronts(_ items: [PhotosPickerItem]) async {
        loading = true
        error = nil
        defer { frontPickerItems = []; loading = false }
        for item in items {
            let data = try? await item.loadTransferable(type: Data.self)
            let jpeg = await Task.detached { data.flatMap(CardPhoto.jpeg) }.value
            guard let jpeg else {
                error = "A photo couldn’t be opened. Check the fronts below and choose the missing one again."
                continue
            }
            selection.append([jpeg], frontsOnly: true)
        }
    }

    private func save() {
        guard canSave, let handling = selection.handling, let draft = selection.approved(for: draft) else { return }
        saving = true
        error = nil
        Task { [draft, cards = selection.cards, singleSided] in
            defer { saving = false }
            do {
                let kept = try await store.keepCapture(draft, cards: cards, singleSided: singleSided) { photos, second, target in
                    await reviewer.review(photos, store: store, handling: handling, secondLook: second, target: target)
                }
                if kept { dismiss() }
            } catch {
                if store.captureConflict(draft) == nil { self.error = error.localizedDescription }
            }
        }
    }
}

struct DocumentCameraView: UIViewControllerRepresentable {
    var onScan: ([UIImage]) -> Void
    var onCancel: () -> Void
    var onError: (Error) -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(onScan: onScan, onCancel: onCancel, onError: onError)
    }

    func makeUIViewController(context: Context) -> VNDocumentCameraViewController {
        let vc = VNDocumentCameraViewController()
        vc.delegate = context.coordinator
        return vc
    }

    func updateUIViewController(_ uiViewController: VNDocumentCameraViewController, context: Context) {}

    final class Coordinator: NSObject, VNDocumentCameraViewControllerDelegate {
        let onScan: ([UIImage]) -> Void
        let onCancel: () -> Void
        let onError: (Error) -> Void

        init(onScan: @escaping ([UIImage]) -> Void, onCancel: @escaping () -> Void, onError: @escaping (Error) -> Void) {
            self.onScan = onScan
            self.onCancel = onCancel
            self.onError = onError
        }

        func documentCameraViewControllerDidCancel(_ controller: VNDocumentCameraViewController) {
            onCancel()
        }

        func documentCameraViewController(_ controller: VNDocumentCameraViewController, didFailWithError error: Error) {
            onError(error)
        }

        func documentCameraViewController(
            _ controller: VNDocumentCameraViewController,
            didFinishWith scan: VNDocumentCameraScan
        ) {
            let images = (0 ..< scan.pageCount).map { scan.imageOfPage(at: $0) }
            onScan(images)
        }
    }
}
#endif

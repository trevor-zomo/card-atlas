#if os(iOS)
import CardGradingKit
import PhotosUI
import SwiftUI
import UIKit
import VisionKit

struct CapturedCardPair: Identifiable {
    let id = UUID()
    var front: UIImage
    var back: UIImage?
}

/// Native iOS card capture sheet supporting VisionKit document scanning and Photos library selection.
/// What is captured is kept on the device first and goes to the server's `POST /api/upload`
/// when the server can take it: at once when it is in reach, later when it is not.
struct CardCaptureSheet: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    var sessionTarget: RescanTarget? = nil
    private var target: RescanTarget? { sessionTarget ?? store.preparedTarget }

    @State private var batch: String = ""
    @State private var singleSided: Bool = false
    @State private var secondLook: Bool = false
    @State private var pairs: [CapturedCardPair] = []
    @State private var showDocScanner: Bool = false
    @State private var frontPickerItems: [PhotosPickerItem] = []
    @State private var pendingBackID: UUID?
    @State private var showBackPicker = false
    @State private var isLoadingPhotos = false
    @State private var confirmDiscard = false
    @State private var backPickerItem: PhotosPickerItem?
    @State private var isUploading: Bool = false
    @StateObject private var reviewer = PhotoCheckController()
    @State private var errorMessage: String?

    var body: some View {
        NavigationStack {
            Form {
                Section("Box name") {
                    TextField("Box name (e.g. box04)", text: $batch)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .disabled(sessionTarget != nil)
                    BoxNameHelp(name: $batch)
                    if sessionTarget == nil, !store.batches.isEmpty {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 8) {
                                ForEach(store.batches, id: \.self) { existing in
                                    Button(existing) { batch = existing }
                                        .buttonStyle(.tonal)
                                        .controlSize(.small)
                                }
                            }
                        }
                    }
                    Toggle("Fronts only", isOn: $singleSided)
                        .tint(AppColors.accentFill)
                        .disabled(target != nil)
                    if singleSided && pairs.contains(where: { $0.back != nil }) {
                        Text("Back photos won’t be saved. Turn off Fronts only to include them.")
                            .font(.note)
                            .foregroundStyle(AppColors.warn)
                    }
                    Toggle("Second look (cards already in the library)", isOn: $secondLook)
                        .tint(AppColors.accentFill)
                        .disabled(sessionTarget != nil)
                    if let target, secondLook {
                        Text("Rescan for \(target.cardID). Select one front and add the back to that card.")
                            .font(.note)
                            .foregroundStyle(pairs.count > 1 ? AppColors.warn : AppColors.muted)
                    }
                }

                Section("Photograph the cards") {
                    if VNDocumentCameraViewController.isSupported {
                        Button {
                            showDocScanner = true
                        } label: {
                            Label(
                                singleSided
                                    ? "Scan Fronts with Camera"
                                    : "Scan Front & Back with Camera",
                                systemImage: "camera.viewfinder"
                            )
                            .font(.heading)
                        }
                    }

                    PhotosPicker(
                        selection: $frontPickerItems,
                        maxSelectionCount: 20,
                        selectionBehavior: .ordered,
                        matching: .images
                    ) {
                        Label("Choose front photos", systemImage: "photo.on.rectangle.angled")
                    }
                    .onChange(of: frontPickerItems) { _, items in
                        guard !items.isEmpty else { return }
                        Task { await loadPickedFronts(items) }
                    }

                    if isLoadingPhotos { ProgressView("Loading photos…") }
                    Text(singleSided
                        ? "Each page or photo becomes a separate card."
                        : "In Photos, choose one front per card. Add each back below. With the camera, scan front then back for each card.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }

                if !pairs.isEmpty {
                    Section("Review (\(pairs.count) \(pairs.count == 1 ? "card" : "cards"))") {
                        ForEach(Array(pairs.enumerated()), id: \.element.id) { index, pair in
                            HStack(spacing: 12) {
                                Image(uiImage: pair.front)
                                    .resizable()
                                    .aspectRatio(contentMode: .fit)
                                    .frame(width: 48, height: 66)
                                    .clipShape(RoundedRectangle(cornerRadius: 6))

                                if !singleSided {
                                    if let back = pair.back {
                                        Image(uiImage: back)
                                            .resizable()
                                            .aspectRatio(contentMode: .fit)
                                            .frame(width: 48, height: 66)
                                            .clipShape(RoundedRectangle(cornerRadius: 6))
                                    } else {
                                        Button {
                                            pendingBackID = pair.id
                                            showBackPicker = true
                                        } label: {
                                            VStack(spacing: 3) {
                                                Image(systemName: "plus")
                                                Text("Back").font(.fine)
                                            }
                                            .frame(width: 48, height: 66)
                                            .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 8))
                                        }
                                        .buttonStyle(.borderless)
                                        .accessibilityLabel("Add back for card \(index + 1)")
                                    }
                                }

                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Card \(index + 1)")
                                        .font(.item.weight(.semibold))
                                    Text(pair.back != nil && !singleSided ? "Front & Back ready" : "Front ready")
                                        .font(.note)
                                        .foregroundStyle(AppColors.muted)
                                    if !singleSided && pair.back != nil {
                                        Menu("Edit sides") {
                                            Button("Swap front and back") {
                                                guard let idx = pairs.firstIndex(where: { $0.id == pair.id }),
                                                      let back = pairs[idx].back else { return }
                                                pairs[idx].back = pairs[idx].front
                                                pairs[idx].front = back
                                            }
                                            Button("Remove back", role: .destructive) {
                                                if let idx = pairs.firstIndex(where: { $0.id == pair.id }) {
                                                    pairs[idx].back = nil
                                                }
                                            }
                                        }
                                        .font(.note)
                                        .buttonStyle(.borderless)
                                    }
                                }
                                Spacer()
                                Button(role: .destructive) {
                                    pairs.removeAll { $0.id == pair.id }
                                } label: {
                                    Image(systemName: "trash")
                                }
                                .buttonStyle(.borderless)
                                .accessibilityLabel("Remove card \(index + 1)")
                            }
                        }
                    }
                }

                if !store.connectionStatus.isOnline {
                    Section {
                        Label(
                            "The server is out of reach. These cards are kept on this device and upload by themselves when it is back.",
                            systemImage: "tray.and.arrow.down"
                        )
                        .font(.reading)
                        .foregroundStyle(AppColors.muted)
                    }
                }

                if let errorMessage {
                    Section {
                        Text(errorMessage)
                            .foregroundStyle(AppColors.alert)
                            .font(.reading)
                    }
                }
            }
            .disabled(isLoadingPhotos || isUploading)
            .interactiveDismissDisabled(!pairs.isEmpty || isLoadingPhotos || isUploading)
            .scrollContentBackground(.hidden)
            .background(AppColors.pageBackground)
            .navigationTitle("Add cards")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        if pairs.isEmpty { dismiss() } else { confirmDiscard = true }
                    }
                    .disabled(isLoadingPhotos || isUploading)
                    .confirmationDialog("Discard these photos?", isPresented: $confirmDiscard, titleVisibility: .visible) {
                        Button("Discard", role: .destructive) { dismiss() }
                        Button("Keep editing", role: .cancel) {}
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isUploading
                        ? "Saving..."
                        : (store.connectionStatus.isOnline ? "Upload (\(pairs.count))" : "Keep (\(pairs.count))")) {
                        Task { await upload() }
                    }
                    .disabled(pairs.isEmpty || CardLogic.boxNameError(batch) != nil || isUploading || isLoadingPhotos ||
                              (target != nil && secondLook && pairs.count != 1) ||
                              (target?.step != nil && pairs.first?.back == nil))
                }
            }
            .onAppear {
                if batch.isEmpty {
                    batch = sessionTarget?.batch ?? (store.scanBatch.isEmpty ? (store.batches.last ?? "box01") : store.scanBatch)
                    if target != nil {
                        secondLook = true
                        singleSided = false
                    }
                }
            }
            .onChange(of: batch) { _, box in
                if sessionTarget == nil && store.preparedRescanID != nil && box != store.scanBatch { secondLook = false }
            }
            .onChange(of: secondLook) { _, enabled in
                if sessionTarget == nil && !enabled && store.preparedTarget != nil { store.scanSecondLook = false }
            }
            .photosPicker(isPresented: $showBackPicker, selection: $backPickerItem, matching: .images)
            .onChange(of: backPickerItem) { _, item in
                guard let item, let id = pendingBackID else { return }
                Task { await loadPickedBack(item, for: id) }
            }
            .photoChecks(reviewer)
            .sheet(isPresented: $showDocScanner) {
                DocumentCameraView(
                    onScan: { images in
                        showDocScanner = false
                        appendScannedImages(images)
                    },
                    onCancel: {
                        showDocScanner = false
                    },
                    onError: { err in
                        showDocScanner = false
                        errorMessage = err.localizedDescription
                    }
                )
                .ignoresSafeArea()
            }
        }
    }

    private func appendScannedImages(_ images: [UIImage]) {
        if singleSided {
            pairs.append(contentsOf: images.map { CapturedCardPair(front: $0, back: nil) })
        } else {
            var idx = 0
            while idx < images.count {
                let front = images[idx]
                let back = (idx + 1 < images.count) ? images[idx + 1] : nil
                pairs.append(CapturedCardPair(front: front, back: back))
                idx += 2
            }
        }
    }

    private func loadPickedFronts(_ items: [PhotosPickerItem]) async {
        isLoadingPhotos = true
        errorMessage = nil
        defer { frontPickerItems = []; isLoadingPhotos = false }
        var loaded: [CapturedCardPair] = []
        for (index, item) in items.enumerated() {
            guard let data = try? await item.loadTransferable(type: Data.self),
                  let image = UIImage(data: data) else {
                errorMessage = "Couldn’t load photo \(index + 1). None of this selection was added. Select the fronts again."
                return
            }
            loaded.append(CapturedCardPair(front: image, back: nil))
        }
        pairs.append(contentsOf: loaded)
    }

    private func loadPickedBack(_ item: PhotosPickerItem, for id: UUID) async {
        isLoadingPhotos = true
        errorMessage = nil
        defer { backPickerItem = nil; pendingBackID = nil; isLoadingPhotos = false }
        guard let data = try? await item.loadTransferable(type: Data.self),
              let image = UIImage(data: data) else {
            errorMessage = "Couldn’t load that back photo. Choose another image."
            return
        }
        guard let index = pairs.firstIndex(where: { $0.id == id }) else { return }
        pairs[index].back = image
    }

    private func upload() async {
        isUploading = true
        errorMessage = nil
        defer { isUploading = false }

        var cards: [CapturedCard] = []
        for (index, pair) in pairs.enumerated() {
            let back = singleSided ? nil : pair.back
            let backData = back?.jpegData(compressionQuality: 0.92)
            guard let frontData = pair.front.jpegData(compressionQuality: 0.92),
                  back == nil || backData != nil else {
                errorMessage = "Couldn’t prepare card \(index + 1). Replace that photo and try again. Nothing was uploaded."
                return
            }
            cards.append(CapturedCard(front: frontData, back: backData))
        }
        let selected = target, source = store.collectionSource
        guard let approved = await reviewer.review(cards, store: store, secondLook: secondLook, target: selected) else { return }
        guard selected == target, source == store.collectionSource else {
            errorMessage = "The library or selected card changed. Review these photos again."
            return
        }
        let kept = await store.keepCapture(
            batch: batch,
            cards: approved,
            singleSided: singleSided,
            secondLook: secondLook,
            sessionTarget: sessionTarget
        )
        if kept {
            dismiss()
        } else {
            errorMessage = "The cards could not be saved on this device. They are still here: try again."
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

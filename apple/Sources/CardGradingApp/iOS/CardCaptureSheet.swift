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

    @State private var batch: String = ""
    @State private var singleSided: Bool = false
    @State private var secondLook: Bool = false
    @State private var pairs: [CapturedCardPair] = []
    @State private var showDocScanner: Bool = false
    @State private var frontPickerItems: [PhotosPickerItem] = []
    @State private var pendingBackIndex: Int?
    @State private var backPickerItem: PhotosPickerItem?
    @State private var isUploading: Bool = false
    @State private var errorMessage: String?

    var body: some View {
        NavigationStack {
            Form {
                Section("Box the cards go into") {
                    TextField("Box name (e.g. box04)", text: $batch)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    if !store.batches.isEmpty {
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
                    Toggle("Second look (cards already in the library)", isOn: $secondLook)
                        .tint(AppColors.accentFill)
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
                        matching: .images
                    ) {
                        Label("Add photos from the photo library", systemImage: "photo.on.rectangle.angled")
                    }
                    .onChange(of: frontPickerItems) { _, items in
                        Task { await loadPickedFronts(items) }
                    }

                    Text(singleSided
                        ? "Each scanned page becomes one card front."
                        : "When using the camera scanner, scan front then back for each card (pairs are grouped automatically).")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }

                if !pairs.isEmpty {
                    Section("Queued (\(pairs.count) \(pairs.count == 1 ? "card" : "cards"))") {
                        ForEach(Array(pairs.enumerated()), id: \.element.id) { index, pair in
                            HStack(spacing: 12) {
                                Image(uiImage: pair.front)
                                    .resizable()
                                    .aspectRatio(contentMode: .fill)
                                    .frame(width: 48, height: 66)
                                    .clipShape(RoundedRectangle(cornerRadius: 6))

                                if !singleSided {
                                    if let back = pair.back {
                                        Image(uiImage: back)
                                            .resizable()
                                            .aspectRatio(contentMode: .fill)
                                            .frame(width: 48, height: 66)
                                            .clipShape(RoundedRectangle(cornerRadius: 6))
                                    } else {
                                        PhotosPicker(selection: $backPickerItem, matching: .images) {
                                            VStack(spacing: 3) {
                                                Image(systemName: "plus")
                                                Text("Back").font(.fine)
                                            }
                                            .frame(width: 48, height: 66)
                                            .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                                        }
                                        .simultaneousGesture(TapGesture().onEnded {
                                            pendingBackIndex = index
                                        })
                                    }
                                }

                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Card \(index + 1)")
                                        .font(.item.weight(.semibold))
                                    Text(pair.back != nil && !singleSided ? "Front & Back ready" : "Front ready")
                                        .font(.note)
                                        .foregroundStyle(AppColors.muted)
                                }
                                Spacer()
                                Button(role: .destructive) {
                                    pairs.remove(at: index)
                                } label: {
                                    Image(systemName: "trash")
                                }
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
            .scrollContentBackground(.hidden)
            .background(AppColors.pageBackground)
            .navigationTitle("Scan with the camera")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isUploading
                        ? "Saving..."
                        : (store.connectionStatus.isOnline ? "Upload (\(pairs.count))" : "Keep (\(pairs.count))")) {
                        Task { await upload() }
                    }
                    .disabled(pairs.isEmpty || batch.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || isUploading)
                }
            }
            .onAppear {
                if batch.isEmpty {
                    batch = store.scanBatch.isEmpty ? (store.batches.last ?? "box01") : store.scanBatch
                }
            }
            .onChange(of: backPickerItem) { _, item in
                Task { await loadPickedBack(item) }
            }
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
        defer { frontPickerItems = [] }
        for item in items {
            if let data = try? await item.loadTransferable(type: Data.self),
               let img = UIImage(data: data) {
                pairs.append(CapturedCardPair(front: img, back: nil))
            }
        }
    }

    private func loadPickedBack(_ item: PhotosPickerItem?) async {
        defer { backPickerItem = nil; pendingBackIndex = nil }
        guard let item, let idx = pendingBackIndex, pairs.indices.contains(idx),
              let data = try? await item.loadTransferable(type: Data.self),
              let img = UIImage(data: data) else { return }
        pairs[idx].back = img
    }

    private func upload() async {
        isUploading = true
        errorMessage = nil
        defer { isUploading = false }

        let cards: [CapturedCard] = pairs.compactMap { pair in
            guard let frontData = pair.front.jpegData(compressionQuality: 0.92) else { return nil }
            let backData = singleSided ? nil : pair.back?.jpegData(compressionQuality: 0.92)
            return CapturedCard(front: frontData, back: backData)
        }
        guard !cards.isEmpty else {
            errorMessage = "Could not encode captured images."
            return
        }
        // kept on the device before anything is sent: nothing is lost when the server does not answer
        let kept = await store.keepCapture(
            batch: batch,
            cards: cards,
            singleSided: singleSided,
            secondLook: secondLook
        )
        if kept {
            dismiss()
        } else {
            errorMessage = "The cards could not be saved on this device. They are still here: try again."
        }
    }
}

private struct DocumentCameraView: UIViewControllerRepresentable {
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

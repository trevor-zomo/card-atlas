import CardGradingKit
import ImageIO
import SwiftUI

/// The captures that are kept on the device until the server has taken them in: to look through,
/// to delete one, and to send them now.
struct WaitingCapturesView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    @State private var confirmingDeleteId: String?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    summary
                    ForEach(store.waitingCaptures) { capture in
                        captureCard(capture)
                    }
                }
                .frame(maxWidth: 760)
                .frame(maxWidth: .infinity)
                .padding(16)
            }
            .background(AppColors.pageBackground)
            .navigationTitle("Waiting to upload")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Upload now") {
                        store.uploadWaitingCaptures(retryFailed: true)
                    }
                    .disabled(store.waitingCaptures.isEmpty || store.isUploadingCaptures || !store.connectionStatus.isOnline)
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 520, idealWidth: 640, minHeight: 460, idealHeight: 620)
        #endif
    }

    private var summary: some View {
        let captures = store.waitingCaptures.count
        let cards = store.waitingCardCount
        let text: String = {
            if captures == 0 {
                return "Nothing is waiting: every capture is in the library on the server."
            }
            let what = "\(captures) \(captures == 1 ? "capture" : "captures") with \(cards) \(cards == 1 ? "card" : "cards")"
            if store.isUploadingCaptures {
                return "\(what). Uploading now, the oldest first: each capture leaves this list when the server has taken it in."
            }
            if !store.uploadNote.isEmpty {
                return "\(what). \(store.uploadNote)"
            }
            return "\(what), kept on this device until the server has taken them in."
        }()

        return NoticeBanner(
            text: text,
            tone: captures == 0 ? .good : (store.connectionStatus.isOnline ? .info : .warn),
            systemImage: captures == 0 ? "checkmark.seal.fill" : "tray.full.fill"
        )
    }

    private func captureCard(_ capture: QueuedCapture) -> some View {
        let cards = capture.cards.count
        let facts = [
            "\(cards) \(cards == 1 ? "card" : "cards")",
            capture.singleSided ? "fronts only" : nil,
            capture.secondLook ? "second look" : nil,
            ByteCountFormatter.string(fromByteCount: Int64(capture.bytes), countStyle: .file),
        ].compactMap { $0 }.joined(separator: " \u{00b7} ")
        let sending = store.uploadingCaptureId == capture.id

        return SectionCard(tint: capture.failure.isEmpty ? nil : AppColors.alert, padding: 14, spacing: 10) {
            HStack(alignment: .top, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Image(systemName: "shippingbox.fill")
                            .font(.caption)
                            .foregroundStyle(AppColors.accent)
                        Text(capture.batch)
                            .font(.headline)
                    }
                    Text(facts)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Text("Taken \(capture.takenAt.formatted(date: .abbreviated, time: .shortened))")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Spacer(minLength: 6)

                if sending {
                    HStack(spacing: 6) {
                        ProgressView().controlSize(.small)
                        Text("Uploading")
                            .font(.caption.weight(.medium))
                            .foregroundStyle(.secondary)
                    }
                } else if confirmingDeleteId == capture.id {
                    Button("Delete", role: .destructive) {
                        confirmingDeleteId = nil
                        Task { await store.deleteWaitingCapture(capture) }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(AppColors.alert)
                    .controlSize(.small)
                    Button("Keep") { confirmingDeleteId = nil }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                } else {
                    Button(role: .destructive) {
                        confirmingDeleteId = capture.id
                    } label: {
                        Image(systemName: "trash")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .accessibilityLabel("Delete this capture")
                }
            }

            if confirmingDeleteId == capture.id {
                Text("Deleting removes \(cards == 1 ? "this photo" : "these photos") from this device. \(cards == 1 ? "The card is" : "The cards are") not uploaded.")
                    .font(.caption)
                    .foregroundStyle(AppColors.alert)
            }

            if !capture.failure.isEmpty {
                let tried = capture.triedAt.map { " (tried \($0.formatted(date: .omitted, time: .shortened)))" } ?? ""
                Text("Could not be uploaded\(tried): \(capture.failure)")
                    .font(.caption)
                    .foregroundStyle(AppColors.alert)
                    .fixedSize(horizontal: false, vertical: true)
            }

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(Array(capture.cards.enumerated()), id: \.offset) { _, card in
                        HStack(spacing: 2) {
                            WaitingPhoto(capture: capture, file: card.front)
                            if let back = card.back {
                                WaitingPhoto(capture: capture, file: back)
                            }
                        }
                    }
                }
            }
        }
    }
}

/// One photo of a waiting capture, read from the device.
private struct WaitingPhoto: View {
    @EnvironmentObject private var store: AppStore
    let capture: QueuedCapture
    let file: String

    @State private var image: PlatformImage?

    var body: some View {
        ZStack {
            AppColors.stageBackground
            if let image {
                #if os(macOS)
                Image(nsImage: image).resizable().aspectRatio(contentMode: .fit)
                #else
                Image(uiImage: image).resizable().aspectRatio(contentMode: .fit)
                #endif
            } else {
                Image(systemName: "photo")
                    .foregroundStyle(.white.opacity(0.4))
            }
        }
        .frame(width: 58, height: 80)
        .clipShape(RoundedRectangle(cornerRadius: 7, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .strokeBorder(AppColors.stageBorder, lineWidth: 0.75)
        }
        .task(id: "\(capture.id)|\(file)") {
            guard let data = await store.waitingPhoto(of: capture, file: file) else { return }
            image = await Task.detached(priority: .utility) { Self.small(data) }.value
        }
    }

    /// The photo, small: a capture can hold forty photos of twelve megapixels.
    private nonisolated static func small(_ data: Data) -> PlatformImage? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceThumbnailMaxPixelSize: 320,
            kCGImageSourceCreateThumbnailWithTransform: true,
        ]
        guard let small = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return nil }
        #if os(macOS)
        return NSImage(cgImage: small, size: NSSize(width: small.width, height: small.height))
        #else
        return UIImage(cgImage: small)
        #endif
    }
}

import CardGradingKit
import ImageIO
import SwiftUI

/// The captures that are kept on the device until the server has taken them in: to look through,
/// to delete one, and to send them now.
struct WaitingCapturesView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    @State private var reconnecting = false
    @State private var confirmingDeleteId: String?
    @State private var assignment: (capture: QueuedCapture, destination: CaptureDestination)?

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
                    if store.connectionStatus.isOnline {
                        Button("Upload now") { store.uploadWaitingCaptures(retryFailed: true) }
                            .disabled(!store.canUploadWaitingCaptures)
                    } else {
                        Button(reconnecting ? "Checking…" : "Reconnect") {
                            Task {
                                reconnecting = true
                                await store.refresh()
                                reconnecting = false
                            }
                        }
                        .disabled(reconnecting || store.waitingCaptures.isEmpty)
                    }
                }
            }
        }
        .confirmationDialog(
            "Upload these photos to this library?",
            isPresented: Binding(get: { assignment != nil }, set: { if !$0 { assignment = nil } }),
            titleVisibility: .visible, presenting: assignment
        ) { choice in
            Button("Upload to \(choice.capture.batch)") {
                Task { await store.assignCapture(choice.capture, to: choice.destination) }
            }
            Button("Cancel", role: .cancel) {}
        } message: { choice in
            let handling = choice.capture.protectedCards == true
                ? "Protected images. Automatic grading stays paused."
                : "No protection mark is saved. If any image shows plastic or you’re unsure, cancel and add it separately as protected."
            Text("\(choice.destination.label)\nBox \(choice.capture.batch). \(handling) This capture will leave the device after the library accepts it.")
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
                return "No photos are waiting to upload."
            }
            let what = "\(captures) \(captures == 1 ? "capture" : "captures") with \(cards) \(cards == 1 ? "card" : "cards")"
            if store.isUploadingCaptures {
                return "\(what). Uploading now, the oldest first: each capture leaves this list when the server has taken it in."
            }
            if !store.connectionStatus.isOnline {
                let ready = store.waitingCaptures.filter { store.belongsHere($0) && $0.failure.isEmpty }.count
                let note = ready > 0 ? "Ready photos upload automatically when the library reconnects." :
                    "Reconnect to check the destination and retry any failed uploads."
                return "\(what) saved on this device. \(note)"
            }
            if !store.uploadNote.isEmpty {
                return "\(what). \(store.uploadNote)"
            }
            return "\(what), kept on this device until the server has taken them in."
        }()

        return NoticeBanner(
            text: text,
            tone: captures == 0 ? .good : (store.connectionStatus.isOnline ? .accent : .warn),
            systemImage: captures == 0 ? "checkmark.circle.fill" : "tray.full.fill"
        )
    }

    private func captureCard(_ capture: QueuedCapture) -> some View {
        let cards = capture.cards.count
        let facts = [
            "\(cards) \(cards == 1 ? "card" : "cards")",
            capture.singleSided ? "fronts only" : nil,
            capture.protectedCards == true ? "protected · grading paused" : "no protection mark",
            capture.rescanTarget.map { "Rescan for \($0.cardID)" } ?? (capture.secondLook ? "second look" : nil),
            ByteCountFormatter.string(fromByteCount: Int64(capture.bytes), countStyle: .file),
        ].compactMap { $0 }.joined(separator: " \u{00b7} ")
        let sending = store.uploadingCaptureId == capture.id

        return SectionCard(tone: capture.failure.isEmpty ? nil : .alert, spacing: 10) {
            HStack(alignment: .top, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Image(systemName: "shippingbox")
                            .font(.note)
                            .foregroundStyle(AppColors.muted)
                        Text(capture.batch)
                            .font(.heading)
                    }
                    Text(facts)
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                    Text("Taken \(capture.takenAt.formatted(date: .abbreviated, time: .shortened))")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }

                Spacer(minLength: 6)

                if sending {
                    HStack(spacing: 6) {
                        ProgressView().controlSize(.small)
                        Text("Uploading")
                            .font(.note.weight(.medium))
                            .foregroundStyle(AppColors.muted)
                    }
                } else if confirmingDeleteId == capture.id {
                    Button("Delete", role: .destructive) {
                        confirmingDeleteId = nil
                        Task { await store.deleteWaitingCapture(capture) }
                    }
                    .buttonStyle(.primary(.alert))
                    .controlSize(.small)
                    .disabled(store.isUploadingCaptures)
                    Button("Keep") { confirmingDeleteId = nil }
                        .buttonStyle(.tonal)
                        .controlSize(.small)
                } else {
                    Button(role: .destructive) {
                        confirmingDeleteId = capture.id
                    } label: {
                        Image(systemName: "trash")
                    }
                    .buttonStyle(.tonal)
                    .controlSize(.small)
                    .disabled(store.isUploadingCaptures)
                    .accessibilityLabel("Delete this capture")
                }
            }

            if !store.belongsHere(capture) {
                VStack(alignment: .leading, spacing: 8) {
                    Label(capture.destination.map { "Waiting for \($0.label)" } ?? "No library assigned",
                          systemImage: "pause.circle")
                        .font(.note.weight(.medium))
                    if let destination = store.captureDestination, store.canAssign(capture) {
                        Button("Send to \(destination.label)…") {
                            assignment = (capture, destination)
                        }
                        .buttonStyle(.tonal)
                    } else if capture.rescanTarget != nil {
                        Text("Reconnect to the library where you selected this physical card.")
                            .font(.note).foregroundStyle(AppColors.muted)
                    } else if !store.connectionStatus.isOnline {
                        Text("Connect to a library to choose where to upload.")
                            .font(.note).foregroundStyle(AppColors.muted)
                    }
                }
            } else if let destination = capture.destination {
                Text(destination.label).font(.note).foregroundStyle(AppColors.muted)
            }

            if confirmingDeleteId == capture.id {
                Text("Deleting removes \(cards == 1 ? "this photo" : "these photos") from this device. \(cards == 1 ? "The card is" : "The cards are") not uploaded.")
                    .font(.note)
                    .foregroundStyle(AppColors.alert)
            }

            if !capture.failure.isEmpty {
                let tried = capture.triedAt.map { " (tried \($0.formatted(date: .omitted, time: .shortened)))" } ?? ""
                Text("Could not be uploaded\(tried): \(capture.failure)")
                    .font(.note)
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
            AppColors.raisedBackground
            if let image {
                #if os(macOS)
                Image(nsImage: image).resizable().aspectRatio(contentMode: .fit)
                #else
                Image(uiImage: image).resizable().aspectRatio(contentMode: .fit)
                #endif
            } else {
                Image(systemName: "photo")
                    .foregroundStyle(AppColors.muted)
            }
        }
        .frame(width: 58, height: 80)
        .clipShape(RoundedRectangle(cornerRadius: 7, style: .continuous))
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

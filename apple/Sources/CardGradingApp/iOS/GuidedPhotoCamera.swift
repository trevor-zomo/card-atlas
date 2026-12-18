#if os(iOS)
import CardGradingKit
import SwiftUI
import UIKit

/// Review each still before advancing. Accepting the front immediately places it
/// in the parent's draft so cancelling the back never loses an accepted photo.
struct GuidedPhotoCamera: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.openURL) private var openURL
    @StateObject private var camera = CardCameraController()
    @State private var side: RepairSide
    @State private var front: UIImage?
    @State private var still: Data?
    @State private var warnings: [CaptureIssue] = []
    @State private var busy = false
    @State private var captureTask: Task<Void, Never>?
    @State private var failed = false
    private let bothSides: Bool
    private let accept: (RepairSide, Data) -> Void

    init(side: RepairSide, bothSides: Bool = false, accept: @escaping (RepairSide, Data) -> Void) {
        _side = State(initialValue: side)
        self.bothSides = bothSides
        self.accept = accept
    }

    var body: some View {
        VStack(spacing: 12) {
            HStack {
                Button(front == nil ? "Cancel" : "Add back later") { dismiss() }
                    .frame(minHeight: 44)
                Spacer()
                Text(side == .front ? "Front" : "Back").font(.headline)
                if bothSides { Text(side == .front ? "1 of 2" : "2 of 2").font(.subheadline) }
                Spacer()
                if still != nil {
                    Button("Retake") {
                        still = nil
                        warnings = []
                        camera.start()
                    }
                    .frame(minHeight: 44)
                } else {
                    Button { camera.toggleTorch() } label: {
                        Image(systemName: camera.torchOn ? "flashlight.on.fill" : "flashlight.off.fill")
                            .frame(width: 44, height: 44)
                    }
                    .accessibilityLabel(camera.torchOn ? "Turn off light" : "Turn on light")
                    .disabled(!camera.cameraAvailable || busy)
                }
            }
            .padding(.horizontal)
            if let still, let preview = UIImage(data: still) {
                review(preview, data: still)
            } else if camera.cameraAvailable || busy {
                viewfinder
            } else if camera.starting {
                Spacer()
                ProgressView("Starting camera…")
                Spacer()
            } else {
                unavailable
            }
        }
        .padding(.bottom, 12)
        .background(AppColors.stageBackground.ignoresSafeArea())
        .preferredColorScheme(.dark)
        .tint(AppColors.stageAccent)
        .onAppear { camera.start() }
        .onDisappear {
            captureTask?.cancel()
            camera.stop()
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { camera.stop() }
            if phase == .active && still == nil { camera.start() }
        }
    }

    private var viewfinder: some View {
        Group {
            CardCameraPreview(camera: camera)
                .overlay(alignment: .topLeading) {
                    if let front {
                        Image(uiImage: front).resizable().scaledToFit()
                            .frame(width: 52, height: 74).background(.black)
                            .clipShape(RoundedRectangle(cornerRadius: 5))
                            .padding(10)
                            .accessibilityLabel("Front in this pair")
                    }
                }
            HStack(spacing: 18) {
                VStack(alignment: .leading, spacing: 6) {
                    if front != nil { Text("Flip the same card over.").bold() }
                    Text(failed ? "Couldn’t take the photo. Try again." : camera.guide.hint.text)
                        .font(.subheadline)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 0)
                Button { captureTask = Task { await capture() } } label: {
                    ZStack {
                        Circle().strokeBorder(camera.isCardLocked ? AppColors.stageAccent : .white, lineWidth: 3)
                        if busy { ProgressView() }
                        else { Circle().fill(.white).padding(7) }
                    }
                    .frame(width: 70, height: 70)
                }
                .accessibilityLabel("Photograph \(side.rawValue)")
                .disabled(busy || !camera.cameraAvailable)
            }
            .padding(.horizontal, 20)
        }
    }

    private func review(_ preview: UIImage, data: Data) -> some View {
        VStack(spacing: 12) {
            GeometryReader { proxy in
                ScrollView {
                    Image(uiImage: preview)
                        .resizable().scaledToFit()
                        .frame(maxWidth: .infinity, maxHeight: proxy.size.height * 0.74)
                        .accessibilityLabel("Captured \(side.rawValue)")
                    VStack(alignment: .leading, spacing: 10) {
                        if warnings.isEmpty {
                            Text("Check the corners and make sure you can read the print.").font(.subheadline)
                        }
                        CaptureIssuesView(issues: warnings)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding()
                }
            }
            Button { use(data, preview: preview) } label: {
                Text(side == .front && bothSides ? "Use front and take back" : "Use \(side.rawValue)")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.primary)
            .padding(.horizontal)
        }
    }

    private var unavailable: some View {
        ContentUnavailableView {
            Label("Camera unavailable", systemImage: "camera")
        } description: {
            Text(camera.permissionDenied
                 ? "Allow camera access in Settings or go back and choose a photo."
                 : "Try again or go back and choose a photo.")
        } actions: {
            if camera.permissionDenied, let url = URL(string: UIApplication.openSettingsURLString) {
                Button("Open Settings") { openURL(url) }
            } else {
                Button("Try again") { camera.start() }
            }
            Button("Go back") { dismiss() }
        }
    }

    private func capture() async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        guard let data = await camera.capturePhotoJPEG(), !Task.isCancelled else {
            failed = true
            return
        }
        camera.stop()
        let face = side
        warnings = await Task.detached(priority: .userInitiated) { CardPhoto.check(data, side: face) }.value
        failed = false
        still = data
    }

    private func use(_ data: Data, preview: UIImage) {
        accept(side, data)
        if side == .front && bothSides {
            front = preview
            side = .back
            still = nil
            warnings = []
            camera.start()
        } else {
            dismiss()
        }
    }
}
#endif

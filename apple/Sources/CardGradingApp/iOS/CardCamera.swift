#if os(iOS)
@preconcurrency import AVFoundation
import CardGradingKit
import SwiftUI
import UIKit

/// The preview, Vision and still photo must all use the same rotation. Aspect fit
/// leaves the whole sensor visible, including the edges we ask the owner to check.
struct CardCameraPreview: View {
    @ObservedObject var camera: CardCameraController

    var body: some View {
        CameraSurface(camera: camera)
            .background(Color.black)
            .overlay {
                GeometryReader { proxy in
                    let points = camera.guide.overlay(in: proxy.size, fill: false)
                    if points.isEmpty {
                        RoundedRectangle(cornerRadius: 12)
                            .strokeBorder(.white.opacity(0.6), style: StrokeStyle(lineWidth: 2, dash: [9, 7]))
                            .aspectRatio(2.5 / 3.5, contentMode: .fit)
                            .padding(36)
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else {
                        Path { path in
                            path.addLines(points)
                            path.closeSubpath()
                        }
                        .stroke(camera.isCardLocked ? AppColors.stageAccent : Color.white, lineWidth: 3)
                        .shadow(color: .black, radius: 2)
                    }
                }
                .allowsHitTesting(false)
            }
            .accessibilityHidden(true)
    }
}

private struct CameraSurface: UIViewRepresentable {
    let camera: CardCameraController

    func makeUIView(context: Context) -> Host {
        let view = Host()
        view.camera = camera
        view.preview.session = camera.session
        view.preview.videoGravity = .resizeAspect
        return view
    }

    func updateUIView(_ view: Host, context: Context) {
        if view.preview.session !== camera.session { view.preview.session = camera.session }
    }

    final class Host: UIView {
        weak var camera: CardCameraController?
        override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
        var preview: AVCaptureVideoPreviewLayer { layer as! AVCaptureVideoPreviewLayer }

        override func layoutSubviews() {
            super.layoutSubviews()
            guard let scene = window?.windowScene, let connection = preview.connection else { return }
            let orientation: UIInterfaceOrientation
            if #available(iOS 26.0, *) { orientation = scene.effectiveGeometry.interfaceOrientation }
            else { orientation = scene.interfaceOrientation }
            let angle: CGFloat = switch orientation {
            case .landscapeLeft: 180
            case .landscapeRight: 0
            case .portraitUpsideDown: 270
            default: 90
            }
            if connection.isVideoRotationAngleSupported(angle) && connection.videoRotationAngle != angle {
                connection.videoRotationAngle = angle
            }
            camera?.rotate(to: angle)
        }
    }
}

@MainActor
final class CardCameraController: ObservableObject {
    @Published private(set) var cameraAvailable = false
    @Published private(set) var starting = false
    @Published private(set) var permissionDenied = false
    @Published private(set) var torchOn = false
    @Published private(set) var guide = CardFrameGuide()
    var isCardLocked: Bool { guide.hint == .ready }

    private let pipeline = CardCameraPipeline()
    private var startup: Task<Void, Never>?
    var session: AVCaptureSession { pipeline.session }

    init() {
        pipeline.setGuideHandler { [weak self] frame in
            Task { @MainActor [weak self] in
                guard let self, cameraAvailable, guide != frame else { return }
                guide = frame
            }
        }
    }

    func rotate(to angle: CGFloat) { pipeline.rotate(to: angle) }

    func start() {
        guard !starting, !cameraAvailable else { return }
        starting = true
        startup = Task {
            let granted: Bool
            switch AVCaptureDevice.authorizationStatus(for: .video) {
            case .authorized: granted = true
            case .notDetermined: granted = await AVCaptureDevice.requestAccess(for: .video)
            default: granted = false
            }
            guard !Task.isCancelled else { return }
            permissionDenied = !granted
            if granted {
                let ready = await pipeline.configureAndStart()
                guard !Task.isCancelled else { return }
                cameraAvailable = ready
            }
            starting = false
            startup = nil
        }
    }

    func stop() {
        startup?.cancel()
        startup = nil
        pipeline.stop()
        starting = false
        cameraAvailable = false
        torchOn = false
        guide = CardFrameGuide()
    }

    func toggleTorch() {
        pipeline.setTorch(enabled: !torchOn) { [weak self] actual in
            Task { @MainActor [weak self] in
                if self?.cameraAvailable == true { self?.torchOn = actual }
            }
        }
    }

    func capturePhotoJPEG() async -> Data? {
        guard let data = await pipeline.capturePhotoJPEG() else { return nil }
        return await Task.detached(priority: .userInitiated) { CardPhoto.jpeg(data) }.value
    }
}

private final class CardCameraPipeline: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate, AVCapturePhotoCaptureDelegate, @unchecked Sendable {
    let session = AVCaptureSession()
    private let queue = DispatchQueue(label: "cardgrading.camera")
    private let photoOutput = AVCapturePhotoOutput()
    private let videoOutput = AVCaptureVideoDataOutput()
    private var videoDevice: AVCaptureDevice?
    private var isConfigured = false
    private var lastVisionTime: CFAbsoluteTime = 0
    private var rotation: CGFloat = 90
    private var guide = CardFrameGuide()
    private var onGuide: (@Sendable (CardFrameGuide) -> Void)?
    private var pendingID: Int64?
    private var photoContinuation: CheckedContinuation<Data?, Never>?

    func setGuideHandler(_ handler: @escaping @Sendable (CardFrameGuide) -> Void) {
        queue.async { self.onGuide = handler }
    }

    func rotate(to angle: CGFloat) {
        queue.async {
            guard self.rotation != angle else { return }
            self.rotation = angle
            self.applyRotation()
        }
    }

    private func applyRotation() {
        guide = CardFrameGuide()
        onGuide?(guide)
        for output: AVCaptureOutput in [videoOutput, photoOutput] {
            if let connection = output.connection(with: .video), connection.isVideoRotationAngleSupported(rotation) {
                connection.videoRotationAngle = rotation
            }
        }
    }

    private func configure() -> Bool {
        guard let device = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back),
              let input = try? AVCaptureDeviceInput(device: device) else { return false }
        session.beginConfiguration()
        defer { session.commitConfiguration() }
        session.sessionPreset = .photo
        guard session.canAddInput(input) else { return false }
        session.addInput(input)
        guard session.canAddOutput(photoOutput) else {
            session.removeInput(input)
            return false
        }
        session.addOutput(photoOutput)
        // Manual capture remains available if the device cannot stream frames too.
        if session.canAddOutput(videoOutput) {
            videoOutput.alwaysDiscardsLateVideoFrames = true
            videoOutput.setSampleBufferDelegate(self, queue: queue)
            session.addOutput(videoOutput)
        }
        applyRotation()
        videoDevice = device
        isConfigured = true
        return true
    }

    func configureAndStart() async -> Bool {
        await withCheckedContinuation { continuation in
            queue.async {
                guard self.isConfigured || self.configure() else {
                    continuation.resume(returning: false)
                    return
                }
                if !self.session.isRunning {
                    self.session.startRunning()
                }
                continuation.resume(returning: self.session.isRunning)
            }
        }
    }

    func stop() {
        queue.async {
            self.guide = CardFrameGuide()
            self.pendingID = nil
            self.applyTorchOnQueue(false)
            if self.session.isRunning {
                self.session.stopRunning()
            }
            if let pending = self.photoContinuation {
                self.photoContinuation = nil
                pending.resume(returning: nil)
            }
        }
    }

    func setTorch(enabled: Bool, completion: @escaping @Sendable (Bool) -> Void) {
        queue.async {
            let actual = self.applyTorchOnQueue(enabled)
            completion(actual)
        }
    }

    @discardableResult
    private func applyTorchOnQueue(_ enabled: Bool) -> Bool {
        guard let device = videoDevice, device.hasTorch else { return false }
        do {
            try device.lockForConfiguration()
            if enabled {
                try device.setTorchModeOn(level: 0.70)
            } else {
                device.torchMode = .off
            }
            device.unlockForConfiguration()
            return device.torchMode == .on
        } catch {
            return false
        }
    }

    func capturePhotoJPEG() async -> Data? {
        await withCheckedContinuation { continuation in
            queue.async {
                guard self.session.isRunning, self.photoContinuation == nil else {
                    continuation.resume(returning: nil)
                    return
                }
                self.photoContinuation = continuation
                let settings = AVCapturePhotoSettings(format: [AVVideoCodecKey: AVVideoCodecType.jpeg])
                self.pendingID = settings.uniqueID
                self.photoOutput.capturePhoto(with: settings, delegate: self)
            }
        }
    }

    func captureOutput(
        _ output: AVCaptureOutput,
        didOutput sampleBuffer: CMSampleBuffer,
        from connection: AVCaptureConnection
    ) {
        let now = CFAbsoluteTimeGetCurrent()
        guard now - lastVisionTime >= 0.14 else { return }
        lastVisionTime = now

        guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        guide.observe(pixelBuffer)
        onGuide?(guide)
    }

    func photoOutput(
        _ output: AVCapturePhotoOutput,
        didFinishProcessingPhoto photo: AVCapturePhoto,
        error: Error?
    ) {
        finish(id: photo.resolvedSettings.uniqueID, data: error == nil ? photo.fileDataRepresentation() : nil)
    }

    func photoOutput(_ output: AVCapturePhotoOutput, didFinishCaptureFor settings: AVCaptureResolvedPhotoSettings,
                     error: Error?) {
        if error != nil { finish(id: settings.uniqueID, data: nil) }
    }

    private func finish(id: Int64, data: Data?) {
        queue.async {
            guard self.pendingID == id else { return }
            let continuation = self.photoContinuation
            self.photoContinuation = nil
            self.pendingID = nil
            continuation?.resume(returning: data)
        }
    }
}
#endif

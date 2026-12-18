// Built separately by scripts/app_screens.py. Render the real views without starting the
// user's engine, polling the network for libraries or reusing the user's offline cache.
import AppKit
import SwiftUI
@testable import CardGradingKit

@main
struct RenderScreens {
    @MainActor
    static func main() async throws {
        let args = CommandLine.arguments
        guard args.count == 3, let port = UInt16(args[1]) else {
            throw RequestError("Use pretend_server.py --demo --check-ui <directory> --mac")
        }
        let output = URL(fileURLWithPath: args[2], isDirectory: true)
        let name = "CardScreens.\(UUID())"
        let scratch = FileManager.default.temporaryDirectory.appendingPathComponent(name, isDirectory: true)
        try FileManager.default.createDirectory(at: scratch, withIntermediateDirectories: true)
        guard let defaults = UserDefaults(suiteName: name) else { throw RequestError("No test defaults") }
        defer {
            defaults.removePersistentDomain(forName: name)
            try? FileManager.default.removeItem(at: scratch)
        }

        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        app.finishLaunching()
        let manager = LocalServerManager(defaults: defaults)
        manager.backendMode = .local
        manager.shareOnLAN = false
        manager.port = Int(port)
        manager.libraryPath = scratch.path
        let store = AppStore(
            defaultServerURL: "http://127.0.0.1:\(port)",
            cache: OfflineCache(directory: scratch.appendingPathComponent("images")),
            guideStore: OfflineGuideStore(directory: scratch.appendingPathComponent("guide")),
            uploadQueue: UploadQueue(directory: scratch.appendingPathComponent("uploads")),
            userDefaults: defaults, session: URLSession(configuration: .ephemeral)
        )
        guard let client = store.client else { throw RequestError("No test library client") }
        let snapshot = try await client.fetchState()
        store.state = snapshot
        store.jobs = snapshot.jobs ?? LaneJobs()
        store.queue = snapshot.queue
        store.connectionStatus = .online
        store.scanBatch = store.batches.last ?? "box01"

        for dark in [false, true] {
            let size = dark ? NSSize(width: 1000, height: 748) : NSSize(width: 1220, height: 840)
            let name = dark ? "dark" : "light"
            app.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            let root = RootNavigationView()
                .environmentObject(store).environmentObject(manager)
                .frame(width: size.width, height: size.height)
                .preferredColorScheme(dark ? .dark : .light)
            let view = NSHostingView(rootView: root)
            let rect = NSRect(origin: .zero, size: size)
            let window = NSWindow(contentRect: rect, styleMask: .borderless, backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.appearance = app.appearance
            view.appearance = app.appearance
            window.contentView = view
            view.frame = rect
            defer { window.close() }

            for tab in AppTab.allCases {
                store.selectedTab = tab
                view.layoutSubtreeIfNeeded()
                window.displayIfNeeded()
                // Give SwiftUI a chance to fetch local thumbnails and finish the tab transition.
                try await Task.sleep(for: .seconds(1))
                view.layoutSubtreeIfNeeded()
                view.displayIfNeeded()
                let file = "mac-\(name)-\(tab.rawValue).png"
                guard store.selectedTab == tab, let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) else {
                    throw RequestError("Unable to render \(file)")
                }
                view.cacheDisplay(in: view.bounds, to: bitmap)
                guard let data = bitmap.representation(using: .png, properties: [:]) else {
                    throw RequestError("Unable to encode \(file)")
                }
                try data.write(to: output.appendingPathComponent(file), options: .withoutOverwriting)
                print("Saved \(file)")
            }
        }
    }
}

private struct RequestError: LocalizedError {
    let errorDescription: String?
    init(_ description: String) { errorDescription = description }
}

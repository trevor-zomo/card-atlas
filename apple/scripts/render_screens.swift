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

        @MainActor
        func capture<Content: View>(_ content: Content, dark: Bool, sheet: String? = nil) async throws {
            let rootSize = dark ? NSSize(width: 1000, height: 748) : NSSize(width: 1220, height: 840)
            let size = sheet == nil ? rootSize : NSSize(width: 720, height: 825)
            let name = dark ? "dark" : "light"
            app.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            let root = content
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

            let tabs = sheet == nil ? AppTab.allCases : [store.selectedTab]
            for tab in tabs {
                store.selectedTab = tab
                view.layoutSubtreeIfNeeded()
                window.displayIfNeeded()
                // Give SwiftUI a chance to fetch local thumbnails and finish the tab transition.
                try await Task.sleep(for: .seconds(1))
                view.layoutSubtreeIfNeeded()
                view.displayIfNeeded()
                let file = "mac-\(name)-\(sheet ?? tab.rawValue).png"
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

        for dark in [false, true] {
            try await capture(RootNavigationView(), dark: dark)
            guard let home = snapshot.home else { continue }
            if home.gradingCenter != nil {
                try await capture(GradingCenterView(), dark: dark, sheet: "grading")
                try await capture(GradingCenterView(initial: .draft), dark: dark, sheet: "draft")
                if let copy = snapshot.cards.first(where: { !CardLogic.isRescan($0) && !$0.cardCode.isEmpty }) {
                    try await capture(GradingCenterView(cardID: copy.id), dark: dark, sheet: "inspect")
                }
            }
            if home.quickReview != nil {
                try await capture(QuickReviewView(scope: ""), dark: dark, sheet: "quick")
            }
            if let warning = snapshot.scanRepairs?.first(where: { $0.kind == "pair" }) {
                try await capture(ScanRepairView(cardID: warning.id, kind: "pair"), dark: dark, sheet: "repair")
            }
            if home.inbox != nil {
                try await capture(InboxView(initial: .groups()), dark: dark, sheet: "inbox")
                if !home.reviewItems(group: "").isEmpty {
                    try await capture(InboxView(initial: .review()), dark: dark, sheet: "review")
                }
            }
            if let load = home.loads?.first {
                try await capture(InboxView(initial: .receipt(load.id)), dark: dark, sheet: "receipt")
            }
            if home.storage != nil {
                try await capture(StorageView(initial: .boxes), dark: dark, sheet: "storage")
                try await capture(StorageView(initial: .pulls()), dark: dark, sheet: "pulls")
                if let card = snapshot.cards.first(where: { $0.location != nil && !CardLogic.isRescan($0) }) {
                    try await capture(StorageView(initial: .card(card.id)), dark: dark, sheet: "location")
                }
            }
        }
    }
}

private struct RequestError: LocalizedError {
    let errorDescription: String?
    init(_ description: String) { errorDescription = description }
}

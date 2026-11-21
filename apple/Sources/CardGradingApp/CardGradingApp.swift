import CardGradingKit
import SwiftUI

#if os(macOS)
import AppKit
#endif

@main
struct CardGradingApp: App {
    @StateObject private var store: AppStore
    #if os(macOS)
    @StateObject private var server = LocalServerManager()
    #else
    @Environment(\.scenePhase) private var scenePhase
    #endif

    init() {
        #if os(macOS)
        _store = StateObject(wrappedValue: AppStore(defaultServerURL: "http://127.0.0.1:8765"))
        #else
        _store = StateObject(wrappedValue: AppStore(defaultServerURL: "http://localhost:8765"))
        #endif
    }

    var body: some Scene {
        WindowGroup("Card Grading", id: "main") {
            RootNavigationView()
                .environmentObject(store)
                #if os(macOS)
                .environmentObject(server)
                #endif
                .task {
                    #if os(macOS)
                    await server.ensureRunning(store: store)
                    #endif
                    await store.bootstrap()
                }
                #if os(iOS)
                // back in front (after a card show, say): the Mac may be in reach again
                .onChange(of: scenePhase) { _, phase in
                    if phase == .active {
                        Task { await store.cameToFront() }
                    }
                }
                #endif
        }
        #if os(macOS)
        .defaultSize(width: 1220, height: 840)
        .commands {
            CommandMenu("View") {
                Button("Discover") { store.selectedTab = .home }
                    .keyboardShortcut("1", modifiers: .command)
                Button("Scan") { store.selectedTab = .scan }
                    .keyboardShortcut("2", modifiers: .command)
                Button("Cards") { store.selectedTab = .cards }
                    .keyboardShortcut("3", modifiers: .command)
                Button("Sets") { store.selectedTab = .sets }
                    .keyboardShortcut("4", modifiers: .command)
                Button("Tools") { store.selectedTab = .tools }
                    .keyboardShortcut("5", modifiers: .command)
                Divider()
                Button("Scan Feeder Now") { Task { await store.startScan() } }
                    .keyboardShortcut("s", modifiers: [.command, .shift])
                    .disabled(store.isJobRunning || !store.state.scanner || !store.connectionStatus.isOnline)
                Button("Refresh Library") { Task { await store.refresh() } }
                    .keyboardShortcut("r", modifiers: .command)
            }
        }
        #endif

        #if os(macOS)
        MenuBarExtra {
            MenuBarView()
                .environmentObject(store)
                .environmentObject(server)
        } label: {
            Label {
                Text(store.setAsideCards.isEmpty ? "Cards" : "Cards (\(store.setAsideCards.count))")
            } icon: {
                Image(systemName: store.setAsideCards.isEmpty ? "rectangle.stack" : "rectangle.stack.badge.exclamationmark")
            }
        }
        .menuBarExtraStyle(.window)
        #endif
    }
}

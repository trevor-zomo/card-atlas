import CardGradingKit
import SwiftUI

#if os(macOS)
import AppKit

@MainActor
final class CardAtlasAppDelegate: NSObject, NSApplicationDelegate {
    var server: LocalServerManager?
    var store: AppStore?

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let server, let store else { return .terminateNow }
        return server.requestQuit(store: store) { approved in
            sender.reply(toApplicationShouldTerminate: approved)
        }
    }
}
#else
import UIKit
#endif

@main
struct CardGradingApp: App {
    @StateObject private var store: AppStore
    #if os(macOS)
    @StateObject private var server: LocalServerManager
    @NSApplicationDelegateAdaptor(CardAtlasAppDelegate.self) private var appDelegate
    #else
    @Environment(\.scenePhase) private var scenePhase
    #endif

    init() {
        #if os(macOS)
        let setup = CommandLine.arguments.dropFirst().contains("--setup-mac-reader")
        let manager = LocalServerManager(setupMacReader: setup)
        _server = StateObject(wrappedValue: manager)
        _store = StateObject(wrappedValue: AppStore(startDisconnected: manager.backendMode == .local && manager.macReaderOnly))
        #else
        _store = StateObject(wrappedValue: AppStore(defaultServerURL: AppStore.defaultNASServerURL))
        #endif
    }

    var body: some Scene {
        WindowGroup("CardAtlas", id: "main") {
            RootNavigationView()
                .environmentObject(store)
                #if os(macOS)
                .environmentObject(server)
                #endif
                .preferredColorScheme(store.appearance.colorScheme)
                .onAppear { Self.applyAppearance(store.appearance) }
                .onChange(of: store.appearance) { _, mode in Self.applyAppearance(mode) }
                .task {
                    #if os(macOS)
                    appDelegate.server = server
                    appDelegate.store = store
                    await server.ensureRunning(store: store)
                    #endif
                    await store.bootstrap()
                }
                #if os(iOS)
                // back in front (after a card show, say): the server may be in reach again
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
            CommandGroup(replacing: .appTermination) {
                Button("Quit CardAtlas") {
                    NSApplication.shared.terminate(nil)
                }
                .keyboardShortcut("q", modifiers: .command)
                .disabled(server.changingServerWouldInterruptJobs(store: store))
            }
            CommandMenu("View") {
                Button("Discover") { store.selectedTab = .home }
                    .keyboardShortcut("1", modifiers: .command)
                Button("Add cards") { store.selectedTab = .scan }
                    .keyboardShortcut("2", modifiers: .command)
                Button("Cards") { store.selectedTab = .cards }
                    .keyboardShortcut("3", modifiers: .command)
                Button("Sets") { store.selectedTab = .sets }
                    .keyboardShortcut("4", modifiers: .command)
                Button("Tools") { store.selectedTab = .tools }
                    .keyboardShortcut("5", modifiers: .command)
                Divider()
                Button("Review feeder pass…") { confirmFeederFromMenu(store) }
                    .keyboardShortcut("s", modifiers: [.command, .shift])
                    .disabled(!store.canScan)
                Button("Refresh the library") { Task { await store.refresh() } }
                    .keyboardShortcut("r", modifiers: .command)
            }
        }
        #endif

        #if os(macOS)
        MenuBarExtra {
            MenuBarView()
                .environmentObject(store)
                .environmentObject(server)
                .preferredColorScheme(store.appearance.colorScheme)
        } label: {
            Label {
                Text(store.setAsideCards.isEmpty ? "CardAtlas" : "CardAtlas (\(store.setAsideCards.count))")
            } icon: {
                Image(systemName: store.setAsideCards.isEmpty ? "rectangle.stack" : "rectangle.stack.fill")
            }
        }
        .menuBarExtraStyle(.window)
        #endif
    }

    @MainActor
    private static func applyAppearance(_ appearance: AppAppearance) {
        #if os(macOS)
        NSApp?.appearance = switch appearance {
        case .system: nil
        case .light: NSAppearance(named: .aqua)
        case .dark: NSAppearance(named: .darkAqua)
        }
        #else
        let style: UIUserInterfaceStyle = switch appearance {
        case .system: .unspecified
        case .light: .light
        case .dark: .dark
        }
        for scene in UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }) {
            for window in scene.windows {
                window.overrideUserInterfaceStyle = style
            }
        }
        #endif
    }
}

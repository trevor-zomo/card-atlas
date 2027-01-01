import CardGradingKit
import SwiftUI

/// A confirmed write stays confirmed if the following read fails. Use the same
/// feedback and undo behavior for review decisions, moves, and the pull list.
@MainActor
final class CollectionSave: ObservableObject {
    @Published private(set) var busy = false
    @Published var completedMove: UUID?
    @Published var problem: String?
    @Published private(set) var notice: String?
    @Published private(set) var receipt: String?

    func saved(_ message: String, _ id: String? = nil) {
        notice = message.isEmpty ? nil : message
        receipt = id?.isEmpty == true ? nil : id
        problem = nil
    }

    func perform(_ store: AppStore,
                 write: @escaping @MainActor (APIClient) async throws -> (String, String?),
                 after: @escaping @MainActor () -> Void = {}) {
        guard !busy, store.connectionStatus.isOnline, let client = store.client else { return }
        busy = true
        problem = nil
        Task {
            defer { busy = false }
            do {
                let (message, id) = try await write(client)
                guard store.isCurrent(client) else { return }
                saved(message, id)
                await store.refresh()
                guard store.isCurrent(client) else { return }
                if !store.connectionStatus.isOnline {
                    problem = "Saved. Reconnect to see your updated library."
                }
                after()
            } catch {
                if store.isCurrent(client) { problem = error.localizedDescription }
            }
        }
    }
}

struct CollectionFeedback: View {
    @EnvironmentObject private var store: AppStore
    @ObservedObject var save: CollectionSave

    var body: some View {
        if let error = save.problem ?? (store.connectionStatus.isOnline ? nil : "Reconnect to save changes.") {
            HStack {
                Text(error).font(.note).foregroundStyle(AppColors.warn)
                Spacer()
                Button("Reload") {
                    Task {
                        await store.refresh()
                        if store.connectionStatus.isOnline { save.problem = nil }
                    }
                }.buttonStyle(.tonal)
            }
            .padding(12).background(AppColors.panelBackground)
        } else if let message = save.notice {
            HStack {
                Text(message).font(.note).foregroundStyle(AppColors.ink)
                Spacer()
                if let id = save.receipt {
                    Button("Undo") {
                        save.perform(store) { client in
                            _ = try await client.undoChange(id)
                            return ("Change undone.", nil)
                        }
                    }.buttonStyle(.tonal(.accent))
                }
                Button("Dismiss", systemImage: "xmark") { save.saved("") }
                    .labelStyle(.iconOnly).buttonStyle(.tonal)
            }
            .padding(12).background(AppColors.panelBackground)
        }
    }
}

/// Full-resolution zoom is separate from the compact, oriented evidence shown in a stack.
struct CatalogFace: View {
    @EnvironmentObject private var store: AppStore
    let card: Card
    let side: RepairSide
    var angle = 0
    var height: CGFloat = 240
    var requireCurrent = false
    var availability: ((Bool) -> Void)?
    @State private var zoom = false

    private var path: String { side == .front ? card.frontFile : card.backFile }
    private var version: Int { store.imageVersions[card.id] ?? 0 }

    private var imageIdentity: String {
        guard requireCurrent else { return path }
        return "\(path)|\(card.editVersion ?? "")|\(card.imageRevision ?? "")|\(card.scannedAt)|\(version)"
    }

    var body: some View {
        Button { zoom = true } label: {
            GeometryReader { area in
                let sideways = angle % 180 != 0
                CachedCardImage(relativePath: path, width: 1080, version: version,
                                requireCurrent: requireCurrent, onAvailability: availability)
                    .id(imageIdentity)
                    .frame(width: sideways ? area.size.height : area.size.width,
                           height: sideways ? area.size.width : area.size.height)
                    .rotationEffect(.degrees(Double(angle)))
                    .position(x: area.size.width / 2, y: area.size.height / 2)
            }
            .frame(maxWidth: .infinity).frame(height: height)
            .background(AppColors.raisedBackground).clipShape(RoundedRectangle(cornerRadius: 10))
        }
        .buttonStyle(.plain).disabled(path.isEmpty)
        .accessibilityLabel("Enlarge \(side.rawValue) of \(card.id)")
        .sheet(isPresented: $zoom) {
            ZoomableImageSheet(relativePath: path, title: "\(CardLogic.nice(side.rawValue)) · \(card.id)",
                               version: version, geometry: nil, initialShowOverlay: false, rotation: angle,
                               requireCurrent: requireCurrent)
        }
    }
}

struct CatalogPair: View {
    let card: Card
    var detail: IdentityDetail?
    var height: CGFloat = 240
    var requireCurrent = false
    var availability: ((RepairSide, Bool) -> Void)?

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            ForEach(RepairSide.allCases, id: \.self) { side in
                VStack(spacing: 5) {
                    let angle = side == .front ? detail?.frontRotation : detail?.backRotation
                    CatalogFace(card: card, side: side, angle: angle ?? 0, height: height,
                                requireCurrent: requireCurrent) { availability?(side, $0) }
                    Text(side == .front ? "Front" : "Back").font(.note).foregroundStyle(AppColors.muted)
                }
            }
        }
    }
}

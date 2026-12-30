import CardGradingKit
import SwiftUI

#if os(macOS)
import AppKit
typealias PlatformImage = NSImage
#else
import UIKit
typealias PlatformImage = UIImage
#endif

/// Loads card images through `AppStore` + `OfflineCache` so tiles and full-res scans work online and offline.
struct CachedCardImage: View {
    @EnvironmentObject private var store: AppStore

    let relativePath: String
    let width: Int?
    let version: Int
    var contentMode: ContentMode = .fit
    var darkStage: Bool = false
    var requireCurrent = false
    var onAvailability: ((Bool) -> Void)?

    @State private var image: PlatformImage?
    @State private var isLoading: Bool = false

    private var taskKey: String {
        let base = "\(store.imageCacheKey(relativePath))|\(width ?? 0)|\(version)|\(requireCurrent)"
        guard requireCurrent else { return base }
        let clientKey = store.currentClientID?.uuidString ?? "none"
        return "\(base)|\(clientKey)|\(store.connectionStatus.isOnline)"
    }

    var body: some View {
        Group {
            if let image {
                #if os(macOS)
                Image(nsImage: image)
                    .resizable()
                    .aspectRatio(contentMode: contentMode)
                #else
                Image(uiImage: image)
                    .resizable()
                    .aspectRatio(contentMode: contentMode)
                #endif
            } else if relativePath.isEmpty {
                placeholder("No image", icon: "photo")
            } else if isLoading {
                ZStack {
                    placeholderFill
                    ProgressView()
                        .controlSize(.small)
                        .tint(darkStage ? .white.opacity(0.7) : nil)
                }
            } else {
                placeholder("Unavailable", icon: "exclamationmark.triangle")
            }
        }
        .task(id: taskKey) {
            onAvailability?(false)
            // An unavailable comparison face must never keep showing the previous image.
            image = nil
            guard !relativePath.isEmpty else {
                isLoading = false
                return
            }
            isLoading = true
            let data = await store.loadImageData(
                relativePath: relativePath,
                width: width,
                forceRefresh: version > 0, requireCurrent: requireCurrent
            )
            if !Task.isCancelled {
                if let data, let decoded = PlatformImage(data: data) {
                    image = decoded
                    onAvailability?(true)
                }
                isLoading = false
            }
        }
    }

    private var placeholderFill: Color {
        darkStage ? AppColors.stageElevated : AppColors.chipBackground
    }

    private func placeholder(_ label: String, icon: String) -> some View {
        ZStack {
            placeholderFill
            VStack(spacing: 4) {
                Image(systemName: icon)
                    .font(.note)
                    .foregroundStyle(darkStage ? Color.white.opacity(0.35) : AppColors.muted.opacity(0.7))
                Text(label)
                    .font(.fine)
                    .foregroundStyle(darkStage ? Color.white.opacity(0.45) : AppColors.muted)
            }
        }
    }
}

/// Loads magnified full-resolution corner crops via `AppStore.loadCornerImageData` for the 4-Corner Loupe Grid.
struct CachedCornerImage: View {
    @EnvironmentObject private var store: AppStore

    let cardId: String
    let side: String
    let corner: CornerPosition
    var version: Int = 0
    var contentMode: ContentMode = .fill

    @State private var image: PlatformImage?
    @State private var isLoading: Bool = true
    @State private var loadFailed: Bool = false

    private var taskKey: String {
        "\(store.cornerCacheKey(cardId: cardId, side: side, corner: corner))|\(version)"
    }

    var body: some View {
        Group {
            if let image {
                #if os(macOS)
                Image(nsImage: image)
                    .resizable()
                    .aspectRatio(contentMode: contentMode)
                #else
                Image(uiImage: image)
                    .resizable()
                    .aspectRatio(contentMode: contentMode)
                #endif
            } else if isLoading {
                ZStack {
                    AppColors.stageElevated
                    ProgressView()
                        .controlSize(.small)
                        .tint(.white.opacity(0.75))
                }
            } else {
                ZStack {
                    AppColors.stageElevated
                    VStack(spacing: 4) {
                        Image(systemName: loadFailed ? "viewfinder.trianglebadge.exclamationmark" : "viewfinder")
                            .font(.note)
                            .foregroundStyle(.white.opacity(0.35))
                        Text("No crop")
                            .font(.fine)
                            .foregroundStyle(.white.opacity(0.45))
                    }
                }
            }
        }
        .task(id: taskKey) {
            isLoading = true
            loadFailed = false
            image = nil
            let data = await store.loadCornerImageData(
                cardId: cardId,
                side: side,
                corner: corner,
                forceRefresh: version > 0
            )
            if !Task.isCancelled {
                if let data, let decoded = PlatformImage(data: data) {
                    image = decoded
                } else {
                    loadFailed = true
                }
                isLoading = false
            }
        }
    }
}

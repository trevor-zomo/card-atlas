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

    @State private var image: PlatformImage?
    @State private var isLoading: Bool = false

    private var taskKey: String {
        "\(relativePath)|\(width ?? 0)|\(version)|\(store.serverURLString)"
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
            guard !relativePath.isEmpty else {
                image = nil
                isLoading = false
                return
            }
            isLoading = (image == nil)
            let data = await store.loadImageData(
                relativePath: relativePath,
                width: width,
                forceRefresh: version > 0
            )
            if !Task.isCancelled {
                if let data, let decoded = PlatformImage(data: data) {
                    image = decoded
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
                    .font(.caption)
                    .foregroundStyle(darkStage ? Color.white.opacity(0.35) : Color.secondary.opacity(0.7))
                Text(label)
                    .font(.caption2)
                    .foregroundStyle(darkStage ? Color.white.opacity(0.45) : Color.secondary)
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
        "\(cardId)|\(side)|\(corner.shortLabel)|\(version)|\(store.serverURLString)"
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
                            .font(.caption)
                            .foregroundStyle(.white.opacity(0.35))
                        Text("No crop")
                            .font(.caption2)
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

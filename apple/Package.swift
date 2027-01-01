// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "CardGrading",
    platforms: [
        .macOS(.v14),
        .iOS(.v17),
    ],
    products: [
        .library(
            name: "CardGradingKit",
            targets: ["CardGradingKit"]
        ),
        .executable(
            name: "CardGradingApp",
            targets: ["CardGradingApp"]
        ),
    ],
    targets: [
        .target(
            name: "CardGradingKit",
            path: "Sources/CardGradingKit"
        ),
        .executableTarget(
            name: "CardGradingApp",
            dependencies: ["CardGradingKit"],
            path: "Sources/CardGradingApp",
            exclude: [
                "iOS",
            ]
        ),
        .executableTarget(
            name: "CardGradingSelfTest",
            dependencies: ["CardGradingKit"],
            path: "Sources/CardGradingSelfTest"
        ),
        .testTarget(
            name: "CardGradingKitTests",
            dependencies: ["CardGradingKit"],
            path: "Tests/CardGradingKitTests"
        ),
    ]
)

#if os(macOS)
// A standalone local process. The iOS and macOS app targets never link its entry point.
package.products.append(.executable(name: "CardAtlasReader", targets: ["CardAtlasReader"]))
package.targets.append(.executableTarget(name: "CardAtlasReader", dependencies: ["CardGradingKit"]))
#endif

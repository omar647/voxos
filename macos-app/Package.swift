// swift-tools-version:5.9
// VoxOS menu-bar app. `swift build` / `swift test` from this folder; scripts/build_app.sh assembles VoxOS.app.
import PackageDescription

let package = Package(
    name: "VoxOSApp",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "VoxOS", targets: ["VoxOSApp"]),
        .library(name: "VoxOSCore", targets: ["VoxOSCore"]),
    ],
    targets: [
        // Everything that isn't UI: command building, output parsing, settings, environment checks, the child process.
        .target(name: "VoxOSCore"),
        .executableTarget(name: "VoxOSApp", dependencies: ["VoxOSCore"]),
        .testTarget(name: "VoxOSCoreTests", dependencies: ["VoxOSCore"]),
    ]
)

// swift-tools-version:5.9
// Build: sh scripts/build_mac_helper.sh  (needs Xcode or the Command Line Tools: xcode-select --install)
import PackageDescription

let package = Package(
    name: "mac_audiotap",
    platforms: [.macOS(.v13)],
    targets: [
        .executableTarget(
            name: "mac_audiotap",
            path: "Sources/mac_audiotap",
            linkerSettings: [
                .linkedFramework("ScreenCaptureKit"),
                .linkedFramework("CoreMedia"),
                .linkedFramework("CoreGraphics"),
            ]
        )
    ]
)

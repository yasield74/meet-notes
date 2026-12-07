// mac_audiotap: captures macOS system audio (or one app's audio) with ScreenCaptureKit
// and streams it to MeetNotes.
//
// Protocol (used by src/meetnotes/audio/mac_capture.py):
//   mac_audiotap check                 -> stdout: {"screen_recording": true|false}
//   mac_audiotap request               -> asks for Screen Recording permission, same output as check
//   mac_audiotap list                  -> stdout: {"apps": [{"bundle_id", "name", "pid"}, ...]}
//   mac_audiotap capture [--app ID] [--sample-rate 48000] [--channels 2] [--exclude-pid PID]
//       stdout: raw interleaved float32 little-endian PCM, nothing else
//       stderr: one JSON object per line: {"event": "started"|"warning"|"error", ...}
//       Stops when stdin closes (so it never outlives the app), or on SIGTERM/SIGINT.
//
// --app takes a bundle id (com.microsoft.teams2) or an app name (Microsoft Teams); without it
// all system audio is captured. The parent process (MeetNotes itself, e.g. its audio player)
// and this helper are always excluded.

import CoreGraphics
import CoreMedia
import Foundation
import ScreenCaptureKit

// MARK: - output helpers

func emit(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) else { return }
    var line = data
    line.append(0x0A)
    line.withUnsafeBytes { raw in _ = write(STDERR_FILENO, raw.baseAddress, raw.count) }
}

func printJSON(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) else { return }
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
}

func fail(_ message: String, code: String = "error") -> Never {
    emit(["event": "error", "code": code, "message": message])
    exit(1)
}

/// Writes all bytes to stdout; exits quietly if the reader went away.
func writeAll(_ ptr: UnsafeRawPointer, _ count: Int) {
    var offset = 0
    while offset < count {
        let n = write(STDOUT_FILENO, ptr + offset, count - offset)
        if n < 0 {
            if errno == EINTR { continue }
            exit(0)  // EPIPE: MeetNotes stopped reading
        }
        offset += n
    }
}

let permissionHint =
    "Allow screen and system audio recording for MeetNotes (or the Terminal you started it from) in "
    + "System Settings → Privacy & Security → Screen & System Audio Recording, then restart MeetNotes."

func isPermissionError(_ error: Error) -> Bool {
    let ns = error as NSError
    // SCStreamError.userDeclined, and the TCC denial some macOS versions report instead
    return (ns.domain == SCStreamErrorDomain && ns.code == SCStreamError.Code.userDeclined.rawValue)
        || ns.code == -3801
}

// MARK: - arguments

let args = Array(CommandLine.arguments.dropFirst())
let command = args.first ?? "help"

func option(_ name: String) -> String? {
    guard let i = args.firstIndex(of: name), i + 1 < args.count else { return nil }
    return args[i + 1]
}

// MARK: - capture

final class Tap: NSObject, SCStreamOutput, SCStreamDelegate {
    let channels: Int
    let sampleRate: Double
    private var buffer: [Float] = []
    private var warnedFormat = false

    init(channels: Int, sampleRate: Double) {
        self.channels = channels
        self.sampleRate = sampleRate
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, sb.isValid, CMSampleBufferDataIsReady(sb) else { return }
        guard let fmt = CMSampleBufferGetFormatDescription(sb),
              let asbdPtr = CMAudioFormatDescriptionGetStreamBasicDescription(fmt)
        else { return }
        let asbd = asbdPtr.pointee
        let isFloat = asbd.mFormatFlags & kAudioFormatFlagIsFloat != 0
        guard isFloat, asbd.mBitsPerChannel == 32 else {
            if !warnedFormat {
                warnedFormat = true
                emit(["event": "warning", "message": "Unsupported audio format (\(asbd.mBitsPerChannel)-bit, float=\(isFloat))"])
            }
            return
        }
        if !warnedFormat && abs(asbd.mSampleRate - sampleRate) > 1 {
            warnedFormat = true
            emit(["event": "warning", "message": "Audio arrives at \(Int(asbd.mSampleRate)) Hz instead of \(Int(sampleRate)) Hz"])
        }

        var sizeNeeded = 0
        CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sb, bufferListSizeNeededOut: &sizeNeeded, bufferListOut: nil, bufferListSize: 0,
            blockBufferAllocator: nil, blockBufferMemoryAllocator: nil, flags: 0, blockBufferOut: nil)
        guard sizeNeeded > 0 else { return }
        let raw = UnsafeMutableRawPointer.allocate(byteCount: sizeNeeded, alignment: 16)
        defer { raw.deallocate() }
        let abl = raw.bindMemory(to: AudioBufferList.self, capacity: 1)
        var block: CMBlockBuffer?
        let status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sb, bufferListSizeNeededOut: nil, bufferListOut: abl, bufferListSize: sizeNeeded,
            blockBufferAllocator: nil, blockBufferMemoryAllocator: nil,
            flags: kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment, blockBufferOut: &block)
        guard status == noErr else { return }

        let buffers = UnsafeMutableAudioBufferListPointer(abl)
        guard buffers.count > 0 else { return }
        let frames = CMSampleBufferGetNumSamples(sb)
        let srcChannels = max(1, Int(asbd.mChannelsPerFrame))
        let nonInterleaved = asbd.mFormatFlags & kAudioFormatFlagIsNonInterleaved != 0
        let out = channels
        if buffer.count != frames * out {
            buffer = [Float](repeating: 0, count: frames * out)
        }

        buffer.withUnsafeMutableBufferPointer { dst in
            if nonInterleaved {
                // one AudioBuffer per channel (what ScreenCaptureKit normally delivers)
                for c in 0..<out {
                    let b = buffers[min(c, buffers.count - 1)]
                    guard let p = b.mData?.assumingMemoryBound(to: Float.self) else { continue }
                    let n = min(frames, Int(b.mDataByteSize) / 4)
                    for i in 0..<n { dst[i * out + c] = p[i] }
                    for i in n..<frames { dst[i * out + c] = 0 }
                }
            } else {
                let b = buffers[0]
                guard let p = b.mData?.assumingMemoryBound(to: Float.self) else { return }
                let n = min(frames, Int(b.mDataByteSize) / 4 / srcChannels)
                for i in 0..<frames {
                    for c in 0..<out {
                        dst[i * out + c] = i < n ? p[i * srcChannels + min(c, srcChannels - 1)] : 0
                    }
                }
            }
        }
        buffer.withUnsafeBytes { bytes in writeAll(bytes.baseAddress!, bytes.count) }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        if isPermissionError(error) {
            fail(permissionHint, code: "permission")
        }
        fail("Capture stopped: \(error.localizedDescription)", code: "stopped")
    }
}

var activeStream: SCStream?
var activeTap: Tap?
var signalSources: [DispatchSourceSignal] = []

func stopAndExit() -> Never {
    let sem = DispatchSemaphore(value: 0)
    if let s = activeStream {
        s.stopCapture { _ in sem.signal() }
        _ = sem.wait(timeout: .now() + 2)
    }
    exit(0)
}

func shareableContent() async -> SCShareableContent {
    do {
        return try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
    } catch {
        if isPermissionError(error) || !CGPreflightScreenCaptureAccess() {
            fail(permissionHint, code: "permission")
        }
        fail("Could not list shareable content: \(error.localizedDescription)")
    }
}

func listApps() async {
    let content = await shareableContent()
    var seen = Set<String>()
    var apps: [[String: Any]] = []
    for app in content.applications {
        let id = app.bundleIdentifier
        guard !id.isEmpty, !app.applicationName.isEmpty, app.processID != getpid(), !seen.contains(id) else { continue }
        seen.insert(id)
        apps.append(["bundle_id": id, "name": app.applicationName, "pid": Int(app.processID)])
    }
    apps.sort { ($0["name"] as! String).localizedCaseInsensitiveCompare($1["name"] as! String) == .orderedAscending }
    printJSON(["apps": apps])
    exit(0)
}

func capture() async {
    let sampleRate = Int(option("--sample-rate") ?? "48000") ?? 48000
    let channels = max(1, min(2, Int(option("--channels") ?? "2") ?? 2))
    let wanted = option("--app")
    var excluded: Set<pid_t> = [getpid(), getppid()]
    if let p = option("--exclude-pid"), let pid = pid_t(p) { excluded.insert(pid) }

    if !CGPreflightScreenCaptureAccess() {
        _ = CGRequestScreenCaptureAccess()  // shows the system prompt the first time
        fail(permissionHint, code: "permission")
    }
    let content = await shareableContent()
    guard let display = content.displays.first else { fail("No display found") }

    let filter: SCContentFilter
    var description = "All system audio"
    if let wanted = wanted, !wanted.isEmpty {
        let needle = wanted.lowercased()
        let apps = content.applications.filter {
            $0.bundleIdentifier.lowercased() == needle || $0.applicationName.lowercased() == needle
        }
        guard !apps.isEmpty else { fail("\(wanted) is not running", code: "app_not_running") }
        filter = SCContentFilter(display: display, including: apps, exceptingWindows: [])
        description = apps[0].applicationName
    } else {
        let mine = content.applications.filter { excluded.contains($0.processID) }
        filter = SCContentFilter(display: display, excludingApplications: mine, exceptingWindows: [])
    }

    let cfg = SCStreamConfiguration()
    cfg.capturesAudio = true
    cfg.excludesCurrentProcessAudio = true
    cfg.sampleRate = sampleRate
    cfg.channelCount = channels
    // ScreenCaptureKit always captures video too: keep it as small and slow as possible.
    cfg.width = 2
    cfg.height = 2
    cfg.minimumFrameInterval = CMTime(value: 1, timescale: 1)
    cfg.showsCursor = false

    let tap = Tap(channels: channels, sampleRate: Double(sampleRate))
    let stream = SCStream(filter: filter, configuration: cfg, delegate: tap)
    do {
        // a screen output must exist or ScreenCaptureKit logs an error for every video frame
        try stream.addStreamOutput(tap, type: .screen, sampleHandlerQueue: DispatchQueue(label: "video"))
        try stream.addStreamOutput(tap, type: .audio, sampleHandlerQueue: DispatchQueue(label: "audio", qos: .userInteractive))
        try await stream.startCapture()
    } catch {
        if isPermissionError(error) { fail(permissionHint, code: "permission") }
        fail("Could not start capture: \(error.localizedDescription)")
    }
    activeStream = stream
    activeTap = tap
    emit(["event": "started", "sample_rate": sampleRate, "channels": channels, "source": description])

    // stdin closing means MeetNotes stopped (or died): stop capturing.
    Thread.detachNewThread {
        var byte: UInt8 = 0
        while read(STDIN_FILENO, &byte, 1) > 0 {}
        stopAndExit()
    }
}

// MARK: - main

signal(SIGPIPE, SIG_IGN)
for sig in [SIGTERM, SIGINT] {
    signal(sig, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    src.setEventHandler { stopAndExit() }
    src.resume()
    signalSources.append(src)
}

switch command {
case "check":
    printJSON(["screen_recording": CGPreflightScreenCaptureAccess()])
    exit(0)
case "request":
    printJSON(["screen_recording": CGRequestScreenCaptureAccess()])
    exit(0)
case "list":
    Task { await listApps() }
case "capture":
    Task { await capture() }
default:
    FileHandle.standardError.write(
        "usage: mac_audiotap check | request | list | capture [--app ID] [--sample-rate N] [--channels 1|2] [--exclude-pid PID]\n"
            .data(using: .utf8)!)
    exit(command == "help" ? 0 : 2)
}
dispatchMain()

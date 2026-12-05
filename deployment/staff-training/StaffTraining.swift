import AppKit
import Foundation
import SwiftUI

final class Runtime: ObservableObject {
    @Published var status = "Ready to start"
    @Published var running = false
    @Published var starting = false
    private var process: Process?
    private var generation = UUID()
    let url = URL(string: "http://127.0.0.1:3440/training")!
    var data: URL {
        if let override = ProcessInfo.processInfo.environment["STAFF_TRAINING_DATA"] { return URL(fileURLWithPath: override) }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/HiddenOasis/StaffTraining")
    }
    var executable: URL { Bundle.main.resourceURL!.appendingPathComponent("StaffTrainingRuntime/StaffTrainingRuntime") }
    func child(_ args: [String]) throws -> Process {
        let p = Process()
        p.executableURL = executable
        p.arguments = args + ["--data", data.path]
        let inherited = ProcessInfo.processInfo.environment
        p.environment = ["HOME": FileManager.default.homeDirectoryForCurrentUser.path,
                         "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": inherited["TMPDIR"] ?? "/tmp", "LANG": "en_US.UTF-8"]
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        try p.run()
        return p
    }
    func start() {
        guard !starting && !running && process == nil else { return }
        starting = true; status = "Opening your practice…"
        let attempt = UUID(); generation = attempt
        do {
            let p = try child(["--serve"]); process = p
            DispatchQueue.global().async {
                var healthy = false
                for _ in 0..<90 {
                    if !p.isRunning { break }
                    let gate = DispatchSemaphore(value: 0)
                    var request = URLRequest(url: URL(string: "http://127.0.0.1:3440/api/training/catalogue")!)
                    request.timeoutInterval = 2
                    URLSession.shared.dataTask(with: request) { bytes, response, _ in
                        defer { gate.signal() }
                        if (response as? HTTPURLResponse)?.statusCode == 200, let bytes,
                           let payload = try? JSONSerialization.jsonObject(with: bytes) as? [String: Any],
                           payload["environment"] as? String == "isolated-training" { healthy = true }
                    }.resume()
                    _ = gate.wait(timeout: .now() + 3)
                    if healthy { break }
                    Thread.sleep(forTimeInterval: 0.5)
                }
                DispatchQueue.main.async {
                    guard self.generation == attempt else { return }
                    self.starting = false
                    if healthy && p.isRunning {
                        self.running = true; self.status = "Training is running on this computer"
                        NSWorkspace.shared.open(self.url)
                        p.terminationHandler = { _ in DispatchQueue.main.async {
                            if self.generation == attempt { self.running = false; self.process = nil; self.status = "Training stopped. Your saved work is kept." }
                        }}
                    } else {
                        self.stop(); self.status = "Could not open training. Check launcher-error.log or the logs folder with your trainer."
                    }
                }
            }
        } catch { starting = false; status = "Runtime missing. Ask your trainer for the complete app." }
    }
    func stop() {
        generation = UUID(); starting = false; running = false
        if let p = process, p.isRunning {
            p.terminationHandler = nil
            p.terminate()
            // Runtime handles SIGTERM and waits for both child services.
            DispatchQueue.global().async { p.waitUntilExit(); DispatchQueue.main.async { if self.process === p { self.process = nil } } }
        } else { process = nil }
        status = "Stopped. Your saved learning is kept."
    }
    func openFolder() { NSWorkspace.shared.open(data) }
    func backup() {
        guard process == nil else { status = "Stop training and wait a moment before making a backup."; return }
        let panel = NSSavePanel(); panel.nameFieldStringValue = "Staff-training-backup-\(ISO8601DateFormatter().string(from: Date()).replacingOccurrences(of: ":", with: "-")).zip"
        guard panel.runModal() == .OK, let target = panel.url else { return }
        do {
            let p = try child(["--backup", target.path])
            p.terminationHandler = { process in DispatchQueue.main.async {
                self.status = process.terminationStatus == 0 ? "Backup saved. Keep it with your trainer records." : "Backup was not saved. Check the trainer guide and logs."
            }}
        } catch { status = "Could not start backup." }
    }
}

struct TrainingView: View {
    @StateObject var runtime = Runtime()
    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            Text("HIDDEN OASIS").font(.caption).tracking(3).foregroundStyle(.secondary)
            Text("Staff & Payroll\nTraining").font(.system(size: 33, weight: .semibold, design: .serif))
            Text("Fictional records. Practical lessons.\nYour progress stays on this computer.").foregroundStyle(.secondary)
            Label(runtime.status, systemImage: runtime.running ? "checkmark.circle.fill" : "book.closed").font(.callout).fixedSize(horizontal: false, vertical: true)
            HStack {
                if runtime.running { Button("Open training") { NSWorkspace.shared.open(runtime.url) }.buttonStyle(.borderedProminent) }
                else { Button(runtime.starting ? "Starting…" : "Start training") { runtime.start() }.disabled(runtime.starting).buttonStyle(.borderedProminent) }
                Button("Stop training") { runtime.stop() }.disabled(!runtime.running && !runtime.starting)
            }
            Divider()
            HStack { Button("Training data folder") { runtime.openFolder() }; Button("Back up learning") { runtime.backup() }.disabled(runtime.running || runtime.starting) }
            Text("Keep this window open while you practice. Close it to stop the local training services. The Trainer guide is included beside the app.").font(.caption).foregroundStyle(.secondary)
        }
        .padding(35).frame(width: 490, height: 445).tint(Color(red: 0.23, green: 0.36, blue: 0.26))
        .onAppear { runtime.start() }.onDisappear { runtime.stop() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.willTerminateNotification)) { _ in runtime.stop() }
    }
}
final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}
@main struct StaffTrainingApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    var body: some Scene {
        WindowGroup("Hidden Oasis Staff Training") { TrainingView() }.windowResizability(.contentSize)
    }
}

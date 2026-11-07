import AppKit
import Foundation

struct UserSettings: Codable {
    var paused: Bool
    var email_target: String
    var calendar_target: String
    var issue_target: String
    var github_repo: String
    var linear_team: String

    static var defaults: UserSettings {
        UserSettings(
            paused: false,
            email_target: "apple-mail",
            calendar_target: "apple-calendar",
            issue_target: "github",
            github_repo: "",
            linear_team: ""
        )
    }

    init(
        paused: Bool,
        email_target: String,
        calendar_target: String,
        issue_target: String = "github",
        github_repo: String = "",
        linear_team: String = ""
    ) {
        self.paused = paused
        self.email_target = email_target
        self.calendar_target = calendar_target
        self.issue_target = issue_target
        self.github_repo = github_repo
        self.linear_team = linear_team
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.paused = (try? c.decode(Bool.self, forKey: .paused)) ?? false
        self.email_target = (try? c.decode(String.self, forKey: .email_target)) ?? "apple-mail"
        self.calendar_target = (try? c.decode(String.self, forKey: .calendar_target)) ?? "apple-calendar"
        self.issue_target = (try? c.decode(String.self, forKey: .issue_target)) ?? "github"
        self.github_repo = (try? c.decode(String.self, forKey: .github_repo)) ?? ""
        self.linear_team = (try? c.decode(String.self, forKey: .linear_team)) ?? ""
    }
}

func loadSettings(from stateDir: URL) -> UserSettings {
    let fileURL = stateDir.appendingPathComponent("settings.json")
    guard let data = try? Data(contentsOf: fileURL),
          let decoded = try? JSONDecoder().decode(UserSettings.self, from: data) else {
        return .defaults
    }
    return decoded
}

func saveSettings(_ settings: UserSettings, to stateDir: URL) throws {
    try FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
    var data = try encoder.encode(settings)
    data.append(Data("\n".utf8))
    let fileURL = stateDir.appendingPathComponent("settings.json")
    try data.write(to: fileURL, options: .atomic)
}

func launchAgentPlistExists() -> Bool {
    let path = (NSHomeDirectory() as NSString).appendingPathComponent("Library/LaunchAgents/com.clipagent.menubar.plist")
    return FileManager.default.fileExists(atPath: path)
}

func recentAuditLines(from stateDir: URL, limit: Int = 5) -> [String] {
    let auditURL = stateDir.appendingPathComponent("audit.jsonl")
    guard let raw = try? String(contentsOf: auditURL, encoding: .utf8) else {
        return []
    }
    let lines = raw.split(separator: "\n").suffix(limit).reversed()
    var formatted: [String] = []
    for line in lines {
        guard let data = line.data(using: .utf8),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            continue
        }
        let status = (obj["status"] as? String) ?? "action"
        let app = (obj["source_app"] as? String) ?? "App"
        let label = (obj["label"] as? String) ?? (obj["intent"] as? String) ?? ""
        let trimmed = label.count > 34 ? String(label.prefix(34)) + "…" : label
        formatted.append("\(status) · \(trimmed) (\(app))")
    }
    return formatted
}

@MainActor
final class MenuBarController: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let stateDir: URL
    private let clipagentBin: URL
    private let spawnWatcher: Bool
    private var statusItem: NSStatusItem!
    private var watcherProcess: Process?

    init(stateDir: URL, clipagentBin: URL, spawnWatcher: Bool) {
        self.stateDir = stateDir
        self.clipagentBin = clipagentBin
        self.spawnWatcher = spawnWatcher
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        let menu = NSMenu()
        menu.delegate = self
        statusItem.menu = menu
        refreshIcon()

        if spawnWatcher {
            startWatcherIfNeeded()
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let proc = watcherProcess, proc.isRunning {
            proc.terminate()
        }
    }

    private func refreshIcon() {
        let cfg = loadSettings(from: stateDir)
        statusItem.button?.title = cfg.paused ? "⏸📋" : "📋"
        statusItem.button?.toolTip = cfg.paused ? "ClipAgent (Paused)" : "ClipAgent v0.3 (Double Cmd+C + Screenshots)"
    }

    private func startWatcherIfNeeded() {
        guard FileManager.default.isExecutableFile(atPath: clipagentBin.path) else { return }
        let proc = Process()
        proc.executableURL = clipagentBin
        proc.arguments = ["watch", "--double-copy", "--state-dir", stateDir.path]
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try? proc.run()
        watcherProcess = proc
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let cfg = loadSettings(from: stateDir)
        refreshIcon()

        let headerTitle = cfg.paused
            ? "ClipAgent v0.3 — Paused"
            : "ClipAgent v0.3 — Watching (Cmd+C×2 + Screenshots)"
        let header = NSMenuItem(title: headerTitle, action: nil, keyEquivalent: "")
        header.isEnabled = false
        menu.addItem(header)

        let pauseTitle = cfg.paused ? "Resume Clipboard Watching" : "Pause Clipboard Watching"
        let pauseItem = NSMenuItem(title: pauseTitle, action: #selector(togglePause), keyEquivalent: "p")
        pauseItem.target = self
        menu.addItem(pauseItem)

        let autoOn = launchAgentPlistExists()
        let autoItem = NSMenuItem(title: "Start at Mac Login", action: #selector(toggleAutostart), keyEquivalent: "")
        autoItem.target = self
        autoItem.state = autoOn ? .on : .off
        menu.addItem(autoItem)

        menu.addItem(.separator())

        // Email Target submenu
        let emailSub = NSMenu()
        for (id, label) in [
            ("gmail", "Gmail (Browser Compose)"),
            ("apple-mail", "Apple Mail"),
            ("both", "Both (Gmail + Apple Mail)"),
        ] {
            let item = NSMenuItem(title: label, action: #selector(selectEmailTarget(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = id
            item.state = (cfg.email_target == id) ? .on : .off
            emailSub.addItem(item)
        }
        let emailRoot = NSMenuItem(title: "Email App (\(cfg.email_target))", action: nil, keyEquivalent: "")
        emailRoot.submenu = emailSub
        menu.addItem(emailRoot)

        // Calendar Target submenu
        let calSub = NSMenu()
        for (id, label) in [
            ("gcal", "Google Calendar (Browser)"),
            ("apple-calendar", "Apple Calendar"),
            ("both", "Both (Google + Apple Calendar)"),
        ] {
            let item = NSMenuItem(title: label, action: #selector(selectCalendarTarget(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = id
            item.state = (cfg.calendar_target == id) ? .on : .off
            calSub.addItem(item)
        }
        let calRoot = NSMenuItem(title: "Calendar App (\(cfg.calendar_target))", action: nil, keyEquivalent: "")
        calRoot.submenu = calSub
        menu.addItem(calRoot)

        // Issue Target submenu
        let issueSub = NSMenu()
        for (id, label) in [
            ("github", "GitHub Issues"),
            ("linear", "Linear Tickets"),
            ("local", "Local ~/.clipagent/issues.jsonl Only"),
        ] {
            let item = NSMenuItem(title: label, action: #selector(selectIssueTarget(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = id
            item.state = (cfg.issue_target == id) ? .on : .off
            issueSub.addItem(item)
        }
        let issueRoot = NSMenuItem(title: "Bug / Crash App (\(cfg.issue_target))", action: nil, keyEquivalent: "")
        issueRoot.submenu = issueSub
        menu.addItem(issueRoot)

        menu.addItem(.separator())

        let recentHeader = NSMenuItem(title: "Recent Actions", action: nil, keyEquivalent: "")
        recentHeader.isEnabled = false
        menu.addItem(recentHeader)

        let recents = recentAuditLines(from: stateDir, limit: 5)
        if recents.isEmpty {
            let noneItem = NSMenuItem(title: "  No actions recorded yet", action: nil, keyEquivalent: "")
            noneItem.isEnabled = false
            menu.addItem(noneItem)
        } else {
            for entry in recents {
                let item = NSMenuItem(title: "  \(entry)", action: nil, keyEquivalent: "")
                item.isEnabled = false
                menu.addItem(item)
            }
        }

        menu.addItem(.separator())

        let undoItem = NSMenuItem(title: "Undo Last Action", action: #selector(runUndo), keyEquivalent: "z")
        undoItem.target = self
        menu.addItem(undoItem)

        let openFolderItem = NSMenuItem(title: "Open ~/.clipagent Folder", action: #selector(openStateFolder), keyEquivalent: "")
        openFolderItem.target = self
        menu.addItem(openFolderItem)

        menu.addItem(.separator())

        let quitItem = NSMenuItem(title: "Quit ClipAgent", action: #selector(quitApp), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)
    }

    @objc private func togglePause() {
        var cfg = loadSettings(from: stateDir)
        cfg.paused.toggle()
        try? saveSettings(cfg, to: stateDir)
        refreshIcon()
    }

    @objc private func toggleAutostart() {
        guard FileManager.default.isExecutableFile(atPath: clipagentBin.path) else { return }
        let subcmd = launchAgentPlistExists() ? "disable" : "enable"
        let proc = Process()
        proc.executableURL = clipagentBin
        proc.arguments = ["autostart", subcmd, "--state-dir", stateDir.path]
        try? proc.run()
    }

    @objc private func selectEmailTarget(_ sender: NSMenuItem) {
        guard let target = sender.representedObject as? String else { return }
        var cfg = loadSettings(from: stateDir)
        cfg.email_target = target
        try? saveSettings(cfg, to: stateDir)
    }

    @objc private func selectCalendarTarget(_ sender: NSMenuItem) {
        guard let target = sender.representedObject as? String else { return }
        var cfg = loadSettings(from: stateDir)
        cfg.calendar_target = target
        try? saveSettings(cfg, to: stateDir)
    }

    @objc private func selectIssueTarget(_ sender: NSMenuItem) {
        guard let target = sender.representedObject as? String else { return }
        var cfg = loadSettings(from: stateDir)
        cfg.issue_target = target
        try? saveSettings(cfg, to: stateDir)
    }

    @objc private func runUndo() {
        guard FileManager.default.isExecutableFile(atPath: clipagentBin.path) else { return }
        let proc = Process()
        proc.executableURL = clipagentBin
        proc.arguments = ["undo", "--state-dir", stateDir.path]
        try? proc.run()
    }

    @objc private func openStateFolder() {
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        NSWorkspace.shared.open(stateDir)
    }

    @objc private func quitApp() {
        NSApplication.shared.terminate(nil)
    }
}

let args = CommandLine.arguments
var stateDirPath = (NSHomeDirectory() as NSString).appendingPathComponent(".clipagent")
var selfTest = false
var spawnWatcher = true

var idx = 1
while idx < args.count {
    let arg = args[idx]
    if arg == "--self-test" {
        selfTest = true
    } else if arg == "--no-spawn" {
        spawnWatcher = false
    } else if arg == "--state-dir", idx + 1 < args.count {
        stateDirPath = (args[idx + 1] as NSString).expandingTildeInPath
        idx += 1
    }
    idx += 1
}

let stateDirURL = URL(fileURLWithPath: stateDirPath)
let execURL = URL(fileURLWithPath: args[0]).resolvingSymlinksInPath()
let clipagentBinURL = execURL.deletingLastPathComponent().appendingPathComponent("clipagent")

if selfTest {
    var cfg = loadSettings(from: stateDirURL)
    cfg.email_target = "gmail"
    cfg.calendar_target = "gcal"
    cfg.issue_target = "github"
    try saveSettings(cfg, to: stateDirURL)
    let reloaded = loadSettings(from: stateDirURL)
    guard reloaded.email_target == "gmail" && reloaded.calendar_target == "gcal" && reloaded.issue_target == "github" else {
        fputs("Self-test settings mismatch\n", stderr)
        exit(1)
    }
    print("MENUBAR_SELF_TEST_OK state_dir=\(stateDirURL.path)")
    exit(0)
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let controller = MenuBarController(
        stateDir: stateDirURL,
        clipagentBin: clipagentBinURL,
        spawnWatcher: spawnWatcher
    )
    app.delegate = controller
    withExtendedLifetime(controller) {
        app.run()
    }
}

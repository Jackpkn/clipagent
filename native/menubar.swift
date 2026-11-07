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

func loadSavedContacts(from stateDir: URL) -> [(String, String)] {
    let url = stateDir.appendingPathComponent("contacts.json")
    guard let data = try? Data(contentsOf: url),
          let dict = (try? JSONSerialization.jsonObject(with: data)) as? [String: String] else {
        return []
    }
    return dict.sorted { $0.key.localizedCaseInsensitiveCompare($1.key) == .orderedAscending }
}

func parseProfileDefaults(from stateDir: URL) -> (name: String, tone: String, signoff: String) {
    let url = stateDir.appendingPathComponent("profile.md")
    var name = ""
    var tone = "concise, friendly, direct"
    var signoff = "Best,"
    guard let raw = try? String(contentsOf: url, encoding: .utf8) else {
        return (name, tone, signoff)
    }
    for line in raw.split(separator: "\n") {
        let s = line.trimmingCharacters(in: .whitespaces)
        if s.hasPrefix("- Name:") {
            name = s.replacingOccurrences(of: "- Name:", with: "").trimmingCharacters(in: .whitespaces)
        } else if s.hasPrefix("- Tone:") {
            tone = s.replacingOccurrences(of: "- Tone:", with: "").trimmingCharacters(in: .whitespaces)
        } else if s.hasPrefix("- Sign-off:") {
            signoff = s.replacingOccurrences(of: "- Sign-off:", with: "").trimmingCharacters(in: .whitespaces)
        }
    }
    return (name, tone, signoff)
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
    private var logHandle: FileHandle?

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
            showToast(
                title: "ClipAgent Active (📋)",
                subtitle: "Press Cmd+C twice on text or Cmd+Ctrl+Shift+4 screenshot"
            )
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let proc = watcherProcess, proc.isRunning {
            proc.terminate()
        }
        try? logHandle?.close()
    }

    private func hudBinURL() -> URL {
        clipagentBin.deletingLastPathComponent().appendingPathComponent("clipagent-hud")
    }

    private func showToast(title: String, subtitle: String) {
        let hud = hudBinURL()
        guard FileManager.default.isExecutableFile(atPath: hud.path) else { return }
        let proc = Process()
        proc.executableURL = hud
        proc.arguments = ["--toast", "--title", title, "--subtitle", subtitle, "--duration", "2.6"]
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try? proc.run()
    }

    private func refreshIcon() {
        let cfg = loadSettings(from: stateDir)
        statusItem.button?.title = cfg.paused ? "⏸📋" : "📋"
        statusItem.button?.toolTip = cfg.paused ? "ClipAgent (Paused)" : "ClipAgent (Double Cmd+C + Screenshots)"
    }

    private func startWatcherIfNeeded() {
        if let existing = watcherProcess, existing.isRunning {
            return
        }
        guard FileManager.default.isExecutableFile(atPath: clipagentBin.path) else { return }
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        let logURL = stateDir.appendingPathComponent("watcher.log")
        if !FileManager.default.fileExists(atPath: logURL.path) {
            FileManager.default.createFile(atPath: logURL.path, contents: nil)
        }
        let handle = try? FileHandle(forWritingTo: logURL)
        _ = try? handle?.seekToEnd()
        self.logHandle = handle

        let proc = Process()
        proc.executableURL = clipagentBin
        proc.arguments = ["watch", "--double-copy", "--state-dir", stateDir.path]
        proc.standardOutput = handle ?? FileHandle.nullDevice
        proc.standardError = handle ?? FileHandle.nullDevice
        try? proc.run()
        watcherProcess = proc
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let cfg = loadSettings(from: stateDir)
        if spawnWatcher && !cfg.paused {
            startWatcherIfNeeded()
        }
        refreshIcon()

        let headerTitle = cfg.paused
            ? "ClipAgent — Paused"
            : "ClipAgent — Live (Cmd+C×2 + Screenshots)"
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
            ("local", "Local Inbox Only"),
        ] {
            let item = NSMenuItem(title: label, action: #selector(selectIssueTarget(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = id
            item.state = (cfg.issue_target == id) ? .on : .off
            issueSub.addItem(item)
        }
        issueSub.addItem(.separator())
        let repoItem = NSMenuItem(title: "Set GitHub Repo / Linear Team…", action: #selector(configureRepoDialog), keyEquivalent: "")
        repoItem.target = self
        issueSub.addItem(repoItem)

        let issueRoot = NSMenuItem(title: "Bug / Crash App (\(cfg.issue_target))", action: nil, keyEquivalent: "")
        issueRoot.submenu = issueSub
        menu.addItem(issueRoot)

        menu.addItem(.separator())

        // Personal Style & Contacts GUI (zero terminal!)
        let styleItem = NSMenuItem(title: "Personal Style & Sign-off…", action: #selector(editProfileDialog), keyEquivalent: ",")
        styleItem.target = self
        menu.addItem(styleItem)

        let contacts = loadSavedContacts(from: stateDir)
        let contactsSub = NSMenu()
        let addContactItem = NSMenuItem(title: "Add Contact Alias…", action: #selector(addContactDialog), keyEquivalent: "")
        addContactItem.target = self
        contactsSub.addItem(addContactItem)
        if !contacts.isEmpty {
            contactsSub.addItem(.separator())
            for (name, email) in contacts.prefix(10) {
                let cItem = NSMenuItem(title: "\(name) → \(email)", action: nil, keyEquivalent: "")
                cItem.isEnabled = false
                contactsSub.addItem(cItem)
            }
        }
        let contactsRoot = NSMenuItem(title: "Contacts (\(contacts.count) saved)", action: nil, keyEquivalent: "")
        contactsRoot.submenu = contactsSub
        menu.addItem(contactsRoot)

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

    private func makeLabeledField(label: String, value: String, placeholder: String) -> (NSStackView, NSTextField) {
        let lbl = NSTextField(labelWithString: label)
        lbl.font = NSFont.systemFont(ofSize: 12, weight: .medium)
        let field = NSTextField(string: value)
        field.placeholderString = placeholder
        field.frame = NSRect(x: 0, y: 0, width: 290, height: 24)
        let row = NSStackView(views: [lbl, field])
        row.orientation = .vertical
        row.alignment = .leading
        row.spacing = 3
        return (row, field)
    }

    @objc private func editProfileDialog() {
        NSApp.activate(ignoringOtherApps: true)
        let current = parseProfileDefaults(from: stateDir)
        let alert = NSAlert()
        alert.messageText = "Personal Writing Style & Sign-off"
        alert.informativeText = "ClipAgent uses this so email drafts and chat replies sound like you."
        alert.addButton(withTitle: "Save Style")
        alert.addButton(withTitle: "Cancel")

        let (nameRow, nameField) = makeLabeledField(label: "Your Name", value: current.name, placeholder: "e.g. Pawan")
        let (toneRow, toneField) = makeLabeledField(label: "Writing Tone", value: current.tone, placeholder: "concise, friendly, direct")
        let (signRow, signField) = makeLabeledField(label: "Email Sign-off", value: current.signoff, placeholder: "Best, Pawan")

        let container = NSStackView(views: [nameRow, toneRow, signRow])
        container.orientation = .vertical
        container.alignment = .leading
        container.spacing = 10
        container.frame = NSRect(x: 0, y: 0, width: 300, height: 155)
        alert.accessoryView = container

        if alert.runModal() == .alertFirstButtonReturn {
            guard FileManager.default.isExecutableFile(atPath: clipagentBin.path) else { return }
            let proc = Process()
            proc.executableURL = clipagentBin
            proc.arguments = [
                "profile", "set",
                "--name", nameField.stringValue,
                "--tone", toneField.stringValue,
                "--signoff", signField.stringValue,
                "--state-dir", stateDir.path,
            ]
            try? proc.run()
            proc.waitUntilExit()
            showToast(title: "Saved Personal Style", subtitle: "\(nameField.stringValue) · \(toneField.stringValue)")
        }
    }

    @objc private func addContactDialog() {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = "Add Contact Alias"
        alert.informativeText = "When you copy 'email Rahul...', ClipAgent resolves this name automatically."
        alert.addButton(withTitle: "Save Contact")
        alert.addButton(withTitle: "Cancel")

        let (nameRow, nameField) = makeLabeledField(label: "Person Name", value: "", placeholder: "e.g. Rahul Verma")
        let (emailRow, emailField) = makeLabeledField(label: "Email Address", value: "", placeholder: "e.g. rahul@acme.io")

        let container = NSStackView(views: [nameRow, emailRow])
        container.orientation = .vertical
        container.alignment = .leading
        container.spacing = 10
        container.frame = NSRect(x: 0, y: 0, width: 300, height: 105)
        alert.accessoryView = container

        if alert.runModal() == .alertFirstButtonReturn {
            let n = nameField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            let e = emailField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !n.isEmpty, !e.isEmpty, FileManager.default.isExecutableFile(atPath: clipagentBin.path) else { return }
            let proc = Process()
            proc.executableURL = clipagentBin
            proc.arguments = ["contacts", "add", n, e, "--state-dir", stateDir.path]
            try? proc.run()
            proc.waitUntilExit()
            showToast(title: "Saved Contact Alias", subtitle: "\(n) → \(e)")
        }
    }

    @objc private func configureRepoDialog() {
        NSApp.activate(ignoringOtherApps: true)
        var cfg = loadSettings(from: stateDir)
        let alert = NSAlert()
        alert.messageText = "Crash / Stack-Trace Target"
        alert.informativeText = "Used when you double-copy a Python/JS/Swift crash stack trace."
        alert.addButton(withTitle: "Save")
        alert.addButton(withTitle: "Cancel")

        let (ghRow, ghField) = makeLabeledField(label: "GitHub Repository (owner/repo)", value: cfg.github_repo, placeholder: "e.g. acme/backend")
        let (linRow, linField) = makeLabeledField(label: "Linear Team Key (optional)", value: cfg.linear_team, placeholder: "e.g. ENG")

        let container = NSStackView(views: [ghRow, linRow])
        container.orientation = .vertical
        container.alignment = .leading
        container.spacing = 10
        container.frame = NSRect(x: 0, y: 0, width: 300, height: 105)
        alert.accessoryView = container

        if alert.runModal() == .alertFirstButtonReturn {
            cfg.github_repo = ghField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            cfg.linear_team = linField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            try? saveSettings(cfg, to: stateDir)
            showToast(title: "Saved Bug Tracker Repo", subtitle: cfg.github_repo.isEmpty ? "Updated settings" : cfg.github_repo)
        }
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
var explicitClipagentBin: String? = nil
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
    } else if arg == "--clipagent-bin", idx + 1 < args.count {
        explicitClipagentBin = (args[idx + 1] as NSString).expandingTildeInPath
        idx += 1
    }
    idx += 1
}

let stateDirURL = URL(fileURLWithPath: stateDirPath)
let execURL = URL(fileURLWithPath: args[0]).resolvingSymlinksInPath()
let plistBin = Bundle.main.object(forInfoDictionaryKey: "ClipAgentBinPath") as? String
let clipagentBinURL: URL
if let cliOverride = explicitClipagentBin, !cliOverride.isEmpty {
    clipagentBinURL = URL(fileURLWithPath: cliOverride)
} else if let bundledPath = plistBin, !bundledPath.isEmpty {
    clipagentBinURL = URL(fileURLWithPath: bundledPath)
} else {
    clipagentBinURL = execURL.deletingLastPathComponent().appendingPathComponent("clipagent")
}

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
    print("MENUBAR_SELF_TEST_OK state_dir=\(stateDirURL.path) clipagent_bin=\(clipagentBinURL.path)")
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

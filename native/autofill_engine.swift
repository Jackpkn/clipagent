import AppKit
import ApplicationServices
import Carbon
import Foundation

// MARK: - Autofill Data Models

struct AutofillSuggestion: Identifiable, Equatable {
    let id: Int
    let fieldKey: String
    let label: String
    let value: String
    let profile: String
    let score: Double

    static func fromDict(_ dict: [String: Any]) -> AutofillSuggestion? {
        guard let value = dict["value"] as? String, !value.isEmpty else { return nil }
        let id = (dict["id"] as? Int) ?? (dict["id"] as? NSNumber)?.intValue ?? 0
        let fieldKey = (dict["field_key"] as? String) ?? ""
        let label = (dict["label"] as? String) ?? fieldKey
        let profile = (dict["profile"] as? String) ?? "personal"
        let score = (dict["score"] as? Double) ?? (dict["score"] as? NSNumber)?.doubleValue ?? 0.0
        return AutofillSuggestion(
            id: id,
            fieldKey: fieldKey,
            label: label,
            value: value,
            profile: profile,
            score: score
        )
    }
}

struct AutofillEntryRecord: Identifiable, Equatable {
    let id: Int
    let fieldKey: String
    let label: String
    let value: String
    let profile: String
    let aliases: [String]
    let domainHints: [String]
    let useCount: Int

    static func fromDict(_ dict: [String: Any]) -> AutofillEntryRecord? {
        guard let value = dict["value"] as? String, !value.isEmpty else { return nil }
        let id = (dict["id"] as? Int) ?? (dict["id"] as? NSNumber)?.intValue ?? 0
        let fieldKey = (dict["field_key"] as? String) ?? ""
        let label = (dict["label"] as? String) ?? fieldKey
        let profile = (dict["profile"] as? String) ?? "personal"
        let aliases = (dict["aliases"] as? [String]) ?? []
        let domains = (dict["domain_hints"] as? [String]) ?? []
        let useCount = (dict["use_count"] as? Int) ?? (dict["use_count"] as? NSNumber)?.intValue ?? 0
        return AutofillEntryRecord(
            id: id,
            fieldKey: fieldKey,
            label: label,
            value: value,
            profile: profile,
            aliases: aliases,
            domainHints: domains,
            useCount: useCount
        )
    }
}

struct AutofillLearnPrompt: Equatable {
    let fieldKey: String
    let label: String
    let value: String
    let profile: String
    let domainHint: String
    let app: String
    let bundleId: String
    let frame: CGRect
}

struct AutofillMultiFillItem: Identifiable, Equatable {
    var id: Int { fieldIndex }
    let fieldIndex: Int
    let label: String
    let value: String
    let source: String
    let confidence: Double
    let entryId: Int?
    let profile: String

    static func fromDict(_ dict: [String: Any]) -> AutofillMultiFillItem? {
        guard let value = dict["value"] as? String, !value.isEmpty else { return nil }
        let idx = (dict["field_index"] as? Int) ?? (dict["field_index"] as? NSNumber)?.intValue ?? 0
        let label = (dict["label"] as? String) ?? "Field \(idx + 1)"
        let source = (dict["source"] as? String) ?? "ai"
        let conf = (dict["confidence"] as? Double) ?? (dict["confidence"] as? NSNumber)?.doubleValue ?? 0.8
        let entryId = (dict["entry_id"] as? Int) ?? (dict["entry_id"] as? NSNumber)?.intValue
        let profile = (dict["profile"] as? String) ?? "personal"
        return AutofillMultiFillItem(
            fieldIndex: idx,
            label: label,
            value: value,
            source: source,
            confidence: conf,
            entryId: entryId,
            profile: profile
        )
    }
}

struct AutofillFieldSnapshot {
    let requestId: String
    let app: String
    let bundleId: String
    let windowTitle: String
    let url: String
    let role: String
    let subrole: String
    let isMultiline: Bool
    let title: String
    let placeholder: String
    let description: String
    let help: String
    let domId: String
    let domClasses: [String]
    let linkedLabel: String
    let currentValue: String
    let isEmpty: Bool
    let frame: CGRect

    func toIPCDict(includeExtra: [String: Any] = [:]) -> [String: Any] {
        var dict: [String: Any] = [
            "request_id": requestId,
            "app": app,
            "bundle_id": bundleId,
            "window_title": windowTitle,
            "url": url,
            "role": role,
            "subrole": subrole,
            "is_multiline": isMultiline,
            "title": title,
            "placeholder": placeholder,
            "description": description,
            "help": help,
            "dom_id": domId,
            "dom_classes": domClasses,
            "linked_label": linkedLabel,
            "current_value": currentValue,
            "is_empty": isEmpty,
            "frame": [
                "x": Double(frame.origin.x),
                "y": Double(frame.origin.y),
                "width": Double(frame.size.width),
                "height": Double(frame.size.height),
            ],
        ]
        for (k, v) in includeExtra {
            dict[k] = v
        }
        return dict
    }

    var hasSemanticSignal: Bool {
        ![title, placeholder, description, help, domId, linkedLabel]
            .allSatisfy { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
            || !domClasses.isEmpty
    }
}

// MARK: - Clipboard Snapshot & Guarded Restore

protocol AutofillPasteboardLike: AnyObject {
    var currentChangeCount: Int { get }
    func readRawItems() -> [[(NSPasteboard.PasteboardType, Data)]]
    @discardableResult
    func replaceRawItems(_ items: [[(NSPasteboard.PasteboardType, Data)]]) -> Bool
}

extension NSPasteboard: AutofillPasteboardLike {
    var currentChangeCount: Int { changeCount }

    func readRawItems() -> [[(NSPasteboard.PasteboardType, Data)]] {
        var captured: [[(NSPasteboard.PasteboardType, Data)]] = []
        if let items = pasteboardItems {
            for item in items {
                var pairs: [(NSPasteboard.PasteboardType, Data)] = []
                for type in item.types {
                    if let data = item.data(forType: type) {
                        pairs.append((type, data))
                    }
                }
                if !pairs.isEmpty {
                    captured.append(pairs)
                }
            }
        }
        return captured
    }

    @discardableResult
    func replaceRawItems(_ items: [[(NSPasteboard.PasteboardType, Data)]]) -> Bool {
        clearContents()
        guard !items.isEmpty else { return true }
        var restoredItems: [NSPasteboardItem] = []
        for pairs in items {
            let newItem = NSPasteboardItem()
            for (type, data) in pairs {
                newItem.setData(data, forType: type)
            }
            restoredItems.append(newItem)
        }
        return writeObjects(restoredItems)
    }
}

struct PasteboardSnapshot {
    private let itemsData: [[(NSPasteboard.PasteboardType, Data)]]

    static func capture(from pb: AutofillPasteboardLike = NSPasteboard.general) -> PasteboardSnapshot {
        PasteboardSnapshot(itemsData: pb.readRawItems())
    }

    @discardableResult
    func restore(to pb: AutofillPasteboardLike = NSPasteboard.general, expectedChangeCount: Int) -> Bool {
        guard pb.currentChangeCount == expectedChangeCount else {
            return false
        }
        return pb.replaceRawItems(itemsData)
    }
}

// MARK: - Safety & Eligibility Filter

enum AutofillSafetyFilter {
    static let hardBlockedAppKeywords: [String] = [
        "1password",
        "bitwarden",
        "keychain access",
        "passwords",
        "keepassxc",
        "dashlane",
        "lastpass",
        "app.tori.companion",
    ]

    static let quietDeveloperApps: [String] = [
        "terminal",
        "iterm",
        "warp",
        "ghostty",
        "alacritty",
        "kitty",
        "xcode",
        "visual studio code",
        "com.microsoft.vscode",
        "cursor",
        "windsurf",
        "zed",
        "sublime text",
        "intellij",
        "pycharm",
        "webstorm",
        "goland",
        "clion",
        "android studio",
    ]

    static let enhancedAXApps: [String] = [
        "google chrome",
        "com.google.chrome",
        "arc",
        "company.thebrowser.browser",
        "dia",
        "company.thebrowser.dia",
        "brave browser",
        "com.brave.browser",
        "microsoft edge",
        "com.microsoft.edgemac",
        "chromium",
        "vivaldi",
        "opera",
        "firefox",
        "org.mozilla.firefox",
        "zen",
        "orion",
        "comet",
        "helium",
        "sigmaos",
        "notion",
        "slack",
        "linear",
        "discord",
        "figma",
        "electron",
    ]

    static let incognitoMarkers: [String] = [
        "incognito",
        "private browsing",
        "inprivate",
        "private window",
    ]

    static let omniboxMarkers: [String] = [
        "address and search bar",
        "address and search",
        "smart search field",
        "search or enter website name",
        "search or enter url",
        "search with google or enter address",
        "enter address",
        "location bar",
        "open location",
        "url bar",
        "search bar",
        "spotlight",
    ]

    private static let camelBoundaryRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"([a-z])([A-Z])"#,
        options: []
    )

    private static let sensitiveRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"(?i)(?:\b(?:password|passwd|passcode|passphrase|otp|totp|2fa|mfa|cvv|cvc|csc|ssn|iban|swift|bic|secret|token|apikey|bearer|pwd)\b|cc[-_ ]?(?:number|csc|exp)|card[-_ ]?number|credit[-_ ]?card|debit[-_ ]?card|verification[-_ ]?code|security[-_ ]?code|one[-_ ]?time[-_ ]?(?:code|passcode|password)|social[-_ ]?security|routing[-_ ]?number|account[-_ ]?number|api[-_ ]?key|access[-_ ]?key|private[-_ ]?key|secret[-_ ]?key|\batm[-_ ]?pin\b|\bsecurity[-_ ]?pin\b|(?<!postal\s)(?<!zip\s)(?<!india\s)\bpin\b)"#,
        options: []
    )

    static func isHardBlockedApp(appName: String, bundleId: String, autofillMutedApps: [String]) -> Bool {
        let lowApp = appName.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let lowBundle = bundleId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if hardBlockedAppKeywords.contains(where: { lowApp.contains($0) || lowBundle.contains($0) }) {
            return true
        }
        let muted = Set(autofillMutedApps.map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }.filter { !$0.isEmpty })
        if muted.contains(lowApp) || muted.contains(lowBundle) {
            return true
        }
        return false
    }

    static func isQuietApp(appName: String, bundleId: String, ignoredApps: [String]) -> Bool {
        let lowApp = appName.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let lowBundle = bundleId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if quietDeveloperApps.contains(where: { lowApp.contains($0) || lowBundle.contains($0) }) {
            return true
        }
        let ignored = Set(ignoredApps.map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }.filter { !$0.isEmpty })
        return ignored.contains(lowApp) || ignored.contains(lowBundle)
    }

    static func needsEnhancedAX(appName: String, bundleId: String) -> Bool {
        let lowApp = appName.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let lowBundle = bundleId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return enhancedAXApps.contains(where: { lowApp.contains($0) || lowBundle.contains($0) })
    }

    static func isIncognitoWindowTitle(_ title: String) -> Bool {
        let low = title.lowercased()
        return incognitoMarkers.contains(where: { low.contains($0) })
    }

    static func isEligibleEditableRole(role: String, subrole: String, signals: String) -> Bool {
        guard role == kAXTextFieldRole || role == kAXTextAreaRole || role == kAXComboBoxRole else {
            return false
        }
        if subrole == "AXSearchField" || subrole == "AXSecureTextField" {
            return false
        }
        let low = signals.lowercased()
        if omniboxMarkers.contains(where: { low.contains($0) }) {
            return false
        }
        return true
    }

    private static func expandIdentifierTokens(_ text: String) -> String {
        let range = NSRange(text.startIndex..<text.endIndex, in: text)
        let camelSplit = camelBoundaryRegex?.stringByReplacingMatches(
            in: text,
            options: [],
            range: range,
            withTemplate: "$1 $2"
        ) ?? text
        let spaced = camelSplit
            .replacingOccurrences(of: "_", with: " ")
            .replacingOccurrences(of: "-", with: " ")
        return spaced.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
    }

    static func isSensitiveElement(role: String, subrole: String, signals: String) -> Bool {
        if role == "AXSecureTextField" || subrole == "AXSecureTextField" {
            return true
        }
        let trimmed = signals.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, let regex = sensitiveRegex else {
            return false
        }
        let rawRange = NSRange(trimmed.startIndex..<trimmed.endIndex, in: trimmed)
        if regex.firstMatch(in: trimmed, options: [], range: rawRange) != nil {
            return true
        }
        let expanded = expandIdentifierTokens(trimmed)
        let expRange = NSRange(expanded.startIndex..<expanded.endIndex, in: expanded)
        return regex.firstMatch(in: expanded, options: [], range: expRange) != nil
    }
}

// MARK: - AX Helper Primitives

private func afAXString(_ elem: AXUIElement, _ attr: String) -> String {
    var val: CFTypeRef?
    guard AXUIElementCopyAttributeValue(elem, attr as CFString, &val) == .success, let v = val else {
        return ""
    }
    if let s = v as? String {
        return s.trimmingCharacters(in: .whitespacesAndNewlines)
    }
    if let u = v as? URL {
        return u.absoluteString
    }
    return ""
}

private func afAXStringArray(_ elem: AXUIElement, _ attr: String) -> [String] {
    var val: CFTypeRef?
    guard AXUIElementCopyAttributeValue(elem, attr as CFString, &val) == .success, let v = val else {
        return []
    }
    if let arr = v as? [String] {
        return arr.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
    }
    if let s = v as? String, !s.isEmpty {
        return s.split(separator: " ").map(String.init)
    }
    return []
}

private func afAXElement(_ elem: AXUIElement, _ attr: String) -> AXUIElement? {
    var val: CFTypeRef?
    guard AXUIElementCopyAttributeValue(elem, attr as CFString, &val) == .success,
          let v = val,
          CFGetTypeID(v) == AXUIElementGetTypeID() else {
        return nil
    }
    return (v as! AXUIElement)
}

private func afAXChildren(_ elem: AXUIElement) -> [AXUIElement] {
    var val: CFTypeRef?
    guard AXUIElementCopyAttributeValue(elem, kAXChildrenAttribute as CFString, &val) == .success,
          let arr = val as? [AXUIElement] else {
        return []
    }
    return arr
}

private func afAXFrame(_ elem: AXUIElement) -> CGRect? {
    var posRef: CFTypeRef?
    var sizeRef: CFTypeRef?
    guard AXUIElementCopyAttributeValue(elem, kAXPositionAttribute as CFString, &posRef) == .success,
          AXUIElementCopyAttributeValue(elem, kAXSizeAttribute as CFString, &sizeRef) == .success,
          let pRef = posRef, let sRef = sizeRef,
          CFGetTypeID(pRef) == AXValueGetTypeID(),
          CFGetTypeID(sRef) == AXValueGetTypeID() else {
        return nil
    }
    var pt = CGPoint.zero
    var sz = CGSize.zero
    guard AXValueGetValue(pRef as! AXValue, .cgPoint, &pt),
          AXValueGetValue(sRef as! AXValue, .cgSize, &sz),
          sz.width > 8, sz.height > 8 else {
        return nil
    }
    return CGRect(origin: pt, size: sz)
}

private func afScanNearbyLabel(in container: AXUIElement, excluding elem: AXUIElement, frame: CGRect, maxChildren: Int) -> String {
    var bestText = ""
    var bestDist = CGFloat.greatestFiniteMagnitude
    var stack: [(AXUIElement, Int)] = afAXChildren(container).prefix(maxChildren).map { ($0, 0) }
    var visited = 0
    while !stack.isEmpty && visited < 28 {
        let (node, depth) = stack.removeFirst()
        visited += 1
        if CFEqual(node, elem) { continue }
        let sRole = afAXString(node, kAXRoleAttribute)
        if sRole == kAXStaticTextRole || sRole == "AXHeading" {
            let rawText = afAXString(node, kAXValueAttribute)
            let labelText = rawText.isEmpty ? afAXString(node, kAXTitleAttribute) : rawText
            if !labelText.isEmpty, labelText.count <= 90, let sf = afAXFrame(node) {
                let isAbove = sf.maxY <= frame.minY + 14 && (frame.minY - sf.maxY) <= 64 && abs(sf.minX - frame.minX) <= 180
                let isLeft = sf.maxX <= frame.minX + 14 && (frame.minX - sf.maxX) <= 180 && abs(sf.midY - frame.midY) <= 32
                if isAbove || isLeft {
                    let dist = abs(sf.minX - frame.minX) + abs(sf.midY - frame.midY)
                    if dist < bestDist {
                        bestDist = dist
                        bestText = labelText
                    }
                }
            }
        } else if depth == 0 && (sRole == kAXGroupRole || sRole == "AXGenericContainer") {
            for child in afAXChildren(node).prefix(6) {
                stack.append((child, 1))
            }
        }
    }
    return String(bestText.prefix(120))
}

private func afResolveLinkedLabel(_ elem: AXUIElement, frame: CGRect) -> String {
    if let titleElem = afAXElement(elem, kAXTitleUIElementAttribute) {
        let t = afAXString(titleElem, kAXValueAttribute)
        if !t.isEmpty { return String(t.prefix(120)) }
        let t2 = afAXString(titleElem, kAXTitleAttribute)
        if !t2.isEmpty { return String(t2.prefix(120)) }
    }
    var linkedRef: CFTypeRef?
    if AXUIElementCopyAttributeValue(elem, kAXLinkedUIElementsAttribute as CFString, &linkedRef) == .success,
       let linked = linkedRef as? [AXUIElement] {
        for cand in linked.prefix(4) {
            let txt = afAXString(cand, kAXValueAttribute)
            if !txt.isEmpty { return String(txt.prefix(120)) }
            let txt2 = afAXString(cand, kAXTitleAttribute)
            if !txt2.isEmpty { return String(txt2.prefix(120)) }
        }
    }
    guard let parent = afAXElement(elem, kAXParentAttribute) else { return "" }
    let parentHit = afScanNearbyLabel(in: parent, excluding: elem, frame: frame, maxChildren: 20)
    if !parentHit.isEmpty {
        return parentHit
    }
    // Modern React/Tailwind forms often place <label> and <input> in adjacent wrapper <div>s.
    if let grandParent = afAXElement(parent, kAXParentAttribute) {
        let gpHit = afScanNearbyLabel(in: grandParent, excluding: elem, frame: frame, maxChildren: 16)
        if !gpHit.isEmpty {
            return gpHit
        }
    }
    return ""
}

private func afExtractWindowAndURL(_ elem: AXUIElement) -> (windowTitle: String, url: String) {
    var winTitle = ""
    var urlStr = afAXString(elem, "AXURL")
    if urlStr.isEmpty { urlStr = afAXString(elem, kAXDocumentAttribute) }
    var cur: AXUIElement = elem
    for _ in 0..<8 {
        if urlStr.isEmpty {
            urlStr = afAXString(cur, "AXURL")
            if urlStr.isEmpty { urlStr = afAXString(cur, kAXDocumentAttribute) }
        }
        let role = afAXString(cur, kAXRoleAttribute)
        if role == kAXWindowRole || role == "AXWebArea" {
            let t = afAXString(cur, kAXTitleAttribute)
            if !t.isEmpty && winTitle.isEmpty { winTitle = t }
            if role == kAXWindowRole {
                if !t.isEmpty { winTitle = t }
                break
            }
        }
        guard let parent = afAXElement(cur, kAXParentAttribute) else { break }
        cur = parent
    }
    return (String(winTitle.prefix(200)), String(urlStr.prefix(300)))
}

// MARK: - C-Bridge AX Observer Callback

private func autofillAXObserverCallback(
    _ observer: AXObserver,
    _ element: AXUIElement,
    _ notification: CFString,
    _ refcon: UnsafeMutableRawPointer?
) {
    guard let ptr = refcon else { return }
    let engine = Unmanaged<AutofillEngine>.fromOpaque(ptr).takeUnretainedValue()
    let notifName = notification as String
    Task { @MainActor in
        engine.handleAXNotification(element: element, notification: notifName)
    }
}

// MARK: - Native Autofill Engine

@MainActor
final class AutofillEngine {
    var onEmitIPC: (([String: Any]) -> Void)?
    var onDismissUI: (() -> Void)?
    var onStatusNotice: ((String) -> Void)?
    var onCurrentRequestIDChanged: ((String) -> Void)?

    private var autofillEnabled: Bool = true
    private var learnPromptsEnabled: Bool = true
    private var isPaused: Bool = false
    private var autofillMutedApps: [String] = []
    private var ignoredApps: [String] = []

    private var isRunning: Bool = false
    private var workspaceObserver: NSObjectProtocol?
    private var trustPollTimer: Timer?
    private var activeObserver: AXObserver?
    private var activeObservedPid: pid_t = 0
    private var activeObservedAppElement: AXUIElement?
    private var observedValueElement: AXUIElement?

    private var focusDebounceTask: Task<Void, Never>?
    private var requestCounter: Int = 0
    private(set) var currentRequestId: String = ""

    private var activeFocusedElement: AXUIElement?
    private var activeFieldSnapshot: AutofillFieldSnapshot?
    private var trackedBlurElement: AXUIElement?
    private var trackedBlurSnapshot: AutofillFieldSnapshot?
    private var trackedBlurInitialEmpty: Bool = false
    private var suppressedElement: AXUIElement?
    private var suppressObserverUntil: Date = .distantPast

    private var capturedFormElements: [Int: AXUIElement] = [:]

    func updateConfiguration(
        enabled: Bool,
        learnPrompts: Bool,
        paused: Bool,
        autofillMutedApps: [String],
        ignoredApps: [String]
    ) {
        self.autofillEnabled = enabled
        self.learnPromptsEnabled = learnPrompts
        self.isPaused = paused
        self.autofillMutedApps = autofillMutedApps
        self.ignoredApps = ignoredApps
        if !enabled || paused {
            invalidatePendingRequests(cancelRemoteAI: true)
            onDismissUI?()
        }
        if isRunning {
            refreshTrustAndAttachIfReady()
        }
    }

    func invalidatePendingRequests(cancelRemoteAI: Bool = false) {
        _ = nextRequestId()
        if cancelRemoteAI {
            onEmitIPC?(["type": "autofill_cancel_ai"])
        }
    }

    func start() {
        guard !isRunning else { return }
        isRunning = true
        workspaceObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.handleFrontmostAppChanged()
            }
        }
        refreshTrustAndAttachIfReady()
    }

    func stop() {
        isRunning = false
        focusDebounceTask?.cancel()
        focusDebounceTask = nil
        trustPollTimer?.invalidate()
        trustPollTimer = nil
        if let obs = workspaceObserver {
            NSWorkspace.shared.notificationCenter.removeObserver(obs)
            workspaceObserver = nil
        }
        detachObserver()
        activeFocusedElement = nil
        activeFieldSnapshot = nil
        trackedBlurElement = nil
        trackedBlurSnapshot = nil
        capturedFormElements.removeAll()
    }

    func suppressCurrentElementUntilFocusLeaves() {
        suppressedElement = activeFocusedElement
    }

    @discardableResult
    func requestAccessibilityTrustIfNeeded(promptIfUntrusted: Bool) -> Bool {
        if AXIsProcessTrusted() {
            refreshTrustAndAttachIfReady()
            return true
        }
        if promptIfUntrusted {
            let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            _ = AXIsProcessTrustedWithOptions(opts)
            startTrustPollingIfNeeded()
        }
        return false
    }

    private func refreshTrustAndAttachIfReady() {
        guard isRunning, autofillEnabled else {
            trustPollTimer?.invalidate()
            trustPollTimer = nil
            return
        }
        if AXIsProcessTrusted() {
            trustPollTimer?.invalidate()
            trustPollTimer = nil
            attachToFrontmostApp()
        } else {
            startTrustPollingIfNeeded()
        }
    }

    private func startTrustPollingIfNeeded() {
        guard trustPollTimer == nil, isRunning else { return }
        trustPollTimer = Timer.scheduledTimer(withTimeInterval: 3.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self else { return }
                if AXIsProcessTrusted() {
                    self.trustPollTimer?.invalidate()
                    self.trustPollTimer = nil
                    self.attachToFrontmostApp()
                }
            }
        }
    }

    private func handleFrontmostAppChanged() {
        checkTrackedBlurTransition(newElement: nil)
        invalidatePendingRequests(cancelRemoteAI: true)
        onDismissUI?()
        suppressedElement = nil
        activeFocusedElement = nil
        activeFieldSnapshot = nil
        capturedFormElements.removeAll()
        guard AXIsProcessTrusted() else { return }
        attachToFrontmostApp()
    }

    private func attachToFrontmostApp() {
        guard AXIsProcessTrusted(), let front = NSWorkspace.shared.frontmostApplication else {
            detachObserver()
            return
        }
        let pid = front.processIdentifier
        let appName = front.localizedName ?? ""
        let bundleId = front.bundleIdentifier ?? ""
        if AutofillSafetyFilter.isHardBlockedApp(
            appName: appName,
            bundleId: bundleId,
            autofillMutedApps: autofillMutedApps
        ) {
            detachObserver()
            return
        }
        if pid == activeObservedPid, activeObserver != nil {
            return
        }
        detachObserver()

        let appElem = AXUIElementCreateApplication(pid)
        // Enable AXEnhancedUserInterface universally on non-quiet apps (safe no-op on Cocoa apps,
        // automatically unlocks full web DOM inputs in Chrome, Dia, Arc, Brave, Firefox, and Electron apps).
        let isQuiet = AutofillSafetyFilter.isQuietApp(appName: appName, bundleId: bundleId, ignoredApps: ignoredApps)
        if !isQuiet || AutofillSafetyFilter.needsEnhancedAX(appName: appName, bundleId: bundleId) {
            _ = AXUIElementSetAttributeValue(
                appElem,
                "AXEnhancedUserInterface" as CFString,
                kCFBooleanTrue
            )
            _ = AXUIElementSetAttributeValue(
                appElem,
                "AXManualAccessibility" as CFString,
                kCFBooleanTrue
            )
        }

        var obs: AXObserver?
        guard AXObserverCreate(pid, autofillAXObserverCallback, &obs) == .success, let observer = obs else {
            return
        }
        let refcon = Unmanaged.passUnretained(self).toOpaque()
        _ = AXObserverAddNotification(observer, appElem, kAXFocusedUIElementChangedNotification as CFString, refcon)
        _ = AXObserverAddNotification(observer, appElem, kAXWindowMovedNotification as CFString, refcon)
        _ = AXObserverAddNotification(observer, appElem, kAXWindowResizedNotification as CFString, refcon)

        let source = AXObserverGetRunLoopSource(observer)
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .defaultMode)

        activeObserver = observer
        activeObservedPid = pid
        activeObservedAppElement = appElem

        // Inspect currently focused element right away, plus a brief warmup retry for newly-enabled Chromium trees.
        if let focused = afAXElement(appElem, kAXFocusedUIElementAttribute) {
            scheduleFocusInspection(for: focused)
        } else if !isQuiet {
            Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: 250_000_000)
                guard let self, self.activeObservedPid == pid else { return }
                if let focusedLater = afAXElement(appElem, kAXFocusedUIElementAttribute) {
                    self.scheduleFocusInspection(for: focusedLater)
                }
            }
        }
    }

    private func detachObserver() {
        clearValueObserver()
        if let obs = activeObserver {
            if let appElem = activeObservedAppElement {
                _ = AXObserverRemoveNotification(obs, appElem, kAXFocusedUIElementChangedNotification as CFString)
                _ = AXObserverRemoveNotification(obs, appElem, kAXWindowMovedNotification as CFString)
                _ = AXObserverRemoveNotification(obs, appElem, kAXWindowResizedNotification as CFString)
            }
            let source = AXObserverGetRunLoopSource(obs)
            CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .defaultMode)
        }
        activeObserver = nil
        activeObservedPid = 0
        activeObservedAppElement = nil
    }

    private func clearValueObserver() {
        if let obs = activeObserver, let valEl = observedValueElement {
            _ = AXObserverRemoveNotification(obs, valEl, kAXValueChangedNotification as CFString)
        }
        observedValueElement = nil
    }

    private func attachValueObserver(to element: AXUIElement) {
        clearValueObserver()
        guard let obs = activeObserver else { return }
        let refcon = Unmanaged.passUnretained(self).toOpaque()
        if AXObserverAddNotification(obs, element, kAXValueChangedNotification as CFString, refcon) == .success {
            observedValueElement = element
        }
    }

    fileprivate func handleAXNotification(element: AXUIElement, notification: String) {
        guard isRunning, Date() >= suppressObserverUntil else { return }
        switch notification {
        case kAXWindowMovedNotification, kAXWindowResizedNotification:
            onDismissUI?()
        case kAXValueChangedNotification:
            let curVal = afAXString(element, kAXValueAttribute)
            if !curVal.isEmpty {
                onDismissUI?()
            }
        case kAXFocusedUIElementChangedNotification:
            scheduleFocusInspection(for: element)
        default:
            break
        }
    }

    private func nextRequestId() -> String {
        requestCounter += 1
        let id = "af-\(requestCounter)"
        currentRequestId = id
        onCurrentRequestIDChanged?(id)
        return id
    }

    private func scheduleFocusInspection(for element: AXUIElement) {
        focusDebounceTask?.cancel()
        focusDebounceTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 60_000_000)
            guard !Task.isCancelled, let self else { return }
            self.inspectFocusedElement(element)
        }
    }

    private func buildSnapshot(for element: AXUIElement, requestId: String) -> AutofillFieldSnapshot? {
        guard let front = NSWorkspace.shared.frontmostApplication else { return nil }
        let appName = front.localizedName ?? ""
        let bundleId = front.bundleIdentifier ?? ""
        if AutofillSafetyFilter.isHardBlockedApp(
            appName: appName,
            bundleId: bundleId,
            autofillMutedApps: autofillMutedApps
        ) {
            return nil
        }

        let role = afAXString(element, kAXRoleAttribute)
        let subrole = afAXString(element, kAXSubroleAttribute)
        let title = afAXString(element, kAXTitleAttribute)
        let placeholder = afAXString(element, kAXPlaceholderValueAttribute)
        let description = afAXString(element, kAXDescriptionAttribute)
        let help = afAXString(element, kAXHelpAttribute)
        let domId = afAXString(element, "AXDOMIdentifier")
        let domClasses = afAXStringArray(element, "AXDOMClassList")
        let frame = afAXFrame(element) ?? .zero
        let linkedLabel = frame.width > 0 ? afResolveLinkedLabel(element, frame: frame) : ""
        let combinedSignals = [title, placeholder, description, help, domId, linkedLabel, domClasses.joined(separator: " ")]
            .joined(separator: " ")

        guard AutofillSafetyFilter.isEligibleEditableRole(role: role, subrole: subrole, signals: combinedSignals) else {
            return nil
        }
        guard !AutofillSafetyFilter.isSensitiveElement(role: role, subrole: subrole, signals: combinedSignals) else {
            return nil
        }

        let (windowTitle, urlStr) = afExtractWindowAndURL(element)
        if AutofillSafetyFilter.isIncognitoWindowTitle(windowTitle) {
            return nil
        }

        let currentVal = afAXString(element, kAXValueAttribute)
        return AutofillFieldSnapshot(
            requestId: requestId,
            app: appName,
            bundleId: bundleId,
            windowTitle: windowTitle,
            url: urlStr,
            role: role,
            subrole: subrole,
            isMultiline: role == kAXTextAreaRole,
            title: title,
            placeholder: placeholder,
            description: description,
            help: help,
            domId: domId,
            domClasses: domClasses,
            linkedLabel: linkedLabel,
            currentValue: currentVal,
            isEmpty: currentVal.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
            frame: frame
        )
    }

    private func inspectFocusedElement(_ element: AXUIElement) {
        checkTrackedBlurTransition(newElement: element)
        onDismissUI?()
        activeFocusedElement = element

        if let supp = suppressedElement, CFEqual(supp, element) {
            invalidatePendingRequests(cancelRemoteAI: false)
            return
        }
        suppressedElement = nil

        guard autofillEnabled, !isPaused else {
            invalidatePendingRequests(cancelRemoteAI: true)
            return
        }
        guard let front = NSWorkspace.shared.frontmostApplication else { return }
        let appName = front.localizedName ?? ""
        let bundleId = front.bundleIdentifier ?? ""

        // Quiet developer apps skip focus auto-popups and passive blur learning (still allow explicit Option+A).
        if AutofillSafetyFilter.isQuietApp(appName: appName, bundleId: bundleId, ignoredApps: ignoredApps) {
            invalidatePendingRequests(cancelRemoteAI: true)
            activeFieldSnapshot = nil
            return
        }

        let reqId = nextRequestId()
        guard let snap = buildSnapshot(for: element, requestId: reqId) else {
            activeFieldSnapshot = nil
            return
        }
        activeFieldSnapshot = snap
        attachValueObserver(to: element)

        // Track empty single-line field for canonical blur learning once focus leaves.
        if !snap.isMultiline && snap.isEmpty && snap.hasSemanticSignal && learnPromptsEnabled {
            trackedBlurElement = element
            trackedBlurSnapshot = snap
            trackedBlurInitialEmpty = true
        } else {
            trackedBlurElement = nil
            trackedBlurSnapshot = nil
            trackedBlurInitialEmpty = false
        }

        guard snap.isEmpty, snap.hasSemanticSignal, snap.frame.width > 0 else {
            return
        }

        var payload = snap.toIPCDict()
        payload["type"] = "autofill_query"
        onEmitIPC?(payload)
    }

    private func checkTrackedBlurTransition(newElement: AXUIElement?) {
        guard let prevEl = trackedBlurElement,
              let prevSnap = trackedBlurSnapshot,
              trackedBlurInitialEmpty else {
            return
        }
        if let newEl = newElement, CFEqual(prevEl, newEl) {
            return
        }
        trackedBlurElement = nil
        trackedBlurSnapshot = nil
        trackedBlurInitialEmpty = false

        guard autofillEnabled, learnPromptsEnabled, !isPaused, Date() >= suppressObserverUntil else {
            return
        }
        let finalVal = afAXString(prevEl, kAXValueAttribute)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard finalVal.count >= 3, finalVal.count <= 180, !finalVal.contains("\n") else {
            return
        }
        var payload = prevSnap.toIPCDict(includeExtra: ["typed_value": finalVal])
        payload["type"] = "autofill_observe_blur"
        onEmitIPC?(payload)
    }

    // MARK: - On-Demand Smart Autofill (Option+A)

    func triggerSmartFill() {
        guard requestAccessibilityTrustIfNeeded(promptIfUntrusted: true) else {
            onStatusNotice?("Enable Accessibility for Tori in System Settings to use Universal Autofill.")
            return
        }
        guard let front = NSWorkspace.shared.frontmostApplication else { return }
        let appName = front.localizedName ?? ""
        let bundleId = front.bundleIdentifier ?? ""
        if AutofillSafetyFilter.isHardBlockedApp(
            appName: appName,
            bundleId: bundleId,
            autofillMutedApps: autofillMutedApps
        ) {
            onStatusNotice?("Autofill is disabled in \(appName).")
            return
        }

        let appElem = AXUIElementCreateApplication(front.processIdentifier)
        _ = AXUIElementSetAttributeValue(appElem, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
        _ = AXUIElementSetAttributeValue(appElem, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        guard let focused = afAXElement(appElem, kAXFocusedUIElementAttribute) else {
            onStatusNotice?("Click into a text field first, then press Option+A.")
            return
        }
        let reqId = nextRequestId()
        guard let snap = buildSnapshot(for: focused, requestId: reqId) else {
            onStatusNotice?("This field is protected or not an editable text box.")
            return
        }

        activeFocusedElement = focused
        activeFieldSnapshot = snap
        capturedFormElements = [0: focused]

        let surrounding = collectSurroundingEmptyFields(around: focused, baseSnapshot: snap)
        var payload = snap.toIPCDict(includeExtra: ["surrounding_fields": surrounding])
        payload["type"] = "autofill_ai_fill"
        onEmitIPC?(payload)
    }

    private func collectSurroundingEmptyFields(
        around focused: AXUIElement,
        baseSnapshot: AutofillFieldSnapshot
    ) -> [[String: Any]] {
        // Walk up to nearest form/group/web-area container (bounded to 4 levels).
        var container: AXUIElement? = afAXElement(focused, kAXParentAttribute)
        var cur = container
        for _ in 0..<4 {
            guard let c = cur else { break }
            let r = afAXString(c, kAXRoleAttribute)
            if r == "AXWebArea" || r == kAXScrollAreaRole || r == kAXWindowRole || r == "AXForm" {
                container = c
                break
            }
            container = c
            cur = afAXElement(c, kAXParentAttribute)
        }
        guard let root = container else { return [] }

        var results: [[String: Any]] = []
        var queue: [(AXUIElement, Int)] = [(root, 0)]
        var visited = 0
        var nextIndex = 1

        while !queue.isEmpty && results.count < 12 && visited < 120 {
            let (node, depth) = queue.removeFirst()
            visited += 1
            if !CFEqual(node, focused) {
                let role = afAXString(node, kAXRoleAttribute)
                if role == kAXTextFieldRole || role == kAXTextAreaRole || role == kAXComboBoxRole {
                    if let sibSnap = buildSnapshot(for: node, requestId: baseSnapshot.requestId),
                       sibSnap.isEmpty,
                       sibSnap.hasSemanticSignal {
                        capturedFormElements[nextIndex] = node
                        results.append([
                            "field_index": nextIndex,
                            "role": sibSnap.role,
                            "subrole": sibSnap.subrole,
                            "is_multiline": sibSnap.isMultiline,
                            "title": sibSnap.title,
                            "placeholder": sibSnap.placeholder,
                            "description": sibSnap.description,
                            "help": sibSnap.help,
                            "dom_id": sibSnap.domId,
                            "dom_classes": sibSnap.domClasses,
                            "linked_label": sibSnap.linkedLabel,
                            "is_empty": true,
                        ])
                        nextIndex += 1
                    }
                }
            }
            if depth < 4 {
                for child in afAXChildren(node).prefix(32) {
                    queue.append((child, depth + 1))
                }
            }
        }
        return results
    }

    // MARK: - Clipboard-Preserving Text Insertion

    func currentFieldMetadataForUsage() -> (url: String, bundleId: String, windowTitle: String) {
        guard let snap = activeFieldSnapshot else { return ("", "", "") }
        return (snap.url, snap.bundleId, snap.windowTitle)
    }

    private func writeSelfMarkedPasteboard(_ text: String, pb: NSPasteboard = .general) -> Int {
        let marker = NSPasteboard.PasteboardType("app.tori.self-copy")
        pb.declareTypes([.string, marker], owner: nil)
        pb.setString(text, forType: .string)
        pb.setData(Data([1]), forType: marker)
        return pb.changeCount
    }

    private func postKeyCombo(keyCode: CGKeyCode, flags: CGEventFlags) {
        let src = CGEventSource(stateID: .combinedSessionState)
        if let down = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: true),
           let up = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: false) {
            down.flags = flags
            up.flags = flags
            down.post(tap: .cghidEventTap)
            up.post(tap: .cghidEventTap)
        }
    }

    private func canSafelyInsertIntoFrontmostApp() -> Bool {
        guard let front = NSWorkspace.shared.frontmostApplication else { return false }
        let appName = front.localizedName ?? ""
        let bundleId = front.bundleIdentifier ?? ""
        if AutofillSafetyFilter.isHardBlockedApp(
            appName: appName,
            bundleId: bundleId,
            autofillMutedApps: autofillMutedApps
        ) {
            return false
        }
        if let el = activeFocusedElement {
            let role = afAXString(el, kAXRoleAttribute)
            let subrole = afAXString(el, kAXSubroleAttribute)
            if role == "AXSecureTextField" || subrole == "AXSecureTextField" {
                return false
            }
        }
        return true
    }

    func insertTextIntoFocusedField(_ text: String, replaceExisting: Bool = false) {
        guard !text.isEmpty, canSafelyInsertIntoFrontmostApp() else { return }
        suppressObserverUntil = Date().addingTimeInterval(0.35)
        trackedBlurElement = nil
        trackedBlurSnapshot = nil
        trackedBlurInitialEmpty = false

        // Suppress Tori's clipboard watcher across both our self-copy AND the 180ms restore.
        onEmitIPC?(["type": "autofill_suppress_clipboard", "duration_sec": 1.0])

        let targetEl = activeFocusedElement
        let pb = NSPasteboard.general
        let snapshot = PasteboardSnapshot.capture(from: pb)
        let changeCountAfterWrite = writeSelfMarkedPasteboard(text, pb: pb)

        if replaceExisting {
            postKeyCombo(keyCode: CGKeyCode(kVK_ANSI_A), flags: .maskCommand)
            usleep(25_000)
        }
        postKeyCombo(keyCode: CGKeyCode(kVK_ANSI_V), flags: .maskCommand)

        Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 180_000_000)
            guard let self else { return }
            if let el = targetEl {
                let postVal = afAXString(el, kAXValueAttribute)
                if postVal.isEmpty {
                    _ = AXUIElementSetAttributeValue(el, kAXValueAttribute as CFString, text as CFTypeRef)
                }
            }
            snapshot.restore(to: pb, expectedChangeCount: changeCountAfterWrite)
            _ = self
        }
    }

    func applyMultiFieldFills(_ items: [AutofillMultiFillItem]) -> Int {
        guard !items.isEmpty, canSafelyInsertIntoFrontmostApp() else { return 0 }
        let suppressSec = 1.2 + Double(items.count) * 0.14
        suppressObserverUntil = Date().addingTimeInterval(0.45 + Double(items.count) * 0.1)
        trackedBlurElement = nil
        trackedBlurSnapshot = nil
        trackedBlurInitialEmpty = false

        onEmitIPC?(["type": "autofill_suppress_clipboard", "duration_sec": suppressSec])

        let pb = NSPasteboard.general
        let snapshot = PasteboardSnapshot.capture(from: pb)
        var lastChangeCount = pb.changeCount
        var filled = 0

        for item in items {
            guard let el = capturedFormElements[item.fieldIndex] else { continue }
            let role = afAXString(el, kAXRoleAttribute)
            let subrole = afAXString(el, kAXSubroleAttribute)
            if role == "AXSecureTextField" || subrole == "AXSecureTextField" { continue }
            _ = AXUIElementSetAttributeValue(el, kAXFocusedAttribute as CFString, kCFBooleanTrue)
            usleep(45_000)
            lastChangeCount = writeSelfMarkedPasteboard(item.value, pb: pb)
            postKeyCombo(keyCode: CGKeyCode(kVK_ANSI_V), flags: .maskCommand)
            usleep(60_000)
            if afAXString(el, kAXValueAttribute).isEmpty {
                _ = AXUIElementSetAttributeValue(el, kAXValueAttribute as CFString, item.value as CFTypeRef)
            }
            filled += 1
        }

        let expected = lastChangeCount
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 180_000_000)
            snapshot.restore(to: pb, expectedChangeCount: expected)
        }
        return filled
    }
}

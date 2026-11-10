import AppKit
import ApplicationServices
import AVFoundation
import Carbon
import CoreGraphics
import Darwin
import Foundation
import ImageIO
import Speech
import SwiftUI

// MARK: - Persisted UI State (~/.clipagent/ui_state.json)

struct CompanionUIState: Codable {
    var x: Double?
    var y: Double?
    var showOwl: Bool

    enum CodingKeys: String, CodingKey {
        case x
        case y
        case showOwl = "show_owl"
    }

    static let `default` = CompanionUIState(x: nil, y: nil, showOwl: true)
}

final class UIStateStore {
    let fileURL: URL

    init(stateDir: URL) {
        self.fileURL = stateDir.appendingPathComponent("ui_state.json")
    }

    func load() -> CompanionUIState {
        guard let data = try? Data(contentsOf: fileURL),
              let decoded = try? JSONDecoder().decode(CompanionUIState.self, from: data) else {
            return .default
        }
        return decoded
    }

    func save(_ state: CompanionUIState) {
        do {
            try FileManager.default.createDirectory(
                at: fileURL.deletingLastPathComponent(),
                withIntermediateDirectories: true
            )
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
            let data = try encoder.encode(state)
            try data.write(to: fileURL, options: .atomic)
        } catch {
            // Non-fatal UI persistence failure
        }
    }
}

// MARK: - Multi-State Animated Asset Resolution

enum OwlMood: Equatable {
    case idle
    case typing
    case thinking
    case attentive
    case happy
}

struct CompanionAnimationSet {
    let idle: URL?
    let typing: URL?
    let thinking: URL?
    let happy: URL?

    func url(for mood: OwlMood) -> URL? {
        switch mood {
        case .idle:
            return idle
        case .typing, .attentive:
            return typing ?? idle
        case .thinking:
            return thinking ?? idle
        case .happy:
            return happy ?? idle
        }
    }
}

func resolveAssetFile(named base: String, ext: String, stateDir: URL) -> URL? {
    let fm = FileManager.default
    let userOverride = stateDir.appendingPathComponent("\(base).\(ext)")
    if fm.isReadableFile(atPath: userOverride.path) {
        return userOverride
    }
    if let bundled = Bundle.main.url(forResource: base, withExtension: ext) {
        return bundled
    }
    let execURL = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath()
    let binDir = execURL.deletingLastPathComponent()
    let repoAsset = binDir.deletingLastPathComponent().appendingPathComponent("assets/\(base).\(ext)")
    if fm.isReadableFile(atPath: repoAsset.path) {
        return repoAsset
    }
    return nil
}

func resolveCompanionAnimationSet(stateDir: URL) -> CompanionAnimationSet {
    let idleURL = resolveAssetFile(named: "companion", ext: "gif", stateDir: stateDir)
        .flatMap { $0.path.hasPrefix(stateDir.path) ? $0 : nil }
        ?? resolveAssetFile(named: "companion", ext: "apng", stateDir: stateDir)
        ?? resolveAssetFile(named: "companion", ext: "gif", stateDir: stateDir)

    let typingURL = resolveAssetFile(named: "companion_typing", ext: "apng", stateDir: stateDir) ?? idleURL
    let thinkingURL = resolveAssetFile(named: "companion_thinking", ext: "apng", stateDir: stateDir) ?? idleURL
    let doneURL = resolveAssetFile(named: "companion_done", ext: "apng", stateDir: stateDir) ?? idleURL

    return CompanionAnimationSet(
        idle: idleURL,
        typing: typingURL,
        thinking: thinkingURL,
        happy: doneURL
    )
}

// MARK: - Accessibility Selection Reader (AXSelectedText)

func readSelectedTextFromApp(pid: pid_t) -> String? {
    let appElem = AXUIElementCreateApplication(pid)
    var focusedObj: CFTypeRef?
    let focusErr = AXUIElementCopyAttributeValue(
        appElem,
        kAXFocusedUIElementAttribute as CFString,
        &focusedObj
    )
    guard focusErr == .success, let focused = focusedObj else {
        return nil
    }
    // Safe CFTypeRef -> AXUIElement cast in Swift 6
    let focusedElem = unsafeBitCast(focused, to: AXUIElement.self)
    var selectedObj: CFTypeRef?
    let selErr = AXUIElementCopyAttributeValue(
        focusedElem,
        kAXSelectedTextAttribute as CFString,
        &selectedObj
    )
    guard selErr == .success, let rawText = selectedObj as? String else {
        return nil
    }
    let trimmed = rawText.trimmingCharacters(in: .whitespacesAndNewlines)
    return trimmed.isEmpty ? nil : String(trimmed.prefix(8000))
}

// MARK: - View Model & Capsule States

struct ApprovalRequestItem: Equatable {
    let requestID: String
    let intent: String
    let title: String
    let subtitle: String
    let primaryLabel: String
    let secondaryLabel: String
}

struct DoneResultItem: Equatable {
    let id: UUID = UUID()
    let title: String
    let subtitle: String
    let body: String
    let status: String
    let canUndo: Bool

    var hasExpandableCard: Bool {
        let trimmed = body.trimmingCharacters(in: .whitespacesAndNewlines)
        return !trimmed.isEmpty && (trimmed.count > 44 || trimmed.contains("\n") || status == "copied_chat_reply" || status == "saved_note" || status == "executed_command")
    }
}

struct HistoryEntryItem: Equatable, Identifiable {
    let id: String
    let title: String
    let subtitle: String
    let body: String
    let intent: String
    var pinned: Bool = false
}

struct QuickActionChip: Equatable, Identifiable {
    let id: String
    let label: String
    let instruction: String
    let icon: String
}

// MARK: - Push-to-Talk Voice Dictation Controller

final class VoiceDictationController: @unchecked Sendable {
    private let audioEngine = AVAudioEngine()
    private var recognitionRequest: SFSpeechAudioBufferRecognitionRequest?
    private var recognitionTask: SFSpeechRecognitionTask?
    private(set) var isListening: Bool = false

    func startDictation(
        onTranscript: @escaping @MainActor (String) -> Void,
        onFinished: @escaping @MainActor () -> Void
    ) {
        guard !isListening else {
            stopDictation()
            Task { @MainActor in onFinished() }
            return
        }
        guard Bundle.main.object(forInfoDictionaryKey: "NSSpeechRecognitionUsageDescription") != nil else {
            Task { @MainActor in onFinished() }
            return
        }
        let authStatus = SFSpeechRecognizer.authorizationStatus()
        if authStatus == .notDetermined {
            SFSpeechRecognizer.requestAuthorization { [weak self] newStatus in
                if newStatus == .authorized {
                    Task { @MainActor in
                        self?.startDictation(onTranscript: onTranscript, onFinished: onFinished)
                    }
                } else {
                    Task { @MainActor in onFinished() }
                }
            }
            return
        }
        guard authStatus == .authorized else {
            Task { @MainActor in onFinished() }
            return
        }
        guard let recognizer = SFSpeechRecognizer(), recognizer.isAvailable else {
            Task { @MainActor in onFinished() }
            return
        }
        do {
            let req = SFSpeechAudioBufferRecognitionRequest()
            req.shouldReportPartialResults = true
            self.recognitionRequest = req

            let inputNode = audioEngine.inputNode
            let recordingFormat = inputNode.outputFormat(forBus: 0)
            inputNode.removeTap(onBus: 0)
            inputNode.installTap(onBus: 0, bufferSize: 1024, format: recordingFormat) { buffer, _ in
                req.append(buffer)
            }
            audioEngine.prepare()
            try audioEngine.start()
            isListening = true

            recognitionTask = recognizer.recognitionTask(with: req) { [weak self] result, error in
                if let res = result {
                    let transcript = res.bestTranscription.formattedString
                    Task { @MainActor in
                        onTranscript(transcript)
                    }
                }
                if error != nil || (result?.isFinal ?? false) {
                    Task { @MainActor in
                        self?.stopDictation()
                        onFinished()
                    }
                }
            }
        } catch {
            stopDictation()
            Task { @MainActor in onFinished() }
        }
    }

    func stopDictation() {
        guard isListening else { return }
        isListening = false
        audioEngine.stop()
        audioEngine.inputNode.removeTap(onBus: 0)
        recognitionRequest?.endAudio()
        recognitionRequest = nil
        recognitionTask?.cancel()
        recognitionTask = nil
    }
}

enum CapsuleMode: Equatable {
    case idle
    case prompt
    case history
    case thinking(String)
    case approval(ApprovalRequestItem)
    case done(DoneResultItem)
}

@MainActor
final class CompanionViewModel: ObservableObject {
    @Published var mode: CapsuleMode = .idle
    @Published var isPaused: Bool = false
    @Published var showOwl: Bool = true
    @Published var promptText: String = ""
    @Published var promptFocusTrigger: Int = 0
    @Published var keystrokeBounce: CGFloat = 0.0
    @Published var clipboardBadge: String? = nil

    // Feature 1: Drag & Drop onto the Owl
    @Published var isDropTargeted: Bool = false
    @Published var droppedText: String = ""
    @Published var droppedImagePath: String = ""
    @Published var droppedLabel: String = ""

    // Feature 2: "Look at My Screen" toggle
    @Published var includeScreen: Bool = false

    // Feature 5: Highlighted Selection (AXSelectedText)
    @Published var selectedText: String = ""
    @Published var selectedSourceApp: String = ""

    // Feature 4 & 6: Copy confirmation & Time-Machine History
    @Published var copiedFeedback: Bool = false
    @Published var serverHistory: [HistoryEntryItem] = []
    @Published var localClipboardHistory: [HistoryEntryItem] = []
    @Published var historySearchQuery: String = ""
    @Published var pinnedItemIDs: Set<String> = []

    // Multi-turn Refinement & Voice Dictation
    @Published var refineText: String = ""
    @Published var isListeningVoice: Bool = false
    @Published var wasVoiceInput: Bool = false
    let voiceController = VoiceDictationController()

    var sendCommand: (([String: Any]) -> Void)?
    var onPromptEntered: (() -> Void)?
    var onPromptExited: (() -> Void)?
    var onInsertIntoPreviousApp: ((String) -> Void)?
    var onToggleOwlPersisted: ((Bool) -> Void)?
    var onQuitRequested: (() -> Void)?

    private var autoCollapseTask: Task<Void, Never>?
    private var bounceResetTask: Task<Void, Never>?
    private var lastObservedChangeCount: Int = NSPasteboard.general.changeCount

    var owlMood: OwlMood {
        if isListeningVoice {
            return .attentive
        }
        if isDropTargeted {
            return .typing
        }
        switch mode {
        case .idle:
            return .idle
        case .prompt, .history:
            return .typing
        case .thinking:
            return .thinking
        case .approval:
            return .attentive
        case .done:
            return .happy
        }
    }

    var quickActionChips: [QuickActionChip] {
        let hasImage = !droppedImagePath.isEmpty || includeScreen || clipboardBadge == "Screenshot"
        let activeText = (!selectedText.isEmpty ? selectedText : (!droppedText.isEmpty ? droppedText : (NSPasteboard.general.string(forType: .string) ?? ""))).trimmingCharacters(in: .whitespacesAndNewlines)

        if hasImage && activeText.isEmpty {
            return [
                QuickActionChip(id: "qa-ocr", label: "Extract Text", instruction: "Extract all text and key details from this image", icon: "doc.text.viewfinder"),
                QuickActionChip(id: "qa-sum", label: "Summarize", instruction: "Summarize the key points in this screenshot", icon: "sparkles"),
                QuickActionChip(id: "qa-todo", label: "Create Task", instruction: "Create a reminder task from this screenshot", icon: "checkmark.circle"),
            ]
        }
        if activeText.contains("Traceback") || activeText.contains("Error:") || activeText.contains("Exception") || activeText.contains("PANIC") {
            return [
                QuickActionChip(id: "qa-err", label: "Explain Error", instruction: "Explain the root cause of this error and how to fix it", icon: "stethoscope"),
                QuickActionChip(id: "qa-bug", label: "Open Issue", instruction: "Create a bug report issue ticket for this crash", icon: "ladybug"),
                QuickActionChip(id: "qa-fix", label: "Suggest Fix", instruction: "Write the code fix for this stack trace", icon: "wrench.and.screwdriver"),
            ]
        }
        if activeText.contains("func ") || activeText.contains("def ") || activeText.contains("class ") || activeText.contains("const ") {
            return [
                QuickActionChip(id: "qa-code", label: "Explain Code", instruction: "Explain what this code does concisely", icon: "chevron.left.forwardslash.chevron.right"),
                QuickActionChip(id: "qa-ref", label: "Refactor", instruction: "Refactor and clean up this code", icon: "wand.and.stars"),
                QuickActionChip(id: "qa-bugs", label: "Find Bugs", instruction: "Check this code for edge cases or bugs", icon: "ant"),
            ]
        }
        return [
            QuickActionChip(id: "qa-reply", label: "Draft Reply", instruction: "Write a concise, natural reply to this message", icon: "bubble.left.and.bubble.right"),
            QuickActionChip(id: "qa-sum", label: "Summarize", instruction: "Summarize this into key bullet points", icon: "list.bullet"),
            QuickActionChip(id: "qa-gram", label: "Fix Grammar", instruction: "Polish and fix grammar while keeping the tone natural", icon: "text.badge.checkmark"),
            QuickActionChip(id: "qa-short", label: "Make Shorter", instruction: "Rewrite this to be much shorter and more direct", icon: "arrow.down.right.and.arrow.up.left"),
        ]
    }

    var isExpandedSurface: Bool {
        switch mode {
        case .history:
            return true
        case .done(let item):
            return item.hasExpandableCard
        default:
            return false
        }
    }

    /// Normalized (-0.5 ... +0.5) horizontal eye/head tracking across the prompt input bar as the user types.
    var typingGazeProgress: Double {
        guard case .prompt = mode else { return 0.0 }
        let count = promptText.count
        if count == 0 { return -0.35 }
        let clamped = min(1.0, Double(count) / 36.0)
        return clamped - 0.5
    }

    var combinedHistoryItems: [HistoryEntryItem] {
        var merged: [HistoryEntryItem] = []
        var seenBodies = Set<String>()
        for rawItem in serverHistory + localClipboardHistory {
            let key = rawItem.body.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !key.isEmpty, !seenBodies.contains(key) else { continue }
            seenBodies.insert(key)
            var item = rawItem
            if pinnedItemIDs.contains(item.id) {
                item.pinned = true
            }
            merged.append(item)
        }
        merged.sort { a, b in
            if a.pinned != b.pinned {
                return a.pinned && !b.pinned
            }
            return false
        }
        let query = historySearchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if !query.isEmpty {
            merged = merged.filter {
                $0.title.lowercased().contains(query)
                    || $0.subtitle.lowercased().contains(query)
                    || $0.body.lowercased().contains(query)
                    || $0.intent.lowercased().contains(query)
            }
        }
        return Array(merged.prefix(12))
    }

    func pollLocalClipboardSnapshot() {
        let pb = NSPasteboard.general
        let cc = pb.changeCount
        guard cc != lastObservedChangeCount else { return }
        lastObservedChangeCount = cc
        guard let raw = pb.string(forType: .string)?.trimmingCharacters(in: .whitespacesAndNewlines),
              !raw.isEmpty,
              raw.count <= 4000 else {
            return
        }
        let firstLine = raw.components(separatedBy: .newlines).first ?? raw
        let entry = HistoryEntryItem(
            id: "clip-\(cc)",
            title: String(firstLine.prefix(54)),
            subtitle: "Clipboard Copy",
            body: raw,
            intent: "clipboard"
        )
        localClipboardHistory.removeAll { $0.body == raw }
        localClipboardHistory.insert(entry, at: 0)
        if localClipboardHistory.count > 6 {
            localClipboardHistory = Array(localClipboardHistory.prefix(6))
        }
    }

    func refreshClipboardBadge() {
        let pb = NSPasteboard.general
        let imgTypes: [NSPasteboard.PasteboardType] = [.png, .tiff]
        if pb.availableType(from: imgTypes) != nil {
            clipboardBadge = "Screenshot"
            return
        }
        if let str = pb.string(forType: .string)?.trimmingCharacters(in: .whitespacesAndNewlines),
           !str.isEmpty {
            clipboardBadge = "Clip"
            return
        }
        clipboardBadge = nil
    }

    func noteKeystroke() {
        bounceResetTask?.cancel()
        withAnimation(.spring(response: 0.13, dampingFraction: 0.42)) {
            keystrokeBounce = -4.5
        }
        bounceResetTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 95_000_000)
            guard !Task.isCancelled, let self = self else { return }
            withAnimation(.spring(response: 0.22, dampingFraction: 0.68)) {
                self.keystrokeBounce = 0.0
            }
        }
    }

    func attachDroppedText(_ text: String, label: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        droppedText = String(trimmed.prefix(12_000))
        droppedImagePath = ""
        droppedLabel = label
        openPrompt(preserveAttachments: true)
    }

    func attachDroppedImage(path: String, label: String) {
        droppedImagePath = path
        droppedText = ""
        droppedLabel = label
        openPrompt(preserveAttachments: true)
    }

    func clearDroppedAttachment() {
        droppedText = ""
        droppedImagePath = ""
        droppedLabel = ""
    }

    func clearSelectionAttachment() {
        selectedText = ""
    }

    func openPrompt(preserveAttachments: Bool = false) {
        autoCollapseTask?.cancel()
        if !preserveAttachments {
            // Keep existing attachments if already in .prompt, otherwise refresh
        }
        refreshClipboardBadge()
        onPromptEntered?()
        withAnimation(.spring(response: 0.30, dampingFraction: 0.80)) {
            mode = .prompt
        }
        promptFocusTrigger &+= 1
    }

    func closePrompt() {
        voiceController.stopDictation()
        isListeningVoice = false
        wasVoiceInput = false
        promptText = ""
        keystrokeBounce = 0.0
        includeScreen = false
        clearDroppedAttachment()
        clearSelectionAttachment()
        withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
            if case .prompt = mode {
                mode = .idle
            }
        }
        onPromptExited?()
    }

    func toggleVoiceDictation() {
        if isListeningVoice {
            voiceController.stopDictation()
            isListeningVoice = false
            return
        }
        if case .prompt = mode {
            // Already in prompt
        } else {
            openPrompt(preserveAttachments: true)
        }
        isListeningVoice = true
        wasVoiceInput = true
        voiceController.startDictation(
            onTranscript: { [weak self] text in
                self?.promptText = text
                self?.noteKeystroke()
            },
            onFinished: { [weak self] in
                self?.isListeningVoice = false
            }
        )
    }

    func runQuickAction(_ chip: QuickActionChip) {
        promptText = chip.instruction
        submitPrompt()
    }

    func submitRefinement(_ instruction: String, previousOutput: String) {
        let cleanInstr = instruction.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanPrev = previousOutput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanInstr.isEmpty, !cleanPrev.isEmpty else { return }
        autoCollapseTask?.cancel()
        refineText = ""
        withAnimation(.spring(response: 0.30, dampingFraction: 0.80)) {
            mode = .thinking("Refining response…")
        }
        sendCommand?([
            "type": "refine_submit",
            "instruction": cleanInstr,
            "previous_output": cleanPrev,
            "source_app": selectedSourceApp,
        ])
    }

    func togglePinHistoryItem(_ item: HistoryEntryItem) {
        let nowPinned: Bool
        if pinnedItemIDs.contains(item.id) || item.pinned {
            pinnedItemIDs.remove(item.id)
            nowPinned = false
        } else {
            pinnedItemIDs.insert(item.id)
            nowPinned = true
        }
        for idx in serverHistory.indices where serverHistory[idx].id == item.id {
            serverHistory[idx].pinned = nowPinned
        }
        for idx in localClipboardHistory.indices where localClipboardHistory[idx].id == item.id {
            localClipboardHistory[idx].pinned = nowPinned
        }
        sendCommand?([
            "type": "pin_toggle",
            "item_id": item.id,
            "pin": nowPinned,
            "item": [
                "id": item.id,
                "title": item.title,
                "subtitle": item.subtitle,
                "body": item.body,
                "intent": item.intent,
            ],
        ])
    }

    func togglePrompt() {
        if case .prompt = mode {
            closePrompt()
        } else {
            openPrompt()
        }
    }

    func openHistoryDrawer() {
        autoCollapseTask?.cancel()
        pollLocalClipboardSnapshot()
        onPromptEntered?()
        sendCommand?(["type": "history_request"])
        withAnimation(.spring(response: 0.32, dampingFraction: 0.80)) {
            mode = .history
        }
    }

    func toggleHistoryDrawer() {
        if case .history = mode {
            withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
                mode = .idle
            }
            onPromptExited?()
        } else {
            openHistoryDrawer()
        }
    }

    func useHistoryItemInPrompt(_ item: HistoryEntryItem) {
        droppedText = item.body
        droppedImagePath = ""
        droppedLabel = item.title
        openPrompt(preserveAttachments: true)
    }

    func copyTextToClipboard(_ text: String) {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(text, forType: .string)
        lastObservedChangeCount = pb.changeCount
        withAnimation(.easeInOut(duration: 0.15)) {
            copiedFeedback = true
        }
        Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 1_200_000_000)
            self?.copiedFeedback = false
        }
    }

    func insertResultIntoApp(_ text: String) {
        copyTextToClipboard(text)
        withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
            mode = .idle
        }
        onInsertIntoPreviousApp?(text)
    }

    func cancelAutoCollapse() {
        autoCollapseTask?.cancel()
    }

    func dismissDone() {
        autoCollapseTask?.cancel()
        withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
            mode = .idle
        }
        onPromptExited?()
    }

    func submitPrompt() {
        let trimmed = promptText.trimmingCharacters(in: .whitespacesAndNewlines)
        let hasAttachment = !droppedText.isEmpty || !droppedImagePath.isEmpty || !selectedText.isEmpty || includeScreen
        guard !trimmed.isEmpty || hasAttachment else {
            closePrompt()
            return
        }
        let finalInstruction = trimmed.isEmpty ? "Analyze and act on this content" : trimmed
        let sentSelected = selectedText
        let sentDroppedText = droppedText
        let sentDroppedImg = droppedImagePath
        let sentDroppedLbl = droppedLabel
        let sentScreen = includeScreen
        let sentApp = selectedSourceApp
        let sentVoice = wasVoiceInput

        voiceController.stopDictation()
        isListeningVoice = false
        wasVoiceInput = false
        promptText = ""
        keystrokeBounce = 0.0
        includeScreen = false
        clearDroppedAttachment()
        clearSelectionAttachment()
        onPromptExited?()

        let thinkingLabel: String
        if sentVoice {
            thinkingLabel = "Processing voice command…"
        } else if !sentDroppedImg.isEmpty {
            thinkingLabel = "Inspecting \(sentDroppedLbl.isEmpty ? "dropped image" : sentDroppedLbl)…"
        } else if sentScreen {
            thinkingLabel = "Looking at your screen…"
        } else if !sentDroppedText.isEmpty {
            thinkingLabel = "Reading \(sentDroppedLbl.isEmpty ? "dropped file" : sentDroppedLbl)…"
        } else if !sentSelected.isEmpty {
            thinkingLabel = "Reading selection…"
        } else {
            thinkingLabel = "Thinking…"
        }

        withAnimation(.spring(response: 0.30, dampingFraction: 0.80)) {
            mode = .thinking(thinkingLabel)
        }
        sendCommand?([
            "type": "prompt_submit",
            "instruction": finalInstruction,
            "selected_text": sentSelected,
            "dropped_text": sentDroppedText,
            "dropped_image_path": sentDroppedImg,
            "dropped_label": sentDroppedLbl,
            "include_screen": sentScreen,
            "source_app": sentApp,
            "is_voice": sentVoice,
        ])
    }

    func runClipboardNow() {
        autoCollapseTask?.cancel()
        withAnimation(.spring(response: 0.30, dampingFraction: 0.80)) {
            mode = .thinking("Reading clipboard…")
        }
        sendCommand?(["type": "act_now"])
    }

    func togglePause() {
        isPaused.toggle()
        sendCommand?(["type": "toggle_pause"])
    }

    func triggerUndo() {
        autoCollapseTask?.cancel()
        sendCommand?(["type": "undo"])
    }

    func respondApproval(requestID: String, choice: String) {
        autoCollapseTask?.cancel()
        sendCommand?([
            "type": "approval_response",
            "request_id": requestID,
            "choice": choice,
        ])
        if choice == "cancel" {
            withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
                mode = .idle
            }
        } else {
            withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
                mode = .thinking("Working…")
            }
        }
    }

    func toggleOwlVisibility() {
        withAnimation(.spring(response: 0.34, dampingFraction: 0.80)) {
            showOwl.toggle()
        }
        onToggleOwlPersisted?(showOwl)
    }

    func handleServerEvent(_ msg: [String: Any]) {
        guard let type = msg["type"] as? String else { return }
        switch type {
        case "status":
            if let paused = msg["paused"] as? Bool {
                withAnimation(.easeInOut(duration: 0.2)) {
                    isPaused = paused
                }
            }
        case "history_list":
            if let rawItems = msg["items"] as? [[String: Any]] {
                self.serverHistory = rawItems.compactMap { dict in
                    let id = (dict["id"] as? String) ?? UUID().uuidString
                    let title = (dict["title"] as? String) ?? "Action"
                    let subtitle = (dict["subtitle"] as? String) ?? ""
                    let body = (dict["body"] as? String) ?? ""
                    let intent = (dict["intent"] as? String) ?? "note"
                    let isPinned = (dict["pinned"] as? Bool) ?? false
                    if isPinned {
                        self.pinnedItemIDs.insert(id)
                    }
                    guard !title.isEmpty || !body.isEmpty else { return nil }
                    return HistoryEntryItem(id: id, title: title, subtitle: subtitle, body: body, intent: intent, pinned: isPinned)
                }
            }
        case "thinking":
            autoCollapseTask?.cancel()
            let sub = (msg["subtitle"] as? String) ?? "Thinking…"
            withAnimation(.spring(response: 0.30, dampingFraction: 0.80)) {
                mode = .thinking(sub)
            }
        case "approval_request":
            autoCollapseTask?.cancel()
            let item = ApprovalRequestItem(
                requestID: (msg["request_id"] as? String) ?? "",
                intent: (msg["intent"] as? String) ?? "",
                title: (msg["title"] as? String) ?? "Confirm Action",
                subtitle: (msg["subtitle"] as? String) ?? "",
                primaryLabel: (msg["primary_label"] as? String) ?? "Approve",
                secondaryLabel: (msg["secondary_label"] as? String) ?? ""
            )
            withAnimation(.spring(response: 0.34, dampingFraction: 0.80)) {
                mode = .approval(item)
            }
        case "done":
            autoCollapseTask?.cancel()
            copiedFeedback = false
            let item = DoneResultItem(
                title: (msg["title"] as? String) ?? "Done",
                subtitle: (msg["subtitle"] as? String) ?? "",
                body: (msg["body"] as? String) ?? "",
                status: (msg["status"] as? String) ?? "done",
                canUndo: (msg["can_undo"] as? Bool) ?? false
            )
            withAnimation(.spring(response: 0.34, dampingFraction: 0.78)) {
                mode = .done(item)
            }
            let currentID = item.id
            let delayNs: UInt64 = item.hasExpandableCard ? 14_000_000_000 : 3_800_000_000
            autoCollapseTask = Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: delayNs)
                guard !Task.isCancelled, let self = self else { return }
                if case .done(let active) = self.mode, active.id == currentID {
                    withAnimation(.spring(response: 0.34, dampingFraction: 0.84)) {
                        self.mode = .idle
                    }
                }
            }
        case "idle":
            autoCollapseTask?.cancel()
            withAnimation(.spring(response: 0.30, dampingFraction: 0.85)) {
                if case .prompt = mode {
                    // Keep user's active typing session undisturbed
                } else {
                    mode = .idle
                }
            }
        default:
            break
        }
    }
}

// MARK: - Native AppKit Frosted Glass, Prompt NSTextField & Animated Views

struct FrostedCapsuleGlass: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let v = NSVisualEffectView()
        v.material = .hudWindow
        v.blendingMode = .behindWindow
        v.state = .active
        v.wantsLayer = true
        return v
    }

    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {
        nsView.state = .active
    }
}

final class FirstMouseTextField: NSTextField {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        true
    }
}

struct PromptNSTextField: NSViewRepresentable {
    @Binding var text: String
    let focusTrigger: Int
    let onKeystroke: () -> Void
    let onSubmit: () -> Void
    let onCancel: () -> Void
    let onUpArrowInEmpty: () -> Void

    final class Coordinator: NSObject, NSTextFieldDelegate {
        var parent: PromptNSTextField
        var lastFocusTrigger: Int = -1

        init(_ parent: PromptNSTextField) {
            self.parent = parent
        }

        func controlTextDidChange(_ obj: Notification) {
            guard let tf = obj.object as? NSTextField else { return }
            parent.text = tf.stringValue
            parent.onKeystroke()
        }

        func control(_ control: NSControl, textView: NSTextView, doCommandBy commandSelector: Selector) -> Bool {
            if commandSelector == #selector(NSResponder.insertNewline(_:)) {
                parent.onSubmit()
                return true
            }
            if commandSelector == #selector(NSResponder.cancelOperation(_:)) {
                parent.onCancel()
                return true
            }
            if commandSelector == #selector(NSResponder.moveUp(_:)),
               control.stringValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                parent.onUpArrowInEmpty()
                return true
            }
            return false
        }
    }

    func makeCoordinator() -> Coordinator {
        Coordinator(self)
    }

    func makeNSView(context: Context) -> FirstMouseTextField {
        let tf = FirstMouseTextField()
        tf.isBordered = false
        tf.drawsBackground = false
        tf.focusRingType = .none
        tf.isEditable = true
        tf.isSelectable = true
        tf.font = .systemFont(ofSize: 13.0, weight: .regular)
        tf.textColor = NSColor.white.withAlphaComponent(0.96)
        tf.cell?.usesSingleLineMode = true
        tf.cell?.wraps = false
        tf.cell?.isScrollable = true
        tf.placeholderAttributedString = NSAttributedString(
            string: "Ask ClipAgent, drop a file, or click 👁…",
            attributes: [
                .foregroundColor: NSColor.white.withAlphaComponent(0.42),
                .font: NSFont.systemFont(ofSize: 13.0, weight: .regular),
            ]
        )
        tf.delegate = context.coordinator
        DispatchQueue.main.async {
            if let win = tf.window {
                win.makeKeyAndOrderFront(nil)
                win.makeFirstResponder(tf)
            }
        }
        return tf
    }

    func updateNSView(_ nsView: FirstMouseTextField, context: Context) {
        if nsView.stringValue != text {
            nsView.stringValue = text
        }
        if context.coordinator.lastFocusTrigger != focusTrigger {
            context.coordinator.lastFocusTrigger = focusTrigger
            DispatchQueue.main.async {
                if let win = nsView.window {
                    win.makeKeyAndOrderFront(nil)
                    win.makeFirstResponder(nsView)
                }
            }
        }
    }
}

final class CGAnimatedImageNSView: NSView {
    private var animationURL: URL?
    private var playbackToken: UUID?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor.clear.cgColor
        layer?.contentsGravity = .resizeAspect
        layer?.magnificationFilter = .trilinear
        layer?.minificationFilter = .trilinear
    }

    required init?(coder: NSCoder) {
        nil
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        true
    }

    func configure(url: URL?) {
        guard url != animationURL else { return }
        animationURL = url
        let token = UUID()
        playbackToken = token

        guard let targetURL = url else {
            layer?.contents = nil
            return
        }

        CGAnimateImageAtURLWithBlock(targetURL as CFURL, nil) { [weak self] _, cgImage, stop in
            guard let self = self, self.playbackToken == token else {
                stop.pointee = true
                return
            }
            self.layer?.contents = cgImage
        }
    }

    deinit {
        playbackToken = nil
    }
}

struct AnimatedCompanionSprite: NSViewRepresentable {
    let url: URL?

    func makeNSView(context: Context) -> CGAnimatedImageNSView {
        let view = CGAnimatedImageNSView()
        view.configure(url: url)
        return view
    }

    func updateNSView(_ nsView: CGAnimatedImageNSView, context: Context) {
        nsView.configure(url: url)
    }
}

// MARK: - SwiftUI Floating Owl + Multi-Modal Dark Glass Capsule UI

struct ThinkingWaveformIcon: View {
    var body: some View {
        TimelineView(.animation) { context in
            let t = context.date.timeIntervalSinceReferenceDate
            let wave = 0.5 + 0.5 * sin(t * 5.2)
            Image(systemName: "waveform")
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(Color(red: 0.64, green: 0.70, blue: 1.0))
                .scaleEffect(0.90 + 0.22 * wave)
                .opacity(0.64 + 0.36 * wave)
        }
    }
}

struct ActiveCapsuleBorder: View {
    let isActive: Bool
    var cornerRadius: CGFloat = 26

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
        if isActive {
            TimelineView(.animation) { context in
                let angle = context.date.timeIntervalSinceReferenceDate.remainder(dividingBy: 3.2) / 3.2 * 360.0
                shape
                    .strokeBorder(
                        AngularGradient(
                            gradient: Gradient(colors: [
                                Color(red: 0.45, green: 0.58, blue: 1.0).opacity(0.75),
                                Color(red: 0.76, green: 0.52, blue: 1.0).opacity(0.65),
                                Color.white.opacity(0.28),
                                Color(red: 0.38, green: 0.85, blue: 0.96).opacity(0.65),
                                Color(red: 0.45, green: 0.58, blue: 1.0).opacity(0.75),
                            ]),
                            center: .center,
                            startAngle: .degrees(angle),
                            endAngle: .degrees(angle + 360.0)
                        ),
                        lineWidth: 1.35
                    )
            }
        } else {
            shape
                .strokeBorder(
                    LinearGradient(
                        colors: [Color.white.opacity(0.24), Color.white.opacity(0.08)],
                        startPoint: .top,
                        endPoint: .bottom
                    ),
                    lineWidth: 1.0
                )
        }
    }
}

@MainActor
final class ButtonHoverModel: ObservableObject {
    @Published var hovered: Bool = false
}

struct CapsuleIconButton: View {
    let systemName: String
    let dimmed: Bool
    let helpText: String
    let action: () -> Void

    @StateObject private var hoverModel = ButtonHoverModel()

    var body: some View {
        Button(action: action) {
            ZStack {
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(Color.white.opacity(hoverModel.hovered ? 0.11 : 0.001))
                    .padding(.horizontal, 3)
                    .padding(.vertical, 5)
                Image(systemName: systemName)
                    .font(.system(size: 17, weight: .medium))
                    .foregroundStyle(Color.white.opacity(dimmed ? 0.42 : 0.96))
            }
            .frame(width: 52, height: 46)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(helpText)
        .onHover { isHovering in
            withAnimation(.easeOut(duration: 0.14)) {
                hoverModel.hovered = isHovering
            }
        }
    }
}

struct QuickActionChipsRow: View {
    @ObservedObject var viewModel: CompanionViewModel

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 5) {
                ForEach(viewModel.quickActionChips) { chip in
                    Button(action: {
                        viewModel.runQuickAction(chip)
                    }) {
                        HStack(spacing: 3.5) {
                            Image(systemName: chip.icon)
                                .font(.system(size: 9.5, weight: .semibold))
                            Text(chip.label)
                                .font(.system(size: 10.2, weight: .semibold))
                        }
                        .foregroundStyle(Color.white.opacity(0.88))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3.5)
                        .background(
                            Capsule()
                                .fill(Color.white.opacity(0.09))
                                .overlay(
                                    Capsule().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.7)
                                )
                        )
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 12)
        }
        .frame(height: 24)
    }
}

struct PromptInputRow: View {
    @ObservedObject var viewModel: CompanionViewModel

    var body: some View {
        VStack(spacing: 4) {
            QuickActionChipsRow(viewModel: viewModel)
                .padding(.top, 5)

            HStack(spacing: 6) {
                // Feature 2: 1-Click "Look at My Screen" toggle chip
                Button(action: {
                    withAnimation(.easeInOut(duration: 0.16)) {
                        viewModel.includeScreen.toggle()
                    }
                }) {
                    HStack(spacing: 3) {
                        Image(systemName: viewModel.includeScreen ? "eye.fill" : "eye")
                            .font(.system(size: 11.5, weight: .semibold))
                        if viewModel.includeScreen {
                            Text("Screen")
                                .font(.system(size: 10, weight: .semibold))
                        }
                    }
                    .foregroundStyle(
                        viewModel.includeScreen
                            ? Color(red: 0.34, green: 0.94, blue: 0.82)
                            : Color.white.opacity(0.65)
                    )
                    .padding(.horizontal, viewModel.includeScreen ? 7 : 6)
                    .padding(.vertical, 4)
                    .background(
                        Capsule().fill(
                            viewModel.includeScreen
                                ? Color(red: 0.20, green: 0.78, blue: 0.68).opacity(0.26)
                                : Color.white.opacity(0.08)
                        )
                    )
                }
                .buttonStyle(.plain)
                .help("Look at active screen window (zero-copy vision)")

                // Voice Push-to-Talk Mic Button
                Button(action: {
                    viewModel.toggleVoiceDictation()
                }) {
                    Image(systemName: viewModel.isListeningVoice ? "waveform.circle.fill" : "mic.fill")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(
                            viewModel.isListeningVoice
                                ? Color(red: 1.0, green: 0.42, blue: 0.48)
                                : Color.white.opacity(0.68)
                        )
                        .frame(width: 24, height: 22)
                        .background(
                            Capsule().fill(
                                viewModel.isListeningVoice
                                    ? Color(red: 1.0, green: 0.32, blue: 0.42).opacity(0.24)
                                    : Color.white.opacity(0.08)
                            )
                        )
                }
                .buttonStyle(.plain)
                .help("Voice command dictation")

                // Feature 1: Dropped File / Image / Snippet pill
                if !viewModel.droppedLabel.isEmpty {
                    HStack(spacing: 3) {
                        Image(systemName: viewModel.droppedImagePath.isEmpty ? "doc.fill" : "photo.fill")
                            .font(.system(size: 9.5, weight: .semibold))
                        Text(String(viewModel.droppedLabel.prefix(12)))
                            .font(.system(size: 10, weight: .semibold))
                            .lineLimit(1)
                        Button(action: { viewModel.clearDroppedAttachment() }) {
                            Image(systemName: "xmark")
                                .font(.system(size: 8, weight: .bold))
                        }
                        .buttonStyle(.plain)
                    }
                    .foregroundStyle(Color(red: 0.98, green: 0.84, blue: 0.48))
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(Color(red: 0.95, green: 0.68, blue: 0.20).opacity(0.24)))
                } else if !viewModel.selectedText.isEmpty {
                    // Feature 5: Highlighted Selection pill (AXSelectedText)
                    HStack(spacing: 3) {
                        Image(systemName: "selection.pin.in.out")
                            .font(.system(size: 9.5, weight: .semibold))
                        Text("Selection")
                            .font(.system(size: 10, weight: .semibold))
                        Button(action: { viewModel.clearSelectionAttachment() }) {
                            Image(systemName: "xmark")
                                .font(.system(size: 8, weight: .bold))
                        }
                        .buttonStyle(.plain)
                    }
                    .foregroundStyle(Color(red: 0.84, green: 0.68, blue: 1.0))
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(Color(red: 0.66, green: 0.42, blue: 1.0).opacity(0.24)))
                } else if let badge = viewModel.clipboardBadge {
                    Text(badge)
                        .font(.system(size: 10.0, weight: .semibold))
                        .foregroundStyle(Color(red: 0.76, green: 0.82, blue: 1.0))
                        .padding(.horizontal, 7)
                        .padding(.vertical, 3)
                        .background(
                            Capsule()
                                .fill(Color(red: 0.42, green: 0.52, blue: 1.0).opacity(0.22))
                        )
                }

                PromptNSTextField(
                    text: $viewModel.promptText,
                    focusTrigger: viewModel.promptFocusTrigger,
                    onKeystroke: { viewModel.noteKeystroke() },
                    onSubmit: { viewModel.submitPrompt() },
                    onCancel: { viewModel.closePrompt() },
                    onUpArrowInEmpty: { viewModel.openHistoryDrawer() }
                )
                .frame(height: 22)

                let canSend = !viewModel.promptText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    || !viewModel.droppedLabel.isEmpty
                    || !viewModel.selectedText.isEmpty
                    || viewModel.includeScreen

                if canSend {
                    Button(action: { viewModel.submitPrompt() }) {
                        Image(systemName: "arrow.up.circle.fill")
                            .font(.system(size: 20, weight: .semibold))
                            .foregroundStyle(Color.white)
                    }
                    .buttonStyle(.plain)
                }

                Button(action: { viewModel.closePrompt() }) {
                    Image(systemName: "xmark")
                        .font(.system(size: 11.5, weight: .bold))
                        .foregroundStyle(Color.white.opacity(0.55))
                        .frame(width: 22, height: 22)
                        .background(Circle().fill(Color.white.opacity(0.10)))
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 11)
            .padding(.bottom, 5)
        }
        .frame(width: 376, height: 74)
    }
}

// Feature 4: Expandable Frosted-Glass Response Card with 1-Click Insert, Copy & Multi-Turn Refinement
struct ExpandedDoneCardView: View {
    @ObservedObject var viewModel: CompanionViewModel
    let info: DoneResultItem

    private let refinePresets: [(String, String)] = [
        ("Shorter", "Make it shorter and more concise"),
        ("More Formal", "Rewrite in a more formal, professional tone"),
        ("Bullet Points", "Format this into clear bullet points"),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 8) {
                Image(
                    systemName: info.status == "error"
                        ? "exclamationmark.circle.fill"
                        : "checkmark.circle.fill"
                )
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(
                    info.status == "error"
                        ? Color(red: 1.0, green: 0.45, blue: 0.45)
                        : Color(red: 0.40, green: 0.88, blue: 0.64)
                )

                Text(info.title)
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(Color.white.opacity(0.96))
                    .lineLimit(1)

                Spacer(minLength: 4)

                // 1-Click Insert into active app
                Button(action: {
                    viewModel.insertResultIntoApp(info.body)
                }) {
                    HStack(spacing: 4) {
                        Image(systemName: "arrow.turn.down.left")
                            .font(.system(size: 10.5, weight: .bold))
                        Text("Insert")
                            .font(.system(size: 11, weight: .semibold))
                    }
                    .foregroundStyle(Color(red: 0.08, green: 0.09, blue: 0.14))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4.5)
                    .background(Capsule().fill(Color.white))
                }
                .buttonStyle(.plain)
                .help("Paste directly into your previous app")

                // 1-Click Copy
                Button(action: {
                    viewModel.copyTextToClipboard(info.body)
                }) {
                    HStack(spacing: 3.5) {
                        Image(systemName: viewModel.copiedFeedback ? "checkmark" : "doc.on.doc")
                            .font(.system(size: 10, weight: .semibold))
                        Text(viewModel.copiedFeedback ? "Copied" : "Copy")
                            .font(.system(size: 11, weight: .semibold))
                    }
                    .foregroundStyle(Color.white.opacity(0.92))
                    .padding(.horizontal, 9)
                    .padding(.vertical, 4.5)
                    .background(Capsule().fill(Color.white.opacity(0.14)))
                }
                .buttonStyle(.plain)

                if info.canUndo {
                    Button(action: { viewModel.triggerUndo() }) {
                        Text("Undo")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(Color.white.opacity(0.75))
                            .padding(.horizontal, 7)
                            .padding(.vertical, 4.5)
                            .background(Capsule().fill(Color.white.opacity(0.10)))
                    }
                    .buttonStyle(.plain)
                }

                Button(action: { viewModel.dismissDone() }) {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(Color.white.opacity(0.55))
                        .frame(width: 22, height: 22)
                        .background(Circle().fill(Color.white.opacity(0.10)))
                }
                .buttonStyle(.plain)
            }

            ScrollView(.vertical, showsIndicators: true) {
                Text(info.body)
                    .font(.system(size: 12.2, weight: .regular))
                    .foregroundStyle(Color.white.opacity(0.92))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .textSelection(.enabled)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 8)
            }
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color.black.opacity(0.24))
            )

            // In-Place Multi-Turn Refinement Row
            HStack(spacing: 5) {
                ForEach(refinePresets, id: \.0) { label, instr in
                    Button(action: {
                        viewModel.submitRefinement(instr, previousOutput: info.body)
                    }) {
                        Text(label)
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(Color.white.opacity(0.84))
                            .padding(.horizontal, 7)
                            .padding(.vertical, 3.5)
                            .background(Capsule().fill(Color.white.opacity(0.10)))
                    }
                    .buttonStyle(.plain)
                }

                TextField("Refine…", text: $viewModel.refineText)
                    .textFieldStyle(.plain)
                    .font(.system(size: 11, weight: .regular))
                    .foregroundStyle(Color.white.opacity(0.94))
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(
                        Capsule().fill(Color.black.opacity(0.22))
                    )
                    .simultaneousGesture(
                        TapGesture().onEnded {
                            viewModel.cancelAutoCollapse()
                            viewModel.onPromptEntered?()
                        }
                    )
                    .onChange(of: viewModel.refineText) { _, _ in
                        viewModel.cancelAutoCollapse()
                    }
                    .onSubmit {
                        viewModel.submitRefinement(viewModel.refineText, previousOutput: info.body)
                    }

                if !viewModel.refineText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    Button(action: {
                        viewModel.submitRefinement(viewModel.refineText, previousOutput: info.body)
                    }) {
                        Image(systemName: "arrow.up.circle.fill")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(Color.white)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .frame(width: 382, height: 188)
        .onHover { hovering in
            if hovering {
                viewModel.cancelAutoCollapse()
            }
        }
    }
}

// Feature 6: Time-Machine Clipboard & Action History Drawer with Live Search & Pinning
struct HistoryDrawerView: View {
    @ObservedObject var viewModel: CompanionViewModel

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "clock.arrow.circlepath")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(Color(red: 0.64, green: 0.72, blue: 1.0))
                Text("Time-Machine")
                    .font(.system(size: 12.2, weight: .semibold))
                    .foregroundStyle(Color.white.opacity(0.95))

                HStack(spacing: 4) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(Color.white.opacity(0.50))
                    TextField("Search…", text: $viewModel.historySearchQuery)
                        .textFieldStyle(.plain)
                        .font(.system(size: 11, weight: .regular))
                        .foregroundStyle(Color.white.opacity(0.94))
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 3.5)
                .background(Capsule().fill(Color.black.opacity(0.24)))

                Button(action: {
                    withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
                        viewModel.mode = .idle
                    }
                    viewModel.onPromptExited?()
                }) {
                    Image(systemName: "xmark")
                        .font(.system(size: 10.5, weight: .bold))
                        .foregroundStyle(Color.white.opacity(0.58))
                        .frame(width: 22, height: 22)
                        .background(Circle().fill(Color.white.opacity(0.10)))
                }
                .buttonStyle(.plain)
            }

            let items = viewModel.combinedHistoryItems
            if items.isEmpty {
                VStack(spacing: 4) {
                    Text(viewModel.historySearchQuery.isEmpty ? "No history items yet" : "No matching history items")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(Color.white.opacity(0.62))
                    Text("Copy text, drop a file on the owl, or ask in ✎")
                        .font(.system(size: 11, weight: .regular))
                        .foregroundStyle(Color.white.opacity(0.42))
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView(.vertical, showsIndicators: true) {
                    VStack(spacing: 5) {
                        ForEach(items) { item in
                            HStack(spacing: 7) {
                                Image(systemName: iconForIntent(item.intent))
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(Color(red: 0.68, green: 0.76, blue: 1.0))
                                    .frame(width: 18)

                                VStack(alignment: .leading, spacing: 1) {
                                    Text(item.title)
                                        .font(.system(size: 11.5, weight: .semibold))
                                        .foregroundStyle(Color.white.opacity(0.94))
                                        .lineLimit(1)
                                    Text(item.body.replacingOccurrences(of: "\n", with: " "))
                                        .font(.system(size: 10.5, weight: .regular))
                                        .foregroundStyle(Color.white.opacity(0.56))
                                        .lineLimit(1)
                                }
                                Spacer(minLength: 4)

                                Button(action: {
                                    viewModel.togglePinHistoryItem(item)
                                }) {
                                    Image(systemName: item.pinned ? "pin.fill" : "pin")
                                        .font(.system(size: 10, weight: .semibold))
                                        .foregroundStyle(
                                            item.pinned
                                                ? Color(red: 0.98, green: 0.80, blue: 0.34)
                                                : Color.white.opacity(0.52)
                                        )
                                        .frame(width: 22, height: 22)
                                        .background(Circle().fill(Color.white.opacity(item.pinned ? 0.16 : 0.07)))
                                }
                                .buttonStyle(.plain)
                                .help(item.pinned ? "Unpin item" : "Pin to top")

                                Button(action: {
                                    viewModel.useHistoryItemInPrompt(item)
                                }) {
                                    Text("Ask ✎")
                                        .font(.system(size: 10.5, weight: .semibold))
                                        .foregroundStyle(Color.white.opacity(0.92))
                                        .padding(.horizontal, 8)
                                        .padding(.vertical, 3.5)
                                        .background(Capsule().fill(Color(red: 0.44, green: 0.54, blue: 1.0).opacity(0.32)))
                                }
                                .buttonStyle(.plain)

                                Button(action: {
                                    viewModel.copyTextToClipboard(item.body)
                                }) {
                                    Image(systemName: "doc.on.doc")
                                        .font(.system(size: 11, weight: .medium))
                                        .foregroundStyle(Color.white.opacity(0.82))
                                        .frame(width: 24, height: 24)
                                        .background(Circle().fill(Color.white.opacity(0.10)))
                                }
                                .buttonStyle(.plain)
                                .help("Copy to clipboard")
                            }
                            .padding(.horizontal, 9)
                            .padding(.vertical, 6)
                            .background(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .fill(Color.white.opacity(item.pinned ? 0.11 : 0.06))
                            )
                        }
                    }
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .frame(width: 382, height: 178)
    }

    private func iconForIntent(_ intent: String) -> String {
        switch intent {
        case "clipboard": return "doc.on.clipboard"
        case "chat_reply": return "bubble.left.and.bubble.right.fill"
        case "email_draft", "email_send": return "envelope.fill"
        case "calendar_event": return "calendar"
        case "todo_task": return "checkmark.circle.fill"
        case "issue_ticket": return "ladybug.fill"
        case "run_command": return "terminal.fill"
        default: return "note.text"
        }
    }
}

struct FloatingCompanionView: View {
    @ObservedObject var viewModel: CompanionViewModel
    let animations: CompanionAnimationSet

    var body: some View {
        VStack(spacing: 4) {
            Spacer(minLength: 0)
                .allowsHitTesting(false)

            if viewModel.showOwl {
                ZStack {
                    if viewModel.isDropTargeted {
                        Circle()
                            .fill(
                                RadialGradient(
                                    colors: [
                                        Color(red: 0.34, green: 0.92, blue: 0.98).opacity(0.42),
                                        Color.clear,
                                    ],
                                    center: .center,
                                    startRadius: 8,
                                    endRadius: 58
                                )
                            )
                            .frame(width: 118, height: 118)
                    }

                    AnimatedCompanionSprite(url: animations.url(for: viewModel.owlMood))
                        .frame(width: 112, height: 112)
                        .scaleEffect(owlScale)
                        .rotationEffect(.degrees(owlRotation))
                        .offset(x: owlHorizontalOffset, y: owlVerticalOffset + viewModel.keystrokeBounce)
                        .opacity(viewModel.isPaused && viewModel.owlMood == .idle ? 0.68 : 1.0)
                        .shadow(
                            color: owlGlowColor,
                            radius: viewModel.owlMood == .idle ? 9 : 15,
                            x: 0,
                            y: 5
                        )
                }
                .animation(.spring(response: 0.26, dampingFraction: 0.72), value: viewModel.typingGazeProgress)
                .animation(.spring(response: 0.24, dampingFraction: 0.68), value: viewModel.isDropTargeted)
                .transition(.scale(scale: 0.75).combined(with: .opacity))
                .onTapGesture {
                    viewModel.openPrompt()
                }
                .contextMenu { companionContextMenu }
            }

            glassCapsule
                .contextMenu { companionContextMenu }
        }
        .padding(.bottom, 14)
        .frame(width: 396, height: 348, alignment: .bottom)
    }

    private var owlScale: CGFloat {
        if viewModel.isDropTargeted {
            return 1.12
        }
        switch viewModel.owlMood {
        case .idle: return 1.0
        case .typing: return 1.04
        case .thinking: return 1.06
        case .attentive: return 1.04
        case .happy: return 1.10
        }
    }

    private var owlRotation: Double {
        if viewModel.isDropTargeted {
            return -4.0
        }
        switch viewModel.owlMood {
        case .idle: return 0.0
        case .typing: return viewModel.typingGazeProgress * 7.5
        case .thinking: return 0.0
        case .attentive: return 2.5
        case .happy: return 0.0
        }
    }

    private var owlHorizontalOffset: CGFloat {
        switch viewModel.owlMood {
        case .typing:
            return CGFloat(viewModel.typingGazeProgress * 22.0)
        default:
            return 0.0
        }
    }

    private var owlVerticalOffset: CGFloat {
        if viewModel.isDropTargeted {
            return -5
        }
        switch viewModel.owlMood {
        case .idle: return 0
        case .typing: return 3
        case .thinking: return -4
        case .attentive: return 1
        case .happy: return -6
        }
    }

    private var owlGlowColor: Color {
        if viewModel.isDropTargeted {
            return Color(red: 0.34, green: 0.90, blue: 0.98).opacity(0.62)
        }
        switch viewModel.owlMood {
        case .idle:
            return Color.black.opacity(0.36)
        case .typing:
            return Color(red: 0.44, green: 0.56, blue: 1.0).opacity(0.38)
        case .thinking:
            return Color(red: 0.48, green: 0.54, blue: 1.0).opacity(0.52)
        case .attentive:
            return Color(red: 0.56, green: 0.64, blue: 1.0).opacity(0.40)
        case .happy:
            return Color(red: 0.36, green: 0.88, blue: 0.64).opacity(0.45)
        }
    }

    private var isCapsuleActive: Bool {
        if viewModel.isDropTargeted { return true }
        switch viewModel.mode {
        case .idle: return false
        case .prompt, .history, .thinking, .approval, .done: return true
        }
    }

    private var capsuleCornerRadius: CGFloat {
        viewModel.isExpandedSurface ? 22 : 25
    }

    private var glassCapsule: some View {
        let shape = RoundedRectangle(cornerRadius: capsuleCornerRadius, style: .continuous)
        return capsuleBody
            .background(
                ZStack {
                    FrostedCapsuleGlass()
                    Color(red: 0.145, green: 0.138, blue: 0.204).opacity(0.82)
                    LinearGradient(
                        colors: [Color.white.opacity(0.075), Color.clear],
                        startPoint: .top,
                        endPoint: .center
                    )
                }
                .clipShape(shape)
            )
            .clipShape(shape)
            .overlay(ActiveCapsuleBorder(isActive: isCapsuleActive, cornerRadius: capsuleCornerRadius))
            .shadow(color: Color.black.opacity(0.46), radius: 16, x: 0, y: 8)
    }

    @ViewBuilder
    private var capsuleBody: some View {
        switch viewModel.mode {
        case .idle:
            HStack(spacing: 0) {
                CapsuleIconButton(
                    systemName: "square.and.pencil",
                    dimmed: false,
                    helpText: "Ask ClipAgent, Use Selection, or Look at Screen (⌥Space)",
                    action: { viewModel.openPrompt() }
                )
                Rectangle()
                    .fill(Color.white.opacity(0.14))
                    .frame(width: 1, height: 22)
                CapsuleIconButton(
                    systemName: "clock.arrow.circlepath",
                    dimmed: false,
                    helpText: "Time-Machine History Drawer",
                    action: { viewModel.toggleHistoryDrawer() }
                )
                Rectangle()
                    .fill(Color.white.opacity(0.14))
                    .frame(width: 1, height: 22)
                CapsuleIconButton(
                    systemName: "sparkles",
                    dimmed: false,
                    helpText: "Act on Current Clipboard Now",
                    action: { viewModel.runClipboardNow() }
                )
            }
            .frame(width: 162, height: 48)

        case .prompt:
            PromptInputRow(viewModel: viewModel)

        case .history:
            HistoryDrawerView(viewModel: viewModel)

        case .thinking(let subtitle):
            HStack(spacing: 10) {
                ThinkingWaveformIcon()
                Text(subtitle)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(Color.white.opacity(0.92))
                    .lineLimit(1)
            }
            .padding(.horizontal, 18)
            .frame(height: 48)

        case .approval(let req):
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 1.5) {
                    Text(req.title)
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(Color.white.opacity(0.96))
                        .lineLimit(1)
                    if !req.subtitle.isEmpty {
                        Text(req.subtitle)
                            .font(.system(size: 11, weight: .regular))
                            .foregroundStyle(Color.white.opacity(0.60))
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 4)

                if !req.secondaryLabel.isEmpty {
                    Button(action: {
                        viewModel.respondApproval(requestID: req.requestID, choice: "draft")
                    }) {
                        Text(req.secondaryLabel)
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(Color.white.opacity(0.92))
                            .padding(.horizontal, 11)
                            .padding(.vertical, 6)
                            .background(Capsule().fill(Color.white.opacity(0.14)))
                    }
                    .buttonStyle(.plain)
                }

                Button(action: {
                    viewModel.respondApproval(requestID: req.requestID, choice: "approve")
                }) {
                    Text(req.primaryLabel)
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Color(red: 0.09, green: 0.09, blue: 0.13))
                        .padding(.horizontal, 13)
                        .padding(.vertical, 6)
                        .background(Capsule().fill(Color.white))
                }
                .buttonStyle(.plain)

                Button(action: {
                    viewModel.respondApproval(requestID: req.requestID, choice: "cancel")
                }) {
                    Image(systemName: "xmark")
                        .font(.system(size: 10.5, weight: .bold))
                        .foregroundStyle(Color.white.opacity(0.62))
                        .frame(width: 24, height: 24)
                        .background(Circle().fill(Color.white.opacity(0.10)))
                }
                .buttonStyle(.plain)
            }
            .padding(.leading, 16)
            .padding(.trailing, 11)
            .frame(width: 366, height: 52)

        case .done(let info):
            if info.hasExpandableCard {
                ExpandedDoneCardView(viewModel: viewModel, info: info)
            } else {
                HStack(spacing: 10) {
                    Image(
                        systemName: info.status == "error"
                            ? "exclamationmark.circle.fill"
                            : (info.status == "info" ? "sparkles" : "checkmark.circle.fill")
                    )
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(
                        info.status == "error"
                            ? Color(red: 1.0, green: 0.45, blue: 0.45)
                            : (info.status == "info"
                                ? Color(red: 0.64, green: 0.72, blue: 1.0)
                                : Color(red: 0.40, green: 0.88, blue: 0.64))
                    )

                    VStack(alignment: .leading, spacing: 1) {
                        Text(info.title)
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(Color.white.opacity(0.96))
                            .lineLimit(1)
                        if !info.subtitle.isEmpty {
                            Text(info.subtitle)
                                .font(.system(size: 11, weight: .regular))
                                .foregroundStyle(Color.white.opacity(0.60))
                                .lineLimit(1)
                        }
                    }
                    Spacer(minLength: 4)

                    if info.canUndo {
                        Button(action: { viewModel.triggerUndo() }) {
                            Text("Undo")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(Color.white.opacity(0.92))
                                .padding(.horizontal, 11)
                                .padding(.vertical, 5)
                                .background(Capsule().fill(Color.white.opacity(0.14)))
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal, 15)
                .frame(width: 318, height: 50)
            }
        }
    }

    @ViewBuilder
    private var companionContextMenu: some View {
        Button("Time-Machine History") {
            viewModel.openHistoryDrawer()
        }
        Button("Undo Last Action") {
            viewModel.triggerUndo()
        }
        Button(viewModel.showOwl ? "Hide Owl" : "Show Owl") {
            viewModel.toggleOwlVisibility()
        }
        Divider()
        Button("Quit ClipAgent") {
            viewModel.onQuitRequested?()
        }
    }
}

// MARK: - First-Mouse & Drag-and-Drop Hosting View + Draggable Transparent NSPanel

private let companionImageExtensions: Set<String> = [
    "png", "jpg", "jpeg", "webp", "gif", "heic", "tiff", "tif", "bmp",
]

final class FirstMouseHostingView<Content: View>: NSHostingView<Content> {
    var stateDir: URL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".clipagent")
    var onDragTargetChanged: ((Bool) -> Void)?
    var onDroppedText: ((String, String) -> Void)?
    var onDroppedImage: ((String, String) -> Void)?

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        true
    }

    func enableCompanionDragAndDrop() {
        registerForDraggedTypes([.fileURL, .png, .tiff, .string, .URL])
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        onDragTargetChanged?(true)
        return .copy
    }

    override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
        .copy
    }

    override func draggingExited(_ sender: NSDraggingInfo?) {
        onDragTargetChanged?(false)
    }

    override func draggingEnded(_ sender: NSDraggingInfo) {
        onDragTargetChanged?(false)
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        onDragTargetChanged?(false)
        let pb = sender.draggingPasteboard

        // 1. File URLs dropped from Finder / Desktop / Dock
        if let urls = pb.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL],
           let firstURL = urls.first {
            let ext = firstURL.pathExtension.lowercased()
            let label = firstURL.lastPathComponent
            if companionImageExtensions.contains(ext) {
                onDroppedImage?(firstURL.path, label)
                return true
            }
            if let textContent = try? String(contentsOf: firstURL, encoding: .utf8) {
                onDroppedText?(String(textContent.prefix(12_000)), label)
                return true
            }
            onDroppedText?("File path: \(firstURL.path)", label)
            return true
        }

        // 2. Raw image dragged from Safari / Chrome / Preview
        if let imgData = pb.data(forType: .png) ?? pb.data(forType: .tiff),
           let rep = NSBitmapImageRep(data: imgData),
           let pngData = rep.representation(using: .png, properties: [:]) {
            try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
            let dest = stateDir.appendingPathComponent("dropped_image.png")
            if (try? pngData.write(to: dest, options: .atomic)) != nil {
                onDroppedImage?(dest.path, "Dropped Image")
                return true
            }
        }

        // 3. Selected text or URL dragged from any app
        if let str = pb.string(forType: .string) ?? pb.string(forType: .URL) {
            let trimmed = str.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty {
                onDroppedText?(trimmed, "Dropped Snippet")
                return true
            }
        }
        return false
    }
}

final class KeyableFloatingPanel: NSPanel {
    var onOriginChanged: ((NSPoint) -> Void)?

    private var dragStartMouse: NSPoint = .zero
    private var dragStartOrigin: NSPoint = .zero
    private var isDraggingPanel: Bool = false

    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    override func sendEvent(_ event: NSEvent) {
        switch event.type {
        case .leftMouseDown:
            dragStartMouse = NSEvent.mouseLocation
            dragStartOrigin = frame.origin
            isDraggingPanel = false
            if !isKeyWindow {
                makeKey()
            }
            super.sendEvent(event)

        case .leftMouseDragged:
            if firstResponder is NSTextView {
                super.sendEvent(event)
                return
            }
            let cur = NSEvent.mouseLocation
            let dx = cur.x - dragStartMouse.x
            let dy = cur.y - dragStartMouse.y
            if !isDraggingPanel && hypot(dx, dy) > 6.0 {
                isDraggingPanel = true
            }
            if isDraggingPanel {
                let candidate = NSPoint(x: dragStartOrigin.x + dx, y: dragStartOrigin.y + dy)
                setFrameOrigin(clampedOrigin(candidate, size: frame.size))
            } else {
                super.sendEvent(event)
            }

        case .leftMouseUp:
            if isDraggingPanel {
                isDraggingPanel = false
                if let cancelUp = NSEvent.mouseEvent(
                    with: .leftMouseUp,
                    location: NSPoint(x: -500, y: -500),
                    modifierFlags: [],
                    timestamp: event.timestamp,
                    windowNumber: windowNumber,
                    context: nil,
                    eventNumber: event.eventNumber,
                    clickCount: 0,
                    pressure: 0
                ) {
                    super.sendEvent(cancelUp)
                }
                onOriginChanged?(frame.origin)
            } else {
                super.sendEvent(event)
            }

        default:
            super.sendEvent(event)
        }
    }

    func clampedOrigin(_ pt: NSPoint, size: NSSize) -> NSPoint {
        let screens = NSScreen.screens
        guard !screens.isEmpty else { return pt }
        let center = NSPoint(x: pt.x + size.width * 0.5, y: pt.y + size.height * 0.5)
        let targetScreen = screens.first(where: { $0.frame.contains(center) }) ?? NSScreen.main ?? screens[0]
        let vf = targetScreen.visibleFrame
        let minX = vf.minX - size.width * 0.30
        let maxX = vf.maxX - size.width * 0.70
        let minY = vf.minY
        let maxY = vf.maxY - size.height * 0.75
        return NSPoint(
            x: min(max(pt.x, minX), maxX),
            y: min(max(pt.y, minY), maxY)
        )
    }
}

// MARK: - Unix Domain Socket IPC Client

final class CompanionSocketClient: @unchecked Sendable {
    private let sockPath: String
    private let onEvent: ([String: Any]) -> Void
    private let writeLock = NSLock()
    private var activeFD: Int32 = -1
    private var stopped: Bool = false

    init(sockPath: String, onEvent: @escaping ([String: Any]) -> Void) {
        self.sockPath = sockPath
        self.onEvent = onEvent
    }

    func start() {
        Thread.detachNewThread { [weak self] in
            self?.runLoop()
        }
    }

    func stop() {
        writeLock.lock()
        stopped = true
        let fd = activeFD
        activeFD = -1
        writeLock.unlock()
        if fd >= 0 {
            Darwin.shutdown(fd, SHUT_RDWR)
            Darwin.close(fd)
        }
    }

    func send(_ payload: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: payload, options: []) else { return }
        var packet = data
        packet.append(0x0A)

        writeLock.lock()
        let fd = activeFD
        writeLock.unlock()
        guard fd >= 0 else { return }

        packet.withUnsafeBytes { rawBuf in
            guard let base = rawBuf.baseAddress else { return }
            var sent = 0
            while sent < rawBuf.count {
                let n = Darwin.write(fd, base.advanced(by: sent), rawBuf.count - sent)
                if n <= 0 { break }
                sent += n
            }
        }
    }

    private func connectOnce() -> Int32 {
        let fd = Darwin.socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return -1 }

        var noSigPipe: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &noSigPipe, socklen_t(MemoryLayout<Int32>.size))

        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let utf8 = Array(sockPath.utf8)
        guard utf8.count < MemoryLayout.size(ofValue: addr.sun_path) else {
            Darwin.close(fd)
            return -1
        }
        withUnsafeMutableBytes(of: &addr.sun_path) { buf in
            buf.initializeMemory(as: UInt8.self, repeating: 0)
            for (idx, byte) in utf8.enumerated() {
                buf[idx] = byte
            }
        }

        let res = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { saPtr in
                Darwin.connect(fd, saPtr, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        if res != 0 {
            Darwin.close(fd)
            return -1
        }
        return fd
    }

    private func runLoop() {
        while true {
            writeLock.lock()
            let isStopped = stopped
            writeLock.unlock()
            if isStopped { break }

            let fd = connectOnce()
            if fd < 0 {
                Thread.sleep(forTimeInterval: 0.25)
                continue
            }

            writeLock.lock()
            if stopped {
                writeLock.unlock()
                Darwin.close(fd)
                break
            }
            activeFD = fd
            writeLock.unlock()

            var lineBuffer = Data()
            var chunk = [UInt8](repeating: 0, count: 4096)
            while true {
                let n = Darwin.read(fd, &chunk, chunk.count)
                if n <= 0 { break }
                lineBuffer.append(contentsOf: chunk[0..<n])
                while let nlIndex = lineBuffer.firstIndex(of: 0x0A) {
                    let lineData = lineBuffer.subdata(in: 0..<nlIndex)
                    lineBuffer.removeSubrange(0...nlIndex)
                    if !lineData.isEmpty,
                       let obj = try? JSONSerialization.jsonObject(with: lineData) as? [String: Any] {
                        onEvent(obj)
                    }
                }
            }

            writeLock.lock()
            if activeFD == fd {
                activeFD = -1
            }
            writeLock.unlock()
            Darwin.close(fd)
            Thread.sleep(forTimeInterval: 0.25)
        }
    }
}

// MARK: - App Delegate & Lifecycle Controller

@MainActor
final class CompanionAppController: NSObject, NSApplicationDelegate {
    nonisolated(unsafe) static weak var shared: CompanionAppController?

    private let stateDir: URL
    private let clipagentBinPath: String?
    private let spawnWatcher: Bool
    private let uiStore: UIStateStore
    private let viewModel = CompanionViewModel()

    private var panel: KeyableFloatingPanel?
    private var ipcClient: CompanionSocketClient?
    private var watcherProcess: Process?
    private var savedPreviousApp: NSRunningApplication?
    private var hotKeyRef: EventHotKeyRef?
    private var clipboardPollTimer: Timer?

    init(stateDir: URL, clipagentBinPath: String?, spawnWatcher: Bool) {
        self.stateDir = stateDir
        self.clipagentBinPath = clipagentBinPath
        self.spawnWatcher = spawnWatcher
        self.uiStore = UIStateStore(stateDir: stateDir)
        super.init()
        CompanionAppController.shared = self
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)

        let persisted = uiStore.load()
        viewModel.showOwl = persisted.showOwl

        let sockURL = stateDir.appendingPathComponent("companion.sock")
        if spawnWatcher {
            startWatcherDaemon(sockPath: sockURL.path)
        }

        let client = CompanionSocketClient(sockPath: sockURL.path) { [weak self] event in
            Task { @MainActor in
                self?.viewModel.handleServerEvent(event)
            }
        }
        self.ipcClient = client
        client.start()

        viewModel.sendCommand = { [weak self] payload in
            self?.ipcClient?.send(payload)
        }
        viewModel.onPromptEntered = { [weak self] in
            guard let self = self, let p = self.panel else { return }
            if let front = NSWorkspace.shared.frontmostApplication,
               front.bundleIdentifier != Bundle.main.bundleIdentifier,
               front.processIdentifier != ProcessInfo.processInfo.processIdentifier {
                self.savedPreviousApp = front
                let appName = front.localizedName ?? "App"
                self.viewModel.selectedSourceApp = appName
                if let sel = readSelectedTextFromApp(pid: front.processIdentifier) {
                    self.viewModel.selectedText = sel
                }
            }
            p.styleMask.remove(.nonactivatingPanel)
            NSApp.activate()
            p.makeKeyAndOrderFront(nil)
        }
        viewModel.onPromptExited = { [weak self] in
            guard let self = self, let p = self.panel else { return }
            p.makeFirstResponder(nil)
            p.styleMask.insert(.nonactivatingPanel)
            if let prev = self.savedPreviousApp, !prev.isTerminated {
                prev.activate()
            }
        }
        viewModel.onInsertIntoPreviousApp = { [weak self] _ in
            guard let self = self else { return }
            if let prev = self.savedPreviousApp, !prev.isTerminated {
                prev.activate()
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.16) {
                Self.synthesizeCommandVPaste()
            }
        }
        viewModel.onToggleOwlPersisted = { [weak self] newShowOwl in
            guard let self = self else { return }
            var current = self.uiStore.load()
            current.showOwl = newShowOwl
            if let origin = self.panel?.frame.origin {
                current.x = origin.x
                current.y = origin.y
            }
            self.uiStore.save(current)
        }
        viewModel.onQuitRequested = {
            NSApp.terminate(nil)
        }

        setupFloatingPanel(persisted: persisted)
        registerGlobalOptionSpaceHotKey()

        clipboardPollTimer = Timer.scheduledTimer(withTimeInterval: 0.9, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.viewModel.pollLocalClipboardSnapshot()
            }
        }
    }

    private static func synthesizeCommandVPaste() {
        let src = CGEventSource(stateID: .combinedSessionState)
        let vKeyCode: CGKeyCode = 9 // kVK_ANSI_V
        if let down = CGEvent(keyboardEventSource: src, virtualKey: vKeyCode, keyDown: true),
           let up = CGEvent(keyboardEventSource: src, virtualKey: vKeyCode, keyDown: false) {
            down.flags = .maskCommand
            up.flags = .maskCommand
            down.post(tap: .cghidEventTap)
            up.post(tap: .cghidEventTap)
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        clipboardPollTimer?.invalidate()
        clipboardPollTimer = nil
        if let hk = hotKeyRef {
            UnregisterEventHotKey(hk)
            hotKeyRef = nil
        }
        ipcClient?.stop()
        stopWatcherDaemon()
    }

    func toggleInlinePromptFromHotkey() {
        viewModel.togglePrompt()
    }

    private func setupFloatingPanel(persisted: CompanionUIState) {
        let panelSize = NSSize(width: 396, height: 348)
        let defaultOrigin: NSPoint = {
            let vf = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
            let capsuleHalf = 81.0
            let panelHalf = panelSize.width * 0.5
            let rightEdgeX = vf.maxX - 28.0 - capsuleHalf - panelHalf
            let bottomY = vf.minY + 20.0
            return NSPoint(x: rightEdgeX, y: bottomY)
        }()

        let p = KeyableFloatingPanel(
            contentRect: NSRect(origin: defaultOrigin, size: panelSize),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.level = .floating
        p.hidesOnDeactivate = false
        p.becomesKeyOnlyIfNeeded = false
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]

        if let sx = persisted.x, let sy = persisted.y {
            let restored = p.clampedOrigin(NSPoint(x: sx, y: sy), size: panelSize)
            p.setFrameOrigin(restored)
        }

        p.onOriginChanged = { [weak self] newOrigin in
            guard let self = self else { return }
            var current = self.uiStore.load()
            current.x = newOrigin.x
            current.y = newOrigin.y
            current.showOwl = self.viewModel.showOwl
            self.uiStore.save(current)
        }

        let animSet = resolveCompanionAnimationSet(stateDir: stateDir)
        let rootView = FloatingCompanionView(viewModel: viewModel, animations: animSet)
        let hosting = FirstMouseHostingView(rootView: rootView)
        hosting.frame = NSRect(origin: .zero, size: panelSize)
        hosting.stateDir = stateDir
        hosting.onDragTargetChanged = { [weak self] targeted in
            Task { @MainActor in
                self?.viewModel.isDropTargeted = targeted
            }
        }
        hosting.onDroppedText = { [weak self] text, label in
            Task { @MainActor in
                self?.viewModel.attachDroppedText(text, label: label)
            }
        }
        hosting.onDroppedImage = { [weak self] path, label in
            Task { @MainActor in
                self?.viewModel.attachDroppedImage(path: path, label: label)
            }
        }
        hosting.enableCompanionDragAndDrop()
        p.contentView = hosting
        p.orderFrontRegardless()
        self.panel = p
    }

    private func registerGlobalOptionSpaceHotKey() {
        var eventSpec = EventTypeSpec(
            eventClass: OSType(kEventClassKeyboard),
            eventKind: UInt32(kEventHotKeyPressed)
        )
        InstallEventHandler(
            GetApplicationEventTarget(),
            { _, _, _ -> OSStatus in
                Task { @MainActor in
                    CompanionAppController.shared?.toggleInlinePromptFromHotkey()
                }
                return noErr
            },
            1,
            &eventSpec,
            nil,
            nil
        )
        let hotKeyID = EventHotKeyID(signature: OSType(0x434C_4147), id: 1)
        RegisterEventHotKey(
            UInt32(kVK_Space),
            UInt32(optionKey),
            hotKeyID,
            GetApplicationEventTarget(),
            0,
            &hotKeyRef
        )
    }

    private func resolveClipAgentCLI() -> String? {
        if let explicit = clipagentBinPath, FileManager.default.isExecutableFile(atPath: explicit) {
            return explicit
        }
        if let plistPath = Bundle.main.infoDictionary?["ClipAgentBinPath"] as? String,
           FileManager.default.isExecutableFile(atPath: plistPath) {
            return plistPath
        }
        let execURL = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath()
        let sibling = execURL.deletingLastPathComponent().appendingPathComponent("clipagent").path
        if FileManager.default.isExecutableFile(atPath: sibling) {
            return sibling
        }
        return nil
    }

    private func startWatcherDaemon(sockPath: String) {
        guard let cli = resolveClipAgentCLI() else { return }
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        let logURL = stateDir.appendingPathComponent("companion-watch.log")
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        let logHandle = try? FileHandle(forWritingTo: logURL)
        logHandle?.seekToEndOfFile()

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: cli)
        proc.arguments = [
            "watch",
            "--double-copy",
            "--companion-sock", sockPath,
            "--state-dir", stateDir.path,
        ]
        if let lh = logHandle {
            proc.standardOutput = lh
            proc.standardError = lh
        }
        do {
            try proc.run()
            self.watcherProcess = proc
        } catch {
            // Daemon unavailable
        }
    }

    private func stopWatcherDaemon() {
        guard let proc = watcherProcess, proc.isRunning else { return }
        proc.terminate()
        watcherProcess = nil
    }
}

// MARK: - CLI Entrypoint & Headless Self-Test

struct CompanionCLIOptions {
    var selfTest: Bool = false
    var noSpawn: Bool = false
    var hasExplicitStateDir: Bool = false
    var stateDir: URL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".clipagent")
    var clipagentBin: String? = nil

    static func parse(_ args: [String]) -> CompanionCLIOptions {
        var opts = CompanionCLIOptions()
        var idx = 1
        while idx < args.count {
            let arg = args[idx]
            switch arg {
            case "--self-test":
                opts.selfTest = true
            case "--no-spawn":
                opts.noSpawn = true
            case "--state-dir":
                if idx + 1 < args.count {
                    idx += 1
                    let expanded = (args[idx] as NSString).expandingTildeInPath
                    opts.stateDir = URL(fileURLWithPath: expanded)
                    opts.hasExplicitStateDir = true
                }
            case "--clipagent-bin":
                if idx + 1 < args.count {
                    idx += 1
                    opts.clipagentBin = (args[idx] as NSString).expandingTildeInPath
                }
            default:
                break
            }
            idx += 1
        }
        return opts
    }
}

let cliOpts = CompanionCLIOptions.parse(CommandLine.arguments)

if cliOpts.selfTest {
    let testStateDir = cliOpts.hasExplicitStateDir
        ? cliOpts.stateDir
        : URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
            .appendingPathComponent("clipagent-selftest-\(ProcessInfo.processInfo.processIdentifier)")
    defer {
        if !cliOpts.hasExplicitStateDir {
            try? FileManager.default.removeItem(at: testStateDir)
        }
    }
    let store = UIStateStore(stateDir: testStateDir)
    store.save(CompanionUIState(x: 1120.0, y: 42.0, showOwl: true))
    let loaded = store.load()
    guard loaded.x == 1120.0, loaded.y == 42.0, loaded.showOwl == true else {
        fputs("UIStateStore roundtrip failed\n", stderr)
        exit(1)
    }
    let set = resolveCompanionAnimationSet(stateDir: testStateDir)
    guard let animURL = set.idle,
          let src = CGImageSourceCreateWithURL(animURL as CFURL, nil) else {
        fputs("Failed to resolve or read companion animation asset\n", stderr)
        exit(1)
    }
    let count = CGImageSourceGetCount(src)
    guard count >= 10 else {
        fputs("Expected multi-frame animation (>=10 frames), got \(count)\n", stderr)
        exit(1)
    }
    print("COMPANION_SELF_TEST_OK frames=\(count) asset=\(animURL.lastPathComponent)")
    exit(0)
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let controller = CompanionAppController(
        stateDir: cliOpts.stateDir,
        clipagentBinPath: cliOpts.clipagentBin,
        spawnWatcher: !cliOpts.noSpawn
    )
    app.delegate = controller
    withExtendedLifetime(controller) {
        app.run()
    }
}

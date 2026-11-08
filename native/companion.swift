import AppKit
import Carbon
import CoreGraphics
import Darwin
import Foundation
import ImageIO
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
    let status: String
    let canUndo: Bool
}

enum CapsuleMode: Equatable {
    case idle
    case prompt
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

    var sendCommand: (([String: Any]) -> Void)?
    var onPromptEntered: (() -> Void)?
    var onPromptExited: (() -> Void)?
    var onToggleOwlPersisted: ((Bool) -> Void)?
    var onQuitRequested: (() -> Void)?

    private var autoCollapseTask: Task<Void, Never>?
    private var bounceResetTask: Task<Void, Never>?

    var owlMood: OwlMood {
        switch mode {
        case .idle:
            return .idle
        case .prompt:
            return .typing
        case .thinking:
            return .thinking
        case .approval:
            return .attentive
        case .done:
            return .happy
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

    func openPrompt() {
        autoCollapseTask?.cancel()
        refreshClipboardBadge()
        onPromptEntered?()
        withAnimation(.spring(response: 0.30, dampingFraction: 0.80)) {
            mode = .prompt
        }
        promptFocusTrigger &+= 1
    }

    func closePrompt() {
        promptText = ""
        keystrokeBounce = 0.0
        withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
            if case .prompt = mode {
                mode = .idle
            }
        }
        onPromptExited?()
    }

    func togglePrompt() {
        if case .prompt = mode {
            closePrompt()
        } else {
            openPrompt()
        }
    }

    func submitPrompt() {
        let trimmed = promptText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            closePrompt()
            return
        }
        promptText = ""
        keystrokeBounce = 0.0
        onPromptExited?()
        withAnimation(.spring(response: 0.30, dampingFraction: 0.80)) {
            mode = .thinking("Thinking…")
        }
        sendCommand?([
            "type": "prompt_submit",
            "instruction": trimmed,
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
            let item = DoneResultItem(
                title: (msg["title"] as? String) ?? "Done",
                subtitle: (msg["subtitle"] as? String) ?? "",
                status: (msg["status"] as? String) ?? "done",
                canUndo: (msg["can_undo"] as? Bool) ?? false
            )
            withAnimation(.spring(response: 0.34, dampingFraction: 0.78)) {
                mode = .done(item)
            }
            let currentID = item.id
            autoCollapseTask = Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: 3_500_000_000)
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
        tf.font = .systemFont(ofSize: 13.5, weight: .regular)
        tf.textColor = NSColor.white.withAlphaComponent(0.96)
        tf.cell?.usesSingleLineMode = true
        tf.cell?.wraps = false
        tf.cell?.isScrollable = true
        tf.placeholderAttributedString = NSAttributedString(
            string: "Ask ClipAgent or describe what to do…",
            attributes: [
                .foregroundColor: NSColor.white.withAlphaComponent(0.42),
                .font: NSFont.systemFont(ofSize: 13.5, weight: .regular),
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

// MARK: - SwiftUI Floating Owl + ChatGPT-Style Dark Glass Capsule UI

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

    var body: some View {
        if isActive {
            TimelineView(.animation) { context in
                let angle = context.date.timeIntervalSinceReferenceDate.remainder(dividingBy: 3.2) / 3.2 * 360.0
                Capsule(style: .continuous)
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
            Capsule(style: .continuous)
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
                    .padding(.horizontal, 4)
                    .padding(.vertical, 5)
                Image(systemName: systemName)
                    .font(.system(size: 18, weight: .medium))
                    .foregroundStyle(Color.white.opacity(dimmed ? 0.42 : 0.96))
            }
            .frame(width: 56, height: 46)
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

struct PromptInputRow: View {
    @ObservedObject var viewModel: CompanionViewModel

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: "sparkles")
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(Color(red: 0.64, green: 0.70, blue: 1.0))
                .padding(.leading, 4)

            if let badge = viewModel.clipboardBadge {
                Text(badge)
                    .font(.system(size: 10.5, weight: .semibold))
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
                onCancel: { viewModel.closePrompt() }
            )
            .frame(height: 22)

            if !viewModel.promptText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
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
        .padding(.horizontal, 12)
        .frame(width: 356, height: 48)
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
                    .animation(.spring(response: 0.26, dampingFraction: 0.72), value: viewModel.typingGazeProgress)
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
        .frame(width: 376, height: 196, alignment: .bottom)
    }

    private var owlScale: CGFloat {
        switch viewModel.owlMood {
        case .idle: return 1.0
        case .typing: return 1.04
        case .thinking: return 1.06
        case .attentive: return 1.04
        case .happy: return 1.10
        }
    }

    private var owlRotation: Double {
        switch viewModel.owlMood {
        case .idle: return 0.0
        case .typing: return viewModel.typingGazeProgress * 7.5
        case .thinking: return 0.0 // Built directly into companion_thinking.apng loop!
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
        switch viewModel.owlMood {
        case .idle: return 0
        case .typing: return 3 // Leans down closer to the prompt input bar while reading!
        case .thinking: return -4
        case .attentive: return 1
        case .happy: return -6
        }
    }

    private var owlGlowColor: Color {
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
        switch viewModel.mode {
        case .idle: return false
        case .prompt, .thinking, .approval, .done: return true
        }
    }

    private var glassCapsule: some View {
        capsuleBody
            .background(
                ZStack {
                    FrostedCapsuleGlass()
                    Color(red: 0.145, green: 0.138, blue: 0.204).opacity(0.80)
                    LinearGradient(
                        colors: [Color.white.opacity(0.075), Color.clear],
                        startPoint: .top,
                        endPoint: .center
                    )
                }
                .clipShape(Capsule(style: .continuous))
            )
            .clipShape(Capsule(style: .continuous))
            .overlay(ActiveCapsuleBorder(isActive: isCapsuleActive))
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
                    helpText: "Ask ClipAgent (⌥Space)",
                    action: { viewModel.openPrompt() }
                )
                Rectangle()
                    .fill(Color.white.opacity(0.15))
                    .frame(width: 1, height: 22)
                CapsuleIconButton(
                    systemName: "sparkles",
                    dimmed: false,
                    helpText: "Act on Current Clipboard Now",
                    action: { viewModel.runClipboardNow() }
                )
            }
            .frame(width: 115, height: 48)

        case .prompt:
            PromptInputRow(viewModel: viewModel)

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
            .frame(width: 356, height: 52)

        case .done(let info):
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
            .frame(width: 312, height: 50)
        }
    }

    @ViewBuilder
    private var companionContextMenu: some View {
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

// MARK: - First-Mouse Hosting View & Draggable Transparent NSPanel

final class FirstMouseHostingView<Content: View>: NSHostingView<Content> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        true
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
               front.bundleIdentifier != Bundle.main.bundleIdentifier {
                self.savedPreviousApp = front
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
            self.savedPreviousApp = nil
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
    }

    func applicationWillTerminate(_ notification: Notification) {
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
        let panelSize = NSSize(width: 376, height: 196)
        let defaultOrigin: NSPoint = {
            let vf = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
            let capsuleHalf = 58.0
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
    let store = UIStateStore(stateDir: cliOpts.stateDir)
    store.save(CompanionUIState(x: 1120.0, y: 42.0, showOwl: true))
    let loaded = store.load()
    guard loaded.x == 1120.0, loaded.y == 42.0, loaded.showOwl == true else {
        fputs("UIStateStore roundtrip failed\n", stderr)
        exit(1)
    }
    let set = resolveCompanionAnimationSet(stateDir: cliOpts.stateDir)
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

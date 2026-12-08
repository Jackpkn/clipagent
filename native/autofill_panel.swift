import AppKit
import Carbon
import Foundation
import SwiftUI

// MARK: - Multi-Display Coordinate Math (CG top-left -> AppKit bottom-left)

struct AutofillScreenBounds {
    let frame: CGRect
    let visibleFrame: CGRect
}

func computeAutofillPanelFrame(
    fieldCGFrame: CGRect,
    panelSize: CGSize,
    screens: [AutofillScreenBounds],
    primaryHeight: CGFloat,
    gap: CGFloat = 6.0,
    edgeMargin: CGFloat = 8.0
) -> CGRect {
    let fallbackScreen = AutofillScreenBounds(
        frame: CGRect(x: 0, y: 0, width: 1440, height: max(900, primaryHeight)),
        visibleFrame: CGRect(x: 0, y: 0, width: 1440, height: max(860, primaryHeight - 40))
    )
    let available = screens.isEmpty ? [fallbackScreen] : screens

    // If fieldCGFrame is empty (e.g., notice without focused field), anchor near mouse or primary center.
    let hasFieldRect = fieldCGFrame.width > 1 && fieldCGFrame.height > 1
    let fieldLeftX = fieldCGFrame.minX
    let fieldTopAppKitY = primaryHeight - fieldCGFrame.minY
    let fieldBottomAppKitY = primaryHeight - fieldCGFrame.maxY
    let fieldCenterAppKit = CGPoint(
        x: fieldCGFrame.midX,
        y: primaryHeight - fieldCGFrame.midY
    )

    let targetScreen: AutofillScreenBounds
    if hasFieldRect {
        if let containing = available.first(where: { $0.frame.contains(fieldCenterAppKit) }) {
            targetScreen = containing
        } else {
            // Pick screen with nearest center when element sits straddling display borders.
            targetScreen = available.min(by: { lhs, rhs in
                let dl = hypot(lhs.frame.midX - fieldCenterAppKit.x, lhs.frame.midY - fieldCenterAppKit.y)
                let dr = hypot(rhs.frame.midX - fieldCenterAppKit.x, rhs.frame.midY - fieldCenterAppKit.y)
                return dl < dr
            }) ?? available[0]
        }
    } else {
        targetScreen = available[0]
    }

    let vf = targetScreen.visibleFrame
    var targetX: CGFloat
    var targetY: CGFloat

    if hasFieldRect {
        targetX = fieldLeftX
        let yBelow = fieldBottomAppKitY - gap - panelSize.height
        if yBelow >= vf.minY + edgeMargin {
            targetY = yBelow
        } else {
            // Flip cleanly above the text field when near the bottom edge of the screen.
            let yAbove = fieldTopAppKitY + gap
            targetY = yAbove
        }
    } else {
        targetX = vf.midX - panelSize.width * 0.5
        targetY = vf.maxY - panelSize.height - 72.0
    }

    let minX = vf.minX + edgeMargin
    let maxX = max(minX, vf.maxX - panelSize.width - edgeMargin)
    let minY = vf.minY + edgeMargin
    let maxY = max(minY, vf.maxY - panelSize.height - edgeMargin)

    targetX = min(max(targetX, minX), maxX)
    targetY = min(max(targetY, minY), maxY)

    return CGRect(x: round(targetX), y: round(targetY), width: panelSize.width, height: panelSize.height)
}

func currentAutofillScreens() -> (screens: [AutofillScreenBounds], primaryHeight: CGFloat) {
    let all = NSScreen.screens
    let primaryH = all.first?.frame.height ?? NSScreen.main?.frame.height ?? 900.0
    let mapped = all.map { AutofillScreenBounds(frame: $0.frame, visibleFrame: $0.visibleFrame) }
    return (mapped, primaryH)
}

// MARK: - Autofill UI State

enum AutofillOverlayMode: Equatable {
    case hidden
    case suggestions(requestId: String, items: [AutofillSuggestion], canAIFill: Bool, fieldFrame: CGRect)
    case learn(AutofillLearnPrompt)
    case multiPreview(requestId: String, items: [AutofillMultiFillItem], fieldFrame: CGRect)
    case notice(message: String, fieldFrame: CGRect)
}

@MainActor
final class AutofillUIState: ObservableObject {
    @Published var mode: AutofillOverlayMode = .hidden
    @Published var selectedIndex: Int = 0
    @Published var didArrowNavigate: Bool = false
    @Published var entries: [AutofillEntryRecord] = []
    @Published var profileError: String = ""
    @Published var autofillEnabled: Bool = true
    @Published var learnPromptsEnabled: Bool = true
    @Published var autofillMutedApps: [String] = []
    @Published var activeRequestId: String = ""
    @Published var draftKey: String = "email"
    @Published var draftLabel: String = ""
    @Published var draftValue: String = ""
    @Published var draftProfile: String = "personal"

    var isShowingSuggestions: Bool {
        if case .suggestions(_, let items, _, _) = mode {
            return !items.isEmpty
        }
        return false
    }

    var currentSuggestions: [AutofillSuggestion] {
        if case .suggestions(_, let items, _, _) = mode {
            return items
        }
        return []
    }

    var selectedSuggestion: AutofillSuggestion? {
        let items = currentSuggestions
        guard !items.isEmpty else { return nil }
        let idx = min(max(0, selectedIndex), items.count - 1)
        return items[idx]
    }

    func updateActiveRequestId(_ requestId: String) {
        activeRequestId = requestId
    }

    @discardableResult
    func applySuggestions(
        requestId: String,
        items: [AutofillSuggestion],
        canAIFill: Bool,
        fieldFrame: CGRect
    ) -> Bool {
        if !activeRequestId.isEmpty && !requestId.isEmpty && requestId != activeRequestId {
            return false
        }
        selectedIndex = 0
        didArrowNavigate = false
        guard !items.isEmpty else {
            if case .suggestions = mode {
                mode = .hidden
            }
            return false
        }
        mode = .suggestions(
            requestId: requestId,
            items: Array(items.prefix(3)),
            canAIFill: canAIFill,
            fieldFrame: fieldFrame
        )
        return true
    }

    func moveSelection(delta: Int) {
        let items = currentSuggestions
        guard !items.isEmpty else { return }
        let count = items.count
        selectedIndex = (selectedIndex + delta + count) % count
        didArrowNavigate = true
    }

    func showLearnPrompt(_ prompt: AutofillLearnPrompt) {
        selectedIndex = 0
        didArrowNavigate = false
        mode = .learn(prompt)
    }

    @discardableResult
    func showMultiPreview(requestId: String, items: [AutofillMultiFillItem], fieldFrame: CGRect) -> Bool {
        if !activeRequestId.isEmpty && !requestId.isEmpty && requestId != activeRequestId {
            return false
        }
        guard !items.isEmpty else { return false }
        selectedIndex = 0
        didArrowNavigate = false
        mode = .multiPreview(requestId: requestId, items: items, fieldFrame: fieldFrame)
        return true
    }

    func showNotice(_ message: String, fieldFrame: CGRect = .zero) {
        guard !message.isEmpty else { return }
        selectedIndex = 0
        didArrowNavigate = false
        mode = .notice(message: message, fieldFrame: fieldFrame)
    }

    func hide() {
        selectedIndex = 0
        didArrowNavigate = false
        mode = .hidden
    }
}

// MARK: - Non-Activating Floating Panel

final class AutofillFloatingPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    init() {
        super.init(
            contentRect: NSRect(x: 0, y: 0, width: 300, height: 100),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: true
        )
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        level = .floating
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        ignoresMouseEvents = false
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient]
    }
}

// MARK: - Scoped CGEventTap Keyboard Interceptor (Active ONLY While Suggestion Pill Visible)

private func autofillKeyTapCallback(
    _ proxy: CGEventTapProxy,
    _ type: CGEventType,
    _ event: CGEvent,
    _ refcon: UnsafeMutableRawPointer?
) -> Unmanaged<CGEvent>? {
    guard let ptr = refcon else {
        return Unmanaged.passUnretained(event)
    }
    let interceptor = Unmanaged<AutofillKeyInterceptor>.fromOpaque(ptr).takeUnretainedValue()
    return interceptor.handleEvent(type: type, event: event)
}

final class AutofillKeyInterceptor {
    var onAcceptSelected: (() -> Void)?
    var onMoveSelection: ((Int) -> Void)?
    var onEscapeDismiss: (() -> Void)?
    var onTypingDismiss: (() -> Void)?
    var shouldAcceptReturn: (() -> Bool)?

    private var eventTap: CFMachPort?
    private var runLoopSource: CFRunLoopSource?
    private(set) var isActive: Bool = false

    func start() {
        guard !isActive else { return }
        let mask = CGEventMask(1 << CGEventType.keyDown.rawValue)
        let refcon = Unmanaged.passUnretained(self).toOpaque()
        guard let tap = CGEvent.tapCreate(
            tap: .cgSessionEventTap,
            place: .headInsertEventTap,
            options: .defaultTap,
            eventsOfInterest: mask,
            callback: autofillKeyTapCallback,
            userInfo: refcon
        ) else {
            return
        }
        let source = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, tap, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
        CGEvent.tapEnable(tap: tap, enable: true)
        eventTap = tap
        runLoopSource = source
        isActive = true
    }

    func stop() {
        guard isActive else { return }
        if let tap = eventTap {
            CGEvent.tapEnable(tap: tap, enable: false)
            CFMachPortInvalidate(tap)
        }
        if let source = runLoopSource {
            CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .commonModes)
        }
        eventTap = nil
        runLoopSource = nil
        isActive = false
    }

    fileprivate func handleEvent(type: CGEventType, event: CGEvent) -> Unmanaged<CGEvent>? {
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            if let tap = eventTap, isActive {
                CGEvent.tapEnable(tap: tap, enable: true)
            }
            return Unmanaged.passUnretained(event)
        }
        guard type == .keyDown, isActive else {
            return Unmanaged.passUnretained(event)
        }

        let keyCode = Int(event.getIntegerValueField(.keyboardEventKeycode))
        let flags = event.flags
        let hasModifier = !flags.intersection([.maskCommand, .maskControl, .maskAlternate]).isEmpty
        if hasModifier {
            DispatchQueue.main.async { [weak self] in self?.onTypingDismiss?() }
            return Unmanaged.passUnretained(event)
        }

        switch keyCode {
        case Int(kVK_Tab):
            if flags.contains(.maskShift) {
                DispatchQueue.main.async { [weak self] in self?.onTypingDismiss?() }
                return Unmanaged.passUnretained(event)
            }
            DispatchQueue.main.async { [weak self] in self?.onAcceptSelected?() }
            return nil
        case Int(kVK_DownArrow):
            DispatchQueue.main.async { [weak self] in self?.onMoveSelection?(1) }
            return nil
        case Int(kVK_UpArrow):
            DispatchQueue.main.async { [weak self] in self?.onMoveSelection?(-1) }
            return nil
        case Int(kVK_Return), Int(kVK_ANSI_KeypadEnter):
            if shouldAcceptReturn?() == true {
                DispatchQueue.main.async { [weak self] in self?.onAcceptSelected?() }
                return nil
            }
            DispatchQueue.main.async { [weak self] in self?.onTypingDismiss?() }
            return Unmanaged.passUnretained(event)
        case Int(kVK_Escape):
            DispatchQueue.main.async { [weak self] in self?.onEscapeDismiss?() }
            return nil
        default:
            DispatchQueue.main.async { [weak self] in self?.onTypingDismiss?() }
            return Unmanaged.passUnretained(event)
        }
    }

    deinit {
        stop()
    }
}

// MARK: - SwiftUI Overlay Views (Daylight Frosted Glass Matching Tori)

struct AutofillOverlayRootView: View {
    @ObservedObject var state: AutofillUIState
    let onSelectSuggestion: (AutofillSuggestion) -> Void
    let onRequestAIFill: () -> Void
    let onSaveLearn: (AutofillLearnPrompt) -> Void
    let onDismissLearn: (AutofillLearnPrompt) -> Void
    let onMuteAppLearn: (AutofillLearnPrompt) -> Void
    let onApplyMulti: ([AutofillMultiFillItem]) -> Void
    let onCancelMulti: () -> Void

    var body: some View {
        Group {
            switch state.mode {
            case .hidden:
                EmptyView()
            case .suggestions(_, let items, let canAIFill, _):
                AutofillSuggestionPillView(
                    items: items,
                    selectedIndex: state.selectedIndex,
                    canAIFill: canAIFill,
                    onSelect: onSelectSuggestion,
                    onAIFill: onRequestAIFill
                )
            case .learn(let prompt):
                AutofillLearnChipView(
                    prompt: prompt,
                    onSave: { onSaveLearn(prompt) },
                    onDismiss: { onDismissLearn(prompt) },
                    onMuteApp: { onMuteAppLearn(prompt) }
                )
            case .multiPreview(_, let items, _):
                AutofillMultiPreviewView(
                    items: items,
                    onApply: { onApplyMulti(items) },
                    onCancel: onCancelMulti
                )
            case .notice(let message, _):
                AutofillNoticeChipView(message: message)
            }
        }
        .padding(4)
    }
}

private struct AutofillSuggestionPillView: View {
    let items: [AutofillSuggestion]
    let selectedIndex: Int
    let canAIFill: Bool
    let onSelect: (AutofillSuggestion) -> Void
    let onAIFill: () -> Void

    private var showProfileBadges: Bool {
        let profiles = Set(items.map { $0.profile.lowercased() })
        return profiles.count > 1 || profiles.contains(where: { $0 != "personal" })
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            ForEach(Array(items.enumerated()), id: \.element.id) { idx, item in
                let isSelected = idx == min(max(0, selectedIndex), max(0, items.count - 1))
                Button {
                    onSelect(item)
                } label: {
                    HStack(spacing: 8) {
                        VStack(alignment: .leading, spacing: 1) {
                            HStack(spacing: 5) {
                                Text(item.label)
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundColor(Color(red: 0.27, green: 0.30, blue: 0.35))
                                    .lineLimit(1)
                                if showProfileBadges {
                                    Text(item.profile.capitalized)
                                        .font(.system(size: 9.5, weight: .semibold))
                                        .foregroundColor(Color(red: 0.14, green: 0.39, blue: 0.92))
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 1)
                                        .background(
                                            Capsule().fill(Color(red: 0.14, green: 0.39, blue: 0.92).opacity(0.11))
                                        )
                                }
                            }
                            Text(item.value)
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundColor(Color(red: 0.05, green: 0.06, blue: 0.09))
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                        Spacer(minLength: 6)
                        if isSelected {
                            Text("Tab")
                                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                .foregroundColor(Color(red: 0.14, green: 0.39, blue: 0.92))
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(
                                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                                        .fill(Color(red: 0.14, green: 0.39, blue: 0.92).opacity(0.12))
                                )
                        }
                    }
                    .padding(.horizontal, 9)
                    .padding(.vertical, 6)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(isSelected ? Color(red: 0.14, green: 0.39, blue: 0.92).opacity(0.09) : Color.clear)
                    )
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }

            if canAIFill {
                Divider().opacity(0.35)
                HStack(spacing: 6) {
                    Image(systemName: "sparkles")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundColor(Color(red: 0.85, green: 0.47, blue: 0.04))
                    Text("Tori Autofill")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundColor(Color(red: 0.42, green: 0.45, blue: 0.51))
                    Spacer()
                    Button {
                        onAIFill()
                    } label: {
                        Text("AI Fill")
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundColor(Color(red: 0.14, green: 0.39, blue: 0.92))
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(
                                Capsule().fill(Color(red: 0.14, green: 0.39, blue: 0.92).opacity(0.10))
                            )
                    }
                    .buttonStyle(.plain)
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
            }
        }
        .padding(6)
        .frame(width: 312)
        .background(
            RoundedRectangle(cornerRadius: 13, style: .continuous)
                .fill(Color.white.opacity(0.95))
                .overlay(
                    RoundedRectangle(cornerRadius: 13, style: .continuous)
                        .stroke(Color.black.opacity(0.10), lineWidth: 1)
                )
                .shadow(color: Color.black.opacity(0.14), radius: 14, x: 0, y: 6)
        )
    }
}

private struct AutofillLearnChipView: View {
    let prompt: AutofillLearnPrompt
    let onSave: () -> Void
    let onDismiss: () -> Void
    let onMuteApp: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 6) {
                Circle()
                    .fill(Color(red: 0.85, green: 0.47, blue: 0.04))
                    .frame(width: 7, height: 7)
                Text("Save \"\(prompt.label)\" to Tori?")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundColor(Color(red: 0.06, green: 0.07, blue: 0.10))
                    .lineLimit(1)
                Spacer()
            }
            Text(prompt.value)
                .font(.system(size: 11.5, weight: .regular))
                .foregroundColor(Color(red: 0.33, green: 0.36, blue: 0.42))
                .lineLimit(1)
                .truncationMode(.middle)
            HStack(spacing: 6) {
                Button("Save", action: onSave)
                    .buttonStyle(.plain)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundColor(.white)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Capsule().fill(Color(red: 0.14, green: 0.39, blue: 0.92)))

                Button("Dismiss", action: onDismiss)
                    .buttonStyle(.plain)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundColor(Color(red: 0.30, green: 0.33, blue: 0.39))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(Capsule().fill(Color.black.opacity(0.06)))

                Spacer()
                if !prompt.app.isEmpty {
                    Button("Mute \(prompt.app)", action: onMuteApp)
                        .buttonStyle(.plain)
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundColor(Color(red: 0.50, green: 0.53, blue: 0.58))
                }
            }
        }
        .padding(10)
        .frame(width: 318)
        .background(
            RoundedRectangle(cornerRadius: 13, style: .continuous)
                .fill(Color.white.opacity(0.96))
                .overlay(
                    RoundedRectangle(cornerRadius: 13, style: .continuous)
                        .stroke(Color.black.opacity(0.10), lineWidth: 1)
                )
                .shadow(color: Color.black.opacity(0.14), radius: 12, x: 0, y: 5)
        )
    }
}

private struct AutofillMultiPreviewView: View {
    let items: [AutofillMultiFillItem]
    let onApply: () -> Void
    let onCancel: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: "sparkles")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundColor(Color(red: 0.85, green: 0.47, blue: 0.04))
                Text("Fill \(items.count) fields")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundColor(Color(red: 0.06, green: 0.07, blue: 0.10))
                Spacer()
            }
            VStack(alignment: .leading, spacing: 4) {
                ForEach(items.prefix(6)) { item in
                    HStack(spacing: 6) {
                        Text(item.label)
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundColor(Color(red: 0.30, green: 0.33, blue: 0.39))
                            .frame(width: 92, alignment: .leading)
                            .lineLimit(1)
                        Text(item.value)
                            .font(.system(size: 11.5, weight: .regular))
                            .foregroundColor(Color(red: 0.06, green: 0.07, blue: 0.10))
                            .lineLimit(1)
                            .truncationMode(.tail)
                    }
                }
                if items.count > 6 {
                    Text("+ \(items.count - 6) more fields")
                        .font(.system(size: 10.5))
                        .foregroundColor(Color(red: 0.46, green: 0.49, blue: 0.55))
                }
            }
            HStack(spacing: 8) {
                Button("Fill \(items.count) Fields", action: onApply)
                    .buttonStyle(.plain)
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundColor(.white)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 5)
                    .background(Capsule().fill(Color(red: 0.14, green: 0.39, blue: 0.92)))

                Button("Cancel", action: onCancel)
                    .buttonStyle(.plain)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundColor(Color(red: 0.30, green: 0.33, blue: 0.39))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(Capsule().fill(Color.black.opacity(0.06)))
                Spacer()
            }
        }
        .padding(11)
        .frame(width: 344)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color.white.opacity(0.96))
                .overlay(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .stroke(Color.black.opacity(0.10), lineWidth: 1)
                )
                .shadow(color: Color.black.opacity(0.16), radius: 16, x: 0, y: 6)
        )
    }
}

private struct AutofillNoticeChipView: View {
    let message: String

    var body: some View {
        HStack(spacing: 7) {
            Image(systemName: "bolt.fill")
                .font(.system(size: 10.5, weight: .semibold))
                .foregroundColor(Color(red: 0.14, green: 0.39, blue: 0.92))
            Text(message)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundColor(Color(red: 0.08, green: 0.09, blue: 0.12))
                .lineLimit(2)
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 7)
        .frame(maxWidth: 320, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 11, style: .continuous)
                .fill(Color.white.opacity(0.95))
                .overlay(
                    RoundedRectangle(cornerRadius: 11, style: .continuous)
                        .stroke(Color.black.opacity(0.10), lineWidth: 1)
                )
                .shadow(color: Color.black.opacity(0.12), radius: 10, x: 0, y: 4)
        )
    }
}

// MARK: - Autofill Profile Management Sheet

private struct AutofillQuickKeyOption: Identifiable {
    var id: String { key }
    let key: String
    let title: String
}

struct AutofillProfileManagerView: View {
    @ObservedObject var state: AutofillUIState
    let onClose: () -> Void
    let onToggleAutofill: () -> Void
    let onToggleLearnPrompts: () -> Void
    let onSaveEntry: (_ key: String, _ label: String, _ value: String, _ profile: String) -> Void
    let onDeleteEntry: (_ id: Int) -> Void
    let onUnmuteApp: (_ app: String) -> Void
    let onRequestAccessibility: () -> Void

    private let quickKeys: [AutofillQuickKeyOption] = [
        AutofillQuickKeyOption(key: "email", title: "Email"),
        AutofillQuickKeyOption(key: "full_name", title: "Full Name"),
        AutofillQuickKeyOption(key: "phone", title: "Phone"),
        AutofillQuickKeyOption(key: "github_url", title: "GitHub"),
        AutofillQuickKeyOption(key: "linkedin_url", title: "LinkedIn"),
        AutofillQuickKeyOption(key: "website", title: "Website"),
        AutofillQuickKeyOption(key: "organization", title: "Company"),
        AutofillQuickKeyOption(key: "street_address", title: "Address"),
        AutofillQuickKeyOption(key: "city", title: "City"),
        AutofillQuickKeyOption(key: "postal_code", title: "Postal Code"),
        AutofillQuickKeyOption(key: "bio", title: "Bio"),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Tori Universal Autofill")
                        .font(.system(size: 15, weight: .bold))
                        .foregroundColor(Color(red: 0.05, green: 0.06, blue: 0.09))
                    Text("Local-only vault in ~/.tori/memory.db · works across Safari, Chrome & Mac apps")
                        .font(.system(size: 11))
                        .foregroundColor(Color(red: 0.42, green: 0.45, blue: 0.51))
                }
                Spacer()
                Button(action: onClose) {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 16))
                        .foregroundColor(Color.black.opacity(0.35))
                }
                .buttonStyle(.plain)
            }

            if !AXIsProcessTrusted() {
                HStack(spacing: 8) {
                    Image(systemName: "hand.raised.fill")
                        .foregroundColor(Color(red: 0.85, green: 0.47, blue: 0.04))
                    Text("Grant Accessibility once so Tori can detect text fields across apps.")
                        .font(.system(size: 11.5))
                        .foregroundColor(Color(red: 0.25, green: 0.28, blue: 0.34))
                    Spacer()
                    Button("Grant Access", action: onRequestAccessibility)
                        .buttonStyle(.plain)
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundColor(.white)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 4)
                        .background(Capsule().fill(Color(red: 0.14, green: 0.39, blue: 0.92)))
                }
                .padding(9)
                .background(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(Color(red: 0.99, green: 0.95, blue: 0.85))
                )
            }

            HStack(spacing: 14) {
                Toggle(isOn: Binding(
                    get: { state.autofillEnabled },
                    set: { _ in onToggleAutofill() }
                )) {
                    Text("Auto-pill on field focus")
                        .font(.system(size: 12, weight: .medium))
                }
                .toggleStyle(.checkbox)

                Toggle(isOn: Binding(
                    get: { state.learnPromptsEnabled },
                    set: { _ in onToggleLearnPrompts() }
                )) {
                    Text("Offer to save new profile fields")
                        .font(.system(size: 12, weight: .medium))
                }
                .toggleStyle(.checkbox)
            }

            // Quick add entry form
            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 6) {
                    Picker("Field", selection: $state.draftKey) {
                        ForEach(quickKeys) { opt in
                            Text(opt.title).tag(opt.key)
                        }
                    }
                    .labelsHidden()
                    .frame(width: 128)

                    Picker("Profile", selection: $state.draftProfile) {
                        Text("Personal").tag("personal")
                        Text("Work").tag("work")
                    }
                    .labelsHidden()
                    .frame(width: 96)

                    TextField("Custom label (optional)", text: $state.draftLabel)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12))
                }
                HStack(spacing: 6) {
                    TextField("Value to fill (e.g. you@example.com)", text: $state.draftValue)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12))
                    Button("Add") {
                        let cleanVal = state.draftValue.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !cleanVal.isEmpty else { return }
                        onSaveEntry(state.draftKey, state.draftLabel, cleanVal, state.draftProfile)
                        state.draftValue = ""
                        state.draftLabel = ""
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundColor(.white)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 5)
                    .background(Capsule().fill(Color(red: 0.14, green: 0.39, blue: 0.92)))
                }
                if !state.profileError.isEmpty {
                    Text(state.profileError)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundColor(.red)
                }
            }
            .padding(10)
            .background(
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .fill(Color.black.opacity(0.035))
            )

            // Saved entries list
            ScrollView {
                VStack(alignment: .leading, spacing: 6) {
                    if state.entries.isEmpty {
                        Text("No saved autofill details yet. Add your email, name, phone, or links above — or just fill any form and click Save.")
                            .font(.system(size: 12))
                            .foregroundColor(Color(red: 0.45, green: 0.48, blue: 0.54))
                            .padding(.vertical, 12)
                    } else {
                        ForEach(state.entries) { entry in
                            HStack(spacing: 8) {
                                VStack(alignment: .leading, spacing: 2) {
                                    HStack(spacing: 5) {
                                        Text(entry.label)
                                            .font(.system(size: 12, weight: .semibold))
                                            .foregroundColor(Color(red: 0.06, green: 0.07, blue: 0.10))
                                        Text(entry.profile.capitalized)
                                            .font(.system(size: 9.5, weight: .semibold))
                                            .foregroundColor(Color(red: 0.14, green: 0.39, blue: 0.92))
                                            .padding(.horizontal, 5)
                                            .padding(.vertical, 1)
                                            .background(Capsule().fill(Color(red: 0.14, green: 0.39, blue: 0.92).opacity(0.10)))
                                    }
                                    Text(entry.value)
                                        .font(.system(size: 12))
                                        .foregroundColor(Color(red: 0.30, green: 0.33, blue: 0.39))
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                }
                                Spacer()
                                Button {
                                    onDeleteEntry(entry.id)
                                } label: {
                                    Image(systemName: "trash")
                                        .font(.system(size: 11.5))
                                        .foregroundColor(Color.black.opacity(0.45))
                                }
                                .buttonStyle(.plain)
                            }
                            .padding(.horizontal, 9)
                            .padding(.vertical, 6)
                            .background(
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .fill(Color.white)
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                                            .stroke(Color.black.opacity(0.07), lineWidth: 1)
                                    )
                            )
                        }
                    }
                }
            }
            .frame(maxHeight: 195)

            if !state.autofillMutedApps.isEmpty {
                VStack(alignment: .leading, spacing: 5) {
                    Text("Muted for Autofill")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundColor(Color(red: 0.42, green: 0.45, blue: 0.51))
                    HStack(spacing: 6) {
                        ForEach(state.autofillMutedApps, id: \.self) { app in
                            Button {
                                onUnmuteApp(app)
                            } label: {
                                HStack(spacing: 4) {
                                    Text(app)
                                    Image(systemName: "xmark")
                                        .font(.system(size: 9, weight: .bold))
                                }
                                .font(.system(size: 11, weight: .medium))
                                .foregroundColor(Color(red: 0.25, green: 0.28, blue: 0.34))
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background(Capsule().fill(Color.black.opacity(0.07)))
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
        }
        .padding(16)
        .frame(width: 470, height: 470)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color(red: 0.985, green: 0.99, blue: 1.0))
                .overlay(
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .stroke(Color.black.opacity(0.10), lineWidth: 1)
                )
                .shadow(color: Color.black.opacity(0.20), radius: 24, x: 0, y: 10)
        )
    }
}

// MARK: - Autofill Overlay & Profile Window Controller

@MainActor
final class AutofillOverlayController {
    let state = AutofillUIState()
    private let panel = AutofillFloatingPanel()
    private var profilePanel: KeyableFloatingPanel?
    private let keyInterceptor = AutofillKeyInterceptor()
    private var globalClickMonitor: Any?
    private var autoHideTask: Task<Void, Never>?

    var onAcceptSuggestion: ((AutofillSuggestion) -> Void)?
    var onRequestAIFill: (() -> Void)?
    var onSaveLearn: ((AutofillLearnPrompt) -> Void)?
    var onDismissLearn: ((AutofillLearnPrompt) -> Void)?
    var onMuteAppLearn: ((AutofillLearnPrompt) -> Void)?
    var onApplyMulti: (([AutofillMultiFillItem]) -> Void)?
    var onEscapeSuppressField: (() -> Void)?
    var onToggleAutofill: (() -> Void)?
    var onToggleLearnPrompts: (() -> Void)?
    var onSaveEntry: ((_ key: String, _ label: String, _ value: String, _ profile: String) -> Void)?
    var onDeleteEntry: ((_ id: Int) -> Void)?
    var onUnmuteApp: ((_ app: String) -> Void)?
    var onRequestAccessibility: (() -> Void)?
    var onOpenProfileRequested: (() -> Void)?

    init() {
        let rootView = AutofillOverlayRootView(
            state: state,
            onSelectSuggestion: { [weak self] item in
                self?.hideOverlay()
                self?.onAcceptSuggestion?(item)
            },
            onRequestAIFill: { [weak self] in
                self?.hideOverlay()
                self?.onRequestAIFill?()
            },
            onSaveLearn: { [weak self] prompt in
                self?.hideOverlay()
                self?.onSaveLearn?(prompt)
            },
            onDismissLearn: { [weak self] prompt in
                self?.hideOverlay()
                self?.onDismissLearn?(prompt)
            },
            onMuteAppLearn: { [weak self] prompt in
                self?.hideOverlay()
                self?.onMuteAppLearn?(prompt)
            },
            onApplyMulti: { [weak self] items in
                self?.hideOverlay()
                self?.onApplyMulti?(items)
            },
            onCancelMulti: { [weak self] in
                self?.hideOverlay()
            }
        )
        let hosting = FirstMouseHostingView(rootView: rootView)
        panel.contentView = hosting

        keyInterceptor.onAcceptSelected = { [weak self] in
            guard let self, let picked = self.state.selectedSuggestion else { return }
            self.hideOverlay()
            self.onAcceptSuggestion?(picked)
        }
        keyInterceptor.onMoveSelection = { [weak self] delta in
            self?.state.moveSelection(delta: delta)
        }
        keyInterceptor.onEscapeDismiss = { [weak self] in
            self?.hideOverlay()
            self?.onEscapeSuppressField?()
        }
        keyInterceptor.onTypingDismiss = { [weak self] in
            self?.hideOverlay()
        }
        keyInterceptor.shouldAcceptReturn = { [weak self] in
            self?.state.didArrowNavigate == true
        }
    }

    func showSuggestions(
        requestId: String,
        items: [AutofillSuggestion],
        canAIFill: Bool,
        fieldFrame: CGRect
    ) {
        // Drop stale responses BEFORE touching autoHideTask or any active overlay (e.g. .learn / .multiPreview).
        if !state.activeRequestId.isEmpty && !requestId.isEmpty && requestId != state.activeRequestId {
            return
        }
        if items.isEmpty {
            if case .suggestions = state.mode {
                hideOverlay()
            }
            return
        }
        autoHideTask?.cancel()
        guard state.applySuggestions(
            requestId: requestId,
            items: items,
            canAIFill: canAIFill,
            fieldFrame: fieldFrame
        ) else {
            return
        }
        let estHeight = CGFloat(items.count) * 44.0 + (canAIFill ? 32.0 : 0.0) + 20.0
        presentPanel(size: CGSize(width: 320, height: estHeight), fieldFrame: fieldFrame, enableKeyTap: true)
    }

    func showLearnPrompt(_ prompt: AutofillLearnPrompt) {
        autoHideTask?.cancel()
        state.showLearnPrompt(prompt)
        presentPanel(size: CGSize(width: 326, height: 108), fieldFrame: prompt.frame, enableKeyTap: false)
        autoHideTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 4_000_000_000)
            guard !Task.isCancelled, let self else { return }
            if case .learn = self.state.mode {
                self.hideOverlay()
            }
        }
    }

    func showMultiPreview(requestId: String, items: [AutofillMultiFillItem], fieldFrame: CGRect) {
        autoHideTask?.cancel()
        guard state.showMultiPreview(requestId: requestId, items: items, fieldFrame: fieldFrame) else { return }
        let rows = min(items.count, 6)
        let estHeight = CGFloat(rows) * 24.0 + (items.count > 6 ? 18.0 : 0.0) + 92.0
        presentPanel(size: CGSize(width: 352, height: estHeight), fieldFrame: fieldFrame, enableKeyTap: false)
    }

    func showNotice(_ message: String, fieldFrame: CGRect = .zero) {
        autoHideTask?.cancel()
        state.showNotice(message, fieldFrame: fieldFrame)
        presentPanel(size: CGSize(width: 326, height: 54), fieldFrame: fieldFrame, enableKeyTap: false)
        autoHideTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 2_600_000_000)
            guard !Task.isCancelled, let self else { return }
            if case .notice = self.state.mode {
                self.hideOverlay()
            }
        }
    }

    func hideOverlay() {
        autoHideTask?.cancel()
        autoHideTask = nil
        keyInterceptor.stop()
        if let clickMon = globalClickMonitor {
            NSEvent.removeMonitor(clickMon)
            globalClickMonitor = nil
        }
        state.hide()
        panel.orderOut(nil)
    }

    private func presentPanel(size: CGSize, fieldFrame: CGRect, enableKeyTap: Bool) {
        let (screens, primaryH) = currentAutofillScreens()
        let frame = computeAutofillPanelFrame(
            fieldCGFrame: fieldFrame,
            panelSize: size,
            screens: screens,
            primaryHeight: primaryH
        )
        panel.setFrame(frame, display: true)
        panel.orderFrontRegardless()

        if enableKeyTap {
            keyInterceptor.start()
        } else {
            keyInterceptor.stop()
        }

        if globalClickMonitor == nil {
            globalClickMonitor = NSEvent.addGlobalMonitorForEvents(
                matching: [.leftMouseDown, .rightMouseDown]
            ) { [weak self] _ in
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let mouseLoc = NSEvent.mouseLocation
                    if !self.panel.frame.contains(mouseLoc) {
                        self.hideOverlay()
                    }
                }
            }
        }
    }

    func openProfileManager() {
        onOpenProfileRequested?()
        if profilePanel == nil {
            let size = NSSize(width: 470, height: 470)
            let vf = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
            let origin = NSPoint(x: vf.midX - size.width * 0.5, y: vf.midY - size.height * 0.5 + 24.0)
            let win = KeyableFloatingPanel(
                contentRect: NSRect(origin: origin, size: size),
                styleMask: [.borderless, .nonactivatingPanel],
                backing: .buffered,
                defer: true
            )
            win.isOpaque = false
            win.backgroundColor = .clear
            win.hasShadow = false
            win.level = .floating
            win.hidesOnDeactivate = false
            win.becomesKeyOnlyIfNeeded = false
            win.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]

            let view = AutofillProfileManagerView(
                state: state,
                onClose: { [weak self] in self?.closeProfileManager() },
                onToggleAutofill: { [weak self] in self?.onToggleAutofill?() },
                onToggleLearnPrompts: { [weak self] in self?.onToggleLearnPrompts?() },
                onSaveEntry: { [weak self] k, l, v, p in self?.onSaveEntry?(k, l, v, p) },
                onDeleteEntry: { [weak self] id in self?.onDeleteEntry?(id) },
                onUnmuteApp: { [weak self] app in self?.onUnmuteApp?(app) },
                onRequestAccessibility: { [weak self] in self?.onRequestAccessibility?() }
            )
            let host = FirstMouseHostingView(rootView: view)
            host.frame = NSRect(origin: .zero, size: size)
            host.autoresizingMask = [.width, .height]
            win.contentView = host
            profilePanel = win
        }
        guard let win = profilePanel else { return }
        let vf = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let size = win.frame.size
        let centered = NSPoint(x: vf.midX - size.width * 0.5, y: vf.midY - size.height * 0.5 + 24.0)
        win.setFrameOrigin(win.clampedOrigin(centered, size: size))
        NSApp.activate(ignoringOtherApps: true)
        win.makeKeyAndOrderFront(nil)
    }

    func closeProfileManager() {
        profilePanel?.makeFirstResponder(nil)
        profilePanel?.orderOut(nil)
    }

    func teardown() {
        hideOverlay()
        closeProfileManager()
    }
}

// MARK: - Self-Test Verification Suite

@MainActor
func runAutofillSelfTests() -> Bool {
    // 1. Multi-display & bottom-edge coordinate flipping
    let primary = AutofillScreenBounds(
        frame: CGRect(x: 0, y: 0, width: 1440, height: 900),
        visibleFrame: CGRect(x: 0, y: 40, width: 1440, height: 835)
    )
    let secondaryLeft = AutofillScreenBounds(
        frame: CGRect(x: -1920, y: 0, width: 1920, height: 1080),
        visibleFrame: CGRect(x: -1920, y: 0, width: 1920, height: 1055)
    )
    let panelSize = CGSize(width: 320, height: 120)

    // Normal placement below field on primary display
    let normalField = CGRect(x: 200, y: 200, width: 280, height: 32)
    let normalRes = computeAutofillPanelFrame(
        fieldCGFrame: normalField,
        panelSize: panelSize,
        screens: [primary, secondaryLeft],
        primaryHeight: 900
    )
    // Field bottom in AppKit = 900 - 232 = 668; panel top should be below 668
    guard normalRes.maxY <= 668, normalRes.minX == 200 else {
        fputs("Autofill normal frame placement failed: \(normalRes)\n", stderr)
        return false
    }

    // Bottom-edge flip: field near bottom of primary screen (CG y=820 -> AppKit bottom=48)
    let bottomField = CGRect(x: 200, y: 820, width: 280, height: 32)
    let flippedRes = computeAutofillPanelFrame(
        fieldCGFrame: bottomField,
        panelSize: panelSize,
        screens: [primary, secondaryLeft],
        primaryHeight: 900
    )
    // AppKit field top = 900 - 820 = 80; panel must flip above field (minY >= 80)
    guard flippedRes.minY >= 80, flippedRes.maxY <= primary.visibleFrame.maxY else {
        fputs("Autofill bottom-edge flip failed: \(flippedRes)\n", stderr)
        return false
    }

    // Negative-X secondary monitor clamping
    let secField = CGRect(x: -150, y: 300, width: 140, height: 30)
    let secRes = computeAutofillPanelFrame(
        fieldCGFrame: secField,
        panelSize: panelSize,
        screens: [primary, secondaryLeft],
        primaryHeight: 900
    )
    guard secRes.minX >= secondaryLeft.visibleFrame.minX,
          secRes.maxX <= secondaryLeft.visibleFrame.maxX else {
        fputs("Autofill secondary display clamp failed: \(secRes)\n", stderr)
        return false
    }

    // 2. Safety filter checks (including underscore/camelCase, PIN code, and browser omniboxes)
    guard AutofillSafetyFilter.isSensitiveElement(role: "AXSecureTextField", subrole: "", signals: "Email"),
          AutofillSafetyFilter.isSensitiveElement(role: kAXTextFieldRole, subrole: "", signals: "Enter your password"),
          AutofillSafetyFilter.isSensitiveElement(role: kAXTextFieldRole, subrole: "", signals: "6-digit OTP code"),
          AutofillSafetyFilter.isSensitiveElement(role: kAXTextFieldRole, subrole: "", signals: "user_password"),
          AutofillSafetyFilter.isSensitiveElement(role: kAXTextFieldRole, subrole: "", signals: "email_otp"),
          AutofillSafetyFilter.isSensitiveElement(role: kAXTextFieldRole, subrole: "", signals: "card_cvv"),
          AutofillSafetyFilter.isSensitiveElement(role: kAXTextFieldRole, subrole: "", signals: "confirmPassword"),
          AutofillSafetyFilter.isSensitiveElement(role: kAXTextFieldRole, subrole: "", signals: "Enter your PIN code"),
          !AutofillSafetyFilter.isSensitiveElement(role: kAXTextFieldRole, subrole: "", signals: "Postal PIN Code"),
          !AutofillSafetyFilter.isSensitiveElement(role: kAXTextFieldRole, subrole: "", signals: "Pincode"),
          !AutofillSafetyFilter.isEligibleEditableRole(role: kAXTextFieldRole, subrole: "", signals: "Search with Google or enter address"),
          !AutofillSafetyFilter.isEligibleEditableRole(role: kAXTextFieldRole, subrole: "", signals: "Search or enter URL"),
          !AutofillSafetyFilter.isEligibleEditableRole(role: kAXTextFieldRole, subrole: "", signals: "Address and Search"),
          AutofillSafetyFilter.isHardBlockedApp(appName: "1Password", bundleId: "com.1password.1password", autofillMutedApps: []),
          AutofillSafetyFilter.isHardBlockedApp(appName: "Slack", bundleId: "com.tinyspeck.slackmacgap", autofillMutedApps: ["Slack"]),
          AutofillSafetyFilter.isIncognitoWindowTitle("Checkout - Private Browsing"),
          AutofillSafetyFilter.isQuietApp(appName: "Cursor", bundleId: "com.todesktop.230313mzl4w4u92", ignoredApps: []),
          AutofillSafetyFilter.isQuietApp(appName: "Terminal", bundleId: "com.apple.Terminal", ignoredApps: []),
          AutofillSafetyFilter.needsEnhancedAX(appName: "Dia", bundleId: "company.thebrowser.dia") else {
        fputs("Autofill safety filter self-test failed\n", stderr)
        return false
    }

    // 3. Stale request_id dropping, arrow navigation state, and learn-chip survival (C2/I5)
    let ui = AutofillUIState()
    ui.updateActiveRequestId("af-2")
    let sample = AutofillSuggestion(id: 1, fieldKey: "email", label: "Email", value: "a@b.com", profile: "personal", score: 0.9)
    let sample2 = AutofillSuggestion(id: 2, fieldKey: "email", label: "Email", value: "a@work.io", profile: "work", score: 0.85)
    guard !ui.applySuggestions(requestId: "af-1", items: [sample], canAIFill: true, fieldFrame: normalField),
          !ui.isShowingSuggestions else {
        fputs("Autofill stale request_id was not dropped\n", stderr)
        return false
    }
    guard ui.applySuggestions(requestId: "af-2", items: [sample, sample2], canAIFill: true, fieldFrame: normalField),
          ui.isShowingSuggestions,
          !ui.didArrowNavigate else {
        fputs("Autofill active request_id did not render suggestions\n", stderr)
        return false
    }
    ui.moveSelection(delta: 1)
    guard ui.selectedIndex == 1, ui.didArrowNavigate else {
        fputs("Autofill arrow navigation state failed\n", stderr)
        return false
    }
    ui.hide()
    guard !ui.isShowingSuggestions, !ui.didArrowNavigate else {
        fputs("Autofill hide did not reset state\n", stderr)
        return false
    }

    // Verify C2: empty or stale autofill_suggestions must NEVER kill an active .learn chip
    let overlayCtrl = AutofillOverlayController()
    let learnSample = AutofillLearnPrompt(
        fieldKey: "github_url",
        label: "GitHub",
        value: "https://github.com/Jackpkn",
        profile: "personal",
        domainHint: "apply.yc.com",
        app: "Safari",
        bundleId: "com.apple.Safari",
        frame: normalField
    )
    overlayCtrl.state.updateActiveRequestId("af-10")
    overlayCtrl.showLearnPrompt(learnSample)
    overlayCtrl.showSuggestions(requestId: "af-10", items: [], canAIFill: true, fieldFrame: normalField)
    overlayCtrl.showSuggestions(requestId: "af-9", items: [sample], canAIFill: true, fieldFrame: normalField)
    guard case .learn(let surviving) = overlayCtrl.state.mode, surviving == learnSample else {
        fputs("Autofill learn chip destroyed by empty or stale suggestions\n", stderr)
        overlayCtrl.teardown()
        return false
    }
    overlayCtrl.teardown()

    // Verify I5: invalidatePendingRequests bumps active requestId and emits autofill_cancel_ai
    let eng = AutofillEngine()
    var emittedCancel = false
    var latestId = ""
    eng.onEmitIPC = { payload in
        if (payload["type"] as? String) == "autofill_cancel_ai" {
            emittedCancel = true
        }
    }
    eng.onCurrentRequestIDChanged = { id in latestId = id }
    eng.invalidatePendingRequests(cancelRemoteAI: true)
    let firstInvalidId = latestId
    eng.invalidatePendingRequests(cancelRemoteAI: false)
    guard emittedCancel, !firstInvalidId.isEmpty, latestId != firstInvalidId else {
        fputs("AutofillEngine invalidatePendingRequests failed\n", stderr)
        return false
    }

    // 4. PasteboardSnapshot multi-UTI preservation & changeCount race guard
    final class InMemoryTestPasteboard: AutofillPasteboardLike {
        var currentChangeCount: Int = 1
        var stored: [[(NSPasteboard.PasteboardType, Data)]] = []
        func readRawItems() -> [[(NSPasteboard.PasteboardType, Data)]] { stored }
        func replaceRawItems(_ items: [[(NSPasteboard.PasteboardType, Data)]]) -> Bool {
            stored = items
            currentChangeCount += 1
            return true
        }
        func writeString(_ text: String) {
            stored = [[(.string, Data(text.utf8))]]
            currentChangeCount += 1
        }
    }

    let customType = NSPasteboard.PasteboardType("app.tori.custom-binary")
    let memPB = InMemoryTestPasteboard()
    _ = memPB.replaceRawItems([[(.string, Data("Original Rich Copy".utf8)), (customType, Data([0xDE, 0xAD, 0xBE, 0xEF]))]])
    let memSnap = PasteboardSnapshot.capture(from: memPB)
    memPB.writeString("Autofill Temp Value")
    let memExpectedCC = memPB.currentChangeCount
    guard memSnap.restore(to: memPB, expectedChangeCount: memExpectedCC),
          memPB.stored.first?.first(where: { $0.0 == .string })?.1 == Data("Original Rich Copy".utf8),
          memPB.stored.first?.first(where: { $0.0 == customType })?.1 == Data([0xDE, 0xAD, 0xBE, 0xEF]) else {
        fputs("Autofill PasteboardSnapshot in-memory restore failed\n", stderr)
        return false
    }
    let memSnap2 = PasteboardSnapshot.capture(from: memPB)
    memPB.writeString("Autofill Temp 2")
    let staleMemCC = memPB.currentChangeCount
    memPB.writeString("User Newer Copy")
    guard !memSnap2.restore(to: memPB, expectedChangeCount: staleMemCC),
          memPB.stored.first?.first(where: { $0.0 == .string })?.1 == Data("User Newer Copy".utf8) else {
        fputs("Autofill PasteboardSnapshot in-memory race guard failed\n", stderr)
        return false
    }

    // Also exercise real macOS NSPasteboard when the desktop pboard service is reachable.
    let testPB = NSPasteboard(name: NSPasteboard.Name("app.tori.selftest.\(UUID().uuidString)"))
    defer { testPB.releaseGlobally() }
    testPB.clearContents()
    let richItem = NSPasteboardItem()
    richItem.setString("Original Rich Copy", forType: .string)
    richItem.setData(Data([0xDE, 0xAD, 0xBE, 0xEF]), forType: customType)
    if testPB.writeObjects([richItem]) && testPB.string(forType: .string) == "Original Rich Copy" {
        let snap = PasteboardSnapshot.capture(from: testPB)
        testPB.clearContents()
        testPB.setString("Autofill Temp Value", forType: .string)
        let expectedCC = testPB.changeCount
        guard snap.restore(to: testPB, expectedChangeCount: expectedCC),
              testPB.string(forType: .string) == "Original Rich Copy",
              testPB.data(forType: customType) == Data([0xDE, 0xAD, 0xBE, 0xEF]) else {
            fputs("Autofill PasteboardSnapshot restore failed\n", stderr)
            return false
        }
        let snap2 = PasteboardSnapshot.capture(from: testPB)
        testPB.clearContents()
        testPB.setString("Autofill Temp 2", forType: .string)
        let staleCC = testPB.changeCount
        testPB.clearContents()
        testPB.setString("User Newer Copy", forType: .string)
        guard !snap2.restore(to: testPB, expectedChangeCount: staleCC),
              testPB.string(forType: .string) == "User Newer Copy" else {
            fputs("Autofill PasteboardSnapshot race guard failed\n", stderr)
            return false
        }
    }

    return true
}

import AppKit
import Foundation

func clampPillOrigin(cursor: NSPoint, size: NSSize, visibleFrame: NSRect) -> NSPoint {
    var x = cursor.x - (size.width / 2.0)
    var y = cursor.y + 18.0
    if x < visibleFrame.minX + 12 { x = visibleFrame.minX + 12 }
    if x + size.width > visibleFrame.maxX - 12 { x = visibleFrame.maxX - size.width - 12 }
    if y + size.height > visibleFrame.maxY - 12 { y = cursor.y - size.height - 22.0 }
    if y < visibleFrame.minY + 12 { y = visibleFrame.minY + 12 }
    return NSPoint(x: x, y: y)
}

@MainActor
final class PillHUDController: NSObject, NSApplicationDelegate {
    private let isPrompt: Bool
    private let mode: String
    private let pillTitle: String
    private let pillSubtitle: String
    private let duration: Double
    private var panel: NSPanel!

    init(isPrompt: Bool, mode: String, title: String, subtitle: String, duration: Double) {
        self.isPrompt = isPrompt
        self.mode = mode
        self.pillTitle = title
        self.pillSubtitle = subtitle
        self.duration = duration
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let width: CGFloat = isPrompt ? 380 : 320
        let height: CGFloat = isPrompt ? 118 : 68
        let cursor = NSEvent.mouseLocation
        let screenFrame = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let origin = clampPillOrigin(cursor: cursor, size: NSSize(width: width, height: height), visibleFrame: screenFrame)

        panel = NSPanel(
            contentRect: NSRect(origin: origin, size: NSSize(width: width, height: height)),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.level = .floating
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true

        let effect = NSVisualEffectView(frame: NSRect(x: 0, y: 0, width: width, height: height))
        effect.material = .hudWindow
        effect.blendingMode = .behindWindow
        effect.state = .active
        effect.wantsLayer = true
        effect.layer?.cornerRadius = 14
        effect.layer?.masksToBounds = true

        let titleLabel = NSTextField(labelWithString: "📋 " + pillTitle)
        titleLabel.font = NSFont.boldSystemFont(ofSize: 13)
        titleLabel.textColor = .white
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.frame = NSRect(x: 16, y: height - 30, width: width - 32, height: 18)
        effect.addSubview(titleLabel)

        let subLabel = NSTextField(labelWithString: pillSubtitle)
        subLabel.font = NSFont.systemFont(ofSize: 11.5)
        subLabel.textColor = NSColor(white: 0.88, alpha: 1.0)
        subLabel.lineBreakMode = .byTruncatingTail
        subLabel.maximumNumberOfLines = 2
        subLabel.frame = NSRect(x: 16, y: isPrompt ? 48 : 12, width: width - 32, height: 32)
        effect.addSubview(subLabel)

        if isPrompt {
            var xOffset: CGFloat = 16
            let buttons: [(String, String)]
            if mode == "email" {
                buttons = [("Approve & Send", "approve"), ("Save Draft", "draft"), ("Cancel", "cancel")]
            } else if mode == "issue" {
                buttons = [("Open Issue", "approve"), ("Cancel", "cancel")]
            } else {
                buttons = [("Schedule Event", "approve"), ("Cancel", "cancel")]
            }

            for (label, code) in buttons {
                let btn = NSButton(title: label, target: self, action: #selector(buttonClicked(_:)))
                btn.bezelStyle = .rounded
                btn.identifier = NSUserInterfaceItemIdentifier(code)
                btn.sizeToFit()
                btn.frame = NSRect(x: xOffset, y: 12, width: btn.frame.width + 14, height: 26)
                effect.addSubview(btn)
                xOffset += btn.frame.width + 8
            }
        }

        panel.contentView = effect
        panel.orderFrontRegardless()

        let timeoutSec = max(1.0, duration)
        DispatchQueue.main.asyncAfter(deadline: .now() + timeoutSec) { [weak self] in
            if self?.isPrompt == true {
                print("cancel")
                fflush(stdout)
            }
            NSApplication.shared.terminate(nil)
        }
    }

    @objc private func buttonClicked(_ sender: NSButton) {
        let code = sender.identifier?.rawValue ?? "cancel"
        print(code)
        fflush(stdout)
        NSApplication.shared.terminate(nil)
    }
}

let args = CommandLine.arguments
var selfTest = false
var isPrompt = false
var mode = "calendar"
var pillTitle = "ClipAgent"
var pillSubtitle = ""
var duration = 2.4

var i = 1
while i < args.count {
    switch args[i] {
    case "--self-test":
        selfTest = true
    case "--prompt":
        isPrompt = true
        duration = 30.0
    case "--toast":
        isPrompt = false
    case "--mode":
        if i + 1 < args.count { mode = args[i + 1]; i += 1 }
    case "--title":
        if i + 1 < args.count { pillTitle = args[i + 1]; i += 1 }
    case "--subtitle":
        if i + 1 < args.count { pillSubtitle = args[i + 1]; i += 1 }
    case "--duration", "--timeout":
        if i + 1 < args.count { duration = Double(args[i + 1]) ?? duration; i += 1 }
    default:
        break
    }
    i += 1
}

if selfTest {
    let clamped = clampPillOrigin(
        cursor: NSPoint(x: 10, y: 895),
        size: NSSize(width: 320, height: 68),
        visibleFrame: NSRect(x: 0, y: 0, width: 1440, height: 900)
    )
    guard clamped.x >= 12 && clamped.y <= 900 - 68 else {
        fputs("HUD clamp self-test failed\n", stderr)
        exit(1)
    }
    print("HUD_SELF_TEST_OK origin=(\(Int(clamped.x)),\(Int(clamped.y)))")
    exit(0)
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let hud = PillHUDController(
        isPrompt: isPrompt,
        mode: mode,
        title: pillTitle,
        subtitle: pillSubtitle,
        duration: duration
    )
    app.delegate = hud
    withExtendedLifetime(hud) {
        app.run()
    }
}

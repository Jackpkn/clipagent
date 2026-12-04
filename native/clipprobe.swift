import AppKit
import ApplicationServices
import Foundation
import ImageIO
import PDFKit
import Vision

func recognizeTextInImage(url: URL) -> String {
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
          let cgImg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        return ""
    }
    var recognizedLines: [String] = []
    let req = VNRecognizeTextRequest { request, _ in
        guard let observations = request.results as? [VNRecognizedTextObservation] else { return }
        for obs in observations {
            if let top = obs.topCandidates(1).first {
                let line = top.string.trimmingCharacters(in: .whitespacesAndNewlines)
                if !line.isEmpty {
                    recognizedLines.append(line)
                }
            }
        }
    }
    req.recognitionLevel = .fast
    req.usesLanguageCorrection = false
    let handler = VNImageRequestHandler(cgImage: cgImg, options: [:])
    try? handler.perform([req])
    return String(recognizedLines.joined(separator: "\n").prefix(4000))
}

func extractPDFTextJSON(path: String, maxPages: Int = 25, maxChars: Int = 12000) -> [String: Any] {
    let url = URL(fileURLWithPath: path)
    guard let doc = PDFDocument(url: url) else {
        return ["error": "Unable to open PDF", "page_count": 0, "text": ""]
    }
    let pageCount = doc.pageCount
    let limit = min(pageCount, maxPages)
    var chunks: [String] = []
    var totalLen = 0
    for idx in 0..<limit {
        guard let page = doc.page(at: idx),
              let raw = page.string?.trimmingCharacters(in: .whitespacesAndNewlines),
              !raw.isEmpty else {
            continue
        }
        let header = "[Page \(idx + 1)]"
        let piece = "\(header)\n\(raw)"
        chunks.append(piece)
        totalLen += piece.count
        if totalLen >= maxChars {
            break
        }
    }
    var joined = chunks.joined(separator: "\n\n")
    if joined.count > maxChars {
        joined = String(joined.prefix(maxChars)) + "…"
    }
    return [
        "page_count": pageCount,
        "text": joined,
    ]
}

func axString(_ elem: AXUIElement, _ attr: String) -> String {
    var val: CFTypeRef?
    guard AXUIElementCopyAttributeValue(elem, attr as CFString, &val) == .success, let v = val else { return "" }
    if let s = v as? String { return s.trimmingCharacters(in: .whitespacesAndNewlines) }
    if let url = v as? URL { return url.absoluteString }
    return ""
}

func captureCursorContextJSON(cropPath: String?) -> [String: Any] {
    let mouse = NSEvent.mouseLocation
    let primaryH = NSScreen.screens.first?.frame.height ?? NSScreen.main?.frame.height ?? 900.0
    let cgX = mouse.x
    let cgY = primaryH - mouse.y
    let front = NSWorkspace.shared.frontmostApplication
    var appName = front?.localizedName ?? ""
    var bundleId = front?.bundleIdentifier ?? ""
    var role = "", title = "", value = "", selected = "", urlStr = "", windowTitle = ""

    if AXIsProcessTrusted() {
        var hit: AXUIElement?
        if AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), Float(cgX), Float(cgY), &hit) == .success,
           let el = hit {
            var pid: pid_t = 0
            if AXUIElementGetPid(el, &pid) == .success, let app = NSRunningApplication(processIdentifier: pid) {
                appName = app.localizedName ?? appName
                bundleId = app.bundleIdentifier ?? bundleId
            }
            role = axString(el, kAXRoleAttribute)
            title = axString(el, kAXTitleAttribute)
            value = String((axString(el, kAXValueAttribute).isEmpty ? axString(el, kAXDescriptionAttribute) : axString(el, kAXValueAttribute)).prefix(500))
            selected = String(axString(el, kAXSelectedTextAttribute).prefix(500))
            urlStr = axString(el, "AXURL")
            var cur: AXUIElement = el
            for _ in 0..<4 {
                if windowTitle.isEmpty { windowTitle = axString(cur, kAXTitleAttribute) }
                if urlStr.isEmpty { urlStr = axString(cur, "AXURL") }
                var parentRef: CFTypeRef?
                guard AXUIElementCopyAttributeValue(cur, kAXParentAttribute as CFString, &parentRef) == .success,
                      let p = parentRef, CFGetTypeID(p) == AXUIElementGetTypeID() else { break }
                cur = (p as! AXUIElement)
                if axString(cur, kAXRoleAttribute) == kAXWindowRole {
                    windowTitle = axString(cur, kAXTitleAttribute)
                    break
                }
            }
        }
    }

    let blocked = ["1password", "bitwarden", "keychain access", "passwords", "keepassxc", "dashlane", "lastpass"]
    if blocked.contains(where: { appName.lowercased().contains($0) || bundleId.lowercased().contains($0) }) {
        return ["blocked": true, "app": appName, "bundle_id": bundleId]
    }

    var savedCrop = ""
    if let out = cropPath, !out.isEmpty, CGPreflightScreenCaptureAccess() {
        let rx = max(0, Int(cgX - 260)), ry = max(0, Int(cgY - 170))
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        proc.arguments = ["-x", "-R", "\(rx),\(ry),520,340", out]
        try? proc.run()
        proc.waitUntilExit()
        if proc.terminationStatus == 0, FileManager.default.fileExists(atPath: out) { savedCrop = out }
    }

    return [
        "x": Int(cgX), "y": Int(cgY), "app": appName, "bundle_id": bundleId,
        "window_title": String(windowTitle.prefix(200)), "role": role,
        "element_text": String((value.isEmpty ? title : value).prefix(500)),
        "selected_text": selected, "url": urlStr, "crop_path": savedCrop,
    ]
}

if CommandLine.arguments.count >= 2 && CommandLine.arguments[1] == "--cursor-context" {
    let cropArg = CommandLine.arguments.count >= 3 ? (CommandLine.arguments[2] as NSString).expandingTildeInPath : nil
    let outData = try JSONSerialization.data(withJSONObject: captureCursorContextJSON(cropPath: cropArg), options: [])
    FileHandle.standardOutput.write(outData)
    FileHandle.standardOutput.write(Data("\n".utf8))
    exit(0)
}

if CommandLine.arguments.count >= 3 && CommandLine.arguments[1] == "--read-pdf" {
    let pdfPath = (CommandLine.arguments[2] as NSString).expandingTildeInPath
    let outObj = extractPDFTextJSON(path: pdfPath)
    let outData = try JSONSerialization.data(withJSONObject: outObj, options: [])
    FileHandle.standardOutput.write(outData)
    FileHandle.standardOutput.write(Data("\n".utf8))
    exit(0)
}

let concealedTypes: Set<String> = [
    "org.nspasteboard.ConcealedType",
    "org.nspasteboard.TransientType",
    "org.nspasteboard.AutoGeneratedType",
]

let pb = NSPasteboard.general
let changeCount = pb.changeCount
let rawTypes = (pb.types ?? []).map { $0.rawValue }
let isConcealed = !concealedTypes.isDisjoint(with: rawTypes)

// Security by design: if a password manager marked the pasteboard concealed,
// do not read or serialize plaintext secrets or images out of NSPasteboard.
let text = isConcealed ? "" : (pb.string(forType: .string) ?? "")

var filePaths: [String] = []
if !isConcealed {
    if let urls = pb.readObjects(
        forClasses: [NSURL.self],
        options: [.urlReadingFileURLsOnly: true]
    ) as? [URL] {
        var seen: Set<String> = []
        for url in urls where url.isFileURL {
            let p = url.path
            if !p.isEmpty && !seen.contains(p) {
                seen.insert(p)
                filePaths.append(p)
                if filePaths.count >= 10 {
                    break
                }
            }
        }
    }
}

var imagePath = ""
var imageMime = ""
var ocrText = ""

if !isConcealed {
    if let firstFile = filePaths.first, filePaths.count == 1 {
        let firstURL = URL(fileURLWithPath: firstFile)
        let ext = firstURL.pathExtension.lowercased()
        let supportedImageExts: [String: String] = [
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "webp": "image/webp",
        ]
        if let mime = supportedImageExts[ext],
           let attrs = try? FileManager.default.attributesOfItem(atPath: firstFile),
           let fsize = attrs[.size] as? Int64,
           fsize > 0 && fsize <= 15_000_000 {
            imagePath = firstFile
            imageMime = mime
            ocrText = recognizeTextInImage(url: firstURL)
        }
    } else if filePaths.isEmpty && text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
        let hasImage = rawTypes.contains("public.png") || rawTypes.contains("public.tiff")
        if hasImage {
            let tmpDir = URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
            let targetName = "clipagent-img-\(changeCount).png"
            let targetURL = tmpDir.appendingPathComponent(targetName)
            let ocrCacheName = "clipagent-img-\(changeCount).ocr.txt"
            let ocrCacheURL = tmpDir.appendingPathComponent(ocrCacheName)

            if !FileManager.default.fileExists(atPath: targetURL.path) {
                if let existing = try? FileManager.default.contentsOfDirectory(at: tmpDir, includingPropertiesForKeys: nil) {
                    for url in existing where url.lastPathComponent.hasPrefix("clipagent-img-") && url.lastPathComponent != targetName && url.lastPathComponent != ocrCacheName {
                        try? FileManager.default.removeItem(at: url)
                    }
                }

                if let pngData = pb.data(forType: .png) {
                    try? pngData.write(to: targetURL, options: .atomic)
                } else if let tiffData = pb.data(forType: .tiff),
                          let rep = NSBitmapImageRep(data: tiffData),
                          let pngData = rep.representation(using: .png, properties: [:]) {
                    try? pngData.write(to: targetURL, options: .atomic)
                }
            }

            if FileManager.default.fileExists(atPath: targetURL.path) {
                imagePath = targetURL.path
                imageMime = "image/png"
                if let cachedOCR = try? String(contentsOf: ocrCacheURL, encoding: .utf8) {
                    ocrText = cachedOCR
                } else {
                    ocrText = recognizeTextInImage(url: targetURL)
                    try? ocrText.write(to: ocrCacheURL, atomically: true, encoding: .utf8)
                }
            }
        }
    }
}

let frontApp = NSWorkspace.shared.frontmostApplication
let appName = frontApp?.localizedName ?? "Unknown"
let bundleId = frontApp?.bundleIdentifier ?? ""

let payload: [String: Any] = [
    "change_count": changeCount,
    "text": text,
    "types": rawTypes,
    "frontmost_app": appName,
    "bundle_id": bundleId,
    "timestamp": Date().timeIntervalSince1970,
    "image_path": imagePath,
    "image_mime_type": imageMime,
    "ocr_text": ocrText,
    "file_paths": filePaths,
]

let data = try JSONSerialization.data(withJSONObject: payload, options: [])
FileHandle.standardOutput.write(data)
FileHandle.standardOutput.write(Data("\n".utf8))

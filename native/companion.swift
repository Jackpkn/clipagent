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

// MARK: - Persisted UI State (~/.tori/ui_state.json)

struct CompanionUIState: Codable {
    var x: Double?
    var y: Double?
    var showOwl: Bool
    var readerX: Double?
    var readerY: Double?
    var readerWidth: Double?
    var readerHeight: Double?
    var readerRightX: Double? = nil
    var readerTopY: Double? = nil
    var holdFnEnabled: Bool? = nil

    enum CodingKeys: String, CodingKey {
        case x
        case y
        case showOwl = "show_owl"
        case readerX = "reader_x"
        case readerY = "reader_y"
        case readerWidth = "reader_width"
        case readerHeight = "reader_height"
        case readerRightX = "reader_right_x"
        case readerTopY = "reader_top_y"
        case holdFnEnabled = "hold_fn_enabled"
    }

    static let `default` = CompanionUIState(
        x: nil,
        y: nil,
        showOwl: true,
        readerX: nil,
        readerY: nil,
        readerWidth: nil,
        readerHeight: nil,
        readerRightX: nil,
        readerTopY: nil,
        holdFnEnabled: true
    )
}

final class UIStateStore {
    let fileURL: URL

    init(stateDir: URL) {
        self.fileURL = stateDir.appendingPathComponent("ui_state.json")
    }

    func load() -> CompanionUIState {
        let dirURL = fileURL.deletingLastPathComponent()
        let defaultToriDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".tori")
        if dirURL.standardizedFileURL == defaultToriDir.standardizedFileURL,
           !FileManager.default.fileExists(atPath: fileURL.path) {
            let legacyFile = FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent(".clipagent")
                .appendingPathComponent("ui_state.json")
            if FileManager.default.fileExists(atPath: legacyFile.path) {
                try? FileManager.default.createDirectory(at: dirURL, withIntermediateDirectories: true)
                try? FileManager.default.copyItem(at: legacyFile, to: fileURL)
            }
        }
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

struct DoneResultItem: Equatable {
    var id: UUID = UUID()
    var title: String
    var subtitle: String
    var body: String
    var status: String
    var canUndo: Bool

    var hasReaderStatusBanner: Bool {
        status == "opened_gmail_compose" && !subtitle.isEmpty
    }

    var hasExpandableCard: Bool {
        if status == "created_todo"
            || status == "scheduled_calendar_item"
            || status == "undone"
            || status == "nothing_to_undo"
            || status == "info" {
            return false
        }
        let trimmed = body.trimmingCharacters(in: .whitespacesAndNewlines)
        return !trimmed.isEmpty
            && (trimmed.count > 44
                || trimmed.contains("\n")
                || status == "answered"
                || status == "copied_chat_reply"
                || status == "opened_gmail_compose"
                || status == "executed_command")
    }
}

// MARK: - Native Structured Markdown Parser & Inline Formatter

enum MarkdownBlock: Equatable, Identifiable {
    case heading(id: Int, level: Int, text: String)
    case codeBlock(id: Int, language: String, code: String)
    case table(id: Int, headers: [String], alignments: [HorizontalAlignment], rows: [[String]])
    case bulletItem(id: Int, indent: Int, text: String)
    case numberedItem(id: Int, indent: Int, marker: String, text: String)
    case quote(id: Int, text: String)
    case divider(id: Int)
    case paragraph(id: Int, text: String)

    var id: Int {
        switch self {
        case .heading(let id, _, _),
             .codeBlock(let id, _, _),
             .table(let id, _, _, _),
             .bulletItem(let id, _, _),
             .numberedItem(let id, _, _, _),
             .quote(let id, _),
             .divider(let id),
             .paragraph(let id, _):
            return id
        }
    }
}

private func parseMarkdownTableCells(_ rawLine: String) -> [String] {
    var s = rawLine.trimmingCharacters(in: .whitespaces)
    if s.hasPrefix("|") {
        s.removeFirst()
    }
    if s.hasSuffix("|") && !s.hasSuffix("\\|") {
        s.removeLast()
    }
    var cells: [String] = []
    var current = ""
    var escaped = false
    for ch in s {
        if escaped {
            if ch != "|" {
                current.append("\\")
            }
            current.append(ch)
            escaped = false
        } else if ch == "\\" {
            escaped = true
        } else if ch == "|" {
            cells.append(current.trimmingCharacters(in: .whitespaces))
            current = ""
        } else {
            current.append(ch)
        }
    }
    if escaped {
        current.append("\\")
    }
    cells.append(current.trimmingCharacters(in: .whitespaces))
    return cells
}

private func parseMarkdownTableAlignments(_ rawLine: String, expectedColumns: Int) -> [HorizontalAlignment]? {
    let trimmed = rawLine.trimmingCharacters(in: .whitespaces)
    guard trimmed.contains("|"), trimmed.contains("-") else { return nil }
    let cells = parseMarkdownTableCells(trimmed)
    guard cells.count == expectedColumns, expectedColumns >= 2 else { return nil }
    var alignments: [HorizontalAlignment] = []
    for cell in cells {
        guard !cell.isEmpty else { return nil }
        let startsColon = cell.hasPrefix(":")
        let endsColon = cell.hasSuffix(":")
        var core = cell
        if startsColon { core.removeFirst() }
        if endsColon && !core.isEmpty { core.removeLast() }
        guard core.count >= 3, core.allSatisfy({ $0 == "-" }) else {
            return nil
        }
        if startsColon && endsColon {
            alignments.append(.center)
        } else if endsColon {
            alignments.append(.trailing)
        } else {
            alignments.append(.leading)
        }
    }
    return alignments
}

private func parseNumberedListPrefix(_ trimmed: String) -> (marker: String, rest: String)? {
    var digitsEnd = trimmed.startIndex
    while digitsEnd < trimmed.endIndex, trimmed[digitsEnd].isNumber {
        digitsEnd = trimmed.index(after: digitsEnd)
    }
    guard digitsEnd > trimmed.startIndex, digitsEnd < trimmed.endIndex else {
        return nil
    }
    let punct = trimmed[digitsEnd]
    guard punct == "." || punct == ")" else {
        return nil
    }
    let afterPunct = trimmed.index(after: digitsEnd)
    let marker = String(trimmed[..<afterPunct])
    if afterPunct == trimmed.endIndex {
        return (marker, "")
    }
    guard trimmed[afterPunct].isWhitespace else {
        return nil
    }
    let rest = String(trimmed[afterPunct...]).trimmingCharacters(in: .whitespaces)
    return (marker, rest)
}

func parseMarkdownBlocks(_ raw: String) -> [MarkdownBlock] {
    let normalized = raw
        .replacingOccurrences(of: "\r\n", with: "\n")
        .replacingOccurrences(of: "\r", with: "\n")
    let lines = normalized.components(separatedBy: "\n")
    var blocks: [MarkdownBlock] = []
    var nextID = 0
    var paragraphLines: [String] = []

    var inCodeBlock = false
    var codeLang = ""
    var codeLines: [String] = []

    func flushParagraph() {
        guard !paragraphLines.isEmpty else { return }
        let joined = paragraphLines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        paragraphLines.removeAll()
        if !joined.isEmpty {
            blocks.append(.paragraph(id: nextID, text: joined))
            nextID += 1
        }
    }

    var i = 0
    while i < lines.count {
        let rawLine = lines[i]
        let trimmed = rawLine.trimmingCharacters(in: .whitespaces)

        if inCodeBlock {
            if trimmed.hasPrefix("```") {
                blocks.append(.codeBlock(id: nextID, language: codeLang, code: codeLines.joined(separator: "\n")))
                nextID += 1
                inCodeBlock = false
                codeLang = ""
                codeLines.removeAll()
            } else {
                codeLines.append(rawLine)
            }
            i += 1
            continue
        }

        if trimmed.hasPrefix("```") {
            flushParagraph()
            inCodeBlock = true
            codeLang = String(trimmed.dropFirst(3)).trimmingCharacters(in: .whitespaces)
            codeLines.removeAll()
            i += 1
            continue
        }

        if trimmed.isEmpty {
            flushParagraph()
            i += 1
            continue
        }

        if trimmed == "---" || trimmed == "***" || trimmed == "___" {
            flushParagraph()
            blocks.append(.divider(id: nextID))
            nextID += 1
            i += 1
            continue
        }

        if trimmed.hasPrefix("#") {
            var hashes = 0
            for ch in trimmed {
                if ch == "#" { hashes += 1 } else { break }
            }
            let afterHashes = trimmed.dropFirst(hashes)
            if hashes >= 1, hashes <= 6, afterHashes.first?.isWhitespace == true {
                let headingText = afterHashes.trimmingCharacters(in: .whitespaces)
                if !headingText.isEmpty {
                    flushParagraph()
                    blocks.append(.heading(id: nextID, level: min(4, hashes), text: headingText))
                    nextID += 1
                    i += 1
                    continue
                }
            }
        }

        if trimmed.hasPrefix(">") {
            flushParagraph()
            var quoteLines: [String] = []
            while i < lines.count {
                let qt = lines[i].trimmingCharacters(in: .whitespaces)
                guard qt.hasPrefix(">") else { break }
                let bodyLine = String(qt.dropFirst()).trimmingCharacters(in: .whitespaces)
                quoteLines.append(bodyLine)
                i += 1
            }
            let joinedQuote = quoteLines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            if !joinedQuote.isEmpty {
                blocks.append(.quote(id: nextID, text: joinedQuote))
                nextID += 1
            }
            continue
        }

        if trimmed.contains("|"), i + 1 < lines.count {
            let headers = parseMarkdownTableCells(trimmed)
            if headers.count >= 2,
               headers.contains(where: { !$0.isEmpty }),
               let alignments = parseMarkdownTableAlignments(lines[i + 1], expectedColumns: headers.count) {
                flushParagraph()
                i += 2
                var tableRows: [[String]] = []
                while i < lines.count {
                    let rowTrimmed = lines[i].trimmingCharacters(in: .whitespaces)
                    if rowTrimmed.isEmpty || !rowTrimmed.contains("|") || rowTrimmed.hasPrefix("```") || rowTrimmed.hasPrefix("#") {
                        break
                    }
                    var rowCells = parseMarkdownTableCells(rowTrimmed)
                    if rowCells.count < headers.count {
                        rowCells.append(contentsOf: Array(repeating: "", count: headers.count - rowCells.count))
                    } else if rowCells.count > headers.count {
                        rowCells = Array(rowCells.prefix(headers.count))
                    }
                    tableRows.append(rowCells)
                    i += 1
                }
                blocks.append(.table(id: nextID, headers: headers, alignments: alignments, rows: tableRows))
                nextID += 1
                continue
            }
        }

        let leadingSpaces = rawLine.prefix(while: { $0 == " " || $0 == "\t" }).reduce(0) { acc, ch in
            acc + (ch == "\t" ? 2 : 1)
        }
        let indent = min(2, leadingSpaces / 2)

        if trimmed.hasPrefix("- ") || trimmed.hasPrefix("* ") || trimmed.hasPrefix("• ") {
            let itemText = String(trimmed.dropFirst(2)).trimmingCharacters(in: .whitespaces)
            flushParagraph()
            blocks.append(.bulletItem(id: nextID, indent: indent, text: itemText))
            nextID += 1
            i += 1
            continue
        }

        if let numbered = parseNumberedListPrefix(trimmed) {
            flushParagraph()
            var itemText = numbered.rest
            if itemText.isEmpty && i + 1 < lines.count {
                let peekTrimmed = lines[i + 1].trimmingCharacters(in: .whitespaces)
                if !peekTrimmed.isEmpty,
                   !peekTrimmed.hasPrefix("#"),
                   !peekTrimmed.hasPrefix("```"),
                   !peekTrimmed.hasPrefix("- "),
                   !peekTrimmed.hasPrefix("* "),
                   parseNumberedListPrefix(peekTrimmed) == nil {
                    itemText = peekTrimmed
                    i += 1
                }
            }
            blocks.append(.numberedItem(id: nextID, indent: indent, marker: numbered.marker, text: itemText))
            nextID += 1
            i += 1
            continue
        }

        paragraphLines.append(rawLine)
        i += 1
    }

    if inCodeBlock {
        blocks.append(.codeBlock(id: nextID, language: codeLang, code: codeLines.joined(separator: "\n")))
    } else {
        flushParagraph()
    }
    return blocks
}

private let bareLinkDetector: NSDataDetector? = try? NSDataDetector(
    types: NSTextCheckingResult.CheckingType.link.rawValue
)

func styledInlineMarkdown(_ text: String, baseFontSize: CGFloat) -> AttributedString {
    let options = AttributedString.MarkdownParsingOptions(
        interpretedSyntax: .inlineOnlyPreservingWhitespace
    )
    var attributed = (try? AttributedString(markdown: text, options: options)) ?? AttributedString(text)
    if let detector = bareLinkDetector {
        let snapshotRuns = Array(attributed.runs)
        for run in snapshotRuns {
            guard run.link == nil, run.inlinePresentationIntent?.contains(.code) != true else { continue }
            let sliceStr = String(attributed[run.range].characters)
            guard sliceStr.contains("http://") || sliceStr.contains("https://") else { continue }
            let nsRange = NSRange(sliceStr.startIndex..<sliceStr.endIndex, in: sliceStr)
            for match in detector.matches(in: sliceStr, options: [], range: nsRange) {
                guard let url = match.url,
                      let scheme = url.scheme?.lowercased(),
                      scheme == "http" || scheme == "https",
                      let swiftRange = Range(match.range, in: sliceStr) else { continue }
                let startOffset = sliceStr.distance(from: sliceStr.startIndex, to: swiftRange.lowerBound)
                let lengthOffset = sliceStr.distance(from: swiftRange.lowerBound, to: swiftRange.upperBound)
                let attrStart = attributed.characters.index(run.range.lowerBound, offsetBy: startOffset)
                let attrEnd = attributed.characters.index(attrStart, offsetBy: lengthOffset)
                attributed[attrStart..<attrEnd].link = url
            }
        }
    }
    for run in attributed.runs {
        if run.inlinePresentationIntent?.contains(.code) == true {
            attributed[run.range].font = .system(
                size: max(11.5, baseFontSize - 0.8),
                weight: .medium,
                design: .monospaced
            )
            attributed[run.range].foregroundColor = Color(red: 0.72, green: 0.87, blue: 1.0)
            attributed[run.range].backgroundColor = Color.white.opacity(0.12)
        } else if run.link != nil {
            attributed[run.range].foregroundColor = Color(red: 0.54, green: 0.78, blue: 1.0)
            attributed[run.range].underlineStyle = .single
        }
    }
    return attributed
}

enum ReaderLayoutMetrics {
    static let prosePanelWidth: CGFloat = 456.0
    static let codePanelWidth: CGFloat = 576.0
    static let widePanelSize = NSSize(width: 696.0, height: 580.0)
    static let horizontalContentInset: CGFloat = 48.0
    static let bodyVerticalPadding: CGFloat = 20.0
    static let chromeHeight: CGFloat = 113.0
    static let statusBannerHeight: CGFloat = 29.0
    static let minAutoHeight: CGFloat = 160.0
    static let maxAutoHeight: CGFloat = 536.0

    static func effectiveChromeHeight(for item: DoneResultItem) -> CGFloat {
        chromeHeight + (item.hasReaderStatusBanner ? statusBannerHeight : 0.0)
    }
}

private func measureReaderMarkdownTextHeight(
    _ rawText: String,
    font: NSFont,
    lineSpacing: CGFloat,
    width: CGFloat
) -> CGFloat {
    let plain = String(styledInlineMarkdown(rawText, baseFontSize: font.pointSize).characters)
    let paragraphStyle = NSMutableParagraphStyle()
    paragraphStyle.lineSpacing = lineSpacing
    let rect = (plain as NSString).boundingRect(
        with: NSSize(width: max(80.0, width), height: .greatestFiniteMagnitude),
        options: [.usesLineFragmentOrigin, .usesFontLeading],
        attributes: [
            .font: font,
            .paragraphStyle: paragraphStyle,
        ]
    )
    let singleLine = ceil(font.ascender - font.descender + font.leading)
    return ceil(max(singleLine, rect.height))
}

func estimateIdealReaderSize(for item: DoneResultItem) -> NSSize {
    let blocks = parseMarkdownBlocks(item.body)
    let hasWideBlock = blocks.contains { block in
        switch block {
        case .codeBlock, .table:
            return true
        default:
            return false
        }
    }
    let panelWidth = hasWideBlock
        ? ReaderLayoutMetrics.codePanelWidth
        : ReaderLayoutMetrics.prosePanelWidth
    let contentWidth = max(200.0, panelWidth - ReaderLayoutMetrics.horizontalContentInset)

    var blocksHeight: CGFloat = 0.0
    for (idx, block) in blocks.enumerated() {
        if idx > 0 {
            blocksHeight += 10.0
        }
        switch block {
        case .heading(_, let level, let text):
            let fontSize: CGFloat = level == 1 ? 16.0 : (level == 2 ? 14.8 : 13.6)
            let weight: NSFont.Weight = level <= 2 ? .bold : .semibold
            blocksHeight += measureReaderMarkdownTextHeight(
                text,
                font: .systemFont(ofSize: fontSize, weight: weight),
                lineSpacing: 2.0,
                width: contentWidth
            ) + (level <= 2 ? 4.0 : 2.0)

        case .paragraph(_, let text):
            blocksHeight += measureReaderMarkdownTextHeight(
                text,
                font: .systemFont(ofSize: 13.4, weight: .regular),
                lineSpacing: 4.0,
                width: contentWidth
            )

        case .bulletItem(_, let indent, let text):
            let inset = CGFloat(indent) * 14.0 + 20.0
            blocksHeight += measureReaderMarkdownTextHeight(
                text,
                font: .systemFont(ofSize: 13.4, weight: .regular),
                lineSpacing: 3.5,
                width: contentWidth - inset
            )

        case .numberedItem(_, let indent, _, let text):
            let inset = CGFloat(indent) * 14.0 + 30.0
            blocksHeight += measureReaderMarkdownTextHeight(
                text,
                font: .systemFont(ofSize: 13.4, weight: .regular),
                lineSpacing: 3.5,
                width: contentWidth - inset
            )

        case .quote(_, let text):
            blocksHeight += measureReaderMarkdownTextHeight(
                text,
                font: .systemFont(ofSize: 13.0, weight: .regular),
                lineSpacing: 3.5,
                width: contentWidth - 16.0
            ) + 4.0

        case .codeBlock(_, _, let code):
            let lineCount = max(1, code.components(separatedBy: "\n").count)
            blocksHeight += 51.0 + CGFloat(lineCount) * 18.0

        case .table(_, _, _, let rows):
            blocksHeight += 38.0 + CGFloat(max(1, rows.count)) * 31.0

        case .divider:
            blocksHeight += 9.0
        }
    }

    let totalBodyHeight = blocksHeight + ReaderLayoutMetrics.bodyVerticalPadding
    let targetHeight = min(
        max(
            ceil(totalBodyHeight + ReaderLayoutMetrics.effectiveChromeHeight(for: item)),
            ReaderLayoutMetrics.minAutoHeight
        ),
        ReaderLayoutMetrics.maxAutoHeight
    )
    return NSSize(width: panelWidth, height: targetHeight)
}

struct NudgeMicroAction: Equatable, Identifiable {
    let id: String
    let label: String
    let kind: String
    let instruction: String
}

struct CopyNudgeItem: Equatable {
    let id: UUID = UUID()
    let sourceApp: String
    let hasImage: Bool
    let title: String
    let subtitle: String
    let canMuteApp: Bool
    let microActions: [NudgeMicroAction]
}

struct PendingCommandPrompt: Equatable {
    let id: UUID = UUID()
    let title: String
    let command: String
    let reasoning: String
}

struct PendingWatchAlert: Equatable {
    let notificationId: String
    let intentId: String
    let openLoopId: String
    let title: String
    let summary: String
    let evidenceUrls: [String]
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
        let micStatus = AVCaptureDevice.authorizationStatus(for: .audio)
        if micStatus == .notDetermined {
            AVCaptureDevice.requestAccess(for: .audio) { [weak self] granted in
                if granted {
                    Task { @MainActor in
                        self?.startDictation(onTranscript: onTranscript, onFinished: onFinished)
                    }
                } else {
                    Task { @MainActor in onFinished() }
                }
            }
            return
        }
        guard micStatus == .authorized else {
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
    case nudge(CopyNudgeItem)
    case prompt
    case thinking(String)
    case confirmCommand(PendingCommandPrompt)
    case watchAlert(PendingWatchAlert)
    case done(DoneResultItem)
}

@MainActor
final class CompanionViewModel: ObservableObject {
    @Published var mode: CapsuleMode = .idle
    @Published var isPaused: Bool = false
    @Published var launchAtLogin: Bool = false
    @Published var mutedApps: [String] = []
    @Published var showOwl: Bool = true
    @Published var promptText: String = ""
    @Published var promptFocusTrigger: Int = 0
    @Published var promptAutoFocus: Bool = true
    @Published var blinkTrigger: Int = 0
    @Published var clipboardBadge: String? = nil
    @Published var clipboardPreview: String = ""
    @Published var copiedSourceApp: String = ""
    @Published var canMuteCopiedApp: Bool = false
    @Published var includeScreen: Bool = false
    @Published var customImagePath: String = ""
    @Published var selectedSourceApp: String = ""
    @Published var copiedFeedback: Bool = false
    @Published var copiedCodeBlockID: Int? = nil
    @Published var refineText: String = ""
    @Published var refineFocusTrigger: Int = 0
    @Published var isListeningVoice: Bool = false
    @Published var isListeningRefineVoice: Bool = false
    @Published var wasVoiceInput: Bool = false
    @Published var holdFnEnabled: Bool = true
    @Published var isUniversalDictating: Bool = false
    var cursorContext: [String: Any] = [:]
    @Published var activeOutput: DoneResultItem? = nil
    @Published var isReaderVisible: Bool = false
    @Published var isRefiningOutput: Bool = false
    @Published var isStreamingOutput: Bool = false
    @Published var isReaderWide: Bool = false
    @Published var happyPulse: Bool = false
    @Published var activeBackend: String = "auto"
    @Published var preferredBackend: String = "auto"
    @Published var preferredModel: String = ""
    @Published var activeModel: String = "gemini-4-argon"
    @Published var apiKeyHint: String = ""
    @Published var isAIConfigVisible: Bool = false
    @Published var draftBackend: String = "auto"
    @Published var draftModel: String = ""
    @Published var draftApiKey: String = ""
    @Published var draftClearApiKey: Bool = false
    @Published var permissionItems: [PermissionStatusItem] = []
    @Published var updateStatusMessage: String = ""
    @Published var isCheckingUpdates: Bool = false
    @Published var autofillEnabled: Bool = true
    @Published var autofillLearnPrompts: Bool = true
    @Published var autofillMutedApps: [String] = []
    let voiceController = VoiceDictationController()

    var sendCommand: (([String: Any]) -> Bool)?
    var reconnectTimeoutNs: UInt64 = 6_000_000_000
    var thinkingTimeoutNs: UInt64 = 90_000_000_000
    var onPromptEntered: (() -> Void)?
    var onPassivePromptShown: (() -> Void)?
    var onPromptExited: (() -> Void)?
    var onInsertIntoPreviousApp: ((String) -> Void)?
    var onCaptureCursorContext: (() -> Void)?
    var onToggleHoldFnPersisted: ((Bool) -> Void)?
    var onToggleOwlPersisted: ((Bool) -> Void)?
    var onReaderNewOutput: ((DoneResultItem, Bool) -> Void)?
    var onReaderStreamUpdated: ((DoneResultItem) -> Void)?
    var onMeasuredBodyHeight: ((UUID, CGFloat) -> Void)?
    var onReaderUserResized: (() -> Void)?
    var onReaderVisibilityChanged: ((Bool) -> Void)?
    var onToggleReaderZoom: (() -> Void)?
    var onRequestRegionSnip: (() -> Void)?
    var onAIConfigVisibilityChanged: ((Bool) -> Void)?
    var onAutofillStatusUpdated: (() -> Void)?
    var onAutofillServerEvent: (([String: Any]) -> Void)?
    var onQuitRequested: (() -> Void)?

    var autoCollapseTask: Task<Void, Never>?
    private var happyPulseTask: Task<Void, Never>?
    private var thinkingWatchdogTask: Task<Void, Never>?

    @discardableResult
    private func emitCommand(_ payload: [String: Any]) -> Bool {
        return sendCommand?(payload) ?? true
    }

    private func dispatchThinkingCommand(
        _ payload: [String: Any],
        thinkingLabel: String,
        updateCapsuleMode: Bool = true
    ) {
        if updateCapsuleMode {
            withAnimation(.spring(response: 0.30, dampingFraction: 0.80)) {
                mode = .thinking(thinkingLabel)
            }
        }
        let delivered = emitCommand(payload)
        if delivered {
            scheduleThinkingWatchdog(timeoutNs: thinkingTimeoutNs, offlineRecovery: false)
        } else {
            if updateCapsuleMode {
                withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
                    mode = .thinking("Reconnecting to Tori…")
                }
            }
            scheduleThinkingWatchdog(timeoutNs: reconnectTimeoutNs, offlineRecovery: true)
        }
    }

    private func cancelThinkingWatchdog() {
        thinkingWatchdogTask?.cancel()
        thinkingWatchdogTask = nil
    }

    private func scheduleThinkingWatchdog(timeoutNs: UInt64, offlineRecovery: Bool) {
        thinkingWatchdogTask?.cancel()
        thinkingWatchdogTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: timeoutNs)
            guard !Task.isCancelled, let self = self else { return }
            let stuckThinking: Bool
            if case .thinking = self.mode {
                stuckThinking = true
            } else {
                stuckThinking = false
            }
            guard stuckThinking || self.isRefiningOutput || self.isStreamingOutput else { return }
            self.isRefiningOutput = false
            self.isStreamingOutput = false
            let errTitle = offlineRecovery ? "Tori helper reconnecting" : "Request timed out"
            let errSub = offlineRecovery
                ? "Background helper was offline — please ask again."
                : "Tori took too long to respond — please retry."
            let errItem = DoneResultItem(
                title: errTitle,
                subtitle: errSub,
                body: "",
                status: "error",
                canUndo: false
            )
            withAnimation(.spring(response: 0.30, dampingFraction: 0.84)) {
                self.mode = .done(errItem)
            }
            let currentID = errItem.id
            self.autoCollapseTask?.cancel()
            self.autoCollapseTask = Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: 4_500_000_000)
                guard !Task.isCancelled, let self = self else { return }
                if case .done(let active) = self.mode, active.id == currentID {
                    withAnimation(.spring(response: 0.34, dampingFraction: 0.84)) {
                        self.mode = .idle
                    }
                }
            }
        }
    }

    var hasMinimizedOutput: Bool {
        activeOutput != nil && !isReaderVisible
    }

    var owlMood: OwlMood {
        if isListeningVoice || isListeningRefineVoice {
            return .attentive
        }
        if isRefiningOutput || isStreamingOutput {
            return .thinking
        }
        switch mode {
        case .idle:
            if isReaderVisible && !refineText.isEmpty {
                return .typing
            }
            return happyPulse ? .happy : .idle
        case .nudge, .prompt:
            return .typing
        case .thinking:
            return .thinking
        case .confirmCommand, .watchAlert:
            return .attentive
        case .done:
            return .happy
        }
    }

    var isExpandedSurface: Bool {
        switch mode {
        case .prompt, .nudge, .confirmCommand, .watchAlert:
            return true
        default:
            return false
        }
    }

    /// Normalized horizontal reading gaze in [-0.74, +0.74] tracking typed characters smoothly left-to-right.
    var typingGazeX: CGFloat {
        let activeCount: Int
        if case .prompt = mode {
            activeCount = promptText.count
        } else if isReaderVisible && !refineText.isEmpty {
            activeCount = refineText.count
        } else {
            return 0.0
        }
        if activeCount == 0 {
            return -0.68
        }
        if activeCount <= 38 {
            let progress = Double(activeCount) / 38.0
            return CGFloat(-0.68 + progress * 1.40)
        }
        return CGFloat(0.62 + 0.10 * sin(Double(activeCount) * 0.45))
    }

    var promptPlaceholder: String {
        if !customImagePath.isEmpty || clipboardBadge == "Region" {
            return "Ask about this screen region…"
        }
        if clipboardBadge == "Screenshot" {
            return "Ask about this screenshot…"
        }
        if clipboardBadge == "File" {
            return "Ask about this file…"
        }
        if !clipboardPreview.isEmpty {
            return "Ask about what you copied…"
        }
        return "Ask anything…"
    }

    func refreshClipboardBadge() {
        let pb = NSPasteboard.general
        if let types = pb.types, types.contains(NSPasteboard.PasteboardType("app.tori.self-copy")) {
            // Keep existing or skip Tori's own output copy
        }
        if let urls = pb.readObjects(
            forClasses: [NSURL.self],
            options: [.urlReadingFileURLsOnly: true]
        ) as? [URL] {
            let fileURLs = urls.filter { $0.isFileURL }
            if let first = fileURLs.first {
                clipboardBadge = "File"
                let firstName = first.lastPathComponent
                clipboardPreview = fileURLs.count > 1
                    ? "\(firstName) (+\(fileURLs.count - 1) more)"
                    : firstName
                return
            }
        }
        let imgTypes: [NSPasteboard.PasteboardType] = [.png, .tiff]
        if pb.availableType(from: imgTypes) != nil {
            clipboardBadge = "Screenshot"
            clipboardPreview = "Screenshot captured"
            return
        }
        if let str = pb.string(forType: .string)?.trimmingCharacters(in: .whitespacesAndNewlines),
           !str.isEmpty {
            clipboardBadge = "Clip"
            let oneLine = str.replacingOccurrences(of: "\n", with: " ")
            clipboardPreview = String(oneLine.prefix(52))
            return
        }
        clipboardBadge = nil
        clipboardPreview = ""
    }

    func noteKeystroke() {
        autoCollapseTask?.cancel()
        promptAutoFocus = true
    }

    func notePromptFocused() {
        autoCollapseTask?.cancel()
        if !promptAutoFocus {
            promptAutoFocus = true
            onPromptEntered?()
        }
    }

    func openPrompt() {
        autoCollapseTask?.cancel()
        customImagePath = ""
        cursorContext = [:]
        promptAutoFocus = true
        canMuteCopiedApp = false
        refreshClipboardBadge()
        onCaptureCursorContext?()
        blinkTrigger &+= 1
        onPromptEntered?()
        withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
            mode = .prompt
        }
        promptFocusTrigger &+= 1
    }

    func openPromptWithSnippedRegion(_ imagePath: String) {
        autoCollapseTask?.cancel()
        customImagePath = imagePath
        clipboardBadge = "Region"
        clipboardPreview = "Selected screen region"
        promptAutoFocus = true
        canMuteCopiedApp = false
        blinkTrigger &+= 1
        onPromptEntered?()
        withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
            mode = .prompt
        }
        promptFocusTrigger &+= 1
    }

    func requestRegionSnip() {
        onRequestRegionSnip?()
    }

    func closePrompt() {
        autoCollapseTask?.cancel()
        let wasFocused = promptAutoFocus
        voiceController.stopDictation()
        isListeningVoice = false
        isUniversalDictating = false
        wasVoiceInput = false
        promptText = ""
        customImagePath = ""
        cursorContext = [:]
        promptAutoFocus = true
        canMuteCopiedApp = false
        includeScreen = false
        withAnimation(.spring(response: 0.26, dampingFraction: 0.86)) {
            switch mode {
            case .prompt, .nudge:
                mode = .idle
            default:
                break
            }
        }
        if wasFocused {
            onPromptExited?()
        }
    }

    func togglePrompt() {
        if case .prompt = mode {
            if !promptAutoFocus {
                // Was passively shown from copy -> focus it immediately instead of closing!
                notePromptFocused()
                promptFocusTrigger &+= 1
            } else {
                closePrompt()
            }
        } else {
            openPrompt()
        }
    }

    func toggleVoiceDictation() {
        autoCollapseTask?.cancel()
        if isListeningVoice {
            voiceController.stopDictation()
            isListeningVoice = false
            return
        }
        if case .prompt = mode {
            notePromptFocused()
        } else {
            openPrompt()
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

    func submitPrompt() {
        autoCollapseTask?.cancel()
        let trimmed = promptText.trimmingCharacters(in: .whitespacesAndNewlines)
        let hasCustomImg = !customImagePath.isEmpty
        guard !trimmed.isEmpty || includeScreen || hasCustomImg else {
            closePrompt()
            return
        }
        let defaultScreenInstr = hasCustomImg
            ? "Explain what is in this selected screen region clearly and concisely"
            : "Explain what is on my screen clearly and concisely"
        let finalInstruction = trimmed.isEmpty ? defaultScreenInstr : trimmed
        let sentScreen = includeScreen
        let sentImagePath = customImagePath
        let sentCursorCtx = cursorContext
        let sentApp = selectedSourceApp
        let sentVoice = wasVoiceInput

        voiceController.stopDictation()
        isListeningVoice = false
        isUniversalDictating = false
        wasVoiceInput = false
        promptText = ""
        customImagePath = ""
        cursorContext = [:]
        promptAutoFocus = true
        canMuteCopiedApp = false
        includeScreen = false
        onPromptExited?()

        let thinkingLabel: String
        if sentVoice {
            thinkingLabel = "Processing voice command…"
        } else if !sentImagePath.isEmpty {
            thinkingLabel = "Reading selected region…"
        } else if sentScreen {
            thinkingLabel = "Looking at your screen…"
        } else {
            thinkingLabel = "Thinking…"
        }

        var payload: [String: Any] = [
            "type": "prompt_submit",
            "instruction": finalInstruction,
            "include_screen": sentScreen,
            "image_path": sentImagePath,
            "source_app": sentApp,
            "is_voice": sentVoice,
        ]
        if !sentCursorCtx.isEmpty {
            payload["cursor_context"] = sentCursorCtx
        }
        dispatchThinkingCommand(payload, thinkingLabel: thinkingLabel)
    }

    func beginHoldToTalk(dictationOnly: Bool) {
        guard holdFnEnabled, !isPaused else { return }
        autoCollapseTask?.cancel()
        if dictationOnly {
            isUniversalDictating = true
            isListeningVoice = true
            wasVoiceInput = true
            promptText = ""
            onPassivePromptShown?()
            withAnimation(.spring(response: 0.24, dampingFraction: 0.86)) {
                mode = .thinking("Dictating… (release Fn to type)")
            }
        } else {
            isUniversalDictating = false
            openPrompt()
            isListeningVoice = true
            wasVoiceInput = true
        }
        voiceController.startDictation(
            onTranscript: { [weak self] text in
                self?.promptText = text
            },
            onFinished: { [weak self] in
                self?.isListeningVoice = false
            }
        )
    }

    func endHoldToTalk() {
        let wasDictating = isUniversalDictating
        let spoken = promptText.trimmingCharacters(in: .whitespacesAndNewlines)
        voiceController.stopDictation()
        isListeningVoice = false
        isUniversalDictating = false
        if wasDictating {
            promptText = ""
            wasVoiceInput = false
            withAnimation(.spring(response: 0.24, dampingFraction: 0.86)) { mode = .idle }
            if !spoken.isEmpty { insertResultIntoApp(spoken) }
            return
        }
        if !spoken.isEmpty { submitPrompt() } else { closePrompt() }
    }

    func toggleHoldFn() {
        holdFnEnabled.toggle()
        onToggleHoldFnPersisted?(holdFnEnabled)
    }

    func submitRefinement(_ instruction: String, previousOutput: String) {
        let cleanInstr = instruction.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanPrev = previousOutput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanInstr.isEmpty, !cleanPrev.isEmpty else { return }
        autoCollapseTask?.cancel()
        if isListeningRefineVoice {
            voiceController.stopDictation()
            isListeningRefineVoice = false
        }
        refineText = ""
        withAnimation(.easeInOut(duration: 0.20)) {
            isRefiningOutput = true
        }
        dispatchThinkingCommand([
            "type": "refine_submit",
            "instruction": cleanInstr,
            "previous_output": cleanPrev,
            "source_app": selectedSourceApp,
        ], thinkingLabel: "Refining response…", updateCapsuleMode: !isReaderVisible)
    }

    func toggleRefineVoiceDictation() {
        if isListeningRefineVoice {
            voiceController.stopDictation()
            isListeningRefineVoice = false
            return
        }
        if isListeningVoice {
            voiceController.stopDictation()
            isListeningVoice = false
        }
        isListeningRefineVoice = true
        refineFocusTrigger &+= 1
        voiceController.startDictation(
            onTranscript: { [weak self] text in
                self?.refineText = text
            },
            onFinished: { [weak self] in
                self?.isListeningRefineVoice = false
            }
        )
    }

    func minimizeReader() {
        if isListeningRefineVoice {
            voiceController.stopDictation()
            isListeningRefineVoice = false
        }
        guard activeOutput != nil else { return }
        isReaderVisible = false
        onReaderVisibilityChanged?(false)
    }

    func reopenReader() {
        guard activeOutput != nil else { return }
        isReaderVisible = true
        onReaderVisibilityChanged?(true)
    }

    func closeReader() {
        if isListeningRefineVoice {
            voiceController.stopDictation()
            isListeningRefineVoice = false
        }
        isRefiningOutput = false
        isStreamingOutput = false
        refineText = ""
        isReaderVisible = false
        activeOutput = nil
        onReaderVisibilityChanged?(false)
        emitCommand(["type": "clear_session"])
    }

    func toggleReaderZoom() {
        onToggleReaderZoom?()
    }

    func reportMeasuredBodyHeight(_ height: CGFloat, for id: UUID) {
        onMeasuredBodyHeight?(id, height)
    }

    func markReaderManuallyResized() {
        onReaderUserResized?()
    }

    private func writeSelfMarkedStringToPasteboard(_ value: String) {
        let pb = NSPasteboard.general
        let selfMarker = NSPasteboard.PasteboardType("app.tori.self-copy")
        pb.declareTypes([.string, selfMarker], owner: nil)
        pb.setString(value, forType: .string)
        pb.setData(Data([1]), forType: selfMarker)
    }

    func copyTextToClipboard(_ text: String) {
        writeSelfMarkedStringToPasteboard(text)
        withAnimation(.easeInOut(duration: 0.15)) {
            copiedFeedback = true
        }
        Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 1_200_000_000)
            self?.copiedFeedback = false
        }
    }

    func copyCodeSnippet(_ code: String, blockID: Int) {
        writeSelfMarkedStringToPasteboard(code)
        withAnimation(.easeInOut(duration: 0.15)) {
            copiedCodeBlockID = blockID
        }
        Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 1_200_000_000)
            if self?.copiedCodeBlockID == blockID {
                self?.copiedCodeBlockID = nil
            }
        }
    }

    func insertResultIntoApp(_ text: String) {
        copyTextToClipboard(text)
        closeReader()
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

    func togglePause() {
        isPaused.toggle()
        emitCommand(["type": "toggle_pause"])
    }

    func toggleLaunchAtLogin() {
        launchAtLogin.toggle()
        emitCommand(["type": "toggle_autostart"])
    }

    func respondCommandConfirmation(approved: Bool) {
        autoCollapseTask?.cancel()
        let payload: [String: Any] = [
            "type": "confirm_command_response",
            "approved": approved,
        ]
        if approved {
            dispatchThinkingCommand(payload, thinkingLabel: "Running command…")
        } else {
            cancelThinkingWatchdog()
            withAnimation(.spring(response: 0.26, dampingFraction: 0.86)) {
                mode = .idle
            }
            emitCommand(payload)
        }
    }

    func respondWatchAlert(action: String, alert explicitAlert: PendingWatchAlert? = nil) {
        autoCollapseTask?.cancel()
        autoCollapseTask = nil
        let targetAlert: PendingWatchAlert?
        if let explicitAlert = explicitAlert {
            targetAlert = explicitAlert
        } else if case .watchAlert(let current) = mode {
            targetAlert = current
        } else {
            targetAlert = nil
        }
        guard let alert = targetAlert else { return }

        let payload: [String: Any] = [
            "type": "watch_alert_response",
            "notification_id": alert.notificationId,
            "intent_id": alert.intentId,
            "open_loop_id": alert.openLoopId,
            "action": action,
        ]
        if action == "draft_plan" {
            dispatchThinkingCommand(payload, thinkingLabel: "Drafting plan…")
        } else {
            cancelThinkingWatchdog()
            withAnimation(.spring(response: 0.26, dampingFraction: 0.86)) {
                mode = .idle
            }
            emitCommand(payload)
        }
    }

    func dismissWatchAlert() {
        autoCollapseTask?.cancel()
        autoCollapseTask = nil
        withAnimation(.spring(response: 0.26, dampingFraction: 0.86)) {
            if case .watchAlert = mode {
                mode = .idle
            }
        }
    }

    func muteApp(_ appName: String) {
        let trimmed = appName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        autoCollapseTask?.cancel()
        if !mutedApps.contains(trimmed) {
            mutedApps.append(trimmed)
            mutedApps.sort()
        }
        canMuteCopiedApp = false
        if case .prompt = mode, promptText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            closePrompt()
        }
        emitCommand(["type": "mute_app", "app": trimmed])
    }

    func unmuteApp(_ appName: String) {
        let trimmed = appName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        mutedApps.removeAll { $0.caseInsensitiveCompare(trimmed) == .orderedSame }
        emitCommand(["type": "unmute_apps", "app": trimmed])
    }

    func unmuteAllApps() {
        mutedApps.removeAll()
        emitCommand(["type": "unmute_apps"])
    }

    func dismissNudge() {
        closePrompt()
    }

    func triggerUndo() {
        autoCollapseTask?.cancel()
        emitCommand(["type": "undo"])
    }

    func cancelActiveRequest() {
        autoCollapseTask?.cancel()
        cancelThinkingWatchdog()
        emitCommand(["type": "cancel_request"])
        if isStreamingOutput || isRefiningOutput {
            isStreamingOutput = false
            isRefiningOutput = false
        }
        if case .thinking = mode {
            withAnimation(.spring(response: 0.26, dampingFraction: 0.84)) {
                mode = .idle
            }
            onPromptExited?()
        }
    }

    func toggleOwlVisibility() {
        withAnimation(.spring(response: 0.34, dampingFraction: 0.80)) {
            showOwl.toggle()
        }
        onToggleOwlPersisted?(showOwl)
    }

    static var currentAppVersion: String {
        (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "1.5.0"
    }

    func refreshPermissions() {
        permissionItems = collectPermissionHealth()
    }

    func openPermissionSettings(_ urlString: String) {
        guard let url = URL(string: urlString) else { return }
        NSWorkspace.shared.open(url)
    }

    func checkForUpdates(openReaderOnResult: Bool = true) {
        guard !isCheckingUpdates else { return }
        isCheckingUpdates = true
        updateStatusMessage = "Checking GitHub Releases…"
        let currentVer = Self.currentAppVersion
        guard let endpoint = URL(string: "https://api.github.com/repos/Jackpkn/clipagent/releases/latest") else {
            isCheckingUpdates = false
            updateStatusMessage = "Invalid update URL"
            return
        }
        var request = URLRequest(url: endpoint, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 6.0)
        request.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        request.setValue("Tori/\(currentVer)", forHTTPHeaderField: "User-Agent")

        URLSession.shared.dataTask(with: request) { [weak self] data, response, _ in
            Task { @MainActor [weak self] in
                guard let self = self else { return }
                self.isCheckingUpdates = false
                let statusCode = (response as? HTTPURLResponse)?.statusCode ?? 0
                if statusCode == 404 {
                    self.updateStatusMessage = "Up to date (v\(currentVer))"
                    if openReaderOnResult {
                        self.handleServerEvent([
                            "type": "done",
                            "status": "info",
                            "title": "Tori v\(currentVer) is current",
                            "subtitle": "No newer GitHub Release published",
                            "body": "",
                            "can_undo": false,
                        ])
                    }
                    return
                }
                guard statusCode == 200,
                      let rawData = data,
                      let info = parseGitHubLatestRelease(rawData, currentVersion: currentVer) else {
                    self.updateStatusMessage = "Unable to check updates (offline?)"
                    if openReaderOnResult {
                        self.handleServerEvent([
                            "type": "done",
                            "status": "info",
                            "title": "Update check failed",
                            "subtitle": "Check internet connection or try again",
                            "body": "",
                            "can_undo": false,
                        ])
                    }
                    return
                }
                if info.isUpdateAvailable {
                    self.updateStatusMessage = "Tori v\(info.latestVersion) available!"
                    if openReaderOnResult {
                        let dmgLine = info.dmgURL.map { "- **Direct `.dmg` Installer:** [Tori-\(info.latestVersion).dmg](\($0))" } ?? ""
                        let notesBlock = info.notes.isEmpty ? "" : "\n\n---\n\n\(info.notes)"
                        let body = """
                        A newer release **Tori v\(info.latestVersion)** is available (installed: `v\(info.currentVersion)`).

                        \(dmgLine)
                        - **Release Page:** [View on GitHub](\(info.releaseURL))\(notesBlock)
                        """.trimmingCharacters(in: .whitespacesAndNewlines)
                        self.handleServerEvent([
                            "type": "done",
                            "status": "answered",
                            "title": "Update Available · Tori v\(info.latestVersion)",
                            "subtitle": "Click the link below to download",
                            "body": body,
                            "can_undo": false,
                        ])
                    }
                } else {
                    self.updateStatusMessage = "Up to date (v\(currentVer))"
                    if openReaderOnResult {
                        self.handleServerEvent([
                            "type": "done",
                            "status": "info",
                            "title": "Tori v\(currentVer) is up to date",
                            "subtitle": "Latest GitHub release: v\(info.latestVersion)",
                            "body": "",
                            "can_undo": false,
                        ])
                    }
                }
            }
        }.resume()
    }

    func openAIConfig() {
        draftBackend = preferredBackend.isEmpty ? "auto" : preferredBackend
        draftModel = preferredModel
        draftApiKey = ""
        draftClearApiKey = false
        refreshPermissions()
        isAIConfigVisible = true
        onAIConfigVisibilityChanged?(true)
    }

    func closeAIConfig() {
        isAIConfigVisible = false
        draftApiKey = ""
        draftClearApiKey = false
        onAIConfigVisibilityChanged?(false)
    }

    func saveAIConfig() {
        let cleanBackend = draftBackend.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let finalBackend = cleanBackend.isEmpty ? "auto" : cleanBackend
        let cleanModel = draftModel.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanKey = draftApiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        preferredBackend = finalBackend
        preferredModel = cleanModel
        var payload: [String: Any] = [
            "type": "update_ai_config",
            "backend": finalBackend,
            "model": cleanModel,
            "clear_api_key": draftClearApiKey,
        ]
        if !cleanKey.isEmpty {
            payload["api_key"] = cleanKey
            payload["clear_api_key"] = false
        }
        emitCommand(payload)
        closeAIConfig()
    }

    private func pulseOwlHappyBriefly() {
        happyPulseTask?.cancel()
        withAnimation(.spring(response: 0.30, dampingFraction: 0.76)) {
            happyPulse = true
        }
        happyPulseTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 2_200_000_000)
            guard !Task.isCancelled, let self = self else { return }
            withAnimation(.easeInOut(duration: 0.30)) {
                self.happyPulse = false
            }
        }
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
            if let muted = msg["muted_apps"] as? [String] {
                mutedApps = muted
            }
            if let auto = msg["autostart"] as? Bool {
                launchAtLogin = auto
            }
            if let backend = msg["backend"] as? String, !backend.isEmpty {
                activeBackend = backend
            }
            if let prefBackend = msg["preferred_backend"] as? String, !prefBackend.isEmpty {
                preferredBackend = prefBackend
            }
            if let prefModel = msg["preferred_model"] as? String {
                preferredModel = prefModel
            }
            if let modelName = msg["model"] as? String, !modelName.isEmpty {
                activeModel = modelName
            }
            if let hint = msg["api_key_hint"] as? String {
                apiKeyHint = hint
            }
            if let afEnabled = msg["autofill_enabled"] as? Bool {
                autofillEnabled = afEnabled
            }
            if let afLearn = msg["autofill_learn_prompts"] as? Bool {
                autofillLearnPrompts = afLearn
            }
            if let afMuted = msg["autofill_muted_apps"] as? [String] {
                autofillMutedApps = afMuted
            }
            onAutofillStatusUpdated?()
        case "nudge":
            let srcApp = (msg["source_app"] as? String) ?? "macOS"
            let hasImage = (msg["has_image"] as? Bool) ?? false
            let hasFile = (msg["has_file"] as? Bool) ?? false
            let title = (msg["title"] as? String) ?? "Copied"
            let subtitle = (msg["subtitle"] as? String) ?? ""
            let canMute = (msg["can_mute_app"] as? Bool) ?? false

            selectedSourceApp = srcApp
            copiedSourceApp = srcApp
            canMuteCopiedApp = canMute
            clipboardBadge = hasFile ? "File" : (hasImage ? "Screenshot" : "Clip")
            let rawPreview = subtitle.trimmingCharacters(in: .whitespacesAndNewlines)
            clipboardPreview = rawPreview.isEmpty ? title : rawPreview

            if case .thinking = mode {
                // Keep active Gemini request running while updating clipboard context silently.
                break
            }

            blinkTrigger &+= 1
            onPassivePromptShown?()

            if case .prompt = mode {
                // Already open (e.g. user clicked Owl first and then copied): keep open and reflect new copy!
                if !promptAutoFocus && promptText.isEmpty && !isListeningVoice {
                    schedulePassivePromptAutoHide()
                }
            } else {
                autoCollapseTask?.cancel()
                promptAutoFocus = false
                withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
                    mode = .prompt
                }
                schedulePassivePromptAutoHide()
            }
        case "thinking":
            autoCollapseTask?.cancel()
            scheduleThinkingWatchdog(timeoutNs: thinkingTimeoutNs, offlineRecovery: false)
            if (isRefiningOutput || isStreamingOutput) && isReaderVisible {
                break
            }
            let sub = (msg["subtitle"] as? String) ?? "Thinking…"
            withAnimation(.spring(response: 0.30, dampingFraction: 0.80)) {
                mode = .thinking(sub)
            }
        case "cancelled":
            autoCollapseTask?.cancel()
            cancelThinkingWatchdog()
            isStreamingOutput = false
            isRefiningOutput = false
            if case .thinking = mode {
                withAnimation(.spring(response: 0.26, dampingFraction: 0.84)) {
                    mode = .idle
                }
            }
        case "stream_chunk":
            autoCollapseTask?.cancel()
            scheduleThinkingWatchdog(timeoutNs: thinkingTimeoutNs, offlineRecovery: false)
            let chunkTitle = ((msg["title"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let chunkBody = (msg["body"] as? String) ?? ""
            guard !chunkBody.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { break }
            let effectiveTitle = chunkTitle.isEmpty ? "Tori" : chunkTitle
            if isStreamingOutput, var current = activeOutput {
                current.title = effectiveTitle
                current.body = chunkBody
                activeOutput = current
                if !isReaderVisible {
                    isReaderVisible = true
                    onReaderVisibilityChanged?(true)
                }
                onReaderStreamUpdated?(current)
            } else {
                let wasVisible = isReaderVisible
                let item = DoneResultItem(
                    title: effectiveTitle,
                    subtitle: "",
                    body: chunkBody,
                    status: "answered",
                    canUndo: false
                )
                isStreamingOutput = true
                isRefiningOutput = false
                activeOutput = item
                isReaderVisible = true
                isReaderWide = false
                withAnimation(.spring(response: 0.28, dampingFraction: 0.84)) {
                    mode = .idle
                }
                onReaderNewOutput?(item, wasVisible)
                onReaderVisibilityChanged?(true)
            }
        case "confirm_command":
            autoCollapseTask?.cancel()
            autoCollapseTask = nil
            cancelThinkingWatchdog()
            isStreamingOutput = false
            isRefiningOutput = false
            let req = PendingCommandPrompt(
                title: (msg["title"] as? String) ?? "Allow shell command?",
                command: (msg["command"] as? String) ?? "",
                reasoning: (msg["reasoning"] as? String) ?? ""
            )
            blinkTrigger &+= 1
            onPassivePromptShown?()
            withAnimation(.spring(response: 0.30, dampingFraction: 0.82)) {
                mode = .confirmCommand(req)
            }
        case "watch_alert":
            autoCollapseTask?.cancel()
            autoCollapseTask = nil
            cancelThinkingWatchdog()
            isStreamingOutput = false
            isRefiningOutput = false
            let notifID = ((msg["notification_id"] as? String) ?? (msg["id"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let title = ((msg["title"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let summary = ((msg["summary"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !notifID.isEmpty, (!title.isEmpty || !summary.isEmpty) else { break }
            let intentID = ((msg["intent_id"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let openLoopID = ((msg["open_loop_id"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let rawEvidence = (msg["evidence_urls"] as? [Any]) ?? []
            let evidenceURLs: [String] = rawEvidence.compactMap { item -> String? in
                guard let str = item as? String else { return nil }
                let trimmed = str.trimmingCharacters(in: .whitespacesAndNewlines)
                guard let url = URL(string: trimmed), let scheme = url.scheme?.lowercased(),
                      scheme == "http" || scheme == "https" else { return nil }
                return trimmed
            }
            let alert = PendingWatchAlert(
                notificationId: notifID,
                intentId: intentID,
                openLoopId: openLoopID,
                title: title.isEmpty ? "Watch Alert" : title,
                summary: summary,
                evidenceUrls: evidenceURLs
            )
            blinkTrigger &+= 1
            onPassivePromptShown?()
            withAnimation(.spring(response: 0.30, dampingFraction: 0.82)) {
                mode = .watchAlert(alert)
            }
        case "done":
            autoCollapseTask?.cancel()
            cancelThinkingWatchdog()
            let streamedID = isStreamingOutput ? activeOutput?.id : nil
            copiedFeedback = false
            copiedCodeBlockID = nil
            isRefiningOutput = false
            isStreamingOutput = false
            let item = DoneResultItem(
                id: streamedID ?? UUID(),
                title: (msg["title"] as? String) ?? "Done",
                subtitle: (msg["subtitle"] as? String) ?? "",
                body: (msg["body"] as? String) ?? "",
                status: (msg["status"] as? String) ?? "done",
                canUndo: (msg["can_undo"] as? Bool) ?? false
            )
            if item.hasExpandableCard {
                let wasVisible = isReaderVisible
                activeOutput = item
                isReaderVisible = true
                if streamedID == nil {
                    isReaderWide = false
                }
                withAnimation(.spring(response: 0.30, dampingFraction: 0.84)) {
                    mode = .idle
                }
                pulseOwlHappyBriefly()
                if streamedID != nil && wasVisible {
                    onReaderStreamUpdated?(item)
                } else {
                    onReaderNewOutput?(item, wasVisible)
                }
                onReaderVisibilityChanged?(true)
            } else {
                if streamedID != nil {
                    isReaderVisible = false
                    activeOutput = nil
                    onReaderVisibilityChanged?(false)
                }
                if item.status == "undone", var currentOut = activeOutput, currentOut.canUndo {
                    currentOut.canUndo = false
                    activeOutput = currentOut
                }
                withAnimation(.spring(response: 0.34, dampingFraction: 0.78)) {
                    mode = .done(item)
                }
                let currentID = item.id
                autoCollapseTask = Task { @MainActor [weak self] in
                    try? await Task.sleep(nanoseconds: 3_800_000_000)
                    guard !Task.isCancelled, let self = self else { return }
                    if case .done(let active) = self.mode, active.id == currentID {
                        withAnimation(.spring(response: 0.34, dampingFraction: 0.84)) {
                            self.mode = .idle
                        }
                    }
                }
            }
        case "idle":
            autoCollapseTask?.cancel()
            cancelThinkingWatchdog()
            isRefiningOutput = false
            isStreamingOutput = false
            withAnimation(.spring(response: 0.30, dampingFraction: 0.85)) {
                if case .prompt = mode {
                    // Keep active typing session undisturbed
                } else {
                    mode = .idle
                }
            }
        case "autofill_suggestions", "autofill_learn_prompt", "autofill_ai_result", "autofill_entries":
            onAutofillServerEvent?(msg)
        default:
            break
        }
    }

    private func schedulePassivePromptAutoHide() {
        autoCollapseTask?.cancel()
        autoCollapseTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 6_500_000_000)
            guard !Task.isCancelled, let self = self else { return }
            if case .prompt = self.mode,
               !self.promptAutoFocus,
               self.promptText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
               !self.isListeningVoice {
                withAnimation(.spring(response: 0.30, dampingFraction: 0.86)) {
                    self.mode = .idle
                    self.canMuteCopiedApp = false
                }
            }
        }
    }
}

// MARK: - Native AppKit Frosted Glass, Prompt NSTextField & Live 3D Eye-Tracking Owl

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
    var autoFocusOnMount: Bool = true
    var onMouseActivate: (() -> Void)?

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        true
    }

    func activateAndFocus() {
        guard let win = self.window else { return }
        NSApp.activate(ignoringOtherApps: true)
        win.makeKeyAndOrderFront(nil)
        if win.firstResponder !== self.currentEditor() {
            win.makeFirstResponder(self)
        }
        if let editor = self.currentEditor() {
            editor.selectedRange = NSRange(location: self.stringValue.utf16.count, length: 0)
        }
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window != nil && autoFocusOnMount {
            DispatchQueue.main.async { [weak self] in
                guard let self = self, self.autoFocusOnMount else { return }
                self.activateAndFocus()
            }
        }
    }

    override func mouseDown(with event: NSEvent) {
        onMouseActivate?()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
        super.mouseDown(with: event)
    }
}

struct PromptNSTextField: NSViewRepresentable {
    @Binding var text: String
    let focusTrigger: Int
    var placeholder: String = "Ask anything…"
    var autoFocusOnMount: Bool = true
    var onFocus: (() -> Void)? = nil
    let onKeystroke: () -> Void
    let onSubmit: () -> Void
    let onCancel: () -> Void

    final class Coordinator: NSObject, NSTextFieldDelegate {
        var parent: PromptNSTextField
        var lastFocusTrigger: Int
        var lastPlaceholder: String

        init(_ parent: PromptNSTextField) {
            self.parent = parent
            self.lastFocusTrigger = parent.focusTrigger
            self.lastPlaceholder = parent.placeholder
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

    private func styledPlaceholder(_ value: String) -> NSAttributedString {
        NSAttributedString(
            string: value,
            attributes: [
                .foregroundColor: NSColor.white.withAlphaComponent(0.46),
                .font: NSFont.systemFont(ofSize: 13.0, weight: .regular),
            ]
        )
    }

    func makeNSView(context: Context) -> FirstMouseTextField {
        let tf = FirstMouseTextField()
        tf.autoFocusOnMount = autoFocusOnMount
        tf.onMouseActivate = onFocus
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
        tf.placeholderAttributedString = styledPlaceholder(placeholder)
        tf.delegate = context.coordinator
        if autoFocusOnMount {
            DispatchQueue.main.async {
                tf.activateAndFocus()
            }
        }
        return tf
    }

    func updateNSView(_ nsView: FirstMouseTextField, context: Context) {
        context.coordinator.parent = self
        nsView.autoFocusOnMount = autoFocusOnMount
        nsView.onMouseActivate = onFocus
        if context.coordinator.lastPlaceholder != placeholder {
            context.coordinator.lastPlaceholder = placeholder
            nsView.placeholderAttributedString = styledPlaceholder(placeholder)
        }
        if nsView.stringValue != text {
            nsView.stringValue = text
        }
        if context.coordinator.lastFocusTrigger != focusTrigger {
            context.coordinator.lastFocusTrigger = focusTrigger
            DispatchQueue.main.async {
                nsView.activateAndFocus()
            }
        }
    }
}

final class CGAnimatedImageNSView: NSView {
    private var baseURL: URL?
    private var baseFrames: [CGImage] = []
    private var mood: OwlMood = .idle
    private var targetTypingGazeX: CGFloat = -0.68
    private var lastBlinkTrigger: Int = 0

    private var curGazeX: CGFloat = 0.0
    private var curGazeY: CGFloat = 0.0
    private var curHappy: CGFloat = 0.0
    private var blinkProgress: Double = -1.0
    private var nextAutoBlinkAt: TimeInterval = CACurrentMediaTime() + 3.6
    private var wingAccum: Double = 0.0
    private var lastTickTime: TimeInterval = CACurrentMediaTime()
    private var renderTimer: Timer?
    private var currentTimerInterval: TimeInterval = 0.0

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

    override func hitTest(_ point: NSPoint) -> NSView? {
        nil
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window != nil {
            ensureTimer(interval: 1.0 / 30.0)
            renderCurrentComposite()
        } else {
            renderTimer?.invalidate()
            renderTimer = nil
            currentTimerInterval = 0.0
        }
    }

    func configure(
        baseURL: URL?,
        mood: OwlMood = .idle,
        typingGazeX: CGFloat = 0.0,
        blinkTrigger: Int = 0
    ) {
        if baseURL != self.baseURL {
            self.baseURL = baseURL
            self.baseFrames = Self.loadFrames(from: baseURL)
        }
        let moodChanged = (mood != self.mood)
        self.mood = mood
        self.targetTypingGazeX = typingGazeX

        if blinkTrigger != self.lastBlinkTrigger {
            self.lastBlinkTrigger = blinkTrigger
            self.blinkProgress = 0.0
        } else if moodChanged && (mood == .typing || mood == .attentive) && self.blinkProgress < 0 {
            self.blinkProgress = 0.0
        }

        if window != nil {
            ensureTimer(interval: 1.0 / 60.0)
            tick()
        } else if !baseFrames.isEmpty {
            renderCurrentComposite()
        }
    }

    private static func loadFrames(from url: URL?) -> [CGImage] {
        guard let u = url, let src = CGImageSourceCreateWithURL(u as CFURL, nil) else { return [] }
        let count = CGImageSourceGetCount(src)
        return (0..<count).compactMap { CGImageSourceCreateImageAtIndex(src, $0, nil) }
    }

    private func ensureTimer(interval: TimeInterval) {
        guard abs(currentTimerInterval - interval) > 0.002 || renderTimer == nil else { return }
        renderTimer?.invalidate()
        currentTimerInterval = interval
        lastTickTime = CACurrentMediaTime()
        let t = Timer(timeInterval: interval, repeats: true) { [weak self] _ in
            self?.tick()
        }
        RunLoop.main.add(t, forMode: .common)
        renderTimer = t
    }

    private func tick() {
        guard !baseFrames.isEmpty else { return }
        let now = CACurrentMediaTime()
        let dt = min(0.08, max(0.004, now - lastTickTime))
        lastTickTime = now

        let goalX: CGFloat
        let goalY: CGFloat
        let goalHappy: CGFloat
        let showSparkles: Bool
        let warmSparkles: Bool
        let advanceWings: Bool

        switch mood {
        case .idle:
            goalX = 0.0
            goalY = 0.0
            goalHappy = 0.0
            showSparkles = false
            warmSparkles = false
            advanceWings = true
        case .typing:
            goalX = targetTypingGazeX
            goalY = 0.68
            goalHappy = 0.0
            showSparkles = false
            warmSparkles = false
            advanceWings = false
        case .attentive:
            goalX = CGFloat(0.18 * sin(now * 2.2))
            goalY = 0.30
            goalHappy = 0.0
            showSparkles = false
            warmSparkles = false
            advanceWings = false
        case .thinking:
            goalX = CGFloat(0.46 * sin(now * 2.3))
            goalY = -0.40
            goalHappy = 0.0
            showSparkles = true
            warmSparkles = false
            advanceWings = true
        case .happy:
            goalX = 0.0
            goalY = 0.0
            goalHappy = 1.0
            showSparkles = true
            warmSparkles = true
            advanceWings = true
        }

        curGazeX += (goalX - curGazeX) * CGFloat(min(1.0, dt * 16.0))
        curGazeY += (goalY - curGazeY) * CGFloat(min(1.0, dt * 14.0))
        curHappy += (goalHappy - curHappy) * CGFloat(min(1.0, dt * 12.0))

        if blinkProgress >= 0.0 {
            blinkProgress += dt / 0.16
            if blinkProgress >= 1.0 {
                blinkProgress = -1.0
                nextAutoBlinkAt = now + Double.random(in: 3.8...5.8)
            }
        } else if now >= nextAutoBlinkAt && curHappy < 0.25 {
            blinkProgress = 0.0
        }

        if advanceWings {
            wingAccum = (wingAccum + dt * 14.5).truncatingRemainder(dividingBy: Double(baseFrames.count))
        } else {
            wingAccum = 0.0
        }

        renderCurrentComposite(now: now, showSparkles: showSparkles, warmSparkles: warmSparkles)

        let needsFastTick = abs(goalX - curGazeX) > 0.006
            || abs(goalY - curGazeY) > 0.006
            || abs(goalHappy - curHappy) > 0.01
            || blinkProgress >= 0.0
            || showSparkles
            || mood == .attentive
        ensureTimer(interval: needsFastTick ? (1.0 / 60.0) : (advanceWings ? (1.0 / 15.0) : (1.0 / 8.0)))
    }

    private func renderCurrentComposite(
        now: TimeInterval = CACurrentMediaTime(),
        showSparkles: Bool = false,
        warmSparkles: Bool = false
    ) {
        guard !baseFrames.isEmpty else { return }
        let idx = min(baseFrames.count - 1, max(0, Int(wingAccum)))
        let baseImg = baseFrames[idx]
        let w = baseImg.width
        let h = baseImg.height
        guard w > 0, h > 0,
              let ctx = CGContext(
                  data: nil,
                  width: w,
                  height: h,
                  bitsPerComponent: 8,
                  bytesPerRow: 0,
                  space: CGColorSpaceCreateDeviceRGB(),
                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
              ) else {
            layer?.contents = baseImg
            return
        }

        ctx.interpolationQuality = .high
        ctx.draw(baseImg, in: CGRect(x: 0, y: 0, width: w, height: h))

        let phase = Double(idx) / Double(max(1, baseFrames.count))
        let bakedHoverY = (idx == 0) ? CGFloat(0.0) : CGFloat(-1.4 * sin(phase * 2.0 * .pi))
        let blinkVal: CGFloat = blinkProgress >= 0.0
            ? CGFloat(sin(min(1.0, max(0.0, blinkProgress)) * .pi))
            : 0.0

        ctx.saveGState()
        ctx.translateBy(x: 0, y: CGFloat(h))
        ctx.scaleBy(x: 1.0, y: -1.0)
        Self.drawOwlEyes(
            in: ctx,
            leftCenter: CGPoint(x: 133.2, y: 121.4 + bakedHoverY),
            rightCenter: CGPoint(x: 187.2, y: 121.8 + bakedHoverY),
            radius: 17.1,
            gazeX: curGazeX,
            gazeY: curGazeY,
            blink: blinkVal,
            happy: curHappy
        )
        if showSparkles {
            let sp = now * 0.95
            let a1 = CGFloat(0.35 + 0.65 * (0.5 + 0.5 * sin(sp * 2.0 * .pi)))
            let a2 = CGFloat(0.35 + 0.65 * (0.5 + 0.5 * sin((sp + 0.35) * 2.0 * .pi)))
            let a3 = CGFloat(0.30 + 0.65 * (0.5 + 0.5 * sin((sp + 0.68) * 2.0 * .pi)))
            Self.drawSparkle(in: ctx, center: CGPoint(x: 78, y: 58 + bakedHoverY * 0.5), size: 9.0 + 3.5 * a1, alpha: a1, warm: warmSparkles)
            Self.drawSparkle(in: ctx, center: CGPoint(x: 242, y: 54 + bakedHoverY * 0.5), size: 10.0 + 4.0 * a2, alpha: a2, warm: warmSparkles)
            Self.drawSparkle(in: ctx, center: CGPoint(x: 160, y: 36 + bakedHoverY * 0.5), size: 7.0 + 3.0 * a3, alpha: a3, warm: true)
        }
        ctx.restoreGState()

        if let out = ctx.makeImage() {
            layer?.contents = out
        }
    }

    private static func drawSparkle(in ctx: CGContext, center: CGPoint, size: CGFloat, alpha: CGFloat, warm: Bool) {
        guard alpha > 0.02, size > 0.5 else { return }
        ctx.saveGState()
        let glowR = size * 1.65
        let cs = CGColorSpaceCreateDeviceRGB()
        let glowColor = warm
            ? CGColor(red: 1.0, green: 0.92, blue: 0.65, alpha: alpha * 0.42)
            : CGColor(red: 0.72, green: 0.80, blue: 1.0, alpha: alpha * 0.45)
        if let grad = CGGradient(
            colorsSpace: cs,
            colors: [glowColor, CGColor(red: 1, green: 1, blue: 1, alpha: 0)] as CFArray,
            locations: [0.0, 1.0]
        ) {
            ctx.drawRadialGradient(grad, startCenter: center, startRadius: 0, endCenter: center, endRadius: glowR, options: [])
        }

        let path = CGMutablePath()
        let inner = size * 0.24
        path.move(to: CGPoint(x: center.x, y: center.y - size))
        path.addQuadCurve(to: CGPoint(x: center.x + size, y: center.y), control: CGPoint(x: center.x + inner, y: center.y - inner))
        path.addQuadCurve(to: CGPoint(x: center.x, y: center.y + size), control: CGPoint(x: center.x + inner, y: center.y + inner))
        path.addQuadCurve(to: CGPoint(x: center.x - size, y: center.y), control: CGPoint(x: center.x - inner, y: center.y + inner))
        path.addQuadCurve(to: CGPoint(x: center.x, y: center.y - size), control: CGPoint(x: center.x - inner, y: center.y - inner))
        path.closeSubpath()
        ctx.addPath(path)
        ctx.setFillColor(CGColor(red: 1.0, green: 0.99, blue: 0.94, alpha: alpha))
        ctx.fillPath()
        ctx.restoreGState()
    }

    private static func drawOwlEyes(
        in ctx: CGContext,
        leftCenter: CGPoint,
        rightCenter: CGPoint,
        radius: CGFloat,
        gazeX: CGFloat,
        gazeY: CGFloat,
        blink: CGFloat,
        happy: CGFloat
    ) {
        let colorSpace = CGColorSpaceCreateDeviceRGB()
        ctx.saveGState()
        ctx.setShouldAntialias(true)
        ctx.setAllowsAntialiasing(true)

        for (eyeIndex, center) in [leftCenter, rightCenter].enumerated() {
            let r = radius
            let eyeRect = CGRect(x: center.x - r, y: center.y - r, width: r * 2, height: r * 2)

            let collarRect = eyeRect.insetBy(dx: -1.8, dy: -1.8)
            ctx.saveGState()
            ctx.addEllipse(in: collarRect)
            ctx.setFillColor(CGColor(red: 0.86, green: 0.77, blue: 0.62, alpha: 0.95))
            ctx.fillPath()
            ctx.restoreGState()

            let recessRect = eyeRect.insetBy(dx: -0.7, dy: -0.7)
            ctx.saveGState()
            ctx.addEllipse(in: recessRect)
            ctx.setFillColor(CGColor(red: 0.36, green: 0.23, blue: 0.14, alpha: 0.68))
            ctx.fillPath()
            ctx.restoreGState()

            if happy > 0.55 {
                ctx.saveGState()
                ctx.addEllipse(in: eyeRect)
                ctx.clip()
                let lidColors = [
                    CGColor(red: 0.96, green: 0.90, blue: 0.78, alpha: 1.0),
                    CGColor(red: 0.89, green: 0.80, blue: 0.65, alpha: 1.0),
                    CGColor(red: 0.80, green: 0.69, blue: 0.53, alpha: 1.0),
                ] as CFArray
                if let lidGrad = CGGradient(colorsSpace: colorSpace, colors: lidColors, locations: [0.0, 0.74, 1.0]) {
                    ctx.drawRadialGradient(
                        lidGrad,
                        startCenter: CGPoint(x: center.x, y: center.y - r * 0.25),
                        startRadius: 0,
                        endCenter: center,
                        endRadius: r * 1.05,
                        options: [.drawsAfterEndLocation]
                    )
                }
                ctx.setFillColor(CGColor(red: 0.95, green: 0.66, blue: 0.60, alpha: 0.30))
                ctx.fillEllipse(in: CGRect(x: center.x - r * 0.72, y: center.y + r * 0.12, width: r * 1.44, height: r * 0.70))

                let path = CGMutablePath()
                let arcW = r * 0.60
                let arcY = center.y + r * 0.15
                path.move(to: CGPoint(x: center.x - arcW, y: arcY))
                path.addQuadCurve(
                    to: CGPoint(x: center.x + arcW, y: arcY),
                    control: CGPoint(x: center.x, y: center.y - r * 0.56)
                )
                ctx.addPath(path)
                ctx.setStrokeColor(CGColor(red: 0.22, green: 0.12, blue: 0.07, alpha: 0.96))
                ctx.setLineWidth(3.3)
                ctx.setLineCap(.round)
                ctx.strokePath()
                ctx.restoreGState()
                continue
            }

            ctx.saveGState()
            ctx.addEllipse(in: eyeRect)
            ctx.clip()

            let scleraColors = [
                CGColor(red: 0.99, green: 0.98, blue: 0.95, alpha: 1.0),
                CGColor(red: 0.95, green: 0.92, blue: 0.86, alpha: 1.0),
                CGColor(red: 0.80, green: 0.74, blue: 0.65, alpha: 1.0),
            ] as CFArray
            if let scleraGrad = CGGradient(colorsSpace: colorSpace, colors: scleraColors, locations: [0.0, 0.76, 1.0]) {
                ctx.drawRadialGradient(
                    scleraGrad,
                    startCenter: CGPoint(x: center.x + gazeX * 2.0, y: center.y + gazeY * 2.0),
                    startRadius: r * 0.1,
                    endCenter: center,
                    endRadius: r,
                    options: [.drawsAfterEndLocation]
                )
            }

            let maxShiftX = r * 0.34
            let maxShiftY = r * 0.30
            let convergence: CGFloat = (gazeY > 0.15) ? (eyeIndex == 0 ? 0.8 : -0.8) : 0.0
            let irisCenter = CGPoint(
                x: center.x + gazeX * maxShiftX + convergence,
                y: center.y + gazeY * maxShiftY
            )
            let irisR = r * 0.74
            let irisRect = CGRect(x: irisCenter.x - irisR, y: irisCenter.y - irisR, width: irisR * 2, height: irisR * 2)

            ctx.setFillColor(CGColor(red: 0.16, green: 0.08, blue: 0.04, alpha: 1.0))
            ctx.fillEllipse(in: irisRect)

            ctx.saveGState()
            ctx.addEllipse(in: irisRect.insetBy(dx: 1.1, dy: 1.1))
            ctx.clip()
            let irisColors = [
                CGColor(red: 0.64, green: 0.38, blue: 0.17, alpha: 1.0),
                CGColor(red: 0.39, green: 0.21, blue: 0.09, alpha: 1.0),
                CGColor(red: 0.20, green: 0.10, blue: 0.05, alpha: 1.0),
            ] as CFArray
            if let irisGrad = CGGradient(colorsSpace: colorSpace, colors: irisColors, locations: [0.0, 0.56, 1.0]) {
                ctx.drawRadialGradient(
                    irisGrad,
                    startCenter: CGPoint(x: irisCenter.x - gazeX * 1.2, y: irisCenter.y + irisR * 0.40),
                    startRadius: irisR * 0.05,
                    endCenter: irisCenter,
                    endRadius: irisR,
                    options: [.drawsAfterEndLocation]
                )
            }
            ctx.restoreGState()

            let pupilCenter = CGPoint(
                x: irisCenter.x + gazeX * (r * 0.07),
                y: irisCenter.y + gazeY * (r * 0.07)
            )
            let pupilR = irisR * 0.58
            ctx.setFillColor(CGColor(red: 0.05, green: 0.03, blue: 0.05, alpha: 1.0))
            ctx.fillEllipse(in: CGRect(x: pupilCenter.x - pupilR, y: pupilCenter.y - pupilR, width: pupilR * 2, height: pupilR * 2))

            let hl1Center = CGPoint(
                x: irisCenter.x + irisR * 0.30 + gazeX * 0.9,
                y: irisCenter.y - irisR * 0.30 + gazeY * 0.6
            )
            let hl1R = r * 0.195
            ctx.setFillColor(CGColor(red: 1.0, green: 1.0, blue: 1.0, alpha: 0.97))
            ctx.fillEllipse(in: CGRect(x: hl1Center.x - hl1R, y: hl1Center.y - hl1R, width: hl1R * 2, height: hl1R * 2))

            let hl2Center = CGPoint(
                x: irisCenter.x - irisR * 0.30 + gazeX * 0.5,
                y: irisCenter.y + irisR * 0.32 + gazeY * 0.4
            )
            let hl2R = r * 0.085
            ctx.setFillColor(CGColor(red: 1.0, green: 0.98, blue: 0.95, alpha: 0.74))
            ctx.fillEllipse(in: CGRect(x: hl2Center.x - hl2R, y: hl2Center.y - hl2R, width: hl2R * 2, height: hl2R * 2))

            let shadowColors = [
                CGColor(red: 0.18, green: 0.10, blue: 0.05, alpha: 0.32),
                CGColor(red: 0.18, green: 0.10, blue: 0.05, alpha: 0.0),
            ] as CFArray
            if let shadowGrad = CGGradient(colorsSpace: colorSpace, colors: shadowColors, locations: [0.0, 1.0]) {
                ctx.drawLinearGradient(
                    shadowGrad,
                    start: CGPoint(x: center.x, y: center.y - r),
                    end: CGPoint(x: center.x, y: center.y - r * 0.45),
                    options: []
                )
            }

            if blink > 0.02 {
                let lidBottomY = (center.y - r) + (r * 2.06) * min(1.0, blink)
                let curveDip: CGFloat = r * 0.16 * sin(min(1.0, blink) * .pi * 0.5)

                let lidPath = CGMutablePath()
                lidPath.move(to: CGPoint(x: center.x - r * 1.15, y: center.y - r * 1.15))
                lidPath.addLine(to: CGPoint(x: center.x + r * 1.15, y: center.y - r * 1.15))
                lidPath.addLine(to: CGPoint(x: center.x + r * 1.15, y: lidBottomY))
                lidPath.addQuadCurve(
                    to: CGPoint(x: center.x - r * 1.15, y: lidBottomY),
                    control: CGPoint(x: center.x, y: lidBottomY + curveDip)
                )
                lidPath.closeSubpath()

                ctx.saveGState()
                ctx.addPath(lidPath)
                ctx.clip()
                let lidColors = [
                    CGColor(red: 0.95, green: 0.89, blue: 0.76, alpha: 1.0),
                    CGColor(red: 0.86, green: 0.77, blue: 0.62, alpha: 1.0),
                ] as CFArray
                if let lidGrad = CGGradient(colorsSpace: colorSpace, colors: lidColors, locations: [0.0, 1.0]) {
                    ctx.drawLinearGradient(
                        lidGrad,
                        start: CGPoint(x: center.x, y: center.y - r),
                        end: CGPoint(x: center.x, y: center.y + r),
                        options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
                    )
                }
                ctx.restoreGState()

                let lashPath = CGMutablePath()
                lashPath.move(to: CGPoint(x: center.x - r * 0.96, y: lidBottomY))
                lashPath.addQuadCurve(
                    to: CGPoint(x: center.x + r * 0.96, y: lidBottomY),
                    control: CGPoint(x: center.x, y: lidBottomY + curveDip)
                )
                ctx.addPath(lashPath)
                ctx.setStrokeColor(CGColor(red: 0.25, green: 0.14, blue: 0.08, alpha: 0.86))
                ctx.setLineWidth(2.1)
                ctx.setLineCap(.round)
                ctx.strokePath()
            }

            ctx.addEllipse(in: eyeRect.insetBy(dx: 0.35, dy: 0.35))
            ctx.setStrokeColor(CGColor(red: 0.26, green: 0.16, blue: 0.09, alpha: 0.48))
            ctx.setLineWidth(1.0)
            ctx.strokePath()

            ctx.restoreGState()
        }
        ctx.restoreGState()
    }

    deinit {
        renderTimer?.invalidate()
    }
}

struct AnimatedCompanionSprite: NSViewRepresentable {
    let baseURL: URL?
    let mood: OwlMood
    let typingGazeX: CGFloat
    let blinkTrigger: Int

    func makeNSView(context: Context) -> CGAnimatedImageNSView {
        let view = CGAnimatedImageNSView()
        view.configure(baseURL: baseURL, mood: mood, typingGazeX: typingGazeX, blinkTrigger: blinkTrigger)
        return view
    }

    func updateNSView(_ nsView: CGAnimatedImageNSView, context: Context) {
        nsView.configure(baseURL: baseURL, mood: mood, typingGazeX: typingGazeX, blinkTrigger: blinkTrigger)
    }
}

// MARK: - SwiftUI Floating Owl + Dark Glass Capsule UI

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

struct PromptInputRow: View {
    @ObservedObject var viewModel: CompanionViewModel

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if !viewModel.clipboardPreview.isEmpty {
                HStack(spacing: 6) {
                    Image(
                        systemName: viewModel.clipboardBadge == "Screenshot"
                            ? "photo"
                            : (viewModel.clipboardBadge == "File" ? "doc.fill" : "doc.on.clipboard")
                    )
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(Color(red: 0.64, green: 0.76, blue: 1.0))

                    Text(viewModel.clipboardPreview)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(Color.white.opacity(0.72))
                        .lineLimit(1)
                        .truncationMode(.tail)

                    Spacer(minLength: 4)

                    if viewModel.canMuteCopiedApp && !viewModel.copiedSourceApp.isEmpty {
                        Button(action: {
                            viewModel.muteApp(viewModel.copiedSourceApp)
                        }) {
                            Image(systemName: "bell.slash")
                                .font(.system(size: 10, weight: .semibold))
                                .foregroundStyle(Color.white.opacity(0.48))
                                .frame(width: 18, height: 18)
                        }
                        .buttonStyle(.plain)
                        .help("Mute Tori in \(viewModel.copiedSourceApp)")
                    }
                }
                .padding(.horizontal, 3)
            }

            HStack(spacing: 7) {
                Button(action: {
                    viewModel.toggleVoiceDictation()
                }) {
                    Image(systemName: viewModel.isListeningVoice ? "waveform" : "mic.fill")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(
                            viewModel.isListeningVoice
                                ? Color(red: 1.0, green: 0.42, blue: 0.48)
                                : Color.white.opacity(0.78)
                        )
                        .frame(width: 24, height: 24)
                }
                .buttonStyle(.plain)
                .help("Voice input")

                PromptNSTextField(
                    text: $viewModel.promptText,
                    focusTrigger: viewModel.promptFocusTrigger,
                    placeholder: viewModel.promptPlaceholder,
                    autoFocusOnMount: viewModel.promptAutoFocus,
                    onFocus: { viewModel.notePromptFocused() },
                    onKeystroke: { viewModel.noteKeystroke() },
                    onSubmit: { viewModel.submitPrompt() },
                    onCancel: { viewModel.closePrompt() }
                )
                .frame(height: 22)

                let hasTyped = !viewModel.promptText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty

                if hasTyped {
                    Button(action: { viewModel.submitPrompt() }) {
                        Image(systemName: "arrow.up.circle.fill")
                            .font(.system(size: 19, weight: .semibold))
                            .foregroundStyle(Color.white)
                    }
                    .buttonStyle(.plain)
                    .help("Send (Enter)")
                }

                Button(action: { viewModel.closePrompt() }) {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(Color.white.opacity(0.55))
                        .frame(width: 20, height: 20)
                }
                .buttonStyle(.plain)
                .help("Close (Esc)")
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 5)
            .background(
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .fill(Color.black.opacity(0.36))
                    .overlay(
                        RoundedRectangle(cornerRadius: 11, style: .continuous)
                            .strokeBorder(Color.white.opacity(0.20), lineWidth: 1.0)
                    )
            )
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 9)
        .frame(width: 336)
        .onHover { hovering in
            if hovering {
                viewModel.cancelAutoCollapse()
            }
        }
    }
}

// MARK: - Dedicated Floating Markdown Reader View & Window Drag/Resize Helpers

final class WindowDragHandleNSView: NSView {
    var onDoubleClick: (() -> Void)?

    override var mouseDownCanMoveWindow: Bool { true }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        true
    }

    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 {
            onDoubleClick?()
            return
        }
        window?.makeKeyAndOrderFront(nil)
        window?.performDrag(with: event)
    }
}

struct WindowDragHandle: NSViewRepresentable {
    var onDoubleClick: (() -> Void)? = nil

    func makeNSView(context: Context) -> WindowDragHandleNSView {
        let v = WindowDragHandleNSView()
        v.onDoubleClick = onDoubleClick
        return v
    }

    func updateNSView(_ nsView: WindowDragHandleNSView, context: Context) {
        nsView.onDoubleClick = onDoubleClick
    }
}

final class WindowResizeGripNSView: NSView {
    var onUserResize: (() -> Void)? = nil
    private var startMouse: NSPoint = .zero
    private var startFrame: NSRect = .zero

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        true
    }

    override func resetCursorRects() {
        addCursorRect(bounds, cursor: .crosshair)
    }

    override func mouseDown(with event: NSEvent) {
        guard let win = window else { return }
        startMouse = NSEvent.mouseLocation
        startFrame = win.frame
        win.makeKeyAndOrderFront(nil)
    }

    override func mouseDragged(with event: NSEvent) {
        guard let win = window else { return }
        let cur = NSEvent.mouseLocation
        let dx = cur.x - startMouse.x
        let dy = cur.y - startMouse.y
        let newWidth = min(max(startFrame.width + dx, win.minSize.width), win.maxSize.width)
        let newHeight = min(max(startFrame.height - dy, win.minSize.height), win.maxSize.height)
        let newOriginY = startFrame.maxY - newHeight
        let candidate = NSRect(
            x: startFrame.origin.x,
            y: newOriginY,
            width: newWidth,
            height: newHeight
        )
        if let readerPanel = win as? OutputReaderPanel {
            win.setFrame(readerPanel.clampedFrame(candidate), display: true)
        } else {
            win.setFrame(candidate, display: true)
        }
        onUserResize?()
    }
}

struct WindowResizeGrip: NSViewRepresentable {
    var onUserResize: (() -> Void)? = nil

    func makeNSView(context: Context) -> WindowResizeGripNSView {
        let v = WindowResizeGripNSView()
        v.onUserResize = onUserResize
        return v
    }

    func updateNSView(_ nsView: WindowResizeGripNSView, context: Context) {
        nsView.onUserResize = onUserResize
    }
}

struct MarkdownCodeBlockView: View {
    @ObservedObject var viewModel: CompanionViewModel
    let blockID: Int
    let language: String
    let code: String

    var body: some View {
        let isCopied = viewModel.copiedCodeBlockID == blockID
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Text(language.isEmpty ? "code" : language)
                    .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Color.white.opacity(0.48))

                Spacer(minLength: 4)

                Button(action: {
                    viewModel.copyCodeSnippet(code, blockID: blockID)
                }) {
                    Text(isCopied ? "Copied" : "Copy")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(Color.white.opacity(0.84))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 2.5)
                        .background(Capsule().fill(Color.white.opacity(0.11)))
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 6)
            .background(Color.white.opacity(0.04))

            ScrollView(.horizontal, showsIndicators: true) {
                Text(code)
                    .font(.system(size: 12.2, weight: .regular, design: .monospaced))
                    .foregroundStyle(Color(red: 0.90, green: 0.93, blue: 0.99))
                    .lineSpacing(3.0)
                    .textSelection(.enabled)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 10)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color.black.opacity(0.42))
        )
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(Color.white.opacity(0.11), lineWidth: 1.0)
        )
    }
}

struct MarkdownTableView: View {
    let headers: [String]
    let alignments: [HorizontalAlignment]
    let rows: [[String]]

    private func textAlignment(for index: Int) -> TextAlignment {
        guard index < alignments.count else { return .leading }
        switch alignments[index] {
        case .center:
            return .center
        case .trailing:
            return .trailing
        default:
            return .leading
        }
    }

    private func frameAlignment(for index: Int) -> Alignment {
        guard index < alignments.count else { return .leading }
        switch alignments[index] {
        case .center:
            return .center
        case .trailing:
            return .trailing
        default:
            return .leading
        }
    }

    var body: some View {
        ScrollView(.horizontal, showsIndicators: true) {
            Grid(alignment: .topLeading, horizontalSpacing: 0, verticalSpacing: 0) {
                GridRow {
                    ForEach(Array(headers.enumerated()), id: \.offset) { colIdx, header in
                        Text(styledInlineMarkdown(header, baseFontSize: 12.2))
                            .font(.system(size: 12.2, weight: .semibold))
                            .foregroundStyle(Color.white.opacity(0.96))
                            .multilineTextAlignment(textAlignment(for: colIdx))
                            .frame(minWidth: 74, maxWidth: 260, alignment: frameAlignment(for: colIdx))
                            .padding(.horizontal, 11)
                            .padding(.vertical, 7.5)
                    }
                }
                .background(Color.white.opacity(0.07))

                ForEach(Array(rows.enumerated()), id: \.offset) { rowIdx, row in
                    Rectangle()
                        .fill(Color.white.opacity(0.10))
                        .frame(height: 1)
                        .gridCellUnsizedAxes(.horizontal)

                    GridRow {
                        ForEach(Array(row.enumerated()), id: \.offset) { colIdx, cell in
                            Text(styledInlineMarkdown(cell, baseFontSize: 12.4))
                                .font(.system(size: 12.4, weight: .regular))
                                .foregroundStyle(Color.white.opacity(0.90))
                                .lineSpacing(2.5)
                                .multilineTextAlignment(textAlignment(for: colIdx))
                                .frame(minWidth: 74, maxWidth: 260, alignment: frameAlignment(for: colIdx))
                                .padding(.horizontal, 11)
                                .padding(.vertical, 6.5)
                        }
                    }
                    .background(rowIdx % 2 == 1 ? Color.white.opacity(0.025) : Color.clear)
                }
            }
        }
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color.black.opacity(0.36))
        )
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(Color.white.opacity(0.13), lineWidth: 1.0)
        )
    }
}

struct MarkdownDocumentView: View {
    @ObservedObject var viewModel: CompanionViewModel
    let markdown: String

    var body: some View {
        let blocks = parseMarkdownBlocks(markdown)
        VStack(alignment: .leading, spacing: 10) {
            ForEach(blocks) { block in
                switch block {
                case .heading(_, let level, let text):
                    let fontSize: CGFloat = level == 1 ? 16.0 : (level == 2 ? 14.8 : 13.6)
                    let weight: Font.Weight = level <= 2 ? .bold : .semibold
                    Text(styledInlineMarkdown(text, baseFontSize: fontSize))
                        .font(.system(size: fontSize, weight: weight))
                        .foregroundStyle(Color.white.opacity(0.97))
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.top, level <= 2 ? 4 : 2)

                case .paragraph(_, let text):
                    Text(styledInlineMarkdown(text, baseFontSize: 13.4))
                        .font(.system(size: 13.4, weight: .regular))
                        .foregroundStyle(Color.white.opacity(0.92))
                        .lineSpacing(4.0)
                        .fixedSize(horizontal: false, vertical: true)

                case .bulletItem(_, let indent, let text):
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text("•")
                            .font(.system(size: 13.4, weight: .bold))
                            .foregroundStyle(Color(red: 0.62, green: 0.74, blue: 1.0))
                        Text(styledInlineMarkdown(text, baseFontSize: 13.4))
                            .font(.system(size: 13.4, weight: .regular))
                            .foregroundStyle(Color.white.opacity(0.92))
                            .lineSpacing(3.5)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.leading, CGFloat(indent) * 14 + 2)

                case .numberedItem(_, let indent, let marker, let text):
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(marker)
                            .font(.system(size: 12.6, weight: .semibold, design: .monospaced))
                            .foregroundStyle(Color(red: 0.66, green: 0.77, blue: 1.0))
                            .frame(minWidth: 20, alignment: .trailing)
                        Text(styledInlineMarkdown(text, baseFontSize: 13.4))
                            .font(.system(size: 13.4, weight: .regular))
                            .foregroundStyle(Color.white.opacity(0.92))
                            .lineSpacing(3.5)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.leading, CGFloat(indent) * 14)

                case .quote(_, let text):
                    HStack(alignment: .top, spacing: 10) {
                        RoundedRectangle(cornerRadius: 1.5)
                            .fill(Color(red: 0.54, green: 0.66, blue: 1.0).opacity(0.68))
                            .frame(width: 3)
                        Text(styledInlineMarkdown(text, baseFontSize: 13.0))
                            .font(.system(size: 13.0, weight: .regular))
                            .foregroundStyle(Color.white.opacity(0.78))
                            .lineSpacing(3.5)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.vertical, 2)

                case .codeBlock(let blockID, let language, let code):
                    MarkdownCodeBlockView(
                        viewModel: viewModel,
                        blockID: blockID,
                        language: language,
                        code: code
                    )

                case .table(_, let headers, let alignments, let rows):
                    MarkdownTableView(
                        headers: headers,
                        alignments: alignments,
                        rows: rows
                    )

                case .divider:
                    Rectangle()
                        .fill(Color.white.opacity(0.12))
                        .frame(height: 1)
                        .padding(.vertical, 4)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .textSelection(.enabled)
        .environment(\.openURL, OpenURLAction { url in
            NSWorkspace.shared.open(url)
            return .handled
        })
    }
}

struct OutputReaderView: View {
    @ObservedObject var viewModel: CompanionViewModel

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 18, style: .continuous)
        Group {
            if let info = viewModel.activeOutput {
                VStack(alignment: .leading, spacing: 0) {
                    headerBar(for: info)
                        .padding(.bottom, 8)

                    Rectangle()
                        .fill(Color.white.opacity(0.08))
                        .frame(height: 1)

                    if info.hasReaderStatusBanner {
                        HStack(spacing: 6) {
                            Image(systemName: "paperplane.fill")
                                .font(.system(size: 10.5, weight: .semibold))
                                .foregroundStyle(Color(red: 0.56, green: 0.82, blue: 1.0))
                            Text(info.subtitle)
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(Color.white.opacity(0.84))
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Spacer(minLength: 0)
                        }
                        .frame(height: 24)
                        .padding(.top, 5)
                    }

                    readerBody(for: info)

                    followUpBar(for: info)
                        .padding(.top, 6)
                }
                .padding(.horizontal, 14)
                .padding(.top, 11)
                .padding(.bottom, 11)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(
                    ZStack {
                        FrostedCapsuleGlass()
                        Color(red: 0.125, green: 0.122, blue: 0.180).opacity(0.88)
                        LinearGradient(
                            colors: [Color.white.opacity(0.065), Color.clear],
                            startPoint: .top,
                            endPoint: .center
                        )
                    }
                    .clipShape(shape)
                )
                .clipShape(shape)
                .overlay(
                    ActiveCapsuleBorder(
                        isActive: viewModel.isRefiningOutput || viewModel.isStreamingOutput,
                        cornerRadius: 18
                    )
                )
                .overlay(alignment: .bottomTrailing) {
                    ZStack(alignment: .bottomTrailing) {
                        Image(systemName: "line.3.crossed.swirl.circle")
                            .opacity(0)
                        Path { path in
                            path.move(to: CGPoint(x: 5, y: 11))
                            path.addLine(to: CGPoint(x: 11, y: 5))
                            path.move(to: CGPoint(x: 8, y: 12))
                            path.addLine(to: CGPoint(x: 12, y: 8))
                        }
                        .stroke(Color.white.opacity(0.28), style: StrokeStyle(lineWidth: 1.2, lineCap: .round))
                        .frame(width: 15, height: 15)
                        .allowsHitTesting(false)

                        WindowResizeGrip(onUserResize: {
                            viewModel.markReaderManuallyResized()
                        })
                        .frame(width: 18, height: 18)
                    }
                    .padding(3)
                }
                .shadow(color: Color.black.opacity(0.45), radius: 18, x: 0, y: 10)
                .padding(8)
            } else {
                Color.clear
            }
        }
    }

    @ViewBuilder
    private func headerBar(for info: DoneResultItem) -> some View {
        HStack(spacing: 6) {
            HStack(spacing: 8) {
                Text(info.title)
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(
                        info.status == "error"
                            ? Color(red: 1.0, green: 0.52, blue: 0.52)
                            : Color.white.opacity(0.96)
                    )
                    .lineLimit(1)
                    .truncationMode(.tail)

                if viewModel.isRefiningOutput || viewModel.isStreamingOutput {
                    HStack(spacing: 5) {
                        ThinkingWaveformIcon()
                            .scaleEffect(0.75)
                        Text(viewModel.isStreamingOutput ? "Streaming…" : "Updating…")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(Color(red: 0.72, green: 0.80, blue: 1.0))
                    }
                }

                Spacer(minLength: 8)
            }
            .frame(height: 26)
            .contentShape(Rectangle())
            .overlay(
                WindowDragHandle(onDoubleClick: {
                    viewModel.toggleReaderZoom()
                })
            )

            if viewModel.isRefiningOutput || viewModel.isStreamingOutput {
                Button(action: { viewModel.cancelActiveRequest() }) {
                    HStack(spacing: 4) {
                        Image(systemName: "stop.fill")
                            .font(.system(size: 8.5, weight: .bold))
                        Text("Stop")
                            .font(.system(size: 11, weight: .semibold))
                    }
                    .foregroundStyle(Color(red: 1.0, green: 0.62, blue: 0.58))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Capsule().fill(Color(red: 1.0, green: 0.36, blue: 0.36).opacity(0.18)))
                }
                .buttonStyle(.plain)
                .help("Stop generating (Esc)")
            }

            if info.status == "copied_chat_reply" {
                Button(action: {
                    viewModel.insertResultIntoApp(info.body)
                }) {
                    Text("Insert")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(Color(red: 0.08, green: 0.09, blue: 0.14))
                        .padding(.horizontal, 10)
                        .padding(.vertical, 4)
                        .background(Capsule().fill(Color.white))
                }
                .buttonStyle(.plain)
                .help("Paste directly into your previous app")
            }

            Button(action: {
                viewModel.copyTextToClipboard(info.body)
            }) {
                Text(viewModel.copiedFeedback ? "Copied" : "Copy")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Color.white.opacity(0.92))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Capsule().fill(Color.white.opacity(0.14)))
            }
            .buttonStyle(.plain)
            .help("Copy full response")

            if info.canUndo {
                Button(action: { viewModel.triggerUndo() }) {
                    Text("Undo")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(Color.white.opacity(0.78))
                        .padding(.horizontal, 9)
                        .padding(.vertical, 4)
                        .background(Capsule().fill(Color.white.opacity(0.10)))
                }
                .buttonStyle(.plain)
            }

            Button(action: { viewModel.toggleReaderZoom() }) {
                Image(systemName: viewModel.isReaderWide
                    ? "arrow.down.right.and.arrow.up.left"
                    : "arrow.up.left.and.arrow.down.right")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(Color.white.opacity(0.62))
                    .frame(width: 24, height: 24)
                    .background(Circle().fill(Color.white.opacity(0.08)))
            }
            .buttonStyle(.plain)
            .help(viewModel.isReaderWide ? "Auto-fit window size" : "Expand window size")

            Button(action: { viewModel.minimizeReader() }) {
                Image(systemName: "minus")
                    .font(.system(size: 10.5, weight: .bold))
                    .foregroundStyle(Color.white.opacity(0.62))
                    .frame(width: 24, height: 24)
                    .background(Circle().fill(Color.white.opacity(0.08)))
            }
            .buttonStyle(.plain)
            .help("Minimize to Owl")

            Button(action: { viewModel.closeReader() }) {
                Image(systemName: "xmark")
                    .font(.system(size: 10.5, weight: .bold))
                    .foregroundStyle(Color.white.opacity(0.65))
                    .frame(width: 24, height: 24)
                    .background(Circle().fill(Color.white.opacity(0.08)))
            }
            .buttonStyle(.plain)
            .help("Close (Esc)")
        }
    }

    @ViewBuilder
    private func readerBody(for info: DoneResultItem) -> some View {
        ScrollViewReader { proxy in
            ScrollView(.vertical, showsIndicators: true) {
                VStack(alignment: .leading, spacing: 0) {
                    Color.clear
                        .frame(height: 0)
                        .id("reader-scroll-top")

                    MarkdownDocumentView(viewModel: viewModel, markdown: info.body)
                        .padding(.horizontal, 2)
                        .padding(.vertical, 10)
                        .background(
                            GeometryReader { geo in
                                Color.clear
                                    .onAppear {
                                        viewModel.reportMeasuredBodyHeight(geo.size.height, for: info.id)
                                    }
                                    .onChange(of: geo.size.height) { _, newHeight in
                                        viewModel.reportMeasuredBodyHeight(newHeight, for: info.id)
                                    }
                                    .onChange(of: info.id) { _, newID in
                                        viewModel.reportMeasuredBodyHeight(geo.size.height, for: newID)
                                    }
                            }
                        )
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .onChange(of: info.id) { _, _ in
                withAnimation(.easeOut(duration: 0.18)) {
                    proxy.scrollTo("reader-scroll-top", anchor: .top)
                }
            }
        }
    }

    @ViewBuilder
    private func followUpBar(for info: DoneResultItem) -> some View {
        HStack(spacing: 7) {
            Button(action: {
                viewModel.toggleRefineVoiceDictation()
            }) {
                Image(systemName: viewModel.isListeningRefineVoice ? "waveform" : "mic.fill")
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(
                        viewModel.isListeningRefineVoice
                            ? Color(red: 1.0, green: 0.42, blue: 0.48)
                            : Color.white.opacity(0.72)
                    )
                    .frame(width: 22, height: 22)
            }
            .buttonStyle(.plain)
            .help("Dictate follow-up")

            PromptNSTextField(
                text: $viewModel.refineText,
                focusTrigger: viewModel.refineFocusTrigger,
                placeholder: "Ask a follow-up…",
                autoFocusOnMount: false,
                onKeystroke: {},
                onSubmit: {
                    viewModel.submitRefinement(viewModel.refineText, previousOutput: info.body)
                },
                onCancel: {
                    if !viewModel.refineText.isEmpty {
                        viewModel.refineText = ""
                    } else {
                        viewModel.closeReader()
                    }
                }
            )
            .frame(height: 22)

            if !viewModel.refineText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                Button(action: {
                    viewModel.submitRefinement(viewModel.refineText, previousOutput: info.body)
                }) {
                    Image(systemName: "arrow.up.circle.fill")
                        .font(.system(size: 18, weight: .semibold))
                        .foregroundStyle(Color.white)
                }
                .buttonStyle(.plain)
                .help("Send follow-up (Enter)")
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .background(
            RoundedRectangle(cornerRadius: 11, style: .continuous)
                .fill(Color.black.opacity(0.34))
                .overlay(
                    RoundedRectangle(cornerRadius: 11, style: .continuous)
                        .strokeBorder(Color.white.opacity(0.16), lineWidth: 1.0)
                )
        )
    }
}

struct FloatingCompanionView: View {
    @ObservedObject var viewModel: CompanionViewModel
    let animations: CompanionAnimationSet

    var body: some View {
        VStack(alignment: .trailing, spacing: 6) {
            Spacer(minLength: 0)
                .allowsHitTesting(false)

            if viewModel.showOwl {
                Button(action: {
                    viewModel.togglePrompt()
                }) {
                    AnimatedCompanionSprite(
                        baseURL: animations.idle,
                        mood: viewModel.owlMood,
                        typingGazeX: viewModel.typingGazeX,
                        blinkTrigger: viewModel.blinkTrigger
                    )
                    .frame(width: 108, height: 108)
                    .allowsHitTesting(false)
                    .opacity(viewModel.isPaused && viewModel.owlMood == .idle ? 0.68 : 1.0)
                    .shadow(
                        color: owlGlowColor,
                        radius: viewModel.owlMood == .idle ? 9 : 14,
                        x: 0,
                        y: 5
                    )
                    .frame(width: 112, height: 112)
                    .contentShape(Circle())
                }
                .buttonStyle(.plain)
                .transition(.scale(scale: 0.75).combined(with: .opacity))
                .contextMenu { companionContextMenu }
                .padding(.trailing, 4)
            }

            if viewModel.mode != .idle || !viewModel.showOwl || viewModel.hasMinimizedOutput {
                glassCapsule
                    .contextMenu { companionContextMenu }
            }
        }
        .padding(.horizontal, 8)
        .padding(.bottom, 12)
        .frame(width: 372, height: 336, alignment: .bottomTrailing)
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
        case .nudge, .prompt, .thinking, .confirmCommand, .watchAlert, .done: return true
        }
    }

    private var capsuleCornerRadius: CGFloat {
        viewModel.isExpandedSurface ? 18 : 25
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
            if viewModel.hasMinimizedOutput {
                HStack(spacing: 4) {
                    if !viewModel.showOwl {
                        Button(action: { viewModel.openPrompt() }) {
                            Text("Ask")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(Color.white.opacity(0.88))
                                .padding(.horizontal, 11)
                                .frame(height: 30)
                        }
                        .buttonStyle(.plain)
                    }
                    Button(action: { viewModel.reopenReader() }) {
                        Text("Answer")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(Color.white.opacity(0.95))
                            .padding(.horizontal, 13)
                            .frame(height: 30)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help("Reopen minimized answer")
                }
                .padding(.horizontal, 2)
            } else {
                Button(action: { viewModel.openPrompt() }) {
                    Text("Ask")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(Color.white.opacity(0.92))
                        .frame(width: 54, height: 32)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }

        case .nudge, .prompt:
            PromptInputRow(viewModel: viewModel)

        case .thinking(let subtitle):
            HStack(spacing: 8) {
                ThinkingWaveformIcon()
                Text(subtitle)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(Color.white.opacity(0.90))
                    .lineLimit(1)

                Button(action: { viewModel.cancelActiveRequest() }) {
                    Image(systemName: "stop.fill")
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(Color(red: 1.0, green: 0.64, blue: 0.60))
                        .frame(width: 22, height: 22)
                        .background(Circle().fill(Color.white.opacity(0.12)))
                }
                .buttonStyle(.plain)
                .help("Stop request")
            }
            .padding(.horizontal, 13)
            .frame(height: 40)

        case .confirmCommand(let req):
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    Image(systemName: "terminal.fill")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(Color(red: 1.0, green: 0.78, blue: 0.36))
                    Text(req.title.isEmpty ? "Allow shell command?" : req.title)
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Color.white.opacity(0.96))
                        .lineLimit(1)
                    Spacer(minLength: 4)
                }

                Text(req.command)
                    .font(.system(size: 11.2, weight: .medium, design: .monospaced))
                    .foregroundStyle(Color(red: 0.78, green: 0.89, blue: 1.0))
                    .lineLimit(2)
                    .truncationMode(.middle)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 6)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color.black.opacity(0.36))
                            .overlay(
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .strokeBorder(Color.white.opacity(0.12), lineWidth: 1.0)
                            )
                    )

                HStack(spacing: 8) {
                    if !req.reasoning.isEmpty {
                        Text(req.reasoning)
                            .font(.system(size: 10.5, weight: .regular))
                            .foregroundStyle(Color.white.opacity(0.56))
                            .lineLimit(1)
                    }
                    Spacer(minLength: 4)
                    Button(action: { viewModel.respondCommandConfirmation(approved: false) }) {
                        Text("Cancel")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(Color.white.opacity(0.84))
                            .padding(.horizontal, 11)
                            .padding(.vertical, 5)
                            .background(Capsule().fill(Color.white.opacity(0.12)))
                    }
                    .buttonStyle(.plain)

                    Button(action: { viewModel.respondCommandConfirmation(approved: true) }) {
                        Text("Run")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(Color(red: 0.08, green: 0.09, blue: 0.14))
                            .padding(.horizontal, 13)
                            .padding(.vertical, 5)
                            .background(Capsule().fill(Color(red: 0.44, green: 0.89, blue: 0.66)))
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 13)
            .padding(.vertical, 11)
            .frame(width: 344)

        case .watchAlert(let alert):
            WatchAlertCapsuleView(alert: alert, viewModel: viewModel)

        case .done(let info):
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(info.title)
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(
                            info.status == "error"
                                ? Color(red: 1.0, green: 0.50, blue: 0.50)
                                : Color.white.opacity(0.96)
                        )
                        .lineLimit(1)
                    if !info.subtitle.isEmpty {
                        Text(info.subtitle)
                            .font(.system(size: 10.5, weight: .regular))
                            .foregroundStyle(Color.white.opacity(0.58))
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 4)

                if info.canUndo {
                    Button(action: { viewModel.triggerUndo() }) {
                        Text("Undo")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(Color.white.opacity(0.92))
                            .padding(.horizontal, 10)
                            .padding(.vertical, 4)
                            .background(Capsule().fill(Color.white.opacity(0.14)))
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 14)
            .frame(width: 280, height: 44)
        }
    }

    @ViewBuilder
    private var companionContextMenu: some View {
        if viewModel.hasMinimizedOutput {
            Button("Show Last Answer") {
                viewModel.reopenReader()
            }
            Divider()
        } else if viewModel.isReaderVisible {
            Button("Close Answer Window") {
                viewModel.closeReader()
            }
            Divider()
        }
        Button("Snip Screen Region") {
            viewModel.requestRegionSnip()
        }
        Divider()
        Button(viewModel.isPaused ? "Resume Tori" : "Pause Tori") {
            viewModel.togglePause()
        }
        if !viewModel.mutedApps.isEmpty {
            Menu("Muted Apps (\(viewModel.mutedApps.count))") {
                ForEach(viewModel.mutedApps, id: \.self) { appName in
                    Button("Unmute \(appName)") {
                        viewModel.unmuteApp(appName)
                    }
                }
                Divider()
                Button("Unmute All Apps") {
                    viewModel.unmuteAllApps()
                }
            }
        }
        Divider()
        Button("AI Model & API Key…") {
            viewModel.openAIConfig()
        }
        Button("Undo Last Action") {
            viewModel.triggerUndo()
        }
        Button(viewModel.showOwl ? "Hide Owl" : "Show Owl") {
            viewModel.toggleOwlVisibility()
        }
        Button(viewModel.launchAtLogin ? "✓ Launch at Login" : "Launch at Login") {
            viewModel.toggleLaunchAtLogin()
        }
        Divider()
        Button("Quit Tori") {
            viewModel.onQuitRequested?()
        }
    }
}

struct WatchAlertCapsuleView: View {
    let alert: PendingWatchAlert
    @ObservedObject var viewModel: CompanionViewModel

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: "brain.head.profile")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Color(red: 0.58, green: 0.74, blue: 1.0))
                Text("WATCH ALERT")
                    .font(.system(size: 9.5, weight: .bold))
                    .foregroundStyle(Color(red: 0.58, green: 0.74, blue: 1.0))
                    .tracking(0.6)
                Spacer(minLength: 4)
            }

            Text(alert.title)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(Color.white.opacity(0.96))
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)

            if !alert.summary.isEmpty {
                Text(alert.summary)
                    .font(.system(size: 11, weight: .regular))
                    .foregroundStyle(Color.white.opacity(0.74))
                    .lineLimit(3)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if !alert.evidenceUrls.isEmpty {
                HStack(spacing: 6) {
                    ForEach(alert.evidenceUrls.prefix(2), id: \.self) { urlString in
                        if let url = URL(string: urlString),
                           let scheme = url.scheme?.lowercased(),
                           scheme == "http" || scheme == "https" {
                            Button(action: {
                                NSWorkspace.shared.open(url)
                            }) {
                                HStack(spacing: 4) {
                                    Image(systemName: "link")
                                        .font(.system(size: 9, weight: .semibold))
                                    Text(url.host ?? urlString)
                                        .font(.system(size: 10, weight: .medium))
                                        .lineLimit(1)
                                }
                                .foregroundStyle(Color(red: 0.64, green: 0.80, blue: 1.0))
                                .padding(.horizontal, 7)
                                .padding(.vertical, 3)
                                .background(
                                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                                        .fill(Color.white.opacity(0.08))
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    Spacer(minLength: 0)
                }
            }

            VStack(spacing: 6) {
                HStack(spacing: 8) {
                    Button(action: { viewModel.respondWatchAlert(action: "confirm_goal", alert: alert) }) {
                        Text("Confirm Goal")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(Color(red: 0.08, green: 0.09, blue: 0.14))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 5)
                            .background(Capsule().fill(Color(red: 0.44, green: 0.89, blue: 0.66)))
                    }
                    .buttonStyle(.plain)

                    Button(action: { viewModel.respondWatchAlert(action: "draft_plan", alert: alert) }) {
                        Text("Draft Plan")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(Color.white.opacity(0.96))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 5)
                            .background(Capsule().fill(Color(red: 0.38, green: 0.52, blue: 0.96)))
                    }
                    .buttonStyle(.plain)
                }

                HStack(spacing: 8) {
                    Button(action: { viewModel.respondWatchAlert(action: "not_relevant", alert: alert) }) {
                        Text("Not Relevant")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(Color.white.opacity(0.76))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 4.5)
                            .background(Capsule().fill(Color.white.opacity(0.12)))
                    }
                    .buttonStyle(.plain)

                    Button(action: { viewModel.respondWatchAlert(action: "snooze_30d", alert: alert) }) {
                        Text("Snooze 30d")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(Color.white.opacity(0.76))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 4.5)
                            .background(Capsule().fill(Color.white.opacity(0.12)))
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .padding(.horizontal, 13)
        .padding(.vertical, 11)
        .frame(width: 344)
    }
}

// MARK: - macOS Permission Health & GitHub Release Update Helpers

struct PermissionStatusItem: Equatable, Identifiable {
    let id: String
    let label: String
    let detail: String
    let granted: Bool
    let settingsURL: String
}

func collectPermissionHealth(
    screenGranted: Bool = CGPreflightScreenCaptureAccess(),
    micGranted: Bool = (AVCaptureDevice.authorizationStatus(for: .audio) == .authorized),
    speechGranted: Bool = (SFSpeechRecognizer.authorizationStatus() == .authorized),
    accessibilityGranted: Bool = AXIsProcessTrusted()
) -> [PermissionStatusItem] {
    let voiceGranted = micGranted && speechGranted
    let voiceURL = micGranted
        ? "x-apple.systempreferences:com.apple.preference.security?Privacy_SpeechRecognition"
        : "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
    return [
        PermissionStatusItem(
            id: "screen",
            label: "Screen",
            detail: screenGranted ? "Screen Recording allowed" : "Allow Screen Recording for region snip & look",
            granted: screenGranted,
            settingsURL: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
        ),
        PermissionStatusItem(
            id: "voice",
            label: "Voice",
            detail: voiceGranted ? "Microphone & Speech ready" : "Allow Microphone & Speech dictation",
            granted: voiceGranted,
            settingsURL: voiceURL
        ),
        PermissionStatusItem(
            id: "accessibility",
            label: "Control",
            detail: accessibilityGranted ? "Accessibility granted" : "Optional: needed only for auto-paste Insert",
            granted: accessibilityGranted,
            settingsURL: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
        ),
    ]
}

struct AppUpdateReleaseInfo: Equatable {
    let latestVersion: String
    let currentVersion: String
    let isUpdateAvailable: Bool
    let releaseURL: String
    let dmgURL: String?
    let notes: String
}

private func normalizeSemVerComponents(_ raw: String) -> [Int] {
    var trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.hasPrefix("v") || trimmed.hasPrefix("V") {
        trimmed.removeFirst()
    }
    let core = trimmed
        .split(separator: "-", maxSplits: 1, omittingEmptySubsequences: true)
        .first
        .map(String.init) ?? trimmed
    return core.split(separator: ".").map { part in
        let digits = part.prefix { $0.isNumber }
        return Int(digits) ?? 0
    }
}

func compareSemVer(_ lhs: String, _ rhs: String) -> ComparisonResult {
    let a = normalizeSemVerComponents(lhs)
    let b = normalizeSemVerComponents(rhs)
    let count = max(a.count, b.count)
    for i in 0..<count {
        let av = i < a.count ? a[i] : 0
        let bv = i < b.count ? b[i] : 0
        if av < bv { return .orderedAscending }
        if av > bv { return .orderedDescending }
    }
    return .orderedSame
}

func parseGitHubLatestRelease(_ data: Data, currentVersion: String) -> AppUpdateReleaseInfo? {
    guard let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
          let rawTag = (obj["tag_name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
          !rawTag.isEmpty else {
        return nil
    }
    let cleanLatest = rawTag.hasPrefix("v") || rawTag.hasPrefix("V") ? String(rawTag.dropFirst()) : rawTag
    let cleanCurrent = currentVersion.hasPrefix("v") || currentVersion.hasPrefix("V")
        ? String(currentVersion.dropFirst())
        : currentVersion
    let htmlURL = (obj["html_url"] as? String) ?? "https://github.com/Jackpkn/clipagent/releases/tag/\(rawTag)"
    var foundDmgURL: String? = nil
    if let assets = obj["assets"] as? [[String: Any]] {
        for asset in assets {
            if let name = asset["name"] as? String,
               name.lowercased().hasSuffix(".dmg"),
               let dl = asset["browser_download_url"] as? String,
               !dl.isEmpty {
                foundDmgURL = dl
                break
            }
        }
    }
    let rawNotes = ((obj["body"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    let cappedNotes = rawNotes.count > 1800 ? String(rawNotes.prefix(1800)) + "…" : rawNotes
    return AppUpdateReleaseInfo(
        latestVersion: cleanLatest,
        currentVersion: cleanCurrent,
        isUpdateAvailable: compareSemVer(cleanLatest, cleanCurrent) == .orderedDescending,
        releaseURL: htmlURL,
        dmgURL: foundDmgURL,
        notes: cappedNotes
    )
}

// MARK: - Zero-Terminal In-App AI Model & API Key Sheet

final class FirstMouseSecureTextField: NSSecureTextField {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool {
        true
    }

    override func mouseDown(with event: NSEvent) {
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
        super.mouseDown(with: event)
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.modifierFlags.intersection(.deviceIndependentFlagsMask) == .command,
           let chars = event.charactersIgnoringModifiers?.lowercased() {
            switch chars {
            case "v":
                if NSApp.sendAction(#selector(NSText.paste(_:)), to: nil, from: self) { return true }
            case "c":
                if NSApp.sendAction(#selector(NSText.copy(_:)), to: nil, from: self) { return true }
            case "x":
                if NSApp.sendAction(#selector(NSText.cut(_:)), to: nil, from: self) { return true }
            case "a":
                if NSApp.sendAction(#selector(NSResponder.selectAll(_:)), to: nil, from: self) { return true }
            default:
                break
            }
        }
        return super.performKeyEquivalent(with: event)
    }
}

struct PlainConfigTextField: NSViewRepresentable {
    @Binding var text: String
    let placeholder: String
    let onSubmit: () -> Void
    let onCancel: () -> Void

    final class Coordinator: NSObject, NSTextFieldDelegate {
        var parent: PlainConfigTextField
        var lastPlaceholder: String

        init(_ parent: PlainConfigTextField) {
            self.parent = parent
            self.lastPlaceholder = parent.placeholder
        }

        func controlTextDidChange(_ obj: Notification) {
            guard let tf = obj.object as? NSTextField else { return }
            parent.text = tf.stringValue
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

    private func styledPlaceholder(_ value: String) -> NSAttributedString {
        NSAttributedString(
            string: value,
            attributes: [
                .foregroundColor: NSColor.white.withAlphaComponent(0.42),
                .font: NSFont.monospacedSystemFont(ofSize: 12.0, weight: .regular),
            ]
        )
    }

    func makeNSView(context: Context) -> FirstMouseTextField {
        let tf = FirstMouseTextField()
        tf.autoFocusOnMount = false
        tf.isBordered = false
        tf.drawsBackground = false
        tf.focusRingType = .none
        tf.isEditable = true
        tf.isSelectable = true
        tf.font = .monospacedSystemFont(ofSize: 12.0, weight: .regular)
        tf.textColor = NSColor.white.withAlphaComponent(0.95)
        tf.cell?.usesSingleLineMode = true
        tf.cell?.wraps = false
        tf.cell?.isScrollable = true
        tf.placeholderAttributedString = styledPlaceholder(placeholder)
        tf.delegate = context.coordinator
        return tf
    }

    func updateNSView(_ nsView: FirstMouseTextField, context: Context) {
        context.coordinator.parent = self
        if context.coordinator.lastPlaceholder != placeholder {
            context.coordinator.lastPlaceholder = placeholder
            nsView.placeholderAttributedString = styledPlaceholder(placeholder)
        }
        if nsView.stringValue != text {
            nsView.stringValue = text
        }
    }
}

struct SecureConfigTextField: NSViewRepresentable {
    @Binding var text: String
    let placeholder: String
    let onSubmit: () -> Void
    let onCancel: () -> Void

    final class Coordinator: NSObject, NSTextFieldDelegate {
        var parent: SecureConfigTextField
        var lastPlaceholder: String

        init(_ parent: SecureConfigTextField) {
            self.parent = parent
            self.lastPlaceholder = parent.placeholder
        }

        func controlTextDidChange(_ obj: Notification) {
            guard let tf = obj.object as? NSTextField else { return }
            parent.text = tf.stringValue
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

    private func styledPlaceholder(_ value: String) -> NSAttributedString {
        NSAttributedString(
            string: value,
            attributes: [
                .foregroundColor: NSColor.white.withAlphaComponent(0.42),
                .font: NSFont.monospacedSystemFont(ofSize: 12.0, weight: .regular),
            ]
        )
    }

    func makeNSView(context: Context) -> FirstMouseSecureTextField {
        let tf = FirstMouseSecureTextField()
        tf.isBordered = false
        tf.drawsBackground = false
        tf.focusRingType = .none
        tf.isEditable = true
        tf.isSelectable = true
        tf.font = .monospacedSystemFont(ofSize: 12.0, weight: .regular)
        tf.textColor = NSColor.white.withAlphaComponent(0.95)
        tf.cell?.usesSingleLineMode = true
        tf.cell?.wraps = false
        tf.cell?.isScrollable = true
        tf.placeholderAttributedString = styledPlaceholder(placeholder)
        tf.delegate = context.coordinator
        return tf
    }

    func updateNSView(_ nsView: FirstMouseSecureTextField, context: Context) {
        context.coordinator.parent = self
        if context.coordinator.lastPlaceholder != placeholder {
            context.coordinator.lastPlaceholder = placeholder
            nsView.placeholderAttributedString = styledPlaceholder(placeholder)
        }
        if nsView.stringValue != text {
            nsView.stringValue = text
        }
    }
}

struct AIConfigView: View {
    @ObservedObject var viewModel: CompanionViewModel

    private let backendChoices: [(id: String, label: String)] = [
        ("auto", "Auto"),
        ("vertex", "Vertex AI"),
        ("gemini", "Gemini Key"),
        ("ollama", "Ollama"),
    ]

    private var apiKeyPlaceholder: String {
        if viewModel.draftClearApiKey {
            return "Saved key will be cleared on Save"
        }
        if !viewModel.apiKeyHint.isEmpty {
            return "Saved (\(viewModel.apiKeyHint)) — paste new key to replace"
        }
        return "Paste GEMINI_API_KEY (saved in ~/.tori/.env)"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            ZStack {
                WindowDragHandle()
                    .frame(height: 28)

                HStack(spacing: 8) {
                    Image(systemName: "cpu.fill")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Color(red: 0.56, green: 0.76, blue: 1.0))

                    Text("AI Model & API Key")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(Color.white.opacity(0.96))

                    Spacer(minLength: 6)

                    Text("\(viewModel.activeBackend) · \(viewModel.activeModel)")
                        .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(Color(red: 0.62, green: 0.88, blue: 0.78))
                        .lineLimit(1)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(Capsule().fill(Color.white.opacity(0.10)))

                    Button(action: { viewModel.closeAIConfig() }) {
                        Image(systemName: "xmark")
                            .font(.system(size: 10, weight: .bold))
                            .foregroundStyle(Color.white.opacity(0.58))
                            .frame(width: 22, height: 22)
                            .background(Circle().fill(Color.white.opacity(0.08)))
                    }
                    .buttonStyle(.plain)
                    .help("Close (Esc)")
                }
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("AI Backend")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Color.white.opacity(0.68))

                HStack(spacing: 6) {
                    ForEach(backendChoices, id: \.id) { item in
                        let selected = viewModel.draftBackend == item.id
                        Button(action: {
                            viewModel.draftBackend = item.id
                        }) {
                            Text(item.label)
                                .font(.system(size: 11.5, weight: selected ? .semibold : .medium))
                                .foregroundStyle(selected ? Color.white : Color.white.opacity(0.68))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 6)
                                .background(
                                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                                        .fill(
                                            selected
                                                ? Color(red: 0.34, green: 0.54, blue: 0.96).opacity(0.85)
                                                : Color.white.opacity(0.08)
                                        )
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("Model Override (optional)")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Color.white.opacity(0.68))

                PlainConfigTextField(
                    text: $viewModel.draftModel,
                    placeholder: "Default (e.g. gemini-2.5-flash, gemini-4-argon, gemma4:26b)",
                    onSubmit: { viewModel.saveAIConfig() },
                    onCancel: { viewModel.closeAIConfig() }
                )
                .frame(height: 20)
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(Color.black.opacity(0.38))
                        .overlay(
                            RoundedRectangle(cornerRadius: 9, style: .continuous)
                                .strokeBorder(Color.white.opacity(0.16), lineWidth: 1.0)
                        )
                )
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("Gemini API Key")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(Color.white.opacity(0.68))

                    Spacer()

                    if !viewModel.apiKeyHint.isEmpty {
                        Button(action: {
                            viewModel.draftClearApiKey.toggle()
                            if viewModel.draftClearApiKey {
                                viewModel.draftApiKey = ""
                            }
                        }) {
                            Text(viewModel.draftClearApiKey ? "Keep Saved Key" : "Clear Key")
                                .font(.system(size: 10.5, weight: .semibold))
                                .foregroundStyle(
                                    viewModel.draftClearApiKey
                                        ? Color(red: 1.0, green: 0.62, blue: 0.52)
                                        : Color.white.opacity(0.62)
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }

                SecureConfigTextField(
                    text: $viewModel.draftApiKey,
                    placeholder: apiKeyPlaceholder,
                    onSubmit: { viewModel.saveAIConfig() },
                    onCancel: { viewModel.closeAIConfig() }
                )
                .frame(height: 20)
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(Color.black.opacity(0.38))
                        .overlay(
                            RoundedRectangle(cornerRadius: 9, style: .continuous)
                                .strokeBorder(Color.white.opacity(0.16), lineWidth: 1.0)
                        )
                )
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    Text("macOS Permissions")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(Color.white.opacity(0.68))

                    Button(action: { viewModel.refreshPermissions() }) {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(Color.white.opacity(0.55))
                    }
                    .buttonStyle(.plain)
                    .help("Re-check permissions")

                    Spacer()

                    Button(action: { viewModel.checkForUpdates(openReaderOnResult: true) }) {
                        HStack(spacing: 4) {
                            Image(systemName: "arrow.down.circle")
                                .font(.system(size: 10, weight: .semibold))
                            Text(viewModel.isCheckingUpdates ? "Checking…" : "v\(CompanionViewModel.currentAppVersion) · Updates")
                                .font(.system(size: 10.5, weight: .medium))
                        }
                        .foregroundStyle(Color(red: 0.64, green: 0.80, blue: 1.0))
                    }
                    .buttonStyle(.plain)
                    .help("Check GitHub Releases for newer Tori versions")
                }

                HStack(spacing: 6) {
                    ForEach(viewModel.permissionItems) { perm in
                        Button(action: { viewModel.openPermissionSettings(perm.settingsURL) }) {
                            HStack(spacing: 5) {
                                Image(systemName: perm.granted ? "checkmark.circle.fill" : "exclamationmark.circle.fill")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(
                                        perm.granted
                                            ? Color(red: 0.45, green: 0.88, blue: 0.62)
                                            : Color(red: 1.0, green: 0.72, blue: 0.34)
                                    )
                                Text(perm.label)
                                    .font(.system(size: 11, weight: .medium))
                                    .foregroundStyle(Color.white.opacity(0.88))
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 5)
                            .background(
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .fill(Color.white.opacity(perm.granted ? 0.08 : 0.11))
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                                            .strokeBorder(
                                                perm.granted
                                                    ? Color(red: 0.45, green: 0.88, blue: 0.62).opacity(0.24)
                                                    : Color(red: 1.0, green: 0.72, blue: 0.34).opacity(0.32),
                                                lineWidth: 0.8
                                            )
                                    )
                            )
                        }
                        .buttonStyle(.plain)
                        .help("\(perm.detail) — click to open System Settings")
                    }
                }

                if !viewModel.updateStatusMessage.isEmpty {
                    Text(viewModel.updateStatusMessage)
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(Color.white.opacity(0.58))
                        .lineLimit(1)
                }
            }

            HStack(spacing: 8) {
                Text("Saved locally (0600) in ~/.tori/.env · Applied live")
                    .font(.system(size: 10.5, weight: .regular))
                    .foregroundStyle(Color.white.opacity(0.46))
                    .lineLimit(1)

                Spacer(minLength: 6)

                Button(action: { viewModel.closeAIConfig() }) {
                    Text("Cancel")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(Color.white.opacity(0.82))
                        .padding(.horizontal, 13)
                        .padding(.vertical, 6)
                        .background(Capsule().fill(Color.white.opacity(0.12)))
                }
                .buttonStyle(.plain)

                Button(action: { viewModel.saveAIConfig() }) {
                    Text("Save")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(Color.white)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 6)
                        .background(
                            Capsule()
                                .fill(Color(red: 0.34, green: 0.56, blue: 0.98))
                        )
                }
                .buttonStyle(.plain)
            }
        }
        .padding(16)
        .frame(width: 420)
        .background(
            ZStack {
                FrostedCapsuleGlass()
                Color.black.opacity(0.34)
            }
            .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
        )
        .overlay(ActiveCapsuleBorder(isActive: false, cornerRadius: 20))
        .shadow(color: Color.black.opacity(0.42), radius: 20, x: 0, y: 10)
    }
}

// MARK: - First-Mouse Hosting View + Draggable Transparent NSPanel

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
        let minX = vf.minX
        let maxX = vf.maxX - size.width
        let minY = vf.minY
        let maxY = vf.maxY - size.height * 0.75
        return NSPoint(
            x: min(max(pt.x, minX), maxX),
            y: min(max(pt.y, minY), maxY)
        )
    }
}

final class OutputReaderPanel: NSPanel {
    var onCloseRequested: (() -> Void)?

    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    override func cancelOperation(_ sender: Any?) {
        onCloseRequested?()
    }

    override func keyDown(with event: NSEvent) {
        if event.keyCode == 53 {
            onCloseRequested?()
            return
        }
        super.keyDown(with: event)
    }

    func clampedFrame(_ rect: NSRect) -> NSRect {
        let minW = max(240.0, minSize.width)
        let maxW = max(minW, maxSize.width)
        let minH = max(148.0, minSize.height)
        let maxH = max(minH, maxSize.height)
        let clampedSize = NSSize(
            width: min(max(rect.size.width, minW), maxW),
            height: min(max(rect.size.height, minH), maxH)
        )
        let screens = NSScreen.screens
        guard !screens.isEmpty else {
            return NSRect(origin: rect.origin, size: clampedSize)
        }
        let center = NSPoint(
            x: rect.origin.x + clampedSize.width * 0.5,
            y: rect.origin.y + clampedSize.height * 0.5
        )
        let targetScreen = screens.first(where: { $0.frame.contains(center) }) ?? NSScreen.main ?? screens[0]
        let vf = targetScreen.visibleFrame
        let minX = vf.minX + 6.0
        let maxX = max(minX, vf.maxX - clampedSize.width - 6.0)
        let minY = vf.minY + 6.0
        let maxY = max(minY, vf.maxY - clampedSize.height - 6.0)
        let origin = NSPoint(
            x: min(max(rect.origin.x, minX), maxX),
            y: min(max(rect.origin.y, minY), maxY)
        )
        return NSRect(origin: origin, size: clampedSize)
    }
}

// MARK: - Unix Domain Socket IPC Client

final class CompanionSocketClient: @unchecked Sendable {
    private let sockPath: String
    private let onEvent: ([String: Any]) -> Void
    private let writeLock = NSLock()
    private var activeFD: Int32 = -1
    private var stopped: Bool = false
    private var pendingPackets: [Data] = []
    private static let maxPendingPackets = 8

    init(sockPath: String, onEvent: @escaping ([String: Any]) -> Void) {
        self.sockPath = sockPath
        self.onEvent = onEvent
    }

    var isConnected: Bool {
        writeLock.lock()
        let connected = !stopped && activeFD >= 0
        writeLock.unlock()
        return connected
    }

    func start() {
        Thread.detachNewThread { [weak self] in
            self?.runLoop()
        }
    }

    func stop() {
        writeLock.lock()
        stopped = true
        pendingPackets.removeAll()
        let fd = activeFD
        activeFD = -1
        writeLock.unlock()
        if fd >= 0 {
            Darwin.shutdown(fd, SHUT_RDWR)
            Darwin.close(fd)
        }
    }

    private func enqueuePacketLocked(_ packet: Data) {
        if pendingPackets.count >= Self.maxPendingPackets {
            pendingPackets.removeFirst()
        }
        pendingPackets.append(packet)
    }

    private func writeAllBytes(_ packet: Data, to fd: Int32) -> Bool {
        return packet.withUnsafeBytes { rawBuf -> Bool in
            guard let base = rawBuf.baseAddress else { return false }
            var sent = 0
            while sent < rawBuf.count {
                let n = Darwin.write(fd, base.advanced(by: sent), rawBuf.count - sent)
                if n <= 0 { return false }
                sent += n
            }
            return true
        }
    }

    @discardableResult
    func send(_ payload: [String: Any]) -> Bool {
        guard let data = try? JSONSerialization.data(withJSONObject: payload, options: []) else {
            return false
        }
        var packet = data
        packet.append(0x0A)
        let isCancel = (payload["type"] as? String) == "cancel_request"

        writeLock.lock()
        if stopped {
            writeLock.unlock()
            return false
        }
        if isCancel {
            pendingPackets.removeAll()
        }
        let fd = activeFD
        if fd < 0 {
            if !isCancel {
                enqueuePacketLocked(packet)
            }
            writeLock.unlock()
            return false
        }
        writeLock.unlock()

        if writeAllBytes(packet, to: fd) {
            return true
        }

        // Socket write failed (stale/broken watcher connection): wake reader & queue packet for reconnect.
        writeLock.lock()
        if activeFD == fd {
            activeFD = -1
            Darwin.shutdown(fd, SHUT_RDWR)
        }
        if !stopped && !isCancel {
            enqueuePacketLocked(packet)
        }
        writeLock.unlock()
        return false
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
            let queued = pendingPackets
            pendingPackets.removeAll()
            writeLock.unlock()

            var flushFailed = false
            for (idx, pkt) in queued.enumerated() {
                if !writeAllBytes(pkt, to: fd) {
                    writeLock.lock()
                    if activeFD == fd {
                        activeFD = -1
                    }
                    if !stopped {
                        let unsent = Array(queued[idx...])
                        pendingPackets = Array((unsent + pendingPackets).suffix(Self.maxPendingPackets))
                    }
                    writeLock.unlock()
                    Darwin.close(fd)
                    flushFailed = true
                    break
                }
            }
            if flushFailed {
                Thread.sleep(forTimeInterval: 0.25)
                continue
            }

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
final class CompanionAppController: NSObject, NSApplicationDelegate, NSMenuDelegate {
    nonisolated(unsafe) static weak var shared: CompanionAppController?

    private let stateDir: URL
    private let clipagentBinPath: String?
    private let spawnWatcher: Bool
    private let uiStore: UIStateStore
    private let viewModel = CompanionViewModel()

    private var panel: KeyableFloatingPanel?
    private var readerPanel: OutputReaderPanel?
    private var aiConfigPanel: KeyableFloatingPanel?
    private var statusItem: NSStatusItem?
    private var readerMoveObserver: NSObjectProtocol?
    private var readerResizeObserver: NSObjectProtocol?
    private var isProgrammaticFrameUpdate: Bool = false
    private var manuallySizedOutputID: UUID? = nil
    private var lastMeasuredBodyHeight: (id: UUID, height: CGFloat)? = nil
    private var readerAnchorTopRight: NSPoint = NSPoint(x: 1420, y: 680)
    private var ipcClient: CompanionSocketClient?
    private var watcherProcess: Process?
    private var isStoppingWatcher: Bool = false
    private var watcherRestartTask: DispatchWorkItem?
    private var watcherRestartAttempt: Int = 0
    private var watcherLastLaunchAt: Date?
    private var savedPreviousApp: NSRunningApplication?
    private var hotKeyRef: EventHotKeyRef?
    private var snipHotKeyRef: EventHotKeyRef?
    private var autofillHotKeyRef: EventHotKeyRef?
    private let autofillEngine = AutofillEngine()
    private let autofillOverlay = AutofillOverlayController()
    private var flagsGlobalMonitor: Any?
    private var flagsLocalMonitor: Any?
    private var fnHoldTask: Task<Void, Never>?
    private var fnHoldActive: Bool = false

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
        setupStandardEditMenu()

        let persisted = uiStore.load()
        viewModel.showOwl = persisted.showOwl
        viewModel.holdFnEnabled = persisted.holdFnEnabled ?? true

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
            guard let self = self else { return false }
            if self.spawnWatcher {
                self.ensureWatcherRunning()
            }
            return self.ipcClient?.send(payload) ?? false
        }
        viewModel.onPromptEntered = { [weak self] in
            guard let self = self, let p = self.panel else { return }
            self.captureFrontmostAppIfExternal()
            NSApp.activate(ignoringOtherApps: true)
            p.makeKeyAndOrderFront(nil)
        }
        viewModel.onPassivePromptShown = { [weak self] in
            guard let self = self, let p = self.panel else { return }
            self.captureFrontmostAppIfExternal()
            p.orderFrontRegardless()
        }
        viewModel.onPromptExited = { [weak self] in
            guard let self = self, let p = self.panel else { return }
            p.makeFirstResponder(nil)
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
        viewModel.onCaptureCursorContext = { [weak self] in
            self?.captureCursorContextAsync()
        }
        viewModel.onToggleHoldFnPersisted = { [weak self] enabled in
            guard let self = self else { return }
            var current = self.uiStore.load()
            current.holdFnEnabled = enabled
            self.uiStore.save(current)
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
        viewModel.onReaderNewOutput = { [weak self] item, wasVisible in
            guard let self = self else { return }
            self.manuallySizedOutputID = nil
            self.lastMeasuredBodyHeight = nil
            self.fitReaderPanel(to: item, animated: wasVisible, exactBodyHeight: nil)
        }
        viewModel.onReaderStreamUpdated = { [weak self] item in
            guard let self = self, self.manuallySizedOutputID != item.id else { return }
            self.fitReaderPanel(to: item, animated: false, exactBodyHeight: nil)
        }
        viewModel.onMeasuredBodyHeight = { [weak self] id, height in
            guard let self = self,
                  height > 1.0,
                  let active = self.viewModel.activeOutput,
                  active.id == id else { return }
            self.lastMeasuredBodyHeight = (id: id, height: height)
            guard self.manuallySizedOutputID != id else { return }
            self.fitReaderPanel(to: active, animated: false, exactBodyHeight: height)
        }
        viewModel.onReaderUserResized = { [weak self] in
            guard let self = self, let rp = self.readerPanel else { return }
            self.manuallySizedOutputID = self.viewModel.activeOutput?.id
            self.readerAnchorTopRight = NSPoint(x: rp.frame.maxX, y: rp.frame.maxY)
            self.persistReaderFrame(rp.frame)
        }
        viewModel.onReaderVisibilityChanged = { [weak self] visible in
            guard let self = self, let rp = self.readerPanel else { return }
            if visible {
                self.captureFrontmostAppIfExternal()
                self.isProgrammaticFrameUpdate = true
                rp.setFrame(rp.clampedFrame(rp.frame), display: true)
                self.isProgrammaticFrameUpdate = false
                rp.orderFrontRegardless()
            } else {
                let wasKey = rp.isKeyWindow
                rp.makeFirstResponder(nil)
                rp.orderOut(nil)
                if wasKey, let prev = self.savedPreviousApp, !prev.isTerminated {
                    prev.activate()
                }
            }
        }
        viewModel.onToggleReaderZoom = { [weak self] in
            self?.toggleReaderPanelZoom()
        }
        viewModel.onRequestRegionSnip = { [weak self] in
            self?.performInteractiveRegionSnip()
        }
        viewModel.onAIConfigVisibilityChanged = { [weak self] visible in
            guard let self = self, let cfgPanel = self.aiConfigPanel else { return }
            if visible {
                self.captureFrontmostAppIfExternal()
                let vf = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
                let size = cfgPanel.frame.size
                let centered = NSPoint(
                    x: vf.midX - size.width * 0.5,
                    y: vf.midY - size.height * 0.5 + 32.0
                )
                cfgPanel.setFrameOrigin(cfgPanel.clampedOrigin(centered, size: size))
                NSApp.activate(ignoringOtherApps: true)
                cfgPanel.makeKeyAndOrderFront(nil)
            } else {
                let wasKey = cfgPanel.isKeyWindow
                cfgPanel.makeFirstResponder(nil)
                cfgPanel.orderOut(nil)
                if wasKey, let prev = self.savedPreviousApp, !prev.isTerminated {
                    prev.activate()
                }
            }
        }
        viewModel.onQuitRequested = {
            NSApp.terminate(nil)
        }

        setupFloatingPanel(persisted: persisted)
        setupOutputReaderPanel(persisted: persisted)
        setupAIConfigPanel()
        setupAutofillSubsystem()
        setupStatusBarItem()
        registerGlobalOptionSpaceHotKey()
        registerHoldFnVoiceMonitor()
    }

    private func parseFrameDict(_ raw: Any?) -> CGRect {
        guard let d = raw as? [String: Any] else { return .zero }
        let x = (d["x"] as? Double) ?? (d["x"] as? NSNumber)?.doubleValue ?? 0
        let y = (d["y"] as? Double) ?? (d["y"] as? NSNumber)?.doubleValue ?? 0
        let w = (d["width"] as? Double) ?? (d["width"] as? NSNumber)?.doubleValue ?? 0
        let h = (d["height"] as? Double) ?? (d["height"] as? NSNumber)?.doubleValue ?? 0
        return CGRect(x: x, y: y, width: w, height: h)
    }

    private func syncAutofillConfiguration() {
        autofillOverlay.state.autofillEnabled = viewModel.autofillEnabled
        autofillOverlay.state.learnPromptsEnabled = viewModel.autofillLearnPrompts
        autofillOverlay.state.autofillMutedApps = viewModel.autofillMutedApps
        autofillEngine.updateConfiguration(
            enabled: viewModel.autofillEnabled,
            learnPrompts: viewModel.autofillLearnPrompts,
            paused: viewModel.isPaused,
            autofillMutedApps: viewModel.autofillMutedApps,
            ignoredApps: viewModel.mutedApps
        )
    }

    private func setupAutofillSubsystem() {
        autofillEngine.onEmitIPC = { [weak self] payload in
            _ = self?.viewModel.sendCommand?(payload)
        }
        autofillEngine.onDismissUI = { [weak self] in
            self?.autofillOverlay.hideOverlay()
        }
        autofillEngine.onStatusNotice = { [weak self] msg in
            self?.autofillOverlay.showNotice(msg)
        }
        autofillEngine.onCurrentRequestIDChanged = { [weak self] reqId in
            self?.autofillOverlay.state.updateActiveRequestId(reqId)
        }

        autofillOverlay.onAcceptSuggestion = { [weak self] suggestion in
            guard let self else { return }
            self.autofillEngine.insertTextIntoFocusedField(suggestion.value)
            let meta = self.autofillEngine.currentFieldMetadataForUsage()
            _ = self.viewModel.sendCommand?([
                "type": "autofill_record_use",
                "entry_id": suggestion.id,
                "url": meta.url,
                "bundle_id": meta.bundleId,
                "window_title": meta.windowTitle,
            ])
        }
        autofillOverlay.onRequestAIFill = { [weak self] in
            self?.autofillEngine.triggerSmartFill()
        }
        autofillOverlay.onSaveLearn = { [weak self] prompt in
            guard let self else { return }
            _ = self.viewModel.sendCommand?([
                "type": "autofill_save",
                "field_key": prompt.fieldKey,
                "label": prompt.label,
                "value": prompt.value,
                "profile": prompt.profile,
                "domain_hint": prompt.domainHint,
                "source": "learned",
            ])
            self.autofillOverlay.showNotice("Saved \"\(prompt.label)\" to Tori Autofill")
        }
        autofillOverlay.onDismissLearn = { [weak self] prompt in
            _ = self?.viewModel.sendCommand?([
                "type": "autofill_dismiss",
                "field_key": prompt.fieldKey,
                "value": prompt.value,
            ])
        }
        autofillOverlay.onMuteAppLearn = { [weak self] prompt in
            guard let self, !prompt.app.isEmpty else { return }
            _ = self.viewModel.sendCommand?([
                "type": "autofill_mute_app",
                "app": prompt.app,
            ])
            self.autofillOverlay.showNotice("Muted autofill in \(prompt.app)")
        }
        autofillOverlay.onApplyMulti = { [weak self] items in
            guard let self else { return }
            let count = self.autofillEngine.applyMultiFieldFills(items)
            let meta = self.autofillEngine.currentFieldMetadataForUsage()
            for item in items {
                if let entryId = item.entryId, entryId > 0 {
                    _ = self.viewModel.sendCommand?([
                        "type": "autofill_record_use",
                        "entry_id": entryId,
                        "url": meta.url,
                        "bundle_id": meta.bundleId,
                        "window_title": meta.windowTitle,
                    ])
                }
            }
            if count > 0 {
                self.autofillOverlay.showNotice("Filled \(count) field\(count == 1 ? "" : "s") · Cmd+Z to undo")
            }
        }
        autofillOverlay.onEscapeSuppressField = { [weak self] in
            self?.autofillEngine.suppressCurrentElementUntilFocusLeaves()
        }
        autofillOverlay.onToggleAutofill = { [weak self] in
            guard let self else { return }
            if !self.viewModel.autofillEnabled {
                _ = self.autofillEngine.requestAccessibilityTrustIfNeeded(promptIfUntrusted: true)
            }
            _ = self.viewModel.sendCommand?(["type": "toggle_autofill"])
        }
        autofillOverlay.onToggleLearnPrompts = { [weak self] in
            _ = self?.viewModel.sendCommand?(["type": "toggle_autofill_learn_prompts"])
        }
        autofillOverlay.onSaveEntry = { [weak self] key, label, value, profile in
            _ = self?.viewModel.sendCommand?([
                "type": "autofill_save",
                "field_key": key,
                "label": label,
                "value": value,
                "profile": profile,
                "source": "manual",
            ])
        }
        autofillOverlay.onDeleteEntry = { [weak self] id in
            _ = self?.viewModel.sendCommand?([
                "type": "autofill_delete",
                "id": id,
            ])
        }
        autofillOverlay.onUnmuteApp = { [weak self] app in
            _ = self?.viewModel.sendCommand?([
                "type": "autofill_unmute_app",
                "app": app,
            ])
        }
        autofillOverlay.onRequestAccessibility = { [weak self] in
            _ = self?.autofillEngine.requestAccessibilityTrustIfNeeded(promptIfUntrusted: true)
        }
        autofillOverlay.onOpenProfileRequested = { [weak self] in
            _ = self?.viewModel.sendCommand?(["type": "autofill_list"])
        }

        viewModel.onAutofillStatusUpdated = { [weak self] in
            self?.syncAutofillConfiguration()
        }
        viewModel.onAutofillServerEvent = { [weak self] msg in
            self?.handleAutofillServerEvent(msg)
        }

        syncAutofillConfiguration()
        autofillEngine.start()
    }

    private func handleAutofillServerEvent(_ msg: [String: Any]) {
        guard let type = msg["type"] as? String else { return }
        switch type {
        case "autofill_suggestions":
            let reqId = (msg["request_id"] as? String) ?? ""
            let rawItems = (msg["suggestions"] as? [[String: Any]]) ?? []
            let items = rawItems.compactMap(AutofillSuggestion.fromDict)
            let canAI = (msg["can_ai_fill"] as? Bool) ?? true
            let frame = parseFrameDict(msg["frame"])
            autofillOverlay.showSuggestions(
                requestId: reqId,
                items: items,
                canAIFill: canAI,
                fieldFrame: frame
            )
        case "autofill_learn_prompt":
            guard let fieldKey = msg["field_key"] as? String,
                  let label = msg["label"] as? String,
                  let value = msg["value"] as? String,
                  !fieldKey.isEmpty, !value.isEmpty else { return }
            let prompt = AutofillLearnPrompt(
                fieldKey: fieldKey,
                label: label,
                value: value,
                profile: (msg["profile"] as? String) ?? "personal",
                domainHint: (msg["domain_hint"] as? String) ?? "",
                app: (msg["app"] as? String) ?? "",
                bundleId: (msg["bundle_id"] as? String) ?? "",
                frame: parseFrameDict(msg["frame"])
            )
            autofillOverlay.showLearnPrompt(prompt)
        case "autofill_ai_result":
            let reqId = (msg["request_id"] as? String) ?? ""
            if !autofillEngine.currentRequestId.isEmpty && !reqId.isEmpty && reqId != autofillEngine.currentRequestId {
                return
            }
            let rawFills = (msg["fills"] as? [[String: Any]]) ?? []
            let fills = rawFills.compactMap(AutofillMultiFillItem.fromDict)
            let mode = (msg["mode"] as? String) ?? "none"
            let notice = (msg["notice"] as? String) ?? ""
            let frame = parseFrameDict(msg["frame"])
            if mode == "single", let first = fills.first {
                autofillEngine.insertTextIntoFocusedField(first.value, replaceExisting: false)
                if let entryId = first.entryId, entryId > 0 {
                    let meta = autofillEngine.currentFieldMetadataForUsage()
                    _ = viewModel.sendCommand?([
                        "type": "autofill_record_use",
                        "entry_id": entryId,
                        "url": meta.url,
                        "bundle_id": meta.bundleId,
                        "window_title": meta.windowTitle,
                    ])
                }
                autofillOverlay.showNotice("Filled \(first.label) · Cmd+Z to undo", fieldFrame: frame)
            } else if mode == "multi", !fills.isEmpty {
                autofillOverlay.showMultiPreview(requestId: reqId, items: fills, fieldFrame: frame)
            } else if !notice.isEmpty {
                autofillOverlay.showNotice(notice, fieldFrame: frame)
            }
        case "autofill_entries":
            let rawEntries = (msg["entries"] as? [[String: Any]]) ?? []
            autofillOverlay.state.entries = rawEntries.compactMap(AutofillEntryRecord.fromDict)
            autofillOverlay.state.profileError = (msg["error"] as? String) ?? ""
        default:
            break
        }
    }

    private func captureFrontmostAppIfExternal() {
        if let front = NSWorkspace.shared.frontmostApplication,
           front.bundleIdentifier != Bundle.main.bundleIdentifier,
           front.processIdentifier != ProcessInfo.processInfo.processIdentifier {
            savedPreviousApp = front
            viewModel.selectedSourceApp = front.localizedName ?? "App"
        }
    }

    private func persistReaderFrame(_ frame: NSRect) {
        viewModel.isReaderWide = frame.width >= 620.0
        var current = uiStore.load()
        current.readerX = frame.origin.x
        current.readerY = frame.origin.y
        current.readerWidth = frame.size.width
        current.readerHeight = frame.size.height
        current.readerRightX = frame.maxX
        current.readerTopY = frame.maxY
        uiStore.save(current)
    }

    private func applyProgrammaticReaderFrame(_ candidate: NSRect, animate: Bool) {
        guard let rp = readerPanel else { return }
        let clamped = rp.clampedFrame(candidate)
        isProgrammaticFrameUpdate = true
        rp.setFrame(clamped, display: true, animate: animate)
        isProgrammaticFrameUpdate = false
        readerAnchorTopRight = NSPoint(x: rp.frame.maxX, y: rp.frame.maxY)
        persistReaderFrame(rp.frame)
    }

    private func fitReaderPanel(to item: DoneResultItem, animated: Bool, exactBodyHeight: CGFloat?) {
        guard let rp = readerPanel else { return }
        let estimated = estimateIdealReaderSize(for: item)
        let targetWidth = estimated.width
        let targetHeight: CGFloat
        if let exact = exactBodyHeight {
            targetHeight = min(
                max(
                    ceil(exact + ReaderLayoutMetrics.effectiveChromeHeight(for: item)),
                    ReaderLayoutMetrics.minAutoHeight
                ),
                ReaderLayoutMetrics.maxAutoHeight
            )
        } else {
            targetHeight = estimated.height
        }

        if !animated,
           exactBodyHeight != nil,
           abs(rp.frame.width - targetWidth) <= 2.0,
           abs(rp.frame.height - targetHeight) <= 2.0 {
            return
        }

        let candidate = NSRect(
            x: readerAnchorTopRight.x - targetWidth,
            y: readerAnchorTopRight.y - targetHeight,
            width: targetWidth,
            height: targetHeight
        )
        applyProgrammaticReaderFrame(candidate, animate: animated)
    }

    private func toggleReaderPanelZoom() {
        guard readerPanel != nil else { return }
        if viewModel.isReaderWide {
            manuallySizedOutputID = nil
            viewModel.isReaderWide = false
            if let active = viewModel.activeOutput {
                fitReaderPanel(to: active, animated: true, exactBodyHeight: nil)
            }
        } else {
            manuallySizedOutputID = viewModel.activeOutput?.id
            let targetSize = ReaderLayoutMetrics.widePanelSize
            let candidate = NSRect(
                x: readerAnchorTopRight.x - targetSize.width,
                y: readerAnchorTopRight.y - targetSize.height,
                width: targetSize.width,
                height: targetSize.height
            )
            applyProgrammaticReaderFrame(candidate, animate: true)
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
        if let obs = readerMoveObserver {
            NotificationCenter.default.removeObserver(obs)
            readerMoveObserver = nil
        }
        if let obs = readerResizeObserver {
            NotificationCenter.default.removeObserver(obs)
            readerResizeObserver = nil
        }
        if let hk = hotKeyRef {
            UnregisterEventHotKey(hk)
            hotKeyRef = nil
        }
        if let shk = snipHotKeyRef {
            UnregisterEventHotKey(shk)
            snipHotKeyRef = nil
        }
        if let afhk = autofillHotKeyRef {
            UnregisterEventHotKey(afhk)
            autofillHotKeyRef = nil
        }
        autofillEngine.stop()
        autofillOverlay.teardown()
        fnHoldTask?.cancel()
        if let gm = flagsGlobalMonitor { NSEvent.removeMonitor(gm); flagsGlobalMonitor = nil }
        if let lm = flagsLocalMonitor { NSEvent.removeMonitor(lm); flagsLocalMonitor = nil }
        ipcClient?.stop()
        stopWatcherDaemon()
    }

    func toggleInlinePromptFromHotkey() {
        viewModel.togglePrompt()
    }

    func triggerRegionSnipFromHotkey() {
        performInteractiveRegionSnip()
    }

    func triggerAutofillFromHotkey() {
        autofillEngine.triggerSmartFill()
    }

    func performInteractiveRegionSnip() {
        captureFrontmostAppIfExternal()
        if case .prompt = viewModel.mode {
            viewModel.closePrompt()
        }
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        let snipURL = stateDir.appendingPathComponent("snip-\(Int(Date().timeIntervalSince1970 * 1000)).png")
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        proc.arguments = ["-i", "-x", snipURL.path]
        proc.terminationHandler = { [weak self] finished in
            guard finished.terminationStatus == 0 else { return }
            let size = (try? FileManager.default.attributesOfItem(atPath: snipURL.path)[.size] as? Int) ?? 0
            guard size > 64 else { return }
            Task { @MainActor in
                self?.viewModel.openPromptWithSnippedRegion(snipURL.path)
            }
        }
        try? proc.run()
    }

    private func setupFloatingPanel(persisted: CompanionUIState) {
        let panelSize = NSSize(width: 372, height: 336)
        let defaultOrigin: NSPoint = {
            let vf = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
            let rightEdgeX = vf.maxX - panelSize.width - 18.0
            let bottomY = vf.minY + 18.0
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

    private func setupOutputReaderPanel(persisted: CompanionUIState) {
        let vf = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let defaultTopRight = NSPoint(
            x: vf.maxX - 14.0,
            y: min(vf.maxY - 28.0, max(vf.minY + 460.0, vf.midY + 210.0))
        )
        let resolvedTopRight: NSPoint
        if let rx = persisted.readerRightX, let ry = persisted.readerTopY {
            resolvedTopRight = NSPoint(x: rx, y: ry)
        } else if let ox = persisted.readerX, let oy = persisted.readerY {
            let ow = persisted.readerWidth ?? Double(ReaderLayoutMetrics.prosePanelWidth)
            let oh = persisted.readerHeight ?? 456.0
            resolvedTopRight = NSPoint(x: ox + ow, y: oy + oh)
        } else {
            resolvedTopRight = defaultTopRight
        }

        let initialSize = NSSize(width: ReaderLayoutMetrics.prosePanelWidth, height: 220.0)
        let candidateOrigin = NSPoint(
            x: resolvedTopRight.x - initialSize.width,
            y: resolvedTopRight.y - initialSize.height
        )

        let rp = OutputReaderPanel(
            contentRect: NSRect(origin: candidateOrigin, size: initialSize),
            styleMask: [.borderless, .nonactivatingPanel, .resizable],
            backing: .buffered,
            defer: false
        )
        rp.isOpaque = false
        rp.backgroundColor = .clear
        rp.hasShadow = false
        rp.level = .floating
        rp.hidesOnDeactivate = false
        rp.becomesKeyOnlyIfNeeded = false
        rp.minSize = NSSize(width: 356, height: 152)
        rp.maxSize = NSSize(width: 896, height: 856)
        rp.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        rp.setFrame(rp.clampedFrame(NSRect(origin: candidateOrigin, size: initialSize)), display: false)
        self.readerAnchorTopRight = NSPoint(x: rp.frame.maxX, y: rp.frame.maxY)
        viewModel.isReaderWide = false

        rp.onCloseRequested = { [weak self] in
            guard let self = self else { return }
            if self.viewModel.isStreamingOutput || self.viewModel.isRefiningOutput {
                self.viewModel.cancelActiveRequest()
            } else {
                self.viewModel.closeReader()
            }
        }

        let readerRoot = OutputReaderView(viewModel: viewModel)
        let hosting = FirstMouseHostingView(rootView: readerRoot)
        hosting.frame = NSRect(origin: .zero, size: rp.frame.size)
        hosting.autoresizingMask = [.width, .height]
        rp.contentView = hosting

        readerMoveObserver = NotificationCenter.default.addObserver(
            forName: NSWindow.didMoveNotification,
            object: rp,
            queue: .main
        ) { [weak self, weak rp] _ in
            MainActor.assumeIsolated {
                guard let self = self,
                      let rp = rp,
                      rp.isVisible,
                      !self.isProgrammaticFrameUpdate else { return }
                self.readerAnchorTopRight = NSPoint(x: rp.frame.maxX, y: rp.frame.maxY)
                self.persistReaderFrame(rp.frame)
            }
        }
        readerResizeObserver = NotificationCenter.default.addObserver(
            forName: NSWindow.didResizeNotification,
            object: rp,
            queue: .main
        ) { [weak self, weak rp] _ in
            MainActor.assumeIsolated {
                guard let self = self,
                      let rp = rp,
                      rp.isVisible,
                      !self.isProgrammaticFrameUpdate else { return }
                if rp.inLiveResize {
                    self.manuallySizedOutputID = self.viewModel.activeOutput?.id
                }
                self.readerAnchorTopRight = NSPoint(x: rp.frame.maxX, y: rp.frame.maxY)
                self.persistReaderFrame(rp.frame)
            }
        }

        self.readerPanel = rp
    }

    private func setupStandardEditMenu() {
        let mainMenu = NSMenu()
        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Quit Tori", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu

        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSResponder.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu

        NSApp.mainMenu = mainMenu
    }

    private func setupAIConfigPanel() {
        let size = NSSize(width: 436, height: 376)
        let vf = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let origin = NSPoint(x: vf.midX - size.width * 0.5, y: vf.midY - size.height * 0.5 + 32.0)

        let cfg = KeyableFloatingPanel(
            contentRect: NSRect(origin: origin, size: size),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: true
        )
        cfg.isOpaque = false
        cfg.backgroundColor = .clear
        cfg.hasShadow = false
        cfg.level = .floating
        cfg.hidesOnDeactivate = false
        cfg.becomesKeyOnlyIfNeeded = false
        cfg.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]

        let root = AIConfigView(viewModel: viewModel)
        let hosting = FirstMouseHostingView(rootView: root)
        hosting.frame = NSRect(origin: .zero, size: size)
        hosting.autoresizingMask = [.width, .height]
        cfg.contentView = hosting
        self.aiConfigPanel = cfg
    }

    private func setupStatusBarItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = item.button {
            if let img = NSImage(systemSymbolName: "bird.fill", accessibilityDescription: "Tori") {
                img.isTemplate = true
                button.image = img
            } else {
                button.title = "Tori"
            }
            button.toolTip = "Tori — AI Clipboard & Screen Companion"
        }
        let menu = NSMenu()
        menu.delegate = self
        Self.populateStatusMenu(menu, for: viewModel, target: self)
        item.menu = menu
        self.statusItem = item
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        Self.populateStatusMenu(menu, for: viewModel, target: self)
    }

    static func populateStatusMenu(_ menu: NSMenu, for vm: CompanionViewModel, target: AnyObject?) {
        menu.removeAllItems()

        let statusSummary = vm.isPaused
            ? "Tori · Paused"
            : "Tori · \(vm.activeBackend) (\(vm.activeModel))"
        let headerItem = NSMenuItem(title: statusSummary, action: nil, keyEquivalent: "")
        headerItem.isEnabled = false
        menu.addItem(headerItem)
        menu.addItem(.separator())

        let askItem = NSMenuItem(
            title: "Ask Tori",
            action: #selector(statusMenuAskTori),
            keyEquivalent: " "
        )
        askItem.keyEquivalentModifierMask = [.option]
        askItem.target = target
        menu.addItem(askItem)

        let snipItem = NSMenuItem(
            title: "Snip Screen Region",
            action: #selector(statusMenuSnipRegion),
            keyEquivalent: " "
        )
        snipItem.keyEquivalentModifierMask = [.option, .shift]
        snipItem.target = target
        menu.addItem(snipItem)

        let smartAutofillItem = NSMenuItem(
            title: "Smart Autofill",
            action: #selector(statusMenuSmartAutofill),
            keyEquivalent: "a"
        )
        smartAutofillItem.keyEquivalentModifierMask = [.option]
        smartAutofillItem.target = target
        menu.addItem(smartAutofillItem)

        if vm.hasMinimizedOutput {
            let reopenItem = NSMenuItem(
                title: "Show Last Answer",
                action: #selector(statusMenuReopenReader),
                keyEquivalent: ""
            )
            reopenItem.target = target
            menu.addItem(reopenItem)
        } else if vm.isReaderVisible {
            let closeReaderItem = NSMenuItem(
                title: "Close Answer Window",
                action: #selector(statusMenuCloseReader),
                keyEquivalent: ""
            )
            closeReaderItem.target = target
            menu.addItem(closeReaderItem)
        }

        menu.addItem(.separator())

        let owlItem = NSMenuItem(
            title: vm.showOwl ? "Hide Floating Owl" : "Show Floating Owl",
            action: #selector(statusMenuToggleOwl),
            keyEquivalent: ""
        )
        owlItem.target = target
        menu.addItem(owlItem)

        let pauseItem = NSMenuItem(
            title: vm.isPaused ? "Resume Tori" : "Pause Tori",
            action: #selector(statusMenuTogglePause),
            keyEquivalent: ""
        )
        pauseItem.target = target
        menu.addItem(pauseItem)

        let loginItem = NSMenuItem(
            title: "Launch at Login",
            action: #selector(statusMenuToggleLaunchAtLogin),
            keyEquivalent: ""
        )
        loginItem.state = vm.launchAtLogin ? .on : .off
        loginItem.target = target
        menu.addItem(loginItem)

        let holdFnItem = NSMenuItem(
            title: "Hold Fn for Voice (Fn+Shift: Dictate)",
            action: #selector(statusMenuToggleHoldFn),
            keyEquivalent: ""
        )
        holdFnItem.state = vm.holdFnEnabled ? .on : .off
        holdFnItem.target = target
        menu.addItem(holdFnItem)

        let autofillToggleItem = NSMenuItem(
            title: "Universal Autofill",
            action: #selector(statusMenuToggleAutofill),
            keyEquivalent: ""
        )
        autofillToggleItem.state = vm.autofillEnabled ? .on : .off
        autofillToggleItem.target = target
        menu.addItem(autofillToggleItem)

        let autofillProfileItem = NSMenuItem(
            title: "Autofill Profile…",
            action: #selector(statusMenuOpenAutofillProfile),
            keyEquivalent: ""
        )
        autofillProfileItem.target = target
        menu.addItem(autofillProfileItem)

        let aiConfigItem = NSMenuItem(
            title: "AI Model & API Key…",
            action: #selector(statusMenuOpenAIConfig),
            keyEquivalent: ","
        )
        aiConfigItem.keyEquivalentModifierMask = [.command]
        aiConfigItem.target = target
        menu.addItem(aiConfigItem)

        let undoItem = NSMenuItem(
            title: "Undo Last Action",
            action: #selector(statusMenuUndo),
            keyEquivalent: ""
        )
        undoItem.target = target
        menu.addItem(undoItem)

        let updateItem = NSMenuItem(
            title: "Check for Updates…",
            action: #selector(statusMenuCheckUpdates),
            keyEquivalent: ""
        )
        updateItem.target = target
        menu.addItem(updateItem)

        menu.addItem(.separator())

        let quitItem = NSMenuItem(
            title: "Quit Tori",
            action: #selector(statusMenuQuit),
            keyEquivalent: "q"
        )
        quitItem.keyEquivalentModifierMask = [.command]
        quitItem.target = target
        menu.addItem(quitItem)
    }

    @objc private func statusMenuAskTori() {
        viewModel.openPrompt()
    }

    @objc private func statusMenuSnipRegion() {
        performInteractiveRegionSnip()
    }

    @objc private func statusMenuReopenReader() {
        viewModel.reopenReader()
    }

    @objc private func statusMenuCloseReader() {
        viewModel.closeReader()
    }

    @objc private func statusMenuToggleOwl() {
        viewModel.toggleOwlVisibility()
    }

    @objc private func statusMenuTogglePause() {
        viewModel.togglePause()
    }

    @objc private func statusMenuToggleLaunchAtLogin() {
        viewModel.toggleLaunchAtLogin()
    }

    @objc private func statusMenuToggleHoldFn() {
        viewModel.toggleHoldFn()
    }

    @objc private func statusMenuSmartAutofill() {
        autofillEngine.triggerSmartFill()
    }

    @objc private func statusMenuToggleAutofill() {
        if !viewModel.autofillEnabled {
            _ = autofillEngine.requestAccessibilityTrustIfNeeded(promptIfUntrusted: true)
        }
        _ = viewModel.sendCommand?(["type": "toggle_autofill"])
    }

    @objc private func statusMenuOpenAutofillProfile() {
        autofillOverlay.openProfileManager()
    }

    @objc private func statusMenuOpenAIConfig() {
        viewModel.openAIConfig()
    }

    @objc private func statusMenuUndo() {
        viewModel.triggerUndo()
    }

    @objc private func statusMenuCheckUpdates() {
        viewModel.checkForUpdates(openReaderOnResult: true)
    }

    @objc private func statusMenuQuit() {
        NSApp.terminate(nil)
    }

    private func registerGlobalOptionSpaceHotKey() {
        var eventSpec = EventTypeSpec(
            eventClass: OSType(kEventClassKeyboard),
            eventKind: UInt32(kEventHotKeyPressed)
        )
        InstallEventHandler(
            GetApplicationEventTarget(),
            { _, event, _ -> OSStatus in
                var hkID = EventHotKeyID()
                let status = GetEventParameter(
                    event,
                    EventParamName(kEventParamDirectObject),
                    EventParamType(typeEventHotKeyID),
                    nil,
                    MemoryLayout<EventHotKeyID>.size,
                    nil,
                    &hkID
                )
                let pressedID = (status == noErr) ? hkID.id : 1
                Task { @MainActor in
                    if pressedID == 2 {
                        CompanionAppController.shared?.triggerRegionSnipFromHotkey()
                    } else if pressedID == 3 {
                        CompanionAppController.shared?.triggerAutofillFromHotkey()
                    } else {
                        CompanionAppController.shared?.toggleInlinePromptFromHotkey()
                    }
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
        let snipHotKeyID = EventHotKeyID(signature: OSType(0x434C_4147), id: 2)
        RegisterEventHotKey(
            UInt32(kVK_Space),
            UInt32(optionKey | shiftKey),
            snipHotKeyID,
            GetApplicationEventTarget(),
            0,
            &snipHotKeyRef
        )
        let autofillHotKeyID = EventHotKeyID(signature: OSType(0x434C_4147), id: 3)
        RegisterEventHotKey(
            UInt32(kVK_ANSI_A),
            UInt32(optionKey),
            autofillHotKeyID,
            GetApplicationEventTarget(),
            0,
            &autofillHotKeyRef
        )
    }

    private func registerHoldFnVoiceMonitor() {
        flagsGlobalMonitor = NSEvent.addGlobalMonitorForEvents(matching: .flagsChanged) { [weak self] event in
            Task { @MainActor in self?.handleFlagsChanged(event.modifierFlags) }
        }
        flagsLocalMonitor = NSEvent.addLocalMonitorForEvents(matching: .flagsChanged) { [weak self] event in
            Task { @MainActor in self?.handleFlagsChanged(event.modifierFlags) }
            return event
        }
    }

    private func handleFlagsChanged(_ flags: NSEvent.ModifierFlags) {
        guard viewModel.holdFnEnabled, !viewModel.isPaused else { return }
        let fnDown = flags.contains(.function)
        let disallowed = !flags.intersection([.command, .control, .option]).isEmpty
        let dictationOnly = flags.contains(.shift)

        if fnDown && !disallowed {
            guard !fnHoldActive, fnHoldTask == nil else { return }
            fnHoldTask = Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: 180_000_000)
                guard !Task.isCancelled, let self = self else { return }
                self.fnHoldActive = true
                self.fnHoldTask = nil
                self.viewModel.beginHoldToTalk(dictationOnly: dictationOnly)
            }
        } else {
            fnHoldTask?.cancel()
            fnHoldTask = nil
            if fnHoldActive {
                fnHoldActive = false
                viewModel.endHoldToTalk()
            }
        }
    }

    private func resolveClipProbeBinary() -> String? {
        if let resURL = Bundle.main.resourceURL {
            let bundled = resURL.appendingPathComponent("runtime/bin/clipprobe").path
            if FileManager.default.isExecutableFile(atPath: bundled) { return bundled }
        }
        let execDir = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath().deletingLastPathComponent()
        let sibling = execDir.appendingPathComponent("clipprobe").path
        return FileManager.default.isExecutableFile(atPath: sibling) ? sibling : nil
    }

    private func captureCursorContextAsync() {
        guard let probeBin = resolveClipProbeBinary() else { return }
        let cropPath = stateDir.appendingPathComponent("cursor_crop.png").path
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: probeBin)
            proc.arguments = ["--cursor-context", cropPath]
            let pipe = Pipe()
            proc.standardOutput = pipe
            proc.standardError = FileHandle.nullDevice
            do {
                try proc.run()
                proc.waitUntilExit()
                guard proc.terminationStatus == 0 else { return }
                let rawData = pipe.fileHandleForReading.readDataToEndOfFile()
                guard !rawData.isEmpty else { return }
                Task { @MainActor [weak self] in
                    guard let self = self,
                          let dict = (try? JSONSerialization.jsonObject(with: rawData)) as? [String: Any],
                          (dict["blocked"] as? Bool) != true else { return }
                    self.viewModel.cursorContext = dict
                    if self.viewModel.clipboardBadge == nil,
                       let app = dict["app"] as? String, !app.isEmpty {
                        self.viewModel.clipboardBadge = "Pointer · \(app)"
                        if let elText = dict["element_text"] as? String, !elText.isEmpty {
                            self.viewModel.clipboardPreview = String(elText.prefix(72))
                        }
                    }
                }
            } catch {}
        }
    }

    private func resolveClipAgentCLI() -> String? {
        if let explicit = clipagentBinPath, FileManager.default.isExecutableFile(atPath: explicit) {
            return explicit
        }
        if (Bundle.main.infoDictionary?["ToriUseBundledRuntime"] as? Bool) == true,
           let resURL = Bundle.main.resourceURL {
            let bundled = resURL.appendingPathComponent("runtime/bin/tori").path
            if FileManager.default.isExecutableFile(atPath: bundled) {
                return bundled
            }
        }
        for key in ["ToriBinPath", "ClipAgentBinPath"] {
            if let plistPath = Bundle.main.infoDictionary?[key] as? String,
               FileManager.default.isExecutableFile(atPath: plistPath) {
                return plistPath
            }
        }
        if let resURL = Bundle.main.resourceURL {
            let bundledFallback = resURL.appendingPathComponent("runtime/bin/tori").path
            if FileManager.default.isExecutableFile(atPath: bundledFallback) {
                return bundledFallback
            }
        }
        let execURL = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath()
        for name in ["tori", "clipagent"] {
            let sibling = execURL.deletingLastPathComponent().appendingPathComponent(name).path
            if FileManager.default.isExecutableFile(atPath: sibling) {
                return sibling
            }
        }
        return nil
    }

    private func ensureWatcherRunning() {
        guard spawnWatcher, !isStoppingWatcher, watcherRestartTask == nil else { return }
        if let proc = watcherProcess, proc.isRunning {
            return
        }
        let sockURL = stateDir.appendingPathComponent("companion.sock")
        startWatcherDaemon(sockPath: sockURL.path)
    }

    private func startWatcherDaemon(sockPath: String) {
        guard !isStoppingWatcher, let cli = resolveClipAgentCLI() else { return }
        watcherRestartTask?.cancel()
        watcherRestartTask = nil
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)

        // Terminate any lingering orphan watcher PID (including legacy ~/.clipagent) and unlink stale socket
        // BEFORE starting IPC client so CompanionSocketClient only ever connects to the fresh watcher daemon!
        var pidFiles: [URL] = [stateDir.appendingPathComponent("watcher.pid")]
        let defaultToriDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".tori")
        if stateDir.standardizedFileURL == defaultToriDir.standardizedFileURL {
            pidFiles.append(
                FileManager.default.homeDirectoryForCurrentUser
                    .appendingPathComponent(".clipagent")
                    .appendingPathComponent("watcher.pid")
            )
        }
        for pidURL in pidFiles {
            if let pidText = try? String(contentsOf: pidURL, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines),
               let oldPid = Int32(pidText),
               oldPid > 1 {
                Darwin.kill(oldPid, SIGTERM)
            }
        }
        try? FileManager.default.removeItem(atPath: sockPath)

        let logURL = stateDir.appendingPathComponent("companion-watch.log")
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        let logHandle = try? FileHandle(forWritingTo: logURL)
        logHandle?.seekToEndOfFile()

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: cli)
        proc.arguments = [
            "watch",
            "--ask-first",
            "--companion-sock", sockPath,
            "--parent-pid", "\(ProcessInfo.processInfo.processIdentifier)",
            "--state-dir", stateDir.path,
        ]
        if let lh = logHandle {
            proc.standardOutput = lh
            proc.standardError = lh
        }
        proc.terminationHandler = { [weak self] terminated in
            DispatchQueue.main.async {
                guard let self = self,
                      !self.isStoppingWatcher,
                      self.spawnWatcher,
                      self.watcherProcess === terminated else { return }
                self.watcherProcess = nil
                let uptime = self.watcherLastLaunchAt.map { Date().timeIntervalSince($0) } ?? 0
                if uptime > 15.0 {
                    self.watcherRestartAttempt = 0
                }
                let delays: [TimeInterval] = [0.4, 1.0, 2.0, 5.0]
                let delay = delays[min(self.watcherRestartAttempt, delays.count - 1)]
                self.watcherRestartAttempt += 1
                fputs("[Tori] Watcher exited unexpectedly (status=\(terminated.terminationStatus)); restarting in \(delay)s\n", stderr)
                self.watcherRestartTask?.cancel()
                let restartItem = DispatchWorkItem { [weak self] in
                    guard let self = self, !self.isStoppingWatcher, self.spawnWatcher else { return }
                    self.watcherRestartTask = nil
                    self.startWatcherDaemon(sockPath: sockPath)
                }
                self.watcherRestartTask = restartItem
                DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: restartItem)
            }
        }
        do {
            watcherLastLaunchAt = Date()
            try proc.run()
            self.watcherProcess = proc
        } catch {
            // Daemon unavailable
        }
    }

    private func stopWatcherDaemon() {
        isStoppingWatcher = true
        watcherRestartTask?.cancel()
        watcherRestartTask = nil
        guard let proc = watcherProcess else { return }
        watcherProcess = nil
        if proc.isRunning {
            proc.terminate()
        }
    }
}

// MARK: - CLI Entrypoint & Headless Self-Test

struct CompanionCLIOptions {
    var selfTest: Bool = false
    var noSpawn: Bool = false
    var hasExplicitStateDir: Bool = false
    var stateDir: URL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".tori")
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

func runToriCompanionMain() {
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
    store.save(
        CompanionUIState(
            x: 1120.0,
            y: 42.0,
            showOwl: true,
            readerX: 880.0,
            readerY: 220.0,
            readerWidth: 540.0,
            readerHeight: 460.0,
            readerRightX: 1420.0,
            readerTopY: 680.0
        )
    )
    let loaded = store.load()
    guard loaded.x == 1120.0,
          loaded.y == 42.0,
          loaded.showOwl == true,
          loaded.readerX == 880.0,
          loaded.readerY == 220.0,
          loaded.readerWidth == 540.0,
          loaded.readerHeight == 460.0,
          loaded.readerRightX == 1420.0,
          loaded.readerTopY == 680.0 else {
        fputs("UIStateStore roundtrip failed\n", stderr)
        exit(1)
    }

    let sampleMarkdown = """
    This Swift function uses (`CGEvent`) to simulate **Command + V** at the system level.

    ### How it works:
    1.
    Creates an event source
    - Posts key down and key up

    ```swift
    let vKeyCode: CGKeyCode = 9
    ```
    """
    let mdBlocks = parseMarkdownBlocks(sampleMarkdown)
    guard mdBlocks.count == 5 else {
        fputs("Expected 5 parsed Markdown blocks, got \(mdBlocks.count)\n", stderr)
        exit(1)
    }
    guard case .heading(_, 3, "How it works:") = mdBlocks[1],
          case .numberedItem(_, _, "1.", "Creates an event source") = mdBlocks[2],
          case .bulletItem(_, _, "Posts key down and key up") = mdBlocks[3],
          case .codeBlock(_, "swift", "let vKeyCode: CGKeyCode = 9") = mdBlocks[4] else {
        fputs("Markdown block structure mismatch: \(mdBlocks)\n", stderr)
        exit(1)
    }
    let inlinePlain = String(styledInlineMarkdown("Uses `CGEvent` and **Command + V**", baseFontSize: 13.4).characters)
    guard inlinePlain == "Uses CGEvent and Command + V" else {
        fputs("Inline Markdown failed to strip raw punctuation: \(inlinePlain)\n", stderr)
        exit(1)
    }

    let linkedAttr = styledInlineMarkdown(
        "Visit [Tori Repo](https://github.com/Jackpkn/clipagent) or https://example.com/docs",
        baseFontSize: 13.4
    )
    let detectedLinks = linkedAttr.runs.compactMap { $0.link?.absoluteString }
    guard detectedLinks.contains("https://github.com/Jackpkn/clipagent"),
          detectedLinks.contains("https://example.com/docs") else {
        fputs("Expected both Markdown links and bare URLs to be clickable, got \(detectedLinks)\n", stderr)
        exit(1)
    }

    let tableAndQuoteMarkdown = """
    > First blockquote line
    > Second blockquote line

    | Feature | Mode | Latency |
    | :--- | :---: | ---: |
    | SSE Stream | Live | 300ms |
    | URL Reader | Safe | 400ms |
    """
    let richBlocks = parseMarkdownBlocks(tableAndQuoteMarkdown)
    guard richBlocks.count == 2,
          case .quote(_, let joinedQuote) = richBlocks[0],
          joinedQuote == "First blockquote line\nSecond blockquote line",
          case .table(_, let tblHeaders, let tblAligns, let tblRows) = richBlocks[1],
          tblHeaders == ["Feature", "Mode", "Latency"],
          tblAligns.count == 3,
          tblRows.count == 2,
          tblRows[0] == ["SSE Stream", "Live", "300ms"] else {
        fputs("Expected coalesced quote + parsed GFM table, got \(richBlocks)\n", stderr)
        exit(1)
    }
    let tableReplySize = estimateIdealReaderSize(
        for: DoneResultItem(
            title: "Comparison",
            subtitle: "",
            body: tableAndQuoteMarkdown,
            status: "answered",
            canUndo: false
        )
    )
    guard tableReplySize.width == ReaderLayoutMetrics.codePanelWidth else {
        fputs("Table-containing reply should widen to codePanelWidth, got \(tableReplySize)\n", stderr)
        exit(1)
    }

    let shortReplySize = estimateIdealReaderSize(
        for: DoneResultItem(
            title: "Hey there!",
            subtitle: "Ready",
            body: "Hey! Not much—just here and ready to help. Let me know if you want to explain or debug the code on your clipboard, run a command, or set up a task!",
            status: "answered",
            canUndo: false
        )
    )
    guard shortReplySize.width == ReaderLayoutMetrics.prosePanelWidth,
          shortReplySize.height >= ReaderLayoutMetrics.minAutoHeight,
          shortReplySize.height < 230.0 else {
        fputs("Short prose reply should auto-hug compactly, got \(shortReplySize)\n", stderr)
        exit(1)
    }

    let codeReplySize = estimateIdealReaderSize(
        for: DoneResultItem(
            title: "Code",
            subtitle: "",
            body: sampleMarkdown,
            status: "answered",
            canUndo: false
        )
    )
    guard codeReplySize.width == ReaderLayoutMetrics.codePanelWidth else {
        fputs("Code-containing reply should widen to codePanelWidth, got \(codeReplySize)\n", stderr)
        exit(1)
    }

    let longProseBody = (1...55)
        .map { "Line \($0): Detailed architectural explanation of how Tori watches clipboard changes safely." }
        .joined(separator: "\n\n")
    let longReplySize = estimateIdealReaderSize(
        for: DoneResultItem(
            title: "Deep Dive",
            subtitle: "",
            body: longProseBody,
            status: "answered",
            canUndo: false
        )
    )
    guard longReplySize.width == ReaderLayoutMetrics.prosePanelWidth,
          longReplySize.height == ReaderLayoutMetrics.maxAutoHeight else {
        fputs("Long prose reply should cap height at maxAutoHeight, got \(longReplySize)\n", stderr)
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
    MainActor.assumeIsolated {
        let spriteView = CGAnimatedImageNSView(frame: NSRect(x: 0, y: 0, width: 112, height: 112))
        guard spriteView.hitTest(NSPoint(x: 56, y: 56)) == nil else {
            fputs("CGAnimatedImageNSView must pass hitTest through to SwiftUI Button\n", stderr)
            exit(1)
        }
        let testReader = OutputReaderPanel(
            contentRect: NSRect(x: 100, y: 100, width: 516, height: 456),
            styleMask: [.borderless, .nonactivatingPanel, .resizable],
            backing: .buffered,
            defer: true
        )
        guard testReader.styleMask.contains(.resizable), !testReader.styleMask.contains(.titled) else {
            fputs("OutputReaderPanel should be borderless and resizable\n", stderr)
            exit(1)
        }

        let vm = CompanionViewModel()
        vm.togglePrompt()
        guard case .prompt = vm.mode else {
            fputs("Expected .prompt after togglePrompt()\n", stderr)
            exit(1)
        }
        vm.togglePrompt()
        guard case .idle = vm.mode else {
            fputs("Expected .idle after second togglePrompt()\n", stderr)
            exit(1)
        }
        vm.handleServerEvent([
            "type": "nudge",
            "source_app": "Chrome",
            "title": "Copied in Chrome",
            "subtitle": "Kubernetes",
            "can_mute_app": true,
            "micro_actions": [],
        ])
        guard case .prompt = vm.mode,
              !vm.promptAutoFocus,
              vm.clipboardPreview == "Kubernetes",
              vm.owlMood == .typing else {
            fputs("Expected copy event to open non-intrusive Ask bar (.prompt) with eye-tracking mood\n", stderr)
            exit(1)
        }
        // Verify typing eye-tracking moves left-to-right smoothly across characters
        vm.promptText = ""
        let gazeStart = vm.typingGazeX
        vm.promptText = "Explain how Kubernetes schedules pods"
        let gazeEnd = vm.typingGazeX
        guard gazeStart < -0.5, gazeEnd > 0.5 else {
            fputs("Expected typingGazeX to sweep left-to-right (\(gazeStart) -> \(gazeEnd))\n", stderr)
            exit(1)
        }
        vm.promptText = ""

        vm.handleServerEvent([
            "type": "stream_chunk",
            "title": "Swift CGEvent",
            "body": "Streaming partial explanation…",
        ])
        guard vm.isStreamingOutput,
              vm.isReaderVisible,
              let firstStreamID = vm.activeOutput?.id else {
            fputs("Expected stream_chunk to open OutputReaderPanel immediately in streaming mode\n", stderr)
            exit(1)
        }
        vm.handleServerEvent([
            "type": "stream_chunk",
            "title": "Swift CGEvent Command+V Paste",
            "body": "Streaming partial explanation… plus second chunk!",
        ])
        guard vm.activeOutput?.id == firstStreamID else {
            fputs("Subsequent stream_chunk must preserve activeOutput UUID\n", stderr)
            exit(1)
        }

        vm.handleServerEvent([
            "type": "done",
            "status": "answered",
            "title": "Swift CGEvent Command+V Paste",
            "subtitle": "Simulates Command + V",
            "body": sampleMarkdown,
            "can_undo": false,
        ])
        guard vm.isReaderVisible,
              !vm.isStreamingOutput,
              vm.activeOutput?.id == firstStreamID,
              vm.activeOutput?.title == "Swift CGEvent Command+V Paste",
              case .idle = vm.mode else {
            fputs("Expandable output should finalize streamed UUID in OutputReaderPanel while keeping Owl mode .idle\n", stderr)
            exit(1)
        }

        vm.minimizeReader()
        guard !vm.isReaderVisible, vm.hasMinimizedOutput else {
            fputs("Minimize should hide OutputReaderPanel while preserving activeOutput\n", stderr)
            exit(1)
        }
        vm.reopenReader()
        guard vm.isReaderVisible, !vm.hasMinimizedOutput else {
            fputs("Reopen should restore OutputReaderPanel\n", stderr)
            exit(1)
        }

        vm.submitRefinement("Convert to Python", previousOutput: sampleMarkdown)
        guard vm.isRefiningOutput, vm.isReaderVisible, case .idle = vm.mode else {
            fputs("In-place follow-up should keep OutputReaderPanel open in refining state\n", stderr)
            exit(1)
        }

        var sentPayloads: [[String: Any]] = []
        var mockSendResult = true
        vm.sendCommand = { payload in
            sentPayloads.append(payload)
            return mockSendResult
        }

        vm.closeReader()
        guard !vm.isReaderVisible,
              vm.activeOutput == nil,
              !vm.isRefiningOutput,
              sentPayloads.last?["type"] as? String == "clear_session" else {
            fputs("Close should clear OutputReaderPanel state and emit clear_session\n", stderr)
            exit(1)
        }

        vm.openPromptWithSnippedRegion("/tmp/fake-snip.png")
        guard case .prompt = vm.mode,
              vm.customImagePath == "/tmp/fake-snip.png",
              vm.clipboardBadge == "Region" else {
            fputs("openPromptWithSnippedRegion should populate customImagePath and Region badge\n", stderr)
            exit(1)
        }
        vm.submitPrompt()
        guard sentPayloads.last?["type"] as? String == "prompt_submit",
              sentPayloads.last?["image_path"] as? String == "/tmp/fake-snip.png",
              vm.customImagePath.isEmpty else {
            fputs("Submitting snipped region should forward image_path and reset customImagePath\n", stderr)
            exit(1)
        }

        vm.handleServerEvent([
            "type": "confirm_command",
            "title": "Clean temp folder",
            "command": "rm -rf ~/Downloads/old-build",
            "reasoning": "Removes stale build folder",
        ])
        guard case .confirmCommand(let pendingCmd) = vm.mode,
              pendingCmd.command == "rm -rf ~/Downloads/old-build" else {
            fputs("Expected confirm_command event to enter .confirmCommand mode\n", stderr)
            exit(1)
        }
        vm.respondCommandConfirmation(approved: false)
        guard case .idle = vm.mode else {
            fputs("Cancelling command confirmation should return capsule to .idle\n", stderr)
            exit(1)
        }

        vm.handleServerEvent([
            "type": "done",
            "status": "created_todo",
            "title": "Added Reminder",
            "subtitle": "Pay bill tomorrow",
            "body": "Pay electricity bill tomorrow morning in full across all accounts",
            "can_undo": true,
        ])
        guard !vm.isReaderVisible, case .done = vm.mode else {
            fputs("Short reminder confirmations should remain compact Owl toasts\n", stderr)
            exit(1)
        }

        vm.handleServerEvent([
            "type": "status",
            "paused": false,
            "autostart": true,
            "backend": "gemini",
            "preferred_backend": "gemini",
            "preferred_model": "gemini-2.5-flash",
            "model": "gemini-2.5-flash",
            "api_key_hint": "AIza••••9999",
        ])
        guard vm.activeBackend == "gemini",
              vm.preferredBackend == "gemini",
              vm.preferredModel == "gemini-2.5-flash",
              vm.activeModel == "gemini-2.5-flash",
              vm.apiKeyHint == "AIza••••9999",
              vm.launchAtLogin == true else {
            fputs("Expected status event to sync active backend, model, and api_key_hint\n", stderr)
            exit(1)
        }

        vm.openAIConfig()
        guard vm.isAIConfigVisible,
              vm.draftBackend == "gemini",
              vm.draftModel == "gemini-2.5-flash" else {
            fputs("openAIConfig should populate draftBackend and draftModel from current settings\n", stderr)
            exit(1)
        }
        vm.draftBackend = "ollama"
        vm.draftModel = "gemma4:26b"
        vm.draftApiKey = "AIzaSyExampleTestKey1234"
        vm.saveAIConfig()
        guard !vm.isAIConfigVisible,
              sentPayloads.last?["type"] as? String == "update_ai_config",
              sentPayloads.last?["backend"] as? String == "ollama",
              sentPayloads.last?["model"] as? String == "gemma4:26b",
              sentPayloads.last?["api_key"] as? String == "AIzaSyExampleTestKey1234" else {
            fputs("saveAIConfig should emit update_ai_config payload and close sheet\n", stderr)
            exit(1)
        }

        let statusMenu = NSMenu()
        CompanionAppController.populateStatusMenu(statusMenu, for: vm, target: nil)
        let titles = statusMenu.items.map(\.title)
        guard statusMenu.items.count >= 11,
              titles.contains("Ask Tori"),
              titles.contains("Snip Screen Region"),
              titles.contains("Hide Floating Owl"),
              titles.contains("AI Model & API Key…"),
              titles.contains("Check for Updates…"),
              titles.contains("Quit Tori") else {
            fputs("Status menu missing expected items: \(titles)\n", stderr)
            exit(1)
        }

        let perms = collectPermissionHealth(
            screenGranted: true,
            micGranted: false,
            speechGranted: true,
            accessibilityGranted: false
        )
        guard perms.count == 3,
              perms[0].granted == true,
              perms[1].granted == false,
              perms[1].settingsURL.contains("Privacy_Microphone"),
              perms[2].settingsURL.contains("Privacy_Accessibility") else {
            fputs("collectPermissionHealth failed: \(perms)\n", stderr)
            exit(1)
        }

        guard compareSemVer("v1.10.0", "1.4.0") == .orderedDescending,
              compareSemVer("1.4", "1.4.0") == .orderedSame,
              compareSemVer("1.3.9", "1.4.0") == .orderedAscending else {
            fputs("SemVer comparison failed\n", stderr)
            exit(1)
        }
        let releaseSampleJSON = """
        {
          "tag_name": "v1.5.0",
          "html_url": "https://github.com/Jackpkn/clipagent/releases/tag/v1.5.0",
          "body": "Faster Finder PDF reader",
          "assets": [
            {"name": "Tori-1.5.0.dmg", "browser_download_url": "https://github.com/Jackpkn/clipagent/releases/download/v1.5.0/Tori-1.5.0.dmg"}
          ]
        }
        """.data(using: .utf8)!
        guard let parsedRelease = parseGitHubLatestRelease(releaseSampleJSON, currentVersion: "1.4.0"),
              parsedRelease.isUpdateAvailable,
              parsedRelease.latestVersion == "1.5.0",
              parsedRelease.dmgURL?.hasSuffix("Tori-1.5.0.dmg") == true else {
            fputs("parseGitHubLatestRelease failed\n", stderr)
            exit(1)
        }

        vm.handleServerEvent([
            "type": "nudge",
            "source_app": "Finder",
            "has_image": false,
            "has_file": true,
            "title": "Copied file in Finder",
            "subtitle": "Resume.pdf",
            "can_mute_app": true,
            "micro_actions": [],
        ])
        guard vm.clipboardBadge == "File",
              vm.clipboardPreview == "Resume.pdf",
              vm.promptPlaceholder == "Ask about this file…" else {
            fputs("Expected Finder file nudge to set File badge & placeholder\n", stderr)
            exit(1)
        }
        vm.closePrompt()

        vm.handleServerEvent([
            "type": "stream_chunk",
            "title": "Partial Stream",
            "body": "First paragraph streamed before Stop…",
        ])
        guard vm.isStreamingOutput, vm.isReaderVisible else {
            fputs("Expected streaming state before cancelActiveRequest\n", stderr)
            exit(1)
        }
        vm.cancelActiveRequest()
        guard !vm.isStreamingOutput,
              vm.isReaderVisible,
              vm.activeOutput?.body == "First paragraph streamed before Stop…",
              sentPayloads.last?["type"] as? String == "cancel_request" else {
            fputs("cancelActiveRequest during stream should preserve partial output and emit cancel_request\n", stderr)
            exit(1)
        }

        vm.handleServerEvent(["type": "thinking", "subtitle": "Reading copied link…"])
        guard case .thinking = vm.mode else {
            fputs("Expected .thinking before cancelActiveRequest\n", stderr)
            exit(1)
        }
        vm.cancelActiveRequest()
        guard case .idle = vm.mode else {
            fputs("cancelActiveRequest during .thinking should return mode to .idle\n", stderr)
            exit(1)
        }

        // --- Watch Alert Tests ---
        vm.handleServerEvent([
            "type": "watch_alert",
            "notification_id": "notif_test_123",
            "intent_id": "intent_test_456",
            "open_loop_id": "loop_test_789",
            "title": "Flight Booking Follow-up",
            "summary": "Check flight prices to SFO for upcoming conference",
            "evidence_urls": ["https://example.com/flight", "http://tracker.example.com"],
        ])
        guard case .watchAlert(let alert) = vm.mode,
              alert.notificationId == "notif_test_123",
              alert.intentId == "intent_test_456",
              alert.openLoopId == "loop_test_789",
              alert.title == "Flight Booking Follow-up",
              alert.summary == "Check flight prices to SFO for upcoming conference",
              alert.evidenceUrls == ["https://example.com/flight", "http://tracker.example.com"],
              vm.autoCollapseTask == nil else {
            fputs("Expected .watchAlert mode with correct fields and cancelled autoCollapseTask\n", stderr)
            exit(1)
        }

        // Action: draft_plan
        vm.respondWatchAlert(action: "draft_plan")
        guard case .thinking = vm.mode,
              let lastDraft = sentPayloads.last,
              lastDraft["type"] as? String == "watch_alert_response",
              lastDraft["action"] as? String == "draft_plan",
              lastDraft["notification_id"] as? String == "notif_test_123",
              lastDraft["intent_id"] as? String == "intent_test_456",
              lastDraft["open_loop_id"] as? String == "loop_test_789" else {
            fputs("respondWatchAlert(action: draft_plan) failed payload or thinking mode assertion\n", stderr)
            exit(1)
        }

        // Server responds to draft_plan with done event
        vm.handleServerEvent([
            "type": "done",
            "status": "answered",
            "title": "Action Plan Draft",
            "subtitle": "Flight Booking Plan",
            "body": "## Draft Plan\n\n[Open Draft](file:///tmp/test-draft.md)\n\nSteps:\n1. Check airline deals",
            "can_undo": false,
        ])
        guard vm.activeOutput?.hasExpandableCard == true,
              vm.isReaderVisible == true,
              case .idle = vm.mode else {
            fputs("Done event after draft_plan should open OutputReaderPanel with expandable card\n", stderr)
            exit(1)
        }
        vm.closeReader()

        // Action: snooze_30d
        vm.handleServerEvent([
            "type": "watch_alert",
            "notification_id": "notif_test_snooze",
            "intent_id": "intent_test_snooze",
            "open_loop_id": "loop_test_snooze",
            "title": "Snooze Test Alert",
            "summary": "Check monthly subscription",
            "evidence_urls": ["https://example.com/sub"],
        ])
        guard case .watchAlert(let snoozeAlert) = vm.mode,
              snoozeAlert.notificationId == "notif_test_snooze" else {
            fputs("Failed to re-enter .watchAlert mode\n", stderr)
            exit(1)
        }
        vm.respondWatchAlert(action: "snooze_30d")
        guard case .idle = vm.mode,
              let lastSnooze = sentPayloads.last,
              lastSnooze["type"] as? String == "watch_alert_response",
              lastSnooze["action"] as? String == "snooze_30d",
              lastSnooze["notification_id"] as? String == "notif_test_snooze",
              lastSnooze["intent_id"] as? String == "intent_test_snooze",
              lastSnooze["open_loop_id"] as? String == "loop_test_snooze" else {
            fputs("respondWatchAlert(action: snooze_30d) failed\n", stderr)
            exit(1)
        }

        // Action: confirm_goal
        vm.handleServerEvent([
            "type": "watch_alert",
            "notification_id": "notif_test_goal",
            "intent_id": "intent_test_goal",
            "open_loop_id": "loop_test_goal",
            "title": "Goal Test Alert",
            "summary": "Prepare quarterly review",
            "evidence_urls": [],
        ])
        vm.respondWatchAlert(action: "confirm_goal")
        guard case .idle = vm.mode,
              sentPayloads.last?["action"] as? String == "confirm_goal" else {
            fputs("respondWatchAlert(action: confirm_goal) failed\n", stderr)
            exit(1)
        }

        // Action: not_relevant
        vm.handleServerEvent([
            "type": "watch_alert",
            "notification_id": "notif_test_nr",
            "intent_id": "",
            "open_loop_id": "",
            "title": "Not Relevant Test",
            "summary": "Spam loop",
            "evidence_urls": [],
        ])
        vm.respondWatchAlert(action: "not_relevant")
        guard case .idle = vm.mode,
              sentPayloads.last?["action"] as? String == "not_relevant" else {
            fputs("respondWatchAlert(action: not_relevant) failed\n", stderr)
            exit(1)
        }

        // Verify WatchAlertCapsuleView instantiation and body rendering
        let testWatchView = WatchAlertCapsuleView(alert: alert, viewModel: vm)
        _ = testWatchView.body

        // Verify disconnected send + watchdog auto-recovery prevent permanent "Thinking..." hangs
        vm.reconnectTimeoutNs = 25_000_000
        vm.thinkingTimeoutNs = 25_000_000
        mockSendResult = false
        vm.promptText = "explain this error"
        vm.submitPrompt()
        guard case .thinking(let offlineLabel) = vm.mode,
              offlineLabel.contains("Reconnecting") else {
            fputs("Disconnected submitPrompt should enter Reconnecting state immediately\n", stderr)
            exit(1)
        }
        let offlineDeadline = Date().addingTimeInterval(0.6)
        while Date() < offlineDeadline {
            RunLoop.main.run(until: Date().addingTimeInterval(0.01))
            if case .done = vm.mode { break }
        }
        guard case .done(let offlineErr) = vm.mode,
              offlineErr.status == "error",
              offlineErr.title.contains("reconnecting") else {
            fputs("Offline watchdog did not recover cleanly from stuck Thinking state: \(vm.mode)\n", stderr)
            exit(1)
        }

        // Verify connected request timeout recovery
        mockSendResult = true
        vm.promptText = "test hung request"
        vm.submitPrompt()
        let timeoutDeadline = Date().addingTimeInterval(0.6)
        while Date() < timeoutDeadline {
            RunLoop.main.run(until: Date().addingTimeInterval(0.01))
            if case .done = vm.mode { break }
        }
        guard case .done(let timeoutErr) = vm.mode,
              timeoutErr.status == "error",
              timeoutErr.title == "Request timed out" else {
            fputs("Thinking watchdog did not recover cleanly after timeout: \(vm.mode)\n", stderr)
            exit(1)
        }
        mockSendResult = true
        vm.mode = .idle

        guard runAutofillSelfTests() else {
            fputs("Autofill self-test failed\n", stderr)
            exit(1)
        }
    }
    print("COMPANION_SELF_TEST_OK UI_CLICK_HITTEST_OK READER_MARKDOWN_OK WATCH_ALERT_CARD_OK WATCHDOG_RECOVERY_OK AUTOFILL_ENGINE_OK frames=\(count) asset=\(animURL.lastPathComponent)")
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
}

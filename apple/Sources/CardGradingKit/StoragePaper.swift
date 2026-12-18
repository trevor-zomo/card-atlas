import CoreGraphics
import CoreText
import Foundation

/// A local, printable snapshot. The same ordered entries and filters drive the
/// on-screen walk. No images or scan paths are written into these documents.
public enum StoragePaper: Sendable {
    case labels([StorageContainer])
    case pulls([PullEntry])

    public var name: String {
        switch self {
        case .labels: "Storage labels"
        case .pulls: "Pull list"
        }
    }

    public func render(library: String, cards: [Card]) throws -> Data {
        let catalog = Dictionary(uniqueKeysWithValues: cards.map { ($0.id, $0) })
        func card(_ id: String) throws -> Card {
            guard let card = catalog[id] else {
                throw APIError.httpError(409, "The cards changed. Reopen this list before printing.")
            }
            return card
        }
        let output = NSMutableData()
        var page = CGRect(x: 0, y: 0, width: 612, height: 792)
        guard let sink = CGDataConsumer(data: output),
              let pdf = CGContext(consumer: sink, mediaBox: &page, nil) else { throw CocoaError(.fileWriteUnknown) }
        let paper = Sheet(pdf: pdf)
        switch self {
        case .labels(let containers):
            let entries = try containers.map { container in
                let group = try container.cardIDs.map(card)
                var seen = Set<String>()
                let contents = group.compactMap { c -> String? in
                    let divider = c.location?.divider ?? ""
                    let identified = !c.cardCode.isEmpty && !c.year.isEmpty && !c.brand.isEmpty
                    let text = !divider.isEmpty ? divider : identified ? SetInventory.title(year: c.year, brand: c.brand) : ""
                    return !text.isEmpty && seen.insert(text).inserted ? text : nil
                }
                return (container.title, group.count, contents)
            }
            let perPage = 8
            for (index, label) in entries.enumerated() {
                let slot = index % perPage
                if slot == 0 { paper.start(title: name, library: library, index: index, total: entries.count, perPage: perPage) }
                let x = CGFloat(slot % 2) * 278 + 34
                let y = CGFloat(slot / 2) * 168 + 84
                paper.box(x, y, 266, 154)
                paper.lines(library, x + 14, y + 14, width: 238, size: 10, muted: true)
                paper.lines(label.0, x + 14, y + 33, width: 238, size: 18, bold: true, rows: 2)
                paper.lines("\(label.1) \(label.1 == 1 ? "card" : "cards")", x + 14, y + 82, width: 238, size: 12, bold: true)
                let details = Array(label.2.prefix(3)) + (label.2.count > 3 ? ["+\(label.2.count - 3) more"] : [])
                paper.lines(details.joined(separator: " · "), x + 14, y + 105, width: 238, size: 11, muted: true, rows: 2)
                if slot == perPage - 1 || index + 1 == entries.count { pdf.endPDFPage() }
            }
        case .pulls(let entries):
            let rows = try entries.map { (try card($0.id), $0) }
            let perPage = 11
            for (index, row) in rows.enumerated() {
                let (card, entry) = row
                let slot = index % perPage
                if slot == 0 {
                    paper.start(title: "\(name) · \(entries.count)", library: library,
                                index: index, total: rows.count, perPage: perPage)
                    for (x, title) in [(34,"Out"),(64,"Back"),(102,"Location"),(264,"Card"),(420,"Reasons")] {
                        paper.lines(title, CGFloat(x), 72, width: 120, size: 10, bold: true)
                    }
                }
                let y = CGFloat(slot) * 60 + 92
                paper.rule(y)
                paper.check(x: 36, y: y + 21, marked: entry.state != "waiting")
                paper.check(x: 68, y: y + 21, marked: entry.state == "returned")
                paper.lines(card.location?.title ?? card.batch, 102, y + 7, width: 154, size: 10.5, bold: true, rows: 2)
                paper.lines(entry.id, 102, y + 39, width: 154, size: 9, muted: true)
                let number = card.cardNumber.isEmpty ? "" : " #\(card.cardNumber)"
                let title = card.player.isEmpty ? "Unidentified" : CardLogic.nice(card.player)
                paper.lines(title + number, 264, y + 7, width: 148, size: 10.5, bold: true, rows: 2)
                let details = [SetInventory.title(year: card.year, brand: card.brand), card.copyLabel]
                paper.lines(card.cardCode.isEmpty ? "Check identity" : details.filter { !$0.isEmpty }.joined(separator: " · "),
                            264, y + 39, width: 148, size: 9, muted: true)
                paper.lines(entry.reasons, 420, y + 7, width: 158, size: 10.5, rows: 3)
                if slot == perPage - 1 || index + 1 == rows.count {
                    paper.rule(y + 60)
                    pdf.endPDFPage()
                }
            }
        }
        pdf.closePDF()
        return output as Data
    }
}

private struct Sheet {
    let pdf: CGContext

    func start(title: String, library: String, index: Int, total: Int, perPage: Int) {
        pdf.beginPDFPage(nil)
        pdf.setLineWidth(0.6)
        pdf.setStrokeColor(gray: 0.65, alpha: 1)
        lines(title, 34, 24, width: 400, size: 19, bold: true)
        lines(library, 34, 49, width: 410, size: 10, muted: true)
        lines("Page \(index / perPage + 1) of \((total + perPage - 1) / perPage)", 498, 30, width: 88, size: 10)
    }

    func rule(_ y: CGFloat) {
        pdf.move(to: CGPoint(x: 34, y: 792 - y))
        pdf.addLine(to: CGPoint(x: 578, y: 792 - y))
        pdf.strokePath()
    }

    func box(_ x: CGFloat, _ y: CGFloat, _ width: CGFloat, _ height: CGFloat) {
        pdf.stroke(CGRect(x: x, y: 792 - y - height, width: width, height: height))
    }

    func check(x: CGFloat, y: CGFloat, marked: Bool) {
        box(x, y, 13, 13)
        if marked { lines("✓", x + 1, y - 1, width: 16, size: 12, bold: true) }
    }

    /// Wrap in the allotted column and ellipsize the last line. Coordinates
    /// are in points from the top left of a US Letter sheet.
    func lines(_ text: String, _ x: CGFloat, _ y: CGFloat, width: CGFloat, size: CGFloat,
               bold: Bool = false, muted: Bool = false, rows: Int = 1) {
        guard !text.isEmpty else { return }
        let font = CTFontCreateWithName((bold ? "HelveticaNeue-Bold" : "HelveticaNeue") as CFString, size, nil)
        let attributes: [NSAttributedString.Key: Any] = [
            .init(kCTFontAttributeName as String): font,
            .init(kCTForegroundColorAttributeName as String): CGColor(gray: muted ? 0.32 : 0.11, alpha: 1)
        ]
        let value = NSAttributedString(string: text, attributes: attributes)
        let setter = CTTypesetterCreateWithAttributedString(value)
        var offset = 0
        for row in 0..<rows where offset < value.length {
            let remaining = value.length - offset
            let fit = CTTypesetterSuggestLineBreak(setter, offset, Double(width))
            let length = row + 1 == rows ? remaining : min(remaining, max(fit, 1))
            var line = CTTypesetterCreateLine(setter, CFRange(location: offset, length: length))
            if length > fit {
                let dots = CTLineCreateWithAttributedString(NSAttributedString(string: "…", attributes: attributes))
                line = CTLineCreateTruncatedLine(line, Double(width), .end, dots) ?? dots
            }
            pdf.textPosition = CGPoint(x: x, y: 792 - y - size - CGFloat(row) * (size + 3))
            CTLineDraw(line, pdf)
            offset += length
        }
    }
}

import CoreGraphics
import Foundation
import ImageIO
import Vision

/// How sure the on-device Apple Vision reader is about a scanned card.
public enum DeviceReadConfidence: String, Sendable, Equatable {
    /// Matched uniquely to a single card in the set lists by name and printed card number.
    case sure
    /// Strong checklist candidate (likely match or size-twin such as 1975 Topps vs Mini).
    case likely
    /// Not in the cached set lists, but all four code fields (year, maker, number, player) were read by OCR.
    case ocrOnly
    /// Could not read enough to identify the card reliably; leave it unread for the model server.
    case unreadable
}

/// Text read from one side of a card scan, along with the clockwise rotation needed to turn it upright.
public struct SideOCRResult: Sendable, Equatable {
    public var lines: [ReadLine]
    /// Clockwise degrees (`0`, `90`, `180`, or `270`) needed to turn the stored image upright.
    public var rotationDegreesCW: Int

    public init(lines: [ReadLine] = [], rotationDegreesCW: Int = 0) {
        self.lines = lines
        self.rotationDegreesCW = rotationDegreesCW
    }
}

/// Evidence from each face, kept separate even when the two sets share a checklist.
public struct FaceEvidence: Codable, Sendable, Equatable {
    public var front = ""
    public var back = ""
    public var number = ""
    public var warning = ""
    public var sure = false
    public var twin = false

    // Also recognized by the library when the reader withholds the player.
    static let unconfirmedClub = "Check the club on both faces and the number beside Team Records."
    static let unconfirmedFront = "The front does not confirm this identity. Check the scan pair."
    static let clubHeading = "Check the club heading and printed number before linking team cards."
}

/// The result of reading a scanned library card on-device via Apple Vision + GuideMatcher.
public struct DeviceCardReading: Sendable, Equatable {
    public var evidence: FaceEvidence?
    public var suggestions: [GuideCandidate] = []
    public var confidence: DeviceReadConfidence
    public var year: String
    public var brand: String
    public var cardNumber: String
    public var player: String
    public var team: String
    public var playerPosition: String
    public var identifyNote: String
    public var readBy: String
    public var frontRotationCW: Int
    public var backRotationCW: Int

    public init(
        confidence: DeviceReadConfidence = .unreadable,
        year: String = "",
        brand: String = "",
        cardNumber: String = "",
        player: String = "",
        team: String = "",
        playerPosition: String = "",
        identifyNote: String = "",
        readBy: String = "device",
        frontRotationCW: Int = 0,
        backRotationCW: Int = 0
    ) {
        self.confidence = confidence
        self.year = year
        self.brand = brand
        self.cardNumber = cardNumber
        self.player = player
        self.team = team
        self.playerPosition = playerPosition
        self.identifyNote = identifyNote
        self.readBy = readBy
        self.frontRotationCW = frontRotationCW
        self.backRotationCW = backRotationCW
    }

    /// Whether enough was read to save an identification back to the server.
    public var isIdentifiable: Bool {
        confidence != .unreadable
            && !year.isEmpty
            && !brand.isEmpty
            && !cardNumber.isEmpty
            && !player.isEmpty
    }

    /// Run the same conflict checks when only physical size is unresolved.
    /// Photos still need review even when all printed fields agree.
    fileprivate var checkPrintedMatch: Bool {
        confidence == .sure || (confidence == .likely && evidence?.twin == true
            && evidence?.sure == true && evidence?.warning.isEmpty == true)
    }

    /// A generic OCR note, placeholder or proposed turn is not a review draft.
    private static func printed(_ text: String?) -> String {
        let value = (text ?? "").split(whereSeparator: \.isWhitespace).joined(separator: " ")
        switch value.uppercased().trimmingCharacters(in: CharacterSet(charactersIn: ".")) {
        case "UNKNOWN", "NONE", "N/A", "NULL", "NOT VISIBLE", "NOT AVAILABLE", "?": return ""
        default: return value
        }
    }

    var hasReviewEvidence: Bool {
        !suggestions.isEmpty || [player, cardNumber, evidence?.front, evidence?.back, evidence?.number].contains {
            !Self.printed($0).isEmpty
        }
    }

    /// Compare printed text even when OCR only reports a partial read.
    var conflictingFields: Bool {
        guard let proof = evidence else { return false }
        let front = GuideMatcher.words(Self.printed(proof.front)), back = GuideMatcher.words(Self.printed(proof.back))
        if !front.isEmpty && !back.isEmpty && front != back { return true }
        let selected = GuideMatcher.words(Self.printed(player))
        if !selected.isEmpty && [front, back].contains(where: { !$0.isEmpty && $0 != selected }) { return true }
        let number = GuideSet.numberKey(Self.printed(proof.number)), proposed = GuideSet.numberKey(Self.printed(cardNumber))
        return !number.isEmpty && !proposed.isEmpty && number != proposed
    }

    /// A genuine one-sided back does not need a front. A numbered Team
    /// Records heading can independently corroborate a club-only front.
    func disputesPair(on card: Card) -> Bool {
        !card.frontFile.isEmpty && !card.backFile.isEmpty && disputesPair
    }

    var disputesPair: Bool {
        if conflictingFields { return true }
        guard let proof = evidence, Self.printed(proof.front).isEmpty else { return false }
        let back = Self.printed(proof.back), number = Self.printed(proof.number)
        guard !back.isEmpty || !number.isEmpty else { return false }
        let warnings = [FaceEvidence.unconfirmedFront, FaceEvidence.unconfirmedClub]
        if warnings.contains(proof.warning) || warnings.contains(identifyNote) { return true }
        if proof.sure, !proof.twin, back.isEmpty, proof.warning == FaceEvidence.clubHeading { return false }
        return !number.isEmpty && (!back.isEmpty || !Self.printed(player).isEmpty)
    }
}

/// On-device Apple Vision + GuideMatcher fallback reader for scanned library cards.
///
/// Used when the server's VLM card reader is unavailable (or when the owner chooses to read cards
/// directly on this iPhone, iPad, or Mac). Detects scan rotation, reads both sides with accurate
/// Apple Vision OCR, matches against cached set checklists (plus Neural Engine FeaturePrint
/// set-likeness when indexed), and falls back to general OCR parsing for sets outside the lists.
public enum OnDeviceCardReader {

    // MARK: - Orientation Detection & Accurate OCR

    /// Detects whether a scan is turned (`0`, `90`, `180`, or `270` degrees clockwise needed to turn
    /// it upright) and returns upright `[ReadLine]` boxes plus an upright `CGImage`.
    ///
    /// Runs a single `.accurate` Vision pass when the scan is already upright, and a second pass in
    /// the detected orientation only when rotated so `ReadLine` geometry is upright for `GuideMatcher`.
    public static func detectUprightAndReadText(from imageData: Data) -> (result: SideOCRResult, uprightImage: CGImage?) {
        guard let cgImage = OnDeviceVisionEngine.decodeUprightCGImage(from: imageData) else {
            return (SideOCRResult(), nil)
        }
        return detectUprightAndReadText(in: cgImage)
    }

    public static func detectUprightAndReadText(in cgImage: CGImage) -> (result: SideOCRResult, uprightImage: CGImage?) {
        let initialObservations = recognizeAccurateText(in: cgImage, orientation: .up)
        let rotationCW = dominantFixRotationCW(from: initialObservations)

        if rotationCW == 0 {
            let lines = readLines(from: initialObservations)
            return (SideOCRResult(lines: lines, rotationDegreesCW: 0), cgImage)
        }

        let orientedObservations = recognizeAccurateText(in: cgImage, orientation: cgOrientation(forFixCW: rotationCW))
        let lines = readLines(from: orientedObservations)
        let upright = rotateCW(cgImage, degrees: rotationCW) ?? cgImage
        return (SideOCRResult(lines: lines, rotationDegreesCW: rotationCW), upright)
    }

    private static func recognizeAccurateText(
        in cgImage: CGImage,
        orientation: CGImagePropertyOrientation
    ) -> [VNRecognizedTextObservation] {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false
        request.recognitionLanguages = ["en-US"]
        do {
            try VNImageRequestHandler(cgImage: cgImage, orientation: orientation, options: [:]).perform([request])
            return request.results ?? []
        } catch {
            return []
        }
    }

    /// Determines the clockwise rotation (`0`, `90`, `180`, `270`) needed to turn the image upright
    /// from Vision's per-line baseline vectors (`topRight - topLeft` in normalized bottom-left space).
    static func dominantFixRotationCW(from observations: [VNRecognizedTextObservation]) -> Int {
        var weights: [Int: Double] = [0: 0, 90: 0, 180: 0, 270: 0]
        var totalWeight: Double = 0

        for obs in observations {
            guard let top = obs.topCandidates(1).first else { continue }
            let trimmed = top.string.trimmingCharacters(in: .whitespacesAndNewlines)
            let charCount = trimmed.filter { !$0.isWhitespace }.count
            guard charCount > 0 else { continue }

            let dx = Double(obs.topRight.x - obs.topLeft.x)
            let dy = Double(obs.topRight.y - obs.topLeft.y)
            guard hypot(dx, dy) > 1e-5 else { continue }

            let weight = Double(charCount) * Double(max(0.1, top.confidence))
            let bucket: Int
            if dx >= abs(dy) {
                bucket = 0      // reading left -> right: already upright
            } else if -dx >= abs(dy) {
                bucket = 180    // reading right -> left: upside down, turn 180°
            } else if -dy > abs(dx) {
                bucket = 270    // reading top -> bottom (stored 90° CW): turn 270° CW (90° CCW)
            } else {
                bucket = 90     // reading bottom -> top (stored 270° CW): turn 90° CW
            }
            weights[bucket, default: 0] += weight
            totalWeight += weight
        }

        guard totalWeight > 0 else { return 0 }
        let best = weights.max { a, b in
            if abs(a.value - b.value) > 0.001 { return a.value < b.value }
            return a.key != 0 && b.key == 0
        }
        guard let best, best.key != 0 else { return 0 }
        // Require a clear majority of readable characters before declaring a non-zero rotation so a
        // lone vertical border word never falsely turns an upright card.
        if best.value >= 8.0 && best.value >= totalWeight * 0.60 {
            return best.key
        }
        return 0
    }

    static func cgOrientation(forFixCW degrees: Int) -> CGImagePropertyOrientation {
        switch degrees {
        case 90: .right
        case 180: .down
        case 270: .left
        default: .up
        }
    }

    static func rotateCW(_ image: CGImage, degrees: Int) -> CGImage? {
        let normalized = ((degrees % 360) + 360) % 360
        guard normalized != 0 else { return image }
        let w = image.width
        let h = image.height
        let outW = (normalized == 90 || normalized == 270) ? h : w
        let outH = (normalized == 90 || normalized == 270) ? w : h
        guard let cs = image.colorSpace ?? CGColorSpace(name: CGColorSpace.sRGB),
              let ctx = CGContext(
                  data: nil,
                  width: outW,
                  height: outH,
                  bitsPerComponent: 8,
                  bytesPerRow: 0,
                  space: cs,
                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
              ) else {
            return nil
        }
        ctx.translateBy(x: CGFloat(outW) / 2, y: CGFloat(outH) / 2)
        ctx.rotate(by: -CGFloat(normalized) * .pi / 180.0)
        ctx.draw(image, in: CGRect(x: -CGFloat(w) / 2, y: -CGFloat(h) / 2, width: CGFloat(w), height: CGFloat(h)))
        return ctx.makeImage()
    }

    private static func readLines(from observations: [VNRecognizedTextObservation]) -> [ReadLine] {
        observations.compactMap { observation in
            guard let text = observation.topCandidates(1).first?.string.trimmingCharacters(in: .whitespacesAndNewlines),
                  !text.isEmpty else {
                return nil
            }
            let box = observation.boundingBox
            return ReadLine(
                text,
                x: Double(box.minX),
                y: Double(1.0 - box.maxY),
                width: Double(box.width),
                height: Double(box.height)
            )
        }
    }

    // MARK: - Full Card Reading

    /// Reads one scanned card's front and/or back images using Apple Vision OCR, optional FeaturePrint
    /// set-likeness, `GuideMatcher`, and general OCR fallback.
    @VisionActor
    public static func readCard(
        frontData: Data?,
        backData: Data?,
        matcher: GuideMatcher?,
        visionEngine: OnDeviceVisionEngine?,
        cards: [Card],
        ownedSets: Set<String>,
        deviceName: String
    ) async -> DeviceCardReading {
        await read(frontData: frontData, backData: backData, matcher: matcher, visionEngine: visionEngine,
                   cards: cards, ownedSets: ownedSets, deviceName: deviceName, confirm: nil)
    }

    #if os(macOS)
    /// Extra corroboration belongs to the local pipe only. Keep the app's
    /// reader signature, device evidence and HTTP representation unchanged.
    @VisionActor
    public static func readLocalPair(frontData: Data, backData: Data, matcher: GuideMatcher) async
        -> (reading: DeviceCardReading, verifiedNumber: String?) {
        var number: String?
        let reading = await read(frontData: frontData, backData: backData, matcher: matcher, visionEngine: nil,
                                 cards: [], ownedSets: [], deviceName: "Mac", confirm: { number = $0 })
        return (reading, number)
    }
    #endif

    @VisionActor
    private static func read(frontData: Data?, backData: Data?, matcher: GuideMatcher?,
                             visionEngine: OnDeviceVisionEngine?, cards: [Card], ownedSets: Set<String>,
                             deviceName: String, confirm: ((String) -> Void)?) async -> DeviceCardReading {
        let frontOut: (result: SideOCRResult, uprightImage: CGImage?) = frontData.map {
            detectUprightAndReadText(from: $0)
        } ?? (SideOCRResult(), nil)

        let backOut: (result: SideOCRResult, uprightImage: CGImage?) = backData.map {
            detectUprightAndReadText(from: $0)
        } ?? (SideOCRResult(), nil)

        var likeness: [String: Double] = [:]
        if let engine = visionEngine, let uprightFront = frontOut.uprightImage, !cards.isEmpty {
            likeness = await engine.setLikeness(for: uprightFront, cards: cards)
        }

        func verified(_ result: DeviceCardReading, back: SideOCRResult) -> DeviceCardReading {
            guard let matcher, let image = backOut.uprightImage else { return result }
            return checkRivalNumber(result, back: back, matcher: matcher, confirm: confirm, native: {
                readDetail(image, region: $0, scale: 1, gray: false)
            }) {
                readDetail(image, region: $0, scale: 2, gray: true)
            }
        }

        var reading = interpret(
            front: frontOut.result,
            back: backOut.result,
            likeness: likeness,
            matcher: matcher,
            ownedSets: ownedSets,
            deviceName: deviceName
        )
        // A supplied image with no readable text is still part of a pair.
        // Keep the separate back-only path for calls with no front data.
        if frontData != nil, frontOut.result.lines.isEmpty, reading.isIdentifiable {
            return reviewPair(reading)
        }
        if let image = backOut.uprightImage, reading.confidence == .unreadable {
            if let matcher, let checked = joinedNumber(reading, back: backOut.result, read: {
                readDetail(image, region: $0, scale: $1, gray: $1 > 1)
            }) {
                let retry = interpret(front: frontOut.result, back: checked, likeness: likeness, matcher: matcher,
                                      ownedSets: ownedSets, deviceName: deviceName)
                if retry.confidence == .sure, retry.evidence?.warning.isEmpty == true,
                   retry.player == reading.evidence?.front, retry.cardNumber == checked.lines.first?.text {
                    return verified(retry, back: checked)
                }
            }
            // A bad imprint can prevent an otherwise exact checklist match.
            // Run the same rules again with the independently re-read line.
            if let checked = correctedDate(reading, front: frontOut.result, back: backOut.result, read: {
                readDetail(image, region: $0, scale: $1, gray: true)
            }) {
                let retry = interpret(front: frontOut.result, back: checked, likeness: likeness, matcher: matcher,
                                      ownedSets: ownedSets, deviceName: deviceName)
                if retry.isIdentifiable, retry.player == reading.player, retry.cardNumber == reading.cardNumber,
                   retry.confidence == .sure || matcher == nil {
                    return verified(retry, back: checked)
                }
            }
        }
        if reading.confidence == .ocrOnly, let image = backOut.uprightImage {
            let initialYear = reading.year
            checkSmallPrint(&reading, front: frontOut.result, back: backOut.result) { isFront, region, scale, gray in
                guard let source = isFront ? frontOut.uprightImage : image else { return [] }
                return readDetail(source, region: region, scale: scale, gray: gray)
            }
            confirmSportHeading(&reading, back: backOut.result, matcher: matcher, imprintYear: initialYear)
            checkSport(&reading, front: frontOut.result, back: backOut.result)
        }
        return verified(reading, back: backOut.result)
    }

    /// Re-read the number from the original scan if changing one digit
    /// would still match this player and product. Never replace it with a
    /// guess. Only two distinct crops agreeing on a rival veto the result.
    static func checkRivalNumber(_ reading: DeviceCardReading, back: SideOCRResult, matcher: GuideMatcher,
                                 confirm: ((String) -> Void)? = nil, native: ((CGRect) -> [String])? = nil,
                                 read: (CGRect) -> [String]) -> DeviceCardReading {
        guard reading.checkPrintedMatch, reading.isIdentifiable, !reading.disputesPair,
              let proof = reading.evidence, proof.sure, proof.warning.isEmpty,
              proof.number == reading.cardNumber, !proof.front.isEmpty else { return reading }
        if proof.twin {
            // A numbered name below a quiz needs different crops from a
            // corner number. Only the local reader can use the confirmation.
            guard let confirm, let native, !proof.back.isEmpty, let year = Int(reading.year),
                  reading.suggestions.prefix(2).contains(where: {
                      !matcher.rivalNumbers(player: reading.player, brand: $0.brand, number: proof.number,
                                            excludingYear: year).isEmpty
                  }), let box = numberedHeading(in: back.lines, number: proof.number, player: reading.player),
                  read(box.insetBy(dx: -0.012, dy: -0.01)) == [proof.number],
                  native(box.insetBy(dx: -0.023, dy: -0.02)) == [proof.number] else { return reading }
            confirm(proof.number)
            return reading
        }
        let rivals = matcher.rivalNumbers(player: reading.player, brand: reading.brand, number: proof.number)
        guard !rivals.isEmpty, let row = backHeader(back.lines).first(where: {
            GuideMatcher.loneNumber($0.text) == proof.number || $0.text == proof.number
        }) else { return reading }
        let box = CGRect(x: row.x, y: row.y, width: row.width, height: row.height)
        let corner = CGRect(x: box.midX < 0.5 ? 0 : 0.78, y: 0, width: 0.22, height: 0.24)
        let label = box.insetBy(dx: -0.06, dy: -0.05)
        guard !box.isEmpty, corner.contains(box), label != corner else { return reading }
        let labelLines = read(label)
        let first = labelLines.compactMap(GuideMatcher.loneNumber)
        if let confirm, let native, let year = Int(reading.year), !proof.back.isEmpty,
           !matcher.rivalNumbers(player: reading.player, brand: reading.brand, number: proof.number,
                                 excludingYear: year).isEmpty,
           !first.contains(where: rivals.contains),
           let number = corroboratedNumber(proof.number, label: labelLines, corner: read(corner),
                                           right: corner.minX > 0, player: reading.player, brand: reading.brand,
                                           native: native) {
            confirm(number)
        }
        guard first.count == 1, let number = first.first, rivals.contains(number),
              read(corner).compactMap(GuideMatcher.loneNumber) == first else { return reading }
        var review = reading
        review.confidence = .unreadable
        review.cardNumber = ""
        review.year = ""
        review.identifyNote = "The full scan reads #\(proof.number), but two close-ups read #\(number). Check the number and year."
        review.evidence?.number = ""
        review.evidence?.sure = false
        review.evidence?.warning = review.identifyNote
        return review
    }

    /// Require a single literal number on the left of the player's name,
    /// clear of the career table. Never zoom in on an isolated statistic.
    private static func numberedHeading(in lines: [ReadLine], number: String, player: String) -> CGRect? {
        let labels = lines.filter {
            $0.text == number && $0.x < 0.2 && (0.25...0.45).contains($0.y)
                && $0.width > 0 && $0.height > 0 && $0.y + $0.height < 0.48
        }
        guard labels.count == 1, let label = labels.first,
              let surname = GuideMatcher.surname(of: GuideMatcher.words(player)),
              lines.contains(where: { name in
                  let gap = name.x - label.x - label.width
                  return gap >= -0.02 && gap <= GuideMatcher.besideTheName && name.height > 0
                      && GuideMatcher.inOneRow(label, name) && GuideMatcher.words(name.text).contains(surname)
              }) else { return nil }
        return CGRect(x: label.x, y: label.y, width: label.width, height: label.height)
    }

    /// Require a single literal number in each crop. A punctuation-only
    /// difference or a silent crop may trigger one independent native-scale
    /// pair. Never resolve competing digits by taking a majority vote.
    static func corroboratedNumber(_ expected: String, label: [String], corner: [String], right: Bool,
                                   player: String = "", brand: String = "", native: (CGRect) -> [String]) -> String? {
        guard (1...3).contains(expected.count), expected.allSatisfy({ $0.isASCII && $0.isNumber }) else { return nil }
        func number(_ lines: [String]) -> String? {
            if lines.contains(where: {
                GuideMatcher.conflictingLabel($0, number: expected, player: player, brand: brand)
            }) { return nil }
            let candidates = lines.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter {
                GuideMatcher.loneNumber($0) != nil || (!$0.isEmpty && $0.allSatisfy(\.isNumber))
            }
            guard !candidates.isEmpty else { return "" }
            guard candidates.count == 1, let value = candidates.first else { return nil }
            if value == expected { return value }
            return value.trimmingCharacters(in: .punctuationCharacters) == expected ? "" : nil
        }
        guard let first = number(label), let second = number(corner) else { return nil }
        if !first.isEmpty && first == second { return first }
        let header = CGRect(x: 0, y: 0, width: 1, height: 0.25)
        // Stay above the career table. Its year column can sit directly below the card number.
        let edge = CGRect(x: right ? 0.75 : 0, y: 0, width: 0.25, height: 0.5)
        guard let top = number(native(header)), !top.isEmpty, number(native(edge)) == top else { return nil }
        return top
    }

    /// Re-read a small label from the original upright scan. The temporary
    /// enlargement is for recognition only and never changes either scan.
    private static func readDetail(_ source: CGImage, region: CGRect, scale: Int, gray: Bool) -> [String] {
        let bounds = CGRect(x: 0, y: 0, width: source.width, height: source.height)
        let rect = region.applying(CGAffineTransform(scaleX: bounds.width, y: bounds.height))
            .integral.intersection(bounds)
        guard !rect.isEmpty, let crop = source.cropping(to: rect) else { return [] }
        var image = crop
        if scale > 1 {
            let w = crop.width * scale, h = crop.height * scale
            guard max(w, h) <= 2400,
                  let context = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                    space: gray ? CGColorSpaceCreateDeviceGray() : CGColorSpaceCreateDeviceRGB(),
                    bitmapInfo: gray ? 0 : CGImageAlphaInfo.noneSkipLast.rawValue) else { return [] }
            context.interpolationQuality = .high
            context.draw(crop, in: CGRect(x: 0, y: 0, width: w, height: h))
            guard let scaled = context.makeImage() else { return [] }
            image = scaled
        }
        return readLines(from: recognizeAccurateText(in: image, orientation: .up)).map(\.text)
    }

    /// Two touching digits in a corner can arrive as separate lines.
    /// Require both a matching checklist candidate and two independent crop reads.
    static func joinedNumber(_ reading: DeviceCardReading, back: SideOCRResult,
                             read: (CGRect, Int) -> [String]) -> SideOCRResult? {
        guard reading.confidence == .unreadable, reading.cardNumber.isEmpty,
              let proof = reading.evidence, !proof.twin, proof.number.isEmpty,
              !proof.front.isEmpty, proof.front == proof.back, back.lines.count >= 2 else { return nil }
        let left = back.lines[0], right = back.lines[1]
        let digits = left.text + right.text
        let gap = right.x - left.x - left.width
        guard left.text.count == 1, right.text.count == 1, GuideMatcher.loneNumber(digits) == digits,
              left.x < right.x, right.x + right.width < 0.2, max(left.y, right.y) < 0.15,
              min(left.height, right.height) >= 0.03, abs(left.y - right.y) <= 0.01,
              abs(gap) <= min(left.width, right.width) / 3,
              reading.suggestions.contains(where: { $0.card.number == digits && $0.card.names.contains(proof.front)
                  && $0.evidence.name == .exact && $0.evidence.year != .conflict && $0.evidence.maker != .conflict }),
              read(CGRect(x: 0, y: 0, width: 0.22, height: 0.24), 1) == [digits],
              read(CGRect(x: 0, y: 0, width: 0.20, height: 0.22), 2) == [digits] else { return nil }
        var result = back
        result.lines[0].text = digits
        result.lines[0].width = right.x + right.width - left.x
        result.lines.remove(at: 1)
        return result
    }

    /// Require the same dated publisher line from two differently sized
    /// crops. A biography or a season in either crop cannot supply the date.
    private static func checkedDate(_ imprint: ReadLine, maker: String,
                                    read: (CGRect, Int) -> [String]) -> String? {
        let region = CGRect(x: imprint.x - 0.035, y: imprint.y - 0.04,
                            width: imprint.width + 0.07, height: imprint.height + 0.12)
        func date(_ lines: [String]) -> String? {
            let years = lines.filter { GuideMatcher.publisherLine($0, maker: maker) }
                .flatMap { GuideMatcher.years(in: $0) }
            return years.count == 1 ? String(years[0]) : nil
        }
        guard let year = date(read(region, 3)),
              date(read(region.insetBy(dx: -0.02, dy: -0.01), 2)) == year else { return nil }
        return year
    }

    static func correctedDate(_ reading: DeviceCardReading, front: SideOCRResult, back: SideOCRResult,
                              read: (CGRect, Int) -> [String]) -> SideOCRResult? {
        guard let proof = reading.evidence, !proof.twin, reading.confidence == .unreadable,
              let heading = playerHeading(back: back.lines, frontName: proof.front),
              heading.name == reading.player, proof.back == heading.name,
              GuideMatcher.words(proof.front) == GuideMatcher.words(proof.back),
              heading.number == reading.cardNumber, proof.number == heading.number,
              !reading.brand.isEmpty else { return nil }
        let conflict = reading.suggestions.first?.evidence
        guard reading.year.isEmpty || (conflict?.name == .exact && conflict?.number == .printed
              && conflict?.maker == .agrees && conflict?.year == .conflict) else { return nil }
        let indices = back.lines.indices.filter {
            let line = back.lines[$0]
            return line.y > 0.5 && line.width > 0 && GuideMatcher.publisherLine(line.text, maker: reading.brand)
                && line.text.range(of: #"\b[0-9]{4}\b"#, options: .regularExpression) != nil
        }
        guard indices.count == 1, let index = indices.first else { return nil }
        let imprint = back.lines[index]
        guard imprint.text.split(whereSeparator: { !$0.isNumber }).filter({ $0.count == 4 }).count == 1 else { return nil }
        let seasons = front.lines.flatMap { GuideMatcher.years(in: $0.text) }
        let dates = GuideMatcher.years(in: imprint.text)
        if let year = Int(reading.year) {
            guard dates == [year], !seasons.isEmpty, !seasons.contains(year - 1) else { return nil }
        } else if !dates.isEmpty { return nil }
        guard let year = checkedDate(imprint, maker: reading.brand, read: read),
              let issue = Int(year), seasons.isEmpty || seasons.contains(issue - 1) else { return nil }
        var corrected = back
        corrected.lines[index].text = imprint.text.replacingOccurrences(
            of: #"\b[0-9]{4}\b"#, with: year, options: .regularExpression)
        return corrected
    }

    /// Only check an unlisted player with a numbered heading on the back.
    /// A small crop sometimes drops digits, so never shorten the page reading.
    static func checkSmallPrint(_ reading: inout DeviceCardReading, front: SideOCRResult, back: SideOCRResult,
                                read: (Bool, CGRect, Int, Bool) -> [String]) {
        guard reading.confidence == .ocrOnly, let proof = reading.evidence,
              let heading = playerHeading(back: back.lines, frontName: proof.front),
              heading.name == reading.player, heading.number == reading.cardNumber else { return }
        if heading.number.count < 3, let tag = back.lines.prefix(3).first(where: {
            $0.text == heading.number && $0.width > 0 && $0.x < 0.25 && $0.y < 0.2
        }) {
            let region = CGRect(x: 0, y: 0, width: tag.x + max(tag.width, 0.09) + 0.035,
                                height: tag.y + tag.height + 0.06)
            let numbers = read(false, region, 1, false).compactMap(GuideMatcher.loneNumber)
            if numbers.count == 1, let full = numbers.first, full.count == heading.number.count + 1,
               full.hasPrefix(heading.number), read(false, region, 2, false).compactMap(GuideMatcher.loneNumber) == numbers {
                reading.cardNumber = full
                reading.evidence?.number = full
            }
        }
        // A prior season can point to a misread copyright digit. Never
        // derive the issue year from the season or the rest of the stack.
        let seasons = front.lines.flatMap { GuideMatcher.years(in: $0.text) }
        if let year = Int(reading.year), !seasons.isEmpty, !seasons.contains(year - 1),
           let imprint = back.lines.first(where: {
               $0.y > 0.5 && $0.width > 0 && $0.text.contains(reading.year)
                   && $0.text.uppercased().contains(reading.brand.uppercased())
           }) {
            if let date = checkedDate(imprint, maker: reading.brand, read: { read(false, $0, $1, true) }),
               let corrected = Int(date), seasons.contains(corrected - 1) {
                reading.year = date
            }
        }
        if proof.front != proof.back, let name = front.lines.first(where: { $0.text == proof.front && $0.width > 0 }) {
            let region = CGRect(x: name.x, y: name.y, width: name.width, height: name.height)
                .insetBy(dx: -0.045, dy: -0.02)
            if read(true, region, 2, false).contains(where: { GuideMatcher.words($0) == GuideMatcher.words(proof.back) }) {
                reading.evidence?.front = proof.back
            } else {
                reading.confidence = .unreadable
                reading.identifyNote = "The player names differ. Check the spelling on both faces."
                reading.evidence?.warning = reading.identifyNote
            }
        }
    }

    /// A crop can restore a missing digit or correct the imprint. Only trust the
    /// corrected fields after the two face names and the numbered heading agree.
    private static func confirmSportHeading(_ reading: inout DeviceCardReading, back: SideOCRResult,
                                            matcher: GuideMatcher?, imprintYear: String) {
        guard let matcher, reading.confidence == .ocrOnly, let proof = reading.evidence,
              let heading = playerHeading(back: back.lines, frontName: proof.front),
              heading.name == reading.player, proof.back == heading.name, proof.number == reading.cardNumber,
              GuideMatcher.words(proof.front) == GuideMatcher.words(proof.back),
              back.lines.contains(where: {
                  let words = GuideMatcher.words($0.text)
                  return $0.text.contains(imprintYear) && GuideMatcher.hasImprint(reading.brand, in: words)
              }),
              let candidate = matcher.sportPlayer(year: reading.year, maker: reading.brand,
                                                 number: reading.cardNumber, player: reading.player) else { return }
        reading.brand = candidate.brand
        reading.confidence = .sure
        reading.identifyNote = ""
        reading.evidence?.sure = true
        reading.evidence?.warning = ""
        reading.suggestions = [candidate]
    }

    /// Vision sometimes returns a league notice and a publisher imprint
    /// together. Separate only explicitly marked clauses with one dated
    /// publisher. Conflicting dates must be reviewed even on an exact name.
    private static func datedImprints(_ side: SideOCRResult, dates: inout Set<Int>,
                                      publishers: inout Set<String>) -> SideOCRResult {
        func recordPublisher(_ text: String) -> Bool {
            let maker = OnDeviceVisionEngine.parseCardText(lines: [text]).brand
            guard GuideMatcher.publisherLine(text, maker: maker) else { return false }
            publishers.insert(GuideMatcher.publisher(maker))
            return true
        }
        var result = side
        for (index, line) in side.lines.enumerated() {
            let text = line.text.uppercased()
            let years = GuideMatcher.years(in: text)
            guard !years.isEmpty else { continue }
            let words = GuideMatcher.words(text)
            guard text.contains("©") || text.contains("(C)") || words.contains("COPYRIGHT")
                || ["O", "Q", "C"].contains(words.first ?? "") else { continue }
            let parts = text.replacingOccurrences(of: "(C)", with: "©")
                .replacingOccurrences(of: "COPYRIGHT", with: "©").components(separatedBy: "©")
            if parts.count > 2 {
                let marked = parts.dropFirst().map { "©" + $0 }.filter(recordPublisher)
                if !parts[0].contains(where: { $0.isLetter || $0.isNumber }),
                   marked.count == 1, let stamp = marked.first, !words.contains("REPRINT"),
                   GuideMatcher.years(in: stamp).count == 1 {
                    result.lines[index].text = stamp
                    dates.formUnion(GuideMatcher.years(in: stamp))
                    continue
                }
            }
            if recordPublisher(text) { dates.formUnion(years) }
        }
        return result
    }

    /// Pure deterministic interpretation of OCR lines + set-likeness into a `DeviceCardReading`.
    public static func interpret(
        front: SideOCRResult,
        back: SideOCRResult,
        likeness: [String: Double] = [:],
        matcher: GuideMatcher?,
        ownedSets: Set<String> = [],
        deviceName: String = "iPhone"
    ) -> DeviceCardReading {
        var dates = Set<Int>(), publishers = Set<String>()
        let front = datedImprints(front, dates: &dates, publishers: &publishers)
        let back = datedImprints(back, dates: &dates, publishers: &publishers)
        var reading = interpretFaces(front: front, back: back, likeness: likeness, matcher: matcher,
                                     ownedSets: ownedSets, deviceName: deviceName)
        // Two distinct scans of a back can corroborate the name and number
        // without showing a front. Preserve actual disagreements and never
        // transfer a player's name between the designated faces.
        if !back.lines.isEmpty, !reading.disputesPair, GuideMatcher.showsReversePanel(front.lines) {
            reading.evidence?.front = ""
            reading = reviewPair(reading)
            reading.identifyNote = "The front appears to show a card back. Check both images."
            return reading
        }
        // A corroborated label cannot resolve another explicit label on either face.
        if reading.isIdentifiable, !reading.disputesPair,
           (front.lines + back.lines).contains(where: {
               GuideMatcher.conflictingLabel($0.text, number: reading.cardNumber, player: reading.player,
                                            brand: reading.brand, heading: $0.y <= 0.25)
           }) {
            reading.confidence = .unreadable
            reading.identifyNote = "Different card numbers appear on this card. Check both faces."
            reading.evidence?.warning = reading.identifyNote
            reading.evidence?.sure = false
            reading.cardNumber = ""
            reading.evidence?.number = ""
        }
        if reading.isIdentifiable, publishers.count > 1 {
            reading.brand = ""
            reading.confidence = .unreadable
            reading.identifyNote = "Different publishers appear on this card. Check both faces and the set."
            reading.evidence?.warning = reading.identifyNote
            reading.evidence?.sure = false
        }
        // Older designs can reappear. Only a later year beside the complete
        // set name on the front challenges an independently dated publisher.
        let trustedNumber = reading.checkPrintedMatch && reading.isIdentifiable && !reading.disputesPair
            && reading.evidence?.number == reading.cardNumber && reading.evidence?.warning.isEmpty == true
        if trustedNumber, let issue = Int(reading.year),
           dates == [issue], publishers == [GuideMatcher.publisher(reading.brand)] {
            let product = reading.brand.uppercased()
            for line in front.lines {
                guard let year = GuideMatcher.years(in: line.text).first, year > issue else { continue }
                let label = line.text.uppercased().split(whereSeparator: \.isWhitespace).joined(separator: " ")
                if label == "\(year) \(product)" || label == "\(product) \(year)" { dates.insert(year) }
            }
        }
        if reading.isIdentifiable, !dates.isEmpty,
           dates.count > 1 || !dates.contains(where: { String($0) == reading.year }) {
            reading.year = ""
            reading.confidence = .unreadable
            reading.identifyNote = dates.count > 1
                ? "Different publisher dates appear on this card. Check the issue year."
                : "The publisher date disagrees with the suggested year. Check the issue year."
            reading.evidence?.warning = reading.identifyNote
            reading.evidence?.sure = false
        }
        if let matcher, reading.checkPrintedMatch, reading.isIdentifiable, !reading.disputesPair,
           !front.lines.isEmpty, !back.lines.isEmpty {
            let header = backHeader(back.lines)
            let left = trustedNumber ? positionCaptions(front.lines) : []
            let right = trustedNumber ? positionCaptions(header) : []
            if matcher.conflictingClubs(front: front.lines, header: header, frontCaptions: left, backCaptions: right) {
                reading.team = ""
                reading.identifyNote = "The clubs on the two faces disagree. Check the scan pair."
                reading.confidence = .unreadable
                reading.evidence?.warning = reading.identifyNote
                reading.evidence?.sure = false
            } else {
                checkSport(&reading, front: front, back: back)
                if reading.checkPrintedMatch, let top = reading.suggestions.first,
                   matcher.conflictingPlayer(left + right, with: top) {
                    reading = reviewPair(reading)
                    reading.identifyNote = "Another player appears beside a position. Check both faces."
                    reading.evidence?.warning = reading.identifyNote
                }
            }
        }
        return reading
    }

    private static func checkSport(_ reading: inout DeviceCardReading, front: SideOCRResult, back: SideOCRResult) {
        guard reading.checkPrintedMatch else { return }
        if GuideMatcher.conflictingSport(positions: positions(front: front, back: back), brand: reading.brand) {
            reading.identifyNote = "The printed position does not match the sport. Check the set and both faces."
        } else if reading.evidence?.number == reading.cardNumber, reading.evidence?.warning.isEmpty == true,
                  GuideMatcher.conflictingSport(positions: [], brand: reading.brand, front: front.lines) {
            reading.identifyNote = "The sport on the front disagrees with the set. Check both faces."
        } else { return }
        reading.brand = ""
        reading.confidence = .unreadable
        reading.evidence?.warning = reading.identifyNote
        reading.evidence?.sure = false
    }

    private static func interpretFaces(front: SideOCRResult, back: SideOCRResult, likeness: [String: Double],
                                       matcher: GuideMatcher?, ownedSets: Set<String>, deviceName: String) -> DeviceCardReading {
        guard !front.lines.isEmpty || !back.lines.isEmpty else {
            return DeviceCardReading(confidence: .unreadable, readBy: deviceName)
        }

        let frontTexts = front.lines.map(\.text)
        let backTexts = back.lines.map(\.text)
        let allTexts = frontTexts + backTexts
        let paired = !front.lines.isEmpty && !back.lines.isEmpty
        let team = extractTeam(from: frontTexts, backLines: backTexts)
        let position = positions(front: front, back: back).first ?? ""
        let frontParsed = OnDeviceVisionEngine.parseCardText(lines: frontTexts)
        let heading = playerHeading(back: back.lines, frontName: frontParsed.player)
        if let heading, !sameName(heading.name, frontParsed.player) {
            let note = "Different names appear on the two faces. Check the scan pair."
            var reading = DeviceCardReading(confidence: .unreadable, cardNumber: heading.number,
                identifyNote: note, readBy: deviceName, frontRotationCW: front.rotationDegreesCW,
                backRotationCW: back.rotationDegreesCW)
            reading.evidence = FaceEvidence(front: frontParsed.player, back: heading.name,
                                            number: heading.number, warning: note)
            return reading
        }

        // Tier 1: Set-checklist matching via GuideMatcher (strongest signal when set lists are cached)
        var guideMatch: GuideMatch?
        if let matcher {
            let sides = [front.lines, back.lines].filter { !$0.isEmpty }
            let hints = GuideHints(likeness: likeness, ownedSets: ownedSets)
            let matched = matcher.match(sides: sides, hints: hints)
            guideMatch = matched
            // A records table can supply a plausible year and player even
            // when we could not verify the club. Keep it out of OCR fallback.
            if matched.isChecklist || (matched.isTeamRecords && matched.confidence != .sure) {
                var reading = DeviceCardReading(
                    confidence: .unreadable, year: matched.readYear, brand: matched.readMaker,
                    cardNumber: matched.readNumber, player: matched.readName,
                    identifyNote: matched.note, readBy: deviceName, frontRotationCW: front.rotationDegreesCW,
                    backRotationCW: back.rotationDegreesCW
                )
                reading.suggestions = Array(matched.candidates.prefix(5))
                reading.evidence = FaceEvidence(number: matched.readNumber, warning: matched.note)
                return reading
            }

            if matched.conflictingFaces, let top = matched.candidates.first {
                let proof = matcher.faceEvidence(front: front.lines, back: back.lines, match: matched)
                var reading = DeviceCardReading(
                    confidence: .unreadable, year: top.year, brand: top.brand, cardNumber: proof.number,
                    identifyNote: matched.note, readBy: deviceName, frontRotationCW: front.rotationDegreesCW,
                    backRotationCW: back.rotationDegreesCW
                )
                reading.suggestions = Array(matched.candidates.prefix(5))
                reading.evidence = proof
                return reading
            }
            // Several sports can share maker, year and number.
            // When both sides name a player, a team or checklist at that
            // number in another set is not evidence of the player's identity.
            let proof = matcher.faceEvidence(front: front.lines, back: back.lines, match: matched)
            if matched.needsSeriesReview || matched.needsPrintingReview {
                var reading = DeviceCardReading(
                    confidence: .unreadable, year: matched.readYear, brand: matched.readMaker,
                    cardNumber: proof.number, player: proof.front, team: team, playerPosition: position,
                    identifyNote: matched.note, readBy: deviceName,
                    frontRotationCW: front.rotationDegreesCW, backRotationCW: back.rotationDegreesCW
                )
                reading.evidence = proof
                reading.suggestions = Array(matched.candidates.prefix(5))
                return reading
            }
            if let top = matched.candidates.first, case .shared(let printed) = top.evidence.number,
               top.evidence.year == .printed, top.evidence.maker == .agrees,
               proof.number == printed, heading == nil || heading?.number == printed,
               top.card.names.contains(where: { sameName($0, proof.front) && sameName($0, heading?.name ?? proof.back) }) {
                // The checklist suffix is a suggestion. Save only the digits
                // that were read, so a standard price waits for confirmation.
                var reading = DeviceCardReading(
                    confidence: .ocrOnly, year: top.year, brand: top.brand, cardNumber: printed,
                    player: proof.front, team: team, playerPosition: position, identifyNote: matched.note,
                    readBy: deviceName, frontRotationCW: front.rotationDegreesCW, backRotationCW: back.rotationDegreesCW
                )
                reading.evidence = proof
                reading.suggestions = Array(matched.candidates.prefix(5))
                return reading
            }
            if let heading, let top = matched.candidates.first {
                let verifyPrint = GuideMatcher.sports.contains(where: { top.brand.uppercased().hasSuffix(" " + $0) })
                    && (frontParsed.player != heading.name || proof.number.isEmpty || proof.front.isEmpty || proof.back.isEmpty)
                if verifyPrint || top.card.number != heading.number
                    || !top.card.names.contains(where: { sameName($0, heading.name) }) {
                    // Use the explicit player heading below, then recheck tiny digits.
                    guideMatch = nil
                }
            }
            if let top = guideMatch?.candidates.first, matched.confidence == .sure || matched.confidence == .likely {
                let isTwin = matched.answer.count > 1
                let confidence: DeviceReadConfidence = (matched.confidence == .sure && !isTwin) ? .sure : .likely
                let note: String
                switch confidence {
                case .sure:
                    note = ""
                case .likely:
                    let suffix = matched.note.isEmpty ? "check before grading" : matched.note
                    note = isTwin
                        ? "Read on \(deviceName): \(suffix)"
                        : "Read on \(deviceName) (likely) \u{2014} \(suffix)"
                case .ocrOnly, .unreadable:
                    note = ""
                }
                let playerName = (top.card.names.first ?? top.card.player).trimmingCharacters(in: .whitespacesAndNewlines)
                var reading = DeviceCardReading(
                    confidence: confidence,
                    year: top.year.trimmingCharacters(in: .whitespacesAndNewlines),
                    brand: top.brand.trimmingCharacters(in: .whitespacesAndNewlines),
                    cardNumber: top.card.number.trimmingCharacters(in: .whitespacesAndNewlines),
                    player: playerName,
                    team: team,
                    playerPosition: position,
                    identifyNote: note,
                    readBy: deviceName,
                    frontRotationCW: front.rotationDegreesCW,
                    backRotationCW: back.rotationDegreesCW
                )
                reading.evidence = proof
                reading.suggestions = Array(matched.candidates.prefix(5))

                if paired, GuideMatcher.hasCompetingClub(front.lines, for: playerName) {
                    return reviewPair(reading)
                }
                // A name and number from the same back can win the ranking even
                // when the supplied front is a club or an unrecognized player.
                if paired, !proof.warning.isEmpty, !top.card.names.contains(proof.front) {
                    // A numbered team heading can confirm a club-only front.
                    // Keep its warning for the separate copy-linking decision.
                    let records = matched.isTeamRecords && top.evidence.name == .team
                    guard proof.front.isEmpty, proof.sure, proof.number == top.card.number,
                          top.evidence.number == .printed, records || proof.back == playerName,
                          GuideMatcher.teamFront(front.lines, player: frontParsed.player, matches: playerName) else {
                        return reviewPair(reading)
                    }
                }
                return reading
            }
        }

        // Tier 2: General OCR fallback for cards outside the cached set lists
        let backParsed = OnDeviceVisionEngine.parseCardText(lines: backTexts)
        let combinedParsed = OnDeviceVisionEngine.parseCardText(lines: allTexts)

        // (the matcher knows a copyright line from a season of the statistics)
        let year = firstValidYear([guideMatch?.readYear ?? "", backParsed.year, combinedParsed.year, frontParsed.year])
        let series = Set(allTexts.compactMap { text -> String? in
            let words = GuideMatcher.words(text)
            if let series = GuideMatcher.printedSeries(in: words) { return series }
            guard GuideMatcher.sports.contains(words.last ?? "") else { return nil }
            return GuideMatcher.sportLabel(words, maker: OnDeviceVisionEngine.parseCardText(lines: [text]).brand)
        })
        let logo = series.count == 1 ? series.first : nil
        let brand = firstNonEmpty([logo ?? "", backParsed.brand, guideMatch?.readMaker ?? "", combinedParsed.brand, frontParsed.brand])
        let number = heading?.number ?? firstNonEmpty([backParsed.cardNumber, guideMatch?.readNumber ?? "", combinedParsed.cardNumber, frontParsed.cardNumber])
        let player = heading?.name ?? bestPlayerName([frontParsed.player, backParsed.player, guideMatch?.readName ?? "", combinedParsed.player])

        // A figure of the statistics is not the number of a card whose number could not be read. And when
        // the lists have this player's card of the year and maker under another number, that one was misread;
        // when they have it under this number in another year only, the year was.
        let numbered = isCardNumber(number, front: front.lines, back: back.lines)
        let named = (guideMatch?.candidates ?? []).filter { $0.evidence.name == .exact && $0.evidence.maker != .conflict }
        let listed = named.filter { $0.evidence.year != .conflict }
        let agrees = listed.isEmpty ? !named.contains { $0.evidence.number == .printed }
            : listed.contains { GuideSet.numberKey($0.card.number) == GuideSet.numberKey(number) }
        // And a number that is somebody else's in the lists of that very set comes from another card's back, or
        // with a misread year. Only a player whom both sides name and no set of the brand knows can be of another
        // sport, whose sets have the same maker and year.
        let otherSport = back.lines.contains { GuideMatcher.title($0.text, names: frontParsed.player) }
            && !named.contains { GuideSet.makerKey($0.brand) == GuideSet.makerKey(brand) }
        let another = !otherSport && matcher?.isOtherCard(year: year, brand: brand, number: number, player: player) ?? false
        let complete = numbered && agrees && !another && !year.isEmpty && !brand.isEmpty && !player.isEmpty
        var reading = DeviceCardReading(
            confidence: complete ? .ocrOnly : .unreadable,
            year: year,
            brand: brand,
            cardNumber: numbered ? number : "",
            player: player,
            team: team,
            playerPosition: position,
            identifyNote: complete ? "Read on \(deviceName) (not in set lists). Check before grading."
                                   : "Only part of the card was read.",
            readBy: deviceName,
            frontRotationCW: front.rotationDegreesCW,
            backRotationCW: back.rotationDegreesCW
        )
        reading.suggestions = Array((guideMatch?.candidates ?? []).prefix(5))
        if let heading {
            reading.evidence = FaceEvidence(front: frontParsed.player, back: heading.name,
                                            number: heading.number, warning: reading.identifyNote)
            confirmSportHeading(&reading, back: back, matcher: matcher, imprintYear: year)
        } else if let matcher, let match = guideMatch, !match.candidates.isEmpty {
            var proof = matcher.faceEvidence(front: front.lines, back: back.lines, match: match)
            if proof.front.isEmpty { proof.front = frontParsed.player }
            if proof.back.isEmpty { proof.back = backParsed.player }
            if proof.warning.isEmpty { proof.warning = reading.identifyNote }
            reading.evidence = proof
        } else {
            reading.evidence = FaceEvidence(front: frontParsed.player, back: backParsed.player,
                                            number: reading.cardNumber, warning: reading.identifyNote)
        }
        if complete, paired, heading == nil {
            let name = GuideMatcher.words(player)
            let label = backName(back.lines)
            let other = GuideMatcher.words(label)
            guard GuideMatcher.isPersonName(name),
                  front.lines.contains(where: { GuideMatcher.words($0.text).starts(with: name) }),
                  !GuideMatcher.isPersonName(other) || other == name else { return reviewPair(reading) }
            // Vision can return a statistics column ahead of the player's
            // heading. Keep what the header itself says, including split names.
            if other == name, GuideMatcher.words(frontParsed.player) == name,
               guideMatch?.candidates.isEmpty != false {
                reading.evidence?.back = label
            }
        }
        // A series logo can appear on the front while the copyright on the
        // back names only the publisher. Two different logos need review.
        if series.count > 1 || (logo.map { mark in
            OnDeviceVisionEngine.conflictingPublisher(series: mark, lines: allTexts)
        } ?? false) {
            reading.confidence = .unreadable
            reading.brand = ""
            reading.identifyNote = "Check the publisher and series on both faces."
            reading.evidence?.warning = reading.identifyNote
            reading.evidence?.sure = false
            return reading
        }
        // A publisher mentioned in a biography and an unrelated statistic
        // cannot establish the issue year in the absence of a checklist.
        if complete, matcher == nil, !allTexts.contains(where: {
            guard $0.contains(year) else { return false }
            let maker = OnDeviceVisionEngine.parseCardText(lines: [$0]).brand
            return GuideMatcher.publisherLine($0, maker: maker)
        }) {
            reading.confidence = .unreadable
            reading.year = ""
            reading.identifyNote = "Check the issue year on the publisher's imprint."
            reading.evidence?.warning = reading.identifyNote
        }
        return reading
    }

    /// The text at the top of the back can follow an entire column of
    /// statistics in Vision's output. Use its position before limiting the list.
    private static func backName(_ back: [ReadLine]) -> String {
        let header = back.filter { $0.y <= 0.25 }.prefix(6)
        var labels = header.map(\.text)
        // Some headings stack the given name and surname on two centered lines.
        for (first, last) in zip(header, header.dropFirst()) {
            guard first.text.allSatisfy(\.isLetter), last.text.allSatisfy(\.isLetter),
                  abs(first.x + first.width / 2 - last.x - last.width / 2) <= 0.1,
                  abs(first.y - last.y) <= 2 * max(first.height, last.height) else { continue }
            labels.append(first.text + " " + last.text)
        }
        // A fuzzy match can be a different athlete. This path has no
        // independent crop to resolve a spelling difference.
        return OnDeviceVisionEngine.parseCardText(lines: labels).player
    }

    /// Review drafts also receive unreadable results. Keep the actual evidence,
    /// rotations and suggestions, without presenting a candidate as a saved player.
    private static func reviewPair(_ reading: DeviceCardReading) -> DeviceCardReading {
        var review = reading
        review.confidence = .unreadable
        review.player = ""
        review.team = ""
        review.playerPosition = ""
        review.cardNumber = review.evidence?.number ?? ""
        review.identifyNote = FaceEvidence.unconfirmedFront
        review.evidence?.warning = review.identifyNote
        review.evidence?.sure = false
        return review
    }

    // MARK: - Field Helpers

    private static func sameName(_ a: String, _ b: String) -> Bool {
        let x = GuideMatcher.words(a), y = GuideMatcher.words(b)
        if x == y { return true }
        guard x.count == y.count, x.dropLast() == y.dropLast(),
              let left = x.last, let right = y.last, min(left.count, right.count) >= 6 else { return false }
        return GuideMatcher.lettersApart(Array(left.utf8), Array(right.utf8), limit: 1) != nil
    }

    private static func backHeader(_ lines: [ReadLine]) -> [ReadLine] {
        lines.prefix(6).filter { $0.y <= 0.25 }
    }

    /// A separate number above a player and position (e.g. “NAME • QB”).
    /// Keep dates and draft picks in the biography out of card numbers.
    private static func playerHeading(back: [ReadLine], frontName: String) -> (name: String, number: String)? {
        guard GuideMatcher.isPersonName(GuideMatcher.words(frontName)) else { return nil }
        let header = backHeader(back)
        let numbers = header.prefix(3).compactMap { GuideMatcher.loneNumber($0.text) }
        guard numbers.count == 1, let number = numbers.first else { return nil }
        for line in header {
            let text = line.text.uppercased().trimmingCharacters(in: .whitespacesAndNewlines)
            let suffix = #"(?:\s*[•·–—-]\s*[A-Z]{1,3}|\s+(?:QB|RB|FB|WR|TE|OT|OG|C|DE|DT|LB|CB|S|K|P|PG|SG|SF|PF|F|G|D|LW|RW))$"#
            guard let range = text.range(of: suffix, options: .regularExpression) else { continue }
            let name = String(text[..<range.lowerBound])
            if !name.contains(where: \.isNumber), GuideMatcher.isPersonName(GuideMatcher.words(name)) {
                return (name, number.uppercased())
            }
        }
        return nil
    }

    private static func firstNonEmpty(_ values: [String]) -> String {
        for value in values {
            let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty { return trimmed }
        }
        return ""
    }

    /// Whether a number is printed as the number of a card is: marked as one ("#57", "No. 12"), or on a line of its
    /// own and larger than the statistics, or the only figure in the heading of the back. The same figure anywhere
    /// else in the statistics says nothing.
    static func isCardNumber(_ number: String, front: [ReadLine], back: [ReadLine]) -> Bool {
        guard !number.isEmpty else { return false }
        if (front + back).contains(where: { OnDeviceVisionEngine.markedCardNumber(in: $0.text) == number }) { return true }
        let heading = back.filter { $0.y <= 0.25 && GuideMatcher.isFigure($0.text) }
        return back.indices.contains { index in
            let text = back[index].text.trimmingCharacters(in: .whitespaces)
            guard !text.hasPrefix("."), !text.hasPrefix("-"),   // ".191" is an average
                  text.trimmingCharacters(in: .punctuationCharacters).uppercased() == number
                    || GuideMatcher.loneNumber(text)?.uppercased() == number else { return false }
            if heading == [back[index]] { return true }
            let figures = back.indices.filter { $0 != index && GuideMatcher.isFigure(back[$0].text) }
                .map { GuideMatcher.printSize(back[$0]) }.filter { $0 > 0 }.sorted()
            return figures.isEmpty
                || GuideMatcher.printSize(back[index]) >= GuideMatcher.largerThanStatistics * figures[figures.count / 2]
        }
    }

    private static func firstValidYear(_ values: [String]) -> String {
        for value in values {
            let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.count == 4, let y = Int(trimmed), (1900 ... 2030).contains(y) {
                return trimmed
            }
        }
        return ""
    }

    private static func bestPlayerName(_ values: [String]) -> String {
        var best = ""
        var bestWords = 0
        for value in values {
            let cleaned = value
                .replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let letters = cleaned.filter(\.isLetter)
            guard letters.count >= 3 else { continue }
            let words = cleaned.split(separator: " ").count
            if words > bestWords || (words == bestWords && cleaned.count > best.count) {
                best = cleaned
                bestWords = words
            }
        }
        return best
    }

    private static let clubNames: [String] = [
        "RED SOX", "WHITE SOX", "BLUE JAYS", "YANKEES", "DODGERS", "CUBS", "METS", "GIANTS",
        "CARDINALS", "BRAVES", "PHILLIES", "ASTROS", "PIRATES", "REDS", "TIGERS", "ORIOLES",
        "ATHLETICS", "ROYALS", "TWINS", "BREWERS", "ANGELS", "PADRES", "MARINERS", "RANGERS",
        "EXPOS", "INDIANS", "GUARDIANS", "ROCKIES", "MARLINS", "DIAMONDBACKS", "RAYS", "NATIONALS",
        "SENATORS", "PILOTS",
    ] + GuideMatcher.otherClubs

    private static let positionLabels: [(token: String, label: String)] = [
        ("DESIGNATED HITTER", "Designated Hitter"),
        ("FIRST BASEMAN", "First Base"), ("FIRST BASE", "First Base"),
        ("SECOND BASEMAN", "Second Base"), ("SECOND BASE", "Second Base"),
        ("THIRD BASEMAN", "Third Base"), ("THIRD BASE", "Third Base"),
        ("LEFT FIELD", "Outfield"), ("CENTER FIELD", "Outfield"), ("RIGHT FIELD", "Outfield"),
        ("OUTFIELDER", "Outfield"), ("OUTFIELD", "Outfield"),
        ("INFIELDER", "Infield"), ("INFIELD", "Infield"),
        ("SHORTSTOP", "Shortstop"), ("PITCHER", "Pitcher"), ("CATCHER", "Catcher"),
        ("MANAGER", "Manager"),
        ("QUARTERBACK", "Quarterback"), ("RUNNING BACK", "Running Back"),
        ("WIDE RECEIVER", "Wide Receiver"), ("TIGHT END", "Tight End"), ("LINEBACKER", "Linebacker"),
        ("DEFENSIVE END", "Defensive End"), ("DEFENSIVE TACKLE", "Defensive Tackle"),
        ("CORNERBACK", "Cornerback"), ("SAFETY", "Safety"), ("PUNTER", "Punter"),
        ("TACKLE", "Tackle"), ("OFFENSIVE TACKLE", "Tackle"), ("KICKER", "Kicker"), ("CENTER", "Center"),
        ("POINT GUARD", "Point Guard"), ("SHOOTING GUARD", "Shooting Guard"),
        ("SMALL FORWARD", "Small Forward"), ("POWER FORWARD", "Power Forward"),
        ("FORWARD", "Forward"), ("GUARD", "Guard"),
        ("LEFT WING", "Left Wing"), ("RIGHT WING", "Right Wing"), ("DEFENSEMAN", "Defenseman"),
        ("DEFENCEMAN", "Defenseman"), ("GOALIE", "Goalie"), ("GOALTENDER", "Goaltender"),
    ]

    private static func extractTeam(from frontLines: [String], backLines: [String]) -> String {
        // Prefer the front (where the current club is printed prominently) over the back (which lists
        // every past team in the player's career stats table).
        for source in [frontLines, backLines] {
            for line in source {
                let upper = line.uppercased()
                for club in clubNames {
                    if upper.range(of: "\\b\(NSRegularExpression.escapedPattern(for: club))\\b", options: .regularExpression) != nil {
                        return club.capitalized
                    }
                }
            }
        }
        return ""
    }

    /// A player or club printed beside an explicit position can be a separate
    /// heading. Keep the entire other field, never a name from inside a story.
    private static func positionCaptions(_ lines: [ReadLine]) -> [ReadLine] {
        lines.compactMap { line in
            let fields = line.text.uppercased().components(separatedBy: CharacterSet(charactersIn: "•·|–—"))
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            guard fields.count == 2, !line.text.contains(where: \.isNumber),
                  let role = fields.firstIndex(where: { field in positionLabels.contains { $0.token == field } })
            else { return nil }
            var caption = line
            caption.text = fields[1 - role]
            return caption
        }
    }

    /// Restrict position evidence to captions. A school sport or a player's
    /// second career mentioned in a biography is not this card's position.
    private static func positions(front: SideOCRResult, back: SideOCRResult) -> [String] {
        let labels = CharacterSet(charactersIn: "•·|/–—-")
        return (front.lines + backHeader(back.lines)).flatMap { line in
            line.text.uppercased().components(separatedBy: labels).compactMap { text in
                let caption = text.trimmingCharacters(in: .whitespacesAndNewlines)
                return positionLabels.first { $0.token == caption }?.label
            }
        }
    }
}

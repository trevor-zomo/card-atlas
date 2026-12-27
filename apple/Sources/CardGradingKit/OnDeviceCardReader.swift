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
    public static func readCard(
        frontData: Data?,
        backData: Data?,
        matcher: GuideMatcher?,
        visionEngine: OnDeviceVisionEngine?,
        cards: [Card],
        ownedSets: Set<String>,
        deviceName: String
    ) async -> DeviceCardReading {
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

        return interpret(
            front: frontOut.result,
            back: backOut.result,
            likeness: likeness,
            matcher: matcher,
            ownedSets: ownedSets,
            deviceName: deviceName
        )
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
        guard !front.lines.isEmpty || !back.lines.isEmpty else {
            return DeviceCardReading(confidence: .unreadable, readBy: deviceName)
        }

        let frontTexts = front.lines.map(\.text)
        let backTexts = back.lines.map(\.text)
        let allTexts = frontTexts + backTexts
        let team = extractTeam(from: frontTexts, backLines: backTexts)
        let position = extractPosition(from: frontTexts + backTexts)

        // Tier 1: Set-checklist matching via GuideMatcher (strongest signal when set lists are cached)
        var guideMatch: GuideMatch?
        if let matcher {
            let sides = [front.lines, back.lines].filter { !$0.isEmpty }
            let hints = GuideHints(likeness: likeness, ownedSets: ownedSets)
            let matched = matcher.match(sides: sides, hints: hints)
            guideMatch = matched
            if matched.isChecklist {
                var reading = DeviceCardReading(
                    confidence: .unreadable, brand: matched.readMaker, player: matched.readName,
                    identifyNote: matched.note, readBy: deviceName, frontRotationCW: front.rotationDegreesCW,
                    backRotationCW: back.rotationDegreesCW
                )
                reading.suggestions = Array(matched.candidates.prefix(5))
                reading.evidence = FaceEvidence(warning: matched.note)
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
            if let top = matched.candidates.first, matched.confidence == .sure || matched.confidence == .likely {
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
                reading.evidence = matcher.faceEvidence(front: front.lines, back: back.lines, match: matched)
                reading.suggestions = Array(matched.candidates.prefix(5))
                return reading
            }
        }

        // Tier 2: General OCR fallback for cards outside the cached set lists
        let backParsed = OnDeviceVisionEngine.parseCardText(lines: backTexts)
        let frontParsed = OnDeviceVisionEngine.parseCardText(lines: frontTexts)
        let combinedParsed = OnDeviceVisionEngine.parseCardText(lines: allTexts)

        // (the matcher knows a copyright line from a season of the statistics)
        let year = firstValidYear([guideMatch?.readYear ?? "", backParsed.year, combinedParsed.year, frontParsed.year])
        let brand = firstNonEmpty([backParsed.brand, guideMatch?.readMaker ?? "", combinedParsed.brand, frontParsed.brand])
        let number = firstNonEmpty([backParsed.cardNumber, guideMatch?.readNumber ?? "", combinedParsed.cardNumber, frontParsed.cardNumber])
        let player = bestPlayerName([frontParsed.player, backParsed.player, guideMatch?.readName ?? "", combinedParsed.player])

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
        if let matcher, let match = guideMatch, !match.candidates.isEmpty {
            var proof = matcher.faceEvidence(front: front.lines, back: back.lines, match: match)
            if proof.front.isEmpty { proof.front = frontParsed.player }
            if proof.back.isEmpty { proof.back = backParsed.player }
            if proof.warning.isEmpty { proof.warning = reading.identifyNote }
            reading.evidence = proof
        } else {
            reading.evidence = FaceEvidence(front: frontParsed.player, back: backParsed.player,
                                            number: reading.cardNumber, warning: reading.identifyNote)
        }
        return reading
    }

    // MARK: - Field Helpers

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
        "SENATORS", "PILOTS", "LAKERS", "BULLS", "CELTICS", "KNICKS", "WARRIORS", "SPURS", "HEAT",
        "PISTONS", "COWBOYS", "49ERS", "PACKERS", "STEELERS", "PATRIOTS", "CHIEFS", "BEARS", "BILLS",
    ]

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
        ("POINT GUARD", "Point Guard"), ("SHOOTING GUARD", "Shooting Guard"),
        ("SMALL FORWARD", "Small Forward"), ("POWER FORWARD", "Power Forward"),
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

    private static func extractPosition(from lines: [String]) -> String {
        for line in lines {
            let upper = line.uppercased()
            for (token, label) in positionLabels {
                if upper.range(of: "\\b\(NSRegularExpression.escapedPattern(for: token))\\b", options: .regularExpression) != nil {
                    return label
                }
            }
        }
        return ""
    }
}

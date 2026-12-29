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
        if reading.confidence == .ocrOnly, let image = backOut.uprightImage {
            let initialYear = reading.year
            checkSmallPrint(&reading, front: frontOut.result, back: backOut.result) { isFront, region, scale, gray in
                guard let source = isFront ? frontOut.uprightImage : image else { return [] }
                return readDetail(source, region: region, scale: scale, gray: gray)
            }
            confirmSportHeading(&reading, back: backOut.result, matcher: matcher, imprintYear: initialYear)
        }
        return reading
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
            let region = CGRect(x: imprint.x - 0.035, y: imprint.y - 0.04,
                                width: imprint.width + 0.07, height: imprint.height + 0.12)
            let a = OnDeviceVisionEngine.parseCardText(lines: read(false, region, 3, true))
            if a.brand == reading.brand, let corrected = Int(a.year), seasons.contains(corrected - 1) {
                let b = OnDeviceVisionEngine.parseCardText(lines: read(false, region.insetBy(dx: -0.02, dy: -0.01), 2, true))
                if a.brand == b.brand && a.year == b.year { reading.year = a.year }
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
        let paired = !front.lines.isEmpty && !back.lines.isEmpty
        let team = extractTeam(from: frontTexts, backLines: backTexts)
        let position = extractPosition(from: frontTexts + backTexts)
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
            if matched.needsSeriesReview {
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
        let brand = firstNonEmpty([backParsed.brand, guideMatch?.readMaker ?? "", combinedParsed.brand, frontParsed.brand])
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
        if complete, paired, heading == nil,
           !supportsOCRPair(player: player, front: front.lines, back: back.lines) {
            return reviewPair(reading)
        }
        return reading
    }

    /// For unlisted cards, the longest name on either face is just a proposal.
    /// Require it on the front and check for a different name in the back heading.
    /// The numbered position headings above have their own small-print check.
    private static func supportsOCRPair(player: String, front: [ReadLine], back: [ReadLine]) -> Bool {
        let name = GuideMatcher.words(player)
        guard GuideMatcher.isPersonName(name),
              front.contains(where: { GuideMatcher.words($0.text).starts(with: name) }) else { return false }

        let header = backHeader(back)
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
        let other = GuideMatcher.words(OnDeviceVisionEngine.parseCardText(lines: labels).player)
        return !GuideMatcher.isPersonName(other) || other == name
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
        review.identifyNote = "The front does not confirm this identity. Check the scan pair."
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
        ("TACKLE", "Tackle"), ("CENTER", "Center"),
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

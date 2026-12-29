import Foundation

// What the app says of the two things the server does at a time: one row for the scanner (the
// lane that cards come in through) and one for "Label & score" (the cards that are measured,
// read, priced and graded behind the scenes, and the tools of the Tools view). The rows are
// worked out here, from what the server says, so that the window, the phone and the menu bar
// say the same thing in the same words.

/// One row of the activity strip: what a lane is doing, or the last thing it did.
public struct ActivityRow: Equatable, Sendable {
    public enum Tone: Sendable, Equatable {
        /// Something is running.
        case working
        /// The last job finished and nothing is wrong.
        case done
        /// Nothing is wrong and nothing is running: cards are queued, or wait for a button.
        case quiet
        /// Cards wait for a server that does not answer, or part of the last job failed.
        case warn
        /// The last job failed.
        case failed
    }

    public enum Action: Sendable, Equatable {
        /// Stop the running job.
        case stop
        /// Put the row away.
        case dismiss
        /// Have the model servers asked now.
        case checkNow
        /// Label and score the waiting cards now.
        case runNow
        /// Read waiting unread cards on this iPhone/Mac using Apple Vision when the server reader is away.
        case readOnDevice
        /// Stop an in-progress on-device reading batch.
        case stopDeviceRead
    }

    public var lane: JobLane
    public var tone: Tone
    /// An SF Symbol for the row when it shows no spinner.
    public var systemImage: String
    public var title: String
    /// What stands under the title, in smaller type; "" for none.
    public var detail: String
    /// How far a running job is, from 0 to 1; `nil` when it does not count.
    public var fraction: Double?
    public var actions: [Action]
    /// The job's log, for a row that can show it (a job that failed, or finished with a problem).
    public var log: [String]
    /// What tells this row from another that says something else: a row that was put away stays
    /// away only as long as this is the same.
    public var signature: String

    public init(
        lane: JobLane,
        tone: Tone,
        systemImage: String,
        title: String,
        detail: String = "",
        fraction: Double? = nil,
        actions: [Action] = [],
        log: [String] = [],
        signature: String = ""
    ) {
        self.lane = lane
        self.tone = tone
        self.systemImage = systemImage
        self.title = title
        self.detail = detail
        self.fraction = fraction
        self.actions = actions
        self.log = log
        self.signature = signature
    }
}

public enum Activity {
    // MARK: - Words

    /// "1 card", "1,245 cards".
    public static func cards(_ count: Int) -> String {
        "\(count.formatted()) \(count == 1 ? "card" : "cards")"
    }

    /// "40 s", "5 min": a pause of so many seconds, as it is said in a row.
    public static func pause(_ seconds: Int) -> String {
        seconds < 90 ? "\(max(0, seconds)) s" : "\(Int((Double(seconds) / 60).rounded())) min"
    }

    /// A line of a job's log without the dots that say it is still going ("Reading 40 cards ...").
    public static func plain(_ line: String) -> String {
        var text = line.trimmingCharacters(in: .whitespacesAndNewlines)
        while text.hasSuffix(".") || text.hasSuffix("\u{2026}") {
            text.removeLast()
        }
        return text.trimmingCharacters(in: .whitespaces)
    }

    /// What a finished job says, as parts: the server joins them with "; ".
    static func parts(_ message: String) -> [String] {
        message.components(separatedBy: "; ").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }

    private static func sentence(_ text: String) -> String {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let first = trimmed.first else { return "" }
        return first.uppercased() + trimmed.dropFirst()
    }

    /// What a running scan-lane job is doing, from its name: "Scan into box03" is "Scanning into box03".
    static func runningName(_ job: JobStatus) -> String {
        for (name, doing) in [("Scan into ", "Scanning into "), ("Import into ", "Importing into "),
                              ("Upload into ", "Uploading into "), ("Retry ", "Retrying ")]
        where job.name.hasPrefix(name) {
            return doing + job.name.dropFirst(name.count)
        }
        return job.name
    }

    /// What a step of the work on the cards is called while it runs, with how far it is.
    public static func stepText(_ step: String, done: Int, total: Int) -> String? {
        let count = total > 0 ? " \(min(done, total).formatted()) of \(total.formatted())" : ""
        switch step {
        case "measure": return "Measuring" + count
        case "read": return total > 0 ? "Reading" + count : "Reading the cards"
        case "price": return "Checking sets and looking up prices"
        case "grade": return "AI grading" + count
        default: return nil
        }
    }

    /// "149 cards wait to be read": the cards that wait, by what they wait for.
    public static func waitingPhrase(_ queue: QueueStatus) -> String {
        let waiting = queue.waiting
        let kinds = [waiting.measure, waiting.read, waiting.grade].filter { $0 > 0 }.count
        let count = max(queue.cards, waiting.measure, waiting.read, waiting.grade)
        let verb = count == 1 ? "waits" : "wait"
        let what: String
        if kinds > 1 {
            what = "to be labelled and scored"
        } else if waiting.grade > 0 {
            what = "for an AI grade"
        } else if waiting.measure > 0 {
            what = "to be measured"
        } else {
            what = "to be read"
        }
        return "\(cards(count)) \(verb) \(what)"
    }

    /// "12 to read · 149 to AI grade": how many cards wait for each step, when they wait for several.
    public static func waitingBreakdown(_ waiting: QueueWaiting) -> String {
        let parts = [
            waiting.measure > 0 ? "\(waiting.measure.formatted()) to measure" : nil,
            waiting.read > 0 ? "\(waiting.read.formatted()) to read" : nil,
            waiting.grade > 0 ? "\(waiting.grade.formatted()) to AI grade" : nil,
        ].compactMap { $0 }
        return parts.count > 1 ? parts.joined(separator: " \u{00b7} ") : ""
    }

    /// The model servers that hold cards up, as they are named in a sentence.
    public static func blockedServers(_ queue: QueueStatus) -> String {
        let steps = Set(queue.blocked.map(\.step))
        let names = [steps.contains("read") ? "the card reader" : nil, steps.contains("grade") ? "the AI grader" : nil]
            .compactMap { $0 }
        return names.isEmpty ? "a model server" : names.joined(separator: " and ")
    }

    private static let lostConnection = "Lost connection to the server. Checking job status only."

    // MARK: - Scanner

    /// The scanner's row: cards coming in from the feeder, a folder of scans or an upload.
    /// `nil` when there is nothing to say (nothing ran, or what ran last was put away).
    /// `dismissed` are the signatures of the rows that were put away (see `ActivityRow.signature`).
    public static func scannerRow(job: JobStatus?, dismissed: Set<String> = [], disconnected: Bool = false) -> ActivityRow? {
        guard let job else { return nil }
        let signature = "job \(job.number) \(job.state)"

        if job.isRunning {
            let line = plain(job.isFeederJob ? FeederReview.displayAdvice(job.latestLogLine) : job.latestLogLine)
            var title = runningName(job)
            var detail = line
            if let review = job.qualityReview {
                title = "Paused before adding"
                detail = "\(review.items.count) of \(cards(review.total)) flagged. Review the scans to continue."
            } else if job.step == "check", let counted = job.counted {
                title = "Checking \(counted.done.formatted()) of \(counted.total.formatted())"
                detail = job.name
            } else if job.step == "crop", let counted = job.counted {
                title = "Cropping \(counted.done.formatted()) of \(counted.total.formatted())"
                detail = job.name
            }
            if detail == title { detail = "" }
            return ActivityRow(
                lane: .scan, tone: .working, systemImage: "scanner", title: title,
                detail: disconnected ? lostConnection + (job.isFeederJob ? " " + FeederReview.recoveryAdvice : "") : detail,
                fraction: job.progressFraction,
                actions: job.cancellable && job.qualityReview == nil ? [.stop] : [], signature: signature
            )
        }
        if dismissed.contains(signature) { return nil }

        let said = parts(job.isFeederJob ? FeederReview.displayAdvice(job.message) : job.message)
        let log = job.isFeederJob ? job.log.map(FeederReview.displayAdvice) : job.log
        if job.isFailed {
            return ActivityRow(
                lane: .scan, tone: .failed, systemImage: "exclamationmark.octagon.fill",
                title: "\(job.name) failed", detail: sentence(job.isFeederJob ? FeederReview.failureAdvice(job.message) : job.message),
                actions: [.dismiss], log: log, signature: signature
            )
        }
        if job.finishedWithProblem || (job.isFeederJob && job.step == "stopped") {
            return ActivityRow(
                lane: .scan, tone: .warn, systemImage: "exclamationmark.triangle.fill",
                title: sentence(said.first ?? "\(job.name) finished with a problem"),
                detail: sentence(job.isFeederJob ? FeederReview.failureAdvice(job.problem) : job.problem),
                actions: [.dismiss], log: log, signature: signature
            )
        }
        return ActivityRow(
            lane: .scan, tone: .done, systemImage: "checkmark.circle.fill",
            title: sentence(said.first ?? "\(job.name) done"),
            detail: said.dropFirst().joined(separator: " \u{00b7} "),
            actions: [.dismiss], signature: signature
        )
    }

    // MARK: - Label & Score

    /// The row of the work on the cards: the job that labels and scores them (or a tool of the
    /// Tools view) while it runs, else how the cards that wait stand, else what ran last.
    ///
    /// `queue` is `nil` from a server that does not say how its cards stand. `dismissed` are the
    /// signatures of the rows that were put away (see `ActivityRow.signature`).
    public static func labelAndScoreRow(
        job: JobStatus?,
        queue: QueueStatus?,
        dismissed: Set<String> = [],
        disconnected: Bool = false,
        canReadOnDevice: Bool = false
    ) -> ActivityRow? {
        if let job, job.isRunning {
            return runningRow(job, queue: queue, disconnected: disconnected)
        }
        let finished = job.flatMap { dismissed.contains("job \($0.number) \($0.state)") ? nil : $0 }

        if let finished, finished.isFailed {
            let readerFailed = finished.name.hasPrefix("Identify")
            var actions: [ActivityRow.Action] = []
            if canReadOnDevice && readerFailed {
                actions.append(.readOnDevice)
            }
            actions.append(.dismiss)
            return ActivityRow(
                lane: .work, tone: .failed, systemImage: "exclamationmark.octagon.fill",
                title: "\(finished.name) failed", detail: sentence(finished.message),
                actions: actions, log: finished.log, signature: "job \(finished.number) \(finished.state)"
            )
        }

        if let queue, queue.cards > 0 || queue.state != .idle {
            let signature = "queue \(queue.stateName) \(queue.cards) \(queue.blocked.map(\.step).joined(separator: "+"))"
            let breakdown = waitingBreakdown(queue.waiting)
            switch queue.state {
            case .waiting where !dismissed.contains(signature):
                let servers = blockedServers(queue)
                let answer = queue.blocked.count > 1 ? "they do not answer" : "it does not answer"
                let verb = queue.cards == 1 ? "waits" : "wait"
                let again = queue.retryIn.map { $0 > 0 ? "Asking again in \(pause($0))." : "Asking again now." }
                let readBlocked = queue.blocked.contains { $0.step == "read" }
                var actions: [ActivityRow.Action] = [.checkNow]
                if canReadOnDevice && readBlocked {
                    actions.append(.readOnDevice)
                }
                actions.append(.dismiss)
                // (what the last run said of it is the same thing in more words: it is in the log)
                return ActivityRow(
                    lane: .work, tone: .warn, systemImage: "exclamationmark.triangle.fill",
                    title: "\(cards(queue.cards)) \(verb) for \(servers) \u{2014} \(answer).",
                    detail: again ?? "The scanner can go on meanwhile.",
                    actions: actions, log: finished?.log ?? [], signature: signature
                )
            case .paused where !dismissed.contains(signature):
                return ActivityRow(
                    lane: .work, tone: .quiet, systemImage: "pause.circle.fill",
                    title: "\(waitingPhrase(queue)). Automatic labelling is off.",
                    detail: breakdown,
                    actions: [.runNow, .dismiss], signature: signature
                )
            case .queued where finished?.finishedWithProblem != true && !dismissed.contains(signature):
                // with a time, the server goes on by itself; without one it waits for a button
                // (a run that was stopped is not taken up again by itself)
                if let seconds = queue.retryIn {
                    return ActivityRow(
                        lane: .work, tone: .quiet, systemImage: "clock",
                        title: "\(cards(queue.cards)) queued",
                        detail: seconds > 0 ? "Label and score starts in \(pause(seconds))" : "Label and score starts now",
                        signature: signature
                    )
                }
                return ActivityRow(
                    lane: .work, tone: .quiet, systemImage: "clock",
                    title: "\(waitingPhrase(queue)).", detail: breakdown,
                    actions: [.runNow, .dismiss], signature: signature
                )
            default:
                break
            }
        }

        guard let finished else { return nil }
        let signature = "job \(finished.number) \(finished.state)"
        let said = parts(finished.message)
        if finished.finishedWithProblem {
            return ActivityRow(
                lane: .work, tone: .warn, systemImage: "exclamationmark.triangle.fill",
                title: "\(finished.name) finished with a problem", detail: sentence(finished.problem),
                actions: [.dismiss], log: finished.log, signature: signature
            )
        }
        // what the server did by itself and found nothing to do for is not worth a row
        if finished.automatic && (said.isEmpty || said == ["Nothing to do"]) { return nil }
        return ActivityRow(
            lane: .work, tone: .done, systemImage: "checkmark.circle.fill",
            title: "\(finished.name) done", detail: said.joined(separator: " \u{00b7} "),
            actions: [.dismiss], signature: signature
        )
    }

    private static func runningRow(_ job: JobStatus, queue: QueueStatus?, disconnected: Bool) -> ActivityRow {
        // the step that it is at, as the job says it; the queue says the same of the job that
        // works through the waiting cards
        let step = stepText(job.step, done: job.done, total: job.total)
        let line = plain(job.latestLogLine)
        let title = step ?? (line.isEmpty ? job.name : line)
        var facts: [String] = []
        if title != job.name { facts.append(job.name) }
        if job.isPipeline, let queue {
            if queue.cards > 0 { facts.append("\(cards(queue.cards)) still to go") }
            if !queue.blocked.isEmpty {
                let answer = queue.blocked.count > 1 ? "do" : "does"
                facts.append("\(blockedServers(queue)) \(answer) not answer")
            }
        }
        return ActivityRow(
            lane: .work, tone: .working, systemImage: "sparkles", title: title,
            detail: disconnected ? lostConnection : facts.joined(separator: " \u{00b7} "),
            fraction: job.progressFraction,
            actions: job.cancellable ? [.stop] : [], signature: "job \(job.number) \(job.state)"
        )
    }

    /// Activity row shown while this iPhone/Mac is reading unread cards on-device via Apple Vision.
    public static func deviceReadingRow(
        done: Int,
        total: Int,
        identified: Int,
        reviewed: Int = 0,
        deviceName: String
    ) -> ActivityRow {
        let clampedDone = min(done, total)
        let title = total > 0
            ? "Reading \(clampedDone.formatted()) of \(total.formatted()) on \(deviceName)"
            : "Reading cards on \(deviceName)"
        let detail: String
        if done == 0 {
            detail = "Using Apple Vision fallback"
        } else {
            let left = max(0, clampedDone - identified - reviewed)
            var counts = ["\(identified.formatted()) identified"]
            if reviewed > 0 { counts.append("\(reviewed.formatted()) for review") }
            if left > 0 { counts.append("\(left.formatted()) left for server") }
            detail = counts.joined(separator: " · ")
        }
        let fraction = total > 0 ? min(1, max(0, Double(clampedDone) / Double(total))) : nil
        return ActivityRow(
            lane: .work,
            tone: .working,
            systemImage: "text.viewfinder",
            title: title,
            detail: detail,
            fraction: fraction,
            actions: [.stopDeviceRead],
            signature: "device-read \(clampedDone)/\(total)"
        )
    }
}

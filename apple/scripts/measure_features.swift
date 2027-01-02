// Read-only probe for scripts/benchmark_coreml.py. Use the app's actual Vision preprocessing.
import CardGradingKit
import Foundation
import Vision

struct PrintReport: Encodable {
    let dimensions: Int
    let milliseconds: [Double]
    let nearest: [Int]
}

enum ProbeError: Error {
    case invalidArguments, badFeaturePrint, noNearestNeighbor
}

let args = Array(CommandLine.arguments.dropFirst())
guard args.count >= 5, args.count % 2 == 1 else { throw ProbeError.invalidArguments }
let output = URL(fileURLWithPath: args[0])
let engine = OnDeviceVisionEngine(storageURL: output.appendingPathExtension("unused"))
var readings = [VNFeaturePrintObservation]()
var times = [Double]()
var buffer = Data()
for path in args.dropFirst() {
    let data = try Data(contentsOf: URL(fileURLWithPath: path))
    let start = ProcessInfo.processInfo.systemUptime
    let observation = try engine.computeFeaturePrint(from: data)
    times.append((ProcessInfo.processInfo.systemUptime - start) * 1000)
    guard observation.elementType == .float, observation.elementCount > 0,
          observation.data.count == observation.elementCount * MemoryLayout<Float>.size,
          observation.elementCount == (readings.first?.elementCount ?? observation.elementCount) else {
        throw ProbeError.badFeaturePrint
    }
    readings.append(observation)
    buffer.append(observation.data)
}
let count = readings.count / 2
let nearest = try readings.suffix(count).map { probe in
    let distances = try readings.prefix(count).map { stored in
        var value: Float = 0
        try probe.computeDistance(&value, to: stored)
        guard value.isFinite else { throw ProbeError.badFeaturePrint }
        return value
    }
    guard let best = distances.indices.min(by: { distances[$0] < distances[$1] }) else {
        throw ProbeError.noNearestNeighbor
    }
    return best
}
try buffer.write(to: output, options: .withoutOverwriting)
let report = PrintReport(dimensions: readings[0].elementCount, milliseconds: times, nearest: nearest)
FileHandle.standardOutput.write(try JSONEncoder().encode(report))

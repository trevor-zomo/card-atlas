import CardGradingKit
import SwiftUI

struct JobBannerView: View {
    @EnvironmentObject private var store: AppStore
    @State private var logExpanded: Bool = false
    @State private var lastAutoOpenedFailedJob: Int = 0

    var body: some View {
        if store.shouldShowJobBanner, let job = store.job {
            // A job that finished with part of it failed is a warning, never a success.
            let warned = job.finishedWithProblem
            let tint = job.isFailed ? AppColors.alert : (warned ? AppColors.warn : AppColors.accent)

            SectionCard(tint: tint, padding: 14, spacing: 10) {
                HStack(spacing: 10) {
                    if job.isRunning {
                        ProgressView()
                            .controlSize(.small)
                    } else {
                        Image(systemName: job.isFailed || warned ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                            .foregroundStyle(tint)
                    }

                    VStack(alignment: .leading, spacing: 2) {
                        Text(headerText(for: job))
                            .font(.subheadline.weight(.semibold))
                        if warned {
                            Text(job.problem)
                                .font(.caption.weight(.medium))
                                .foregroundStyle(.primary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        if !warned || !job.message.isEmpty {
                            Text(statusText(for: job))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(2)
                        }
                    }

                    Spacer()

                    if job.cancellable && job.isRunning {
                        Button("Stop") {
                            Task { await store.cancelJob() }
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                    }

                    if !job.isRunning {
                        Button("Dismiss") {
                            store.dismissJob()
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                    }
                }

                if let frac = job.progressFraction {
                    ProgressView(value: frac)
                        .tint(AppColors.accent)
                }

                if job.log.count > 1 || job.isFailed || (warned && !job.log.isEmpty) {
                    DisclosureGroup("Activity log (\(job.log.count) lines)", isExpanded: $logExpanded) {
                        ScrollView {
                            Text(job.log.suffix(40).joined(separator: "\n"))
                                .font(.system(.caption2, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(maxHeight: 140)
                        .padding(.top, 4)
                    }
                    .font(.caption)
                    .foregroundStyle(.secondary)
                }
            }
            .onChange(of: job.state) { _, newState in
                if newState == "failed" && lastAutoOpenedFailedJob != job.number {
                    logExpanded = true
                    lastAutoOpenedFailedJob = job.number
                }
            }
            .onAppear {
                if job.isFailed && lastAutoOpenedFailedJob != job.number {
                    logExpanded = true
                    lastAutoOpenedFailedJob = job.number
                }
            }
        }
    }

    private func headerText(for job: JobStatus) -> String {
        if job.isRunning { return "\(job.name)" }
        if job.isFailed { return "\(job.name) failed" }
        if job.finishedWithProblem { return "\(job.name) finished with a problem" }
        return "\(job.name) complete"
    }

    private func statusText(for job: JobStatus) -> String {
        if job.isRunning {
            if store.pollDisconnected {
                return "Lost connection to server \u{2014} retrying..."
            }
            return job.latestLogLine.isEmpty ? "Working..." : job.latestLogLine
        }
        return job.message
    }
}

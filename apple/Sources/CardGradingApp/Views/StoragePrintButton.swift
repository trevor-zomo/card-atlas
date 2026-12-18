import CardGradingKit
import PDFKit
import SwiftUI
import UniformTypeIdentifiers

private struct PrintedList: Transferable, Identifiable, Sendable {
    let id = UUID()
    let title: String
    let data: Data

    static var transferRepresentation: some TransferRepresentation {
        DataRepresentation(exportedContentType: .pdf) { $0.data }.suggestedFileName { $0.title + ".pdf" }
    }
}

struct StoragePrintButton: View {
    @EnvironmentObject private var store: AppStore
    let label: String
    let content: StoragePaper
    @State private var result: PrintedList?
    @State private var error: String?
    @State private var preparing = false

    init(_ label: String, content: StoragePaper) {
        self.label = label
        self.content = content
    }

    var body: some View {
        Button(preparing ? "Preparing…" : label, systemImage: "printer") {
            let cards = store.state.cards
            let library = store.state.home?.source.name ?? ""
            let source = store.collectionSource
            preparing = true
            Task {
                defer { preparing = false }
                do {
                    let snapshot = content
                    let data = try await Task.detached(priority: .userInitiated) {
                        try snapshot.render(library: library, cards: cards)
                    }.value
                    guard store.collectionSource == source else { return }
                    result = PrintedList(title: snapshot.name, data: data)
                } catch { self.error = error.localizedDescription }
            }
        }.buttonStyle(.tonal).disabled(preparing)
        .alert("Couldn’t prepare the PDF", isPresented: Binding(get: { error != nil }, set: { _ in error = nil })) {
            Button("OK") { error = nil }
        } message: { Text(error ?? "") }
        .sheet(item: $result) { paper in
            VStack(spacing: 0) {
                CollectionHeader(title: paper.title)
                PaperPreview(data: paper.data)
                HStack {
                    ShareLink(item: paper, preview: SharePreview(paper.title)) {
                        Label("Share PDF", systemImage: "square.and.arrow.up")
                    }.buttonStyle(.tonal)
                    Button("Print", systemImage: "printer") {
                        #if os(macOS)
                        guard let document = PDFDocument(data: paper.data),
                              let operation = document.printOperation(for: .shared, scalingMode: .pageScaleDownToFit,
                                                                      autoRotate: true) else { return }
                        operation.run()
                        #else
                        let controller = UIPrintInteractionController.shared
                        controller.printingItem = paper.data
                        controller.present(animated: true)
                        #endif
                    }.buttonStyle(.primary)
                }.padding(14)
            }
            #if os(macOS)
            .frame(minWidth: 540, idealWidth: 720, minHeight: 530, idealHeight: 860)
            #endif
        }
    }
}

private struct PaperPreview {
    let data: Data
    @MainActor func preview() -> PDFView {
        let view = PDFView()
        view.document = PDFDocument(data: data)
        view.autoScales = true
        view.displayMode = .singlePageContinuous
        return view
    }
}

#if os(macOS)
extension PaperPreview: NSViewRepresentable {
    func makeNSView(context: Context) -> PDFView { preview() }
    func updateNSView(_ view: PDFView, context: Context) {}
}
#else
extension PaperPreview: UIViewRepresentable {
    func makeUIView(context: Context) -> PDFView { preview() }
    func updateUIView(_ view: PDFView, context: Context) {}
}
#endif

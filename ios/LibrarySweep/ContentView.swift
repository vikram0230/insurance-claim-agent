import RoomPlan
import SwiftUI

@main
struct LibrarySweepApp: App {
    var body: some Scene {
        WindowGroup { ContentView() }
    }
}

struct ContentView: View {
    @StateObject private var model = SweepModel()

    var body: some View {
        switch model.phase {
        case .setup, .failed:
            SetupView(model: model)
        case .live, .finishing, .done:
            SweepView(model: model)
        }
    }
}

struct SetupView: View {
    @ObservedObject var model: SweepModel
    @State private var starting = false

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Library sweep").font(.largeTitle.bold())
            Text("Walk the room once. Start at the left end of the first bookcase, go shelf by shelf from the top, then pan once around the walls and floor. The agent will guide you.")
                .foregroundStyle(.secondary)
            Text("Server").font(.headline)
            TextField("http://<your-mac-ip>:8000", text: $model.serverURL)
                .textFieldStyle(.roundedBorder)
                .keyboardType(.URL)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .onSubmit { Task { await model.checkServer() } }
            HStack {
                Text(model.serverCheck).font(.footnote).foregroundStyle(.secondary)
                Spacer()
                Button("Check") { Task { await model.checkServer() } }.font(.footnote)
            }
            if !model.supported {
                Label("This device can't run RoomPlan. Use an iPhone or iPad with LiDAR.", systemImage: "exclamationmark.triangle")
                    .foregroundStyle(.orange)
            }
            if case .failed(let message) = model.phase {
                Text(message).foregroundStyle(.red)
            }
            Button {
                starting = true
                Task { await model.start(); starting = false }
            } label: {
                Text(starting ? "Connecting…" : "Start sweep").frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .disabled(starting || !model.supported)
            Spacer()
        }
        .padding()
        .task { await model.checkServer() }
    }
}

struct SweepView: View {
    @ObservedObject var model: SweepModel

    var body: some View {
        ZStack {
            RoomCaptureContainer(controller: model.capture)
                .ignoresSafeArea()
                .onAppear { model.beginCapture() }
            VStack(spacing: 8) {
                header
                if !model.notice.isEmpty {
                    Text(model.notice).font(.footnote).padding(8)
                        .background(.orange.opacity(0.85), in: RoundedRectangle(cornerRadius: 8))
                        .foregroundStyle(.white)
                }
                Spacer()
                inventory
                footer
            }
            .padding()
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Circle().fill(model.liveModel.isEmpty ? .yellow : .green).frame(width: 8, height: 8)
                Text(model.liveModel.isEmpty ? "Connecting to agent…" : "Live · shelf \(model.currentShelf)")
                    .font(.caption.bold())
                Spacer()
                Text("\(model.keyframesSaved) frames").font(.caption)
            }
            if !model.agentLine.isEmpty {
                Text(model.agentLine).font(.callout).lineLimit(3)
            }
            if !model.userLine.isEmpty {
                Text("You: \(model.userLine)").font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
        }
        .padding(10)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 12))
    }

    private var inventory: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Seen so far (provisional)").font(.caption.bold())
            ScrollView {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(model.shelves, id: \.self) { Text($0).font(.caption) }
                    ForEach(model.sightings, id: \.self) { Text($0).font(.caption) }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(maxHeight: 120)
            HStack(spacing: 12) {
                Text(depthLabel).font(.caption2)
                HStack(spacing: 4) {
                    Image(systemName: "mic.fill").font(.caption2)
                    ProgressView(value: Double(model.micLevel)).frame(width: 50)
                }
                if model.facesBlurred > 0 { Text("faces blurred: \(model.facesBlurred)").font(.caption2) }
                if model.uploadsFailed > 0 { Text("uploads dropped: \(model.uploadsFailed)").font(.caption2).foregroundStyle(.orange) }
            }
            .foregroundStyle(.secondary)
        }
        .padding(10)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 12))
    }

    private var depthLabel: String {
        switch model.depthOnLastKeyframe {
        case .some(true): return "LiDAR depth: on"
        case .some(false): return "LiDAR depth: missing"
        case .none: return "LiDAR depth: -"
        }
    }

    @ViewBuilder private var footer: some View {
        switch model.phase {
        case .live:
            Button("Finish sweep") { model.finish() }
                .buttonStyle(.borderedProminent).controlSize(.large)
        case .finishing:
            Label("Processing the room scan…", systemImage: "hourglass").padding(8)
                .background(.ultraThinMaterial, in: Capsule())
        case .done:
            if let url = model.reportURL {
                VStack(alignment: .leading, spacing: 6) {
                    Label("Claim packet ready", systemImage: "checkmark.seal").font(.headline)
                    Text(model.packetSummary).font(.caption)
                    Link("Open report", destination: url).buttonStyle(.borderedProminent)
                }
                .padding(10)
                .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 12))
            } else {
                Label(model.roomExported ? "Sweep saved. Building the claim packet…" : "Sweep saved (room scan missing). Building the claim packet…",
                      systemImage: "hourglass").padding(8)
                    .background(.ultraThinMaterial, in: Capsule())
            }
        default:
            EmptyView()
        }
    }
}

struct RoomCaptureContainer: UIViewRepresentable {
    let controller: CaptureController
    func makeUIView(context: Context) -> RoomCaptureView { controller.view }
    func updateUIView(_ uiView: RoomCaptureView, context: Context) {}
}

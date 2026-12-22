import CanaritoCore
import CoreHaptics
import SwiftUI

/// In-app alert, once the person opens the app or taps the notification. The picture does the work,
/// the receptor's words confirm it. No bird, no map, no distance. What is shown follows `AlertScreen`;
/// this view only draws it.
struct AlertView: View {
    let alert: EarthquakeAlert
    let now: Date
    /// False when the person tapped the push: its own sound already rang, a second one would overlap it.
    let playsSound: Bool
    let onClose: () -> Void

    init(alert: EarthquakeAlert, now: Date, playsSound: Bool = true, startsOnAfterScreen: Bool = false, onClose: @escaping () -> Void) {
        self.alert = alert
        self.now = now
        self.playsSound = playsSound
        self.onClose = onClose
        _showingAfter = State(initialValue: startsOnAfterScreen)
    }

    @State private var haptics: CHHapticEngine?
    @State private var sound = AlertSound()
    @State private var showingAfter: Bool
    @ScaledMetric(relativeTo: .callout) private var pictogramSize = 84
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    private var screen: AlertScreen { AlertScreen(alert, now: now, locale: .current) }

    var body: some View {
        Group {
            if showingAfter {
                AfterView(onDone: onClose)
            } else {
                switch screen.kind {
                case .alert, .drill: alertScreen
                case .late: lateScreen
                case .test: testScreen
                }
            }
        }
        .accessibilityElement(children: .contain)
        .onAppear {
            UIApplication.shared.isIdleTimerDisabled = true
            // Late and test alerts: nothing a real, on-time alert does beyond the sound.
            if screen.kind == .alert || screen.kind == .drill {
                playHaptics()
                if playsSound { sound.start() }
            }
        }
        .onDisappear {
            UIApplication.shared.isIdleTimerDisabled = false
            haptics?.stop()
            sound.stop()
        }
    }

    // MARK: screens

    private func screenLayout<Content: View, Buttons: View>(background: Color, foreground: Color, scheme: ColorScheme, topPadding: CGFloat,
                                                            @ViewBuilder content: () -> Content,
                                                            @ViewBuilder buttons: () -> Buttons) -> some View {
        // One VStack, so the space is given once at the top: on the bare views it landed on each of them (cn-5fl).
        painted(ScreenWithFooter {
            VStack(alignment: .leading, spacing: 0) { content() }.padding(.top, topPadding)
        } footer: {
            buttons()
        }, background: background, foreground: foreground, scheme: scheme)
    }

    private func painted(_ page: some View, background: Color, foreground: Color, scheme: ColorScheme) -> some View {
        page
            .foregroundStyle(foreground)
            .padding(.horizontal, 24).padding(.bottom, 30)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(background.ignoresSafeArea())
            // The status bar follows the screen's own color, not the phone's setting.
            .preferredColorScheme(scheme)
    }

    /// Alert and drill: the title, the sentence, the safety line and Cerrar on the screen without scrolling, as far as the
    /// height goes (cn-5fl). The picture gives way: as tall as the room left, down to `pictureFloor`. With less room, and at
    /// accessibility sizes, the screen scrolls with the safety line before the picture.
    @ViewBuilder private var alertScreen: some View {
        if dynamicTypeSize.isAccessibilitySize {
            screenLayout(background: Brand.canary, foreground: Brand.onCanary, scheme: .light, topPadding: 50) {
                alertColumn(pictureFirst: false)
            } buttons: {
                closeButton
            }
        } else {
            // ScreenWithFooter's layout, with a choice of column: inside its ScrollView no height is known to choose by.
            painted(VStack(spacing: 0) {
                ViewThatFits(in: .vertical) {
                    columnInRoom(withQuote: true)
                    // In English, the Spanish quote goes before the picture would go under its floor.
                    columnInRoom(withQuote: false)
                    ScrollView { alertColumn(pictureFirst: false).padding(.top, 50).frame(maxWidth: .infinity, alignment: .leading) }
                        .scrollBounceBehavior(.basedOnSize)
                }
                .clearOfStatusBar()
                closeButton.fixedSize(horizontal: false, vertical: true).padding(.top, 10)
            }, background: Brand.canary, foreground: Brand.onCanary, scheme: .light)
        }
    }

    /// Clipped as the scroll view clips: the picture's bleed stays inside the column, as before.
    private func columnInRoom(withQuote: Bool) -> some View {
        alertColumn(pictureFirst: true, withQuote: withQuote).padding(.top, 50)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading).clipped()
    }

    /// Smaller than this the drawing no longer reads as a person under a table.
    private static let pictureFloor: CGFloat = 90

    /// The texts keep their whole height (fixedSize), so in a column with no room to spare only the picture gives way.
    private func alertColumn(pictureFirst: Bool, withQuote: Bool = true) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            if screen.kind == .drill {
                Text("Simulacro: no es un sismo real").font(.subheadline.weight(.bold)).foregroundStyle(Brand.canary)
                    .padding(.horizontal, 12).padding(.vertical, 8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Brand.onCanary, in: .rect(cornerRadius: 10)).padding(.bottom, 10)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("drillBand")
            }
            AlertTitleRow(title: screen.title, magnitude: screen.magnitudeText).fixedSize(horizontal: false, vertical: true)
            Text(verbatim: screen.body).font(.title3).padding(.top, 12).fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("alertBody")
            if pictureFirst {
                // Its ideal height is the floor's, so the column counts as fitting when the picture fits at the floor; laid
                // out, it takes the room left, up to its whole size.
                Self.pictogram(.safetyPosition, bleed: true).frame(minHeight: Self.pictureFloor, idealHeight: Self.pictureFloor)
                    .padding(.top, 22).padding(.bottom, 18)
            }
            protectiveLine.displayTitle(size: 20, relativeTo: .title3)
                .padding(.top, pictureFirst ? 0 : 22).fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("protectiveLine")
            if withQuote { protectiveQuote }
            if pictureFirst {
                elapsedInRoomLeft
            } else {
                // What to do first, the picture of it after: also the order VoiceOver reads.
                Self.pictogram(.safetyPosition, bleed: true).padding(.top, 18).padding(.bottom, 10)
                elapsed
            }
        }
    }

    /// The guide's line in the phone's language: in Spanish the quote itself.
    private var protectiveLine: Text { Text(verbatim: Brand.translation(GuideText.protectiveLine) ?? GuideText.protectiveLine) }

    /// In English, the UNGRD quote under Canarito's translation.
    @ViewBuilder private var protectiveQuote: some View {
        if Brand.translation(GuideText.protectiveLine) != nil {
            SpanishQuote(text: GuideText.protectiveLine, color: Brand.onCanarySecondary).padding(.top, 4)
        }
    }

    private var elapsed: some View {
        elapsedLine.font(.body).foregroundStyle(Brand.onCanarySecondary).accessibilityIdentifier("alertElapsed")
    }

    /// "Ocurrió hace" is nothing to do: it never counts in what has to fit, and shows whole in the room left over, or not.
    private var elapsedInRoomLeft: some View {
        ViewThatFits(in: .vertical) {
            elapsed.padding(.top, 10)
            Color.clear.frame(height: 0)
        }
        .frame(idealHeight: 0)
        .layoutPriority(-1)
    }

    private var closeButton: some View {
        Button("Cerrar") { if screen.showsAfterSteps { showingAfter = true } else { onClose() } }
            .buttonStyle(.canarito(background: Brand.onCanary, foreground: Brand.canary))
            .accessibilityIdentifier("close")
    }

    private var lateScreen: some View {
        screenLayout(background: Brand.page, foreground: Brand.text, scheme: .dark, topPadding: 56) {
            Label("Aviso tardío", systemImage: "clock")
                .font(.headline).foregroundStyle(Brand.coral).padding(.top, 22).padding(.bottom, 12)
                .accessibilityIdentifier("lateTag")
            elapsedLine.displayTitle(size: 30, relativeTo: .title).padding(.bottom, 8).accessibilityIdentifier("alertElapsed")
            Text(verbatim: screen.body).font(.body).foregroundStyle(Brand.textSecondary).padding(.bottom, 14)
            guideStep(.aftershocks)
        } buttons: {
            Button("Entendido", action: onClose)
                .buttonStyle(.canarito)
                .accessibilityIdentifier("close")
            Brand.sourceLine(GuideText.source).font(.caption).foregroundStyle(Brand.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var testScreen: some View {
        screenLayout(background: Brand.sand, foreground: Brand.onCanary, scheme: .light, topPadding: 50) {
            Text("Prueba: no hay sismo").font(.subheadline.weight(.bold)).foregroundStyle(Brand.onSand)
                .padding(.horizontal, 12).padding(.vertical, 8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Brand.onCanary, in: .rect(cornerRadius: 10)).padding(.bottom, 10)
                .accessibilityIdentifier("testBand")
            Text("Aviso de prueba").displayTitle(size: 20, relativeTo: .title3).accessibilityIdentifier("alertTitle")
                .accessibilityAddTraits(.isHeader)
            Self.pictogram(.safetyPosition, bleed: true).padding(.top, 22).padding(.bottom, 18)
            protectiveLine.displayTitle(size: 20, relativeTo: .title3)
            protectiveQuote
            Text("Así sonará un aviso de sismo. Esto es solo una prueba.").font(.body).foregroundStyle(Brand.onCanarySecondary)
                .padding(.top, 10)
        } buttons: {
            Button("Cerrar", action: onClose)
                .buttonStyle(.canarito(background: Brand.onCanary, foreground: Brand.canary))
                .accessibilityIdentifier("close")
        }
    }

    // MARK: pieces

    /// `bleed`: the drawing runs 8 pt past the text margin on each side, so the floor line is wider
    /// than the text column.
    static func pictogram(_ pictogram: Pictogram, bleed: Bool = false) -> some View {
        Brand.image(pictogram).resizable().scaledToFit()
            .frame(maxWidth: .infinity)
            .padding(.horizontal, bleed ? -8 : 0)
            .accessibilityLabel(Brand.description(pictogram))
            .accessibilityIdentifier("pictogram-\(pictogram.rawValue)")
    }

    private func guideStep(_ pictogram: Pictogram) -> some View {
        GuideRow(pictogram: pictogram, size: pictogramSize)
    }

    /// Ticks every second, so only this line redraws. Left out when the push has no origin time.
    @ViewBuilder
    private var elapsedLine: some View {
        if let occurredAt = alert.occurredAt {
            TimelineView(.periodic(from: now, by: 1)) { context in
                // A no-break space keeps the number with its unit: at large text "35" and "s ago" fell on two lines (cn-0ld).
                switch AlertScreen.elapsed(since: occurredAt, now: context.date) {
                case .seconds(let seconds): Text(screen.kind == .late ? "El sismo ocurrió hace \(seconds)\u{00A0}s" : "Ocurrió hace \(seconds)\u{00A0}s")
                case .minutes(let minutes): Text(screen.kind == .late ? "El sismo ocurrió hace \(minutes)\u{00A0}min" : "Ocurrió hace \(minutes)\u{00A0}min")
                }
            }
        }
    }

    /// A strong tap every second for the first 10 s, only while the app is in front.
    private func playHaptics() {
        guard CHHapticEngine.capabilitiesForHardware().supportsHaptics, let engine = try? CHHapticEngine() else { return }
        let taps = (0..<10).map { second in
            CHHapticEvent(eventType: .hapticTransient,
                          parameters: [CHHapticEventParameter(parameterID: .hapticIntensity, value: 1),
                                       CHHapticEventParameter(parameterID: .hapticSharpness, value: 0.8)],
                          relativeTime: TimeInterval(second))
        }
        guard let pattern = try? CHHapticPattern(events: taps, parameters: []),
              let player = try? engine.makePlayer(with: pattern) else { return }
        try? engine.start()
        try? player.start(atTime: 0)
        haptics = engine
    }
}

/// The title with the magnitude beside it, or under it when the title's widest word does not fit beside it: SwiftUI would
/// cut the word. If it does not fit alone either, the title is as large as it can be with its words whole.
private struct AlertTitleRow: View {
    let title: String
    let magnitude: String?

    var body: some View {
        ViewThatFits(in: .horizontal) {
            beside
            under
            under.dynamicTypeSize(...DynamicTypeSize.accessibility3)
            under.dynamicTypeSize(...DynamicTypeSize.accessibility1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var beside: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline) { titleText; Spacer(); badge }
            HStack { WholeWords.oneWordALine(title, style); Spacer(); badge }.modifier(WholeWords.OnlyItsWidth())
        }
    }

    private var under: some View {
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 0) { titleText; WholeWords.oneWordALine(title, style).modifier(WholeWords.OnlyItsWidth()) }
            badge
        }
    }

    /// Asks for no width of its own, so a title that can wrap between words counts as fitting.
    private var titleText: some View {
        style(Text(verbatim: title))
            .accessibilityIdentifier("alertTitle").accessibilityAddTraits(.isHeader)
            .frame(idealWidth: 0, alignment: .leading)
    }

    private func style(_ text: Text) -> some View { text.displayTitle(size: 20, relativeTo: .title3) }

    @ViewBuilder private var badge: some View {
        if let magnitude {
            Text(magnitude).displayTitle(size: 20, relativeTo: .title3).fixedSize()
                .padding(.horizontal, 10).padding(.vertical, 4)
                .background(Brand.onCanary, in: .rect(cornerRadius: 10)).foregroundStyle(Brand.canary)
                .accessibilityIdentifier("alertMagnitude")
        }
    }
}

/// A pictogram and the guide's words beside it; stacked at accessibility sizes so the text keeps its width.
private struct GuideRow: View {
    let pictogram: Pictogram
    let size: CGFloat
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    var body: some View {
        let layout = dynamicTypeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 10))
                                                         : AnyLayout(HStackLayout(spacing: 14))
        layout {
            Brand.image(pictogram).resizable().scaledToFit().frame(width: size, height: size)
                .accessibilityLabel(Brand.description(pictogram))
            if let translation = Brand.translation(pictogram.guideText) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: translation).font(.callout)
                    SpanishQuote(text: pictogram.guideText, color: Brand.textSecondary)
                }
            } else {
                Text(verbatim: pictogram.guideText).font(.callout)
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Brand.surface, in: .rect(cornerRadius: Brand.radius))
    }
}

/// The UNGRD quote in Spanish, small, under Canarito's translation (cn-kku). VoiceOver leaves it out: it says again the
/// words just read, in another language, and an alert has no time to spare. The source line names the original.
private struct SpanishQuote: View {
    let text: String
    let color: Color

    var body: some View {
        Text(verbatim: text).font(.footnote).foregroundStyle(color).fixedSize(horizontal: false, vertical: true)
            .accessibilityHidden(true)
    }
}

/// What to do once the shaking has stopped, in the guide's order. No question: the answer would go nowhere.
struct AfterView: View {
    let onDone: () -> Void
    @ScaledMetric(relativeTo: .callout) private var pictogramSize = 84

    var body: some View {
        ScreenWithFooter {
            VStack(alignment: .leading, spacing: 10) {
                Text("Cuando pare el temblor").displayTitle(size: 30, relativeTo: .title).padding(.top, 4)
                    .accessibilityAddTraits(.isHeader).accessibilityIdentifier("afterTitle")
                ForEach(AlertScreen.afterSteps, id: \.self) { step in GuideRow(pictogram: step, size: pictogramSize) }
                Brand.sourceLine(GuideText.sourceWithFollowAdvice).font(.caption).foregroundStyle(Brand.textSecondary).padding(.top, 8)
            }
            .padding(.top, 56)
        } footer: {
            Button("Listo", action: onDone)
                .buttonStyle(.canarito)
                .accessibilityIdentifier("done")
        }
        .padding(.horizontal, 24).padding(.bottom, 30)
        .foregroundStyle(Brand.text)
        .background(Brand.page.ignoresSafeArea())
        .preferredColorScheme(.dark)
    }
}

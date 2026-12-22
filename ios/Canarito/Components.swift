import CanaritoCore
import SwiftUI

/// The one button look: filled or outlined, 14 pt radius, a pressed state of its own. Reduce Motion
/// keeps the dimming and drops the scale.
struct CanaritoButtonStyle: ButtonStyle {
    enum Kind { case filled(background: Color, foreground: Color), outlined(Color) }
    let kind: Kind

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.headline)
            .multilineTextAlignment(.center)
            .frame(maxWidth: .infinity, minHeight: 52)
            .padding(.horizontal, 16)
            .foregroundStyle(foreground)
            .background(background, in: .rect(cornerRadius: Brand.radius))
            .overlay { if case .outlined(let color) = kind { RoundedRectangle(cornerRadius: Brand.radius).stroke(color, lineWidth: 2) } }
            .opacity(!isEnabled ? 0.45 : configuration.isPressed ? 0.85 : 1)
            .scaleEffect(configuration.isPressed && isEnabled && !reduceMotion ? 0.96 : 1)
            .animation(.easeOut(duration: 0.15), value: configuration.isPressed)
            .contentShape(.rect(cornerRadius: Brand.radius))
    }

    private var foreground: Color {
        switch kind {
        case .filled(_, let foreground): foreground
        case .outlined(let color): color
        }
    }

    private var background: Color {
        if case .filled(let background, _) = kind { background } else { .clear }
    }
}

extension ButtonStyle where Self == CanaritoButtonStyle {
    static var canarito: CanaritoButtonStyle { .init(kind: .filled(background: Brand.accent, foreground: Brand.onAccent)) }
    static func canarito(background: Color, foreground: Color) -> CanaritoButtonStyle { .init(kind: .filled(background: background, foreground: foreground)) }
    static func canaritoOutlined(_ color: Color = Brand.text) -> CanaritoButtonStyle { .init(kind: .outlined(color)) }
}

/// A surface block: server line, warnings. Flat, tonal, never nested.
struct Card<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 8) { content }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Brand.surface, in: .rect(cornerRadius: Brand.radius))
    }
}

/// An address or a command, which a person reads to type or copy it. It goes to a new line only where the text has a dot,
/// a slash, an @ or a space, a command only at a space, never with a hyphen iOS adds (cn-tec), and a piece wider than the
/// line gets smaller instead of ending in dots. Takes the font of its place.
struct AddressText: View {
    let text: String
    var isCommand = false

    var body: some View {
        PiecesLayout {
            ForEach(Array(AddressBreaks.pieces(text, isCommand: isCommand).enumerated()), id: \.offset) { _, piece in
                // One line each: iOS hyphenates only where it breaks a line. 0.1 so that it shrinks and never cuts.
                Text(verbatim: piece).lineLimit(1).minimumScaleFactor(0.1)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: text))
    }
}

/// Pieces side by side, and a new row when the next one does not fit. A piece wider than the row has one of its own.
private struct PiecesLayout: Layout {
    private struct Row {
        var pieces: [(index: Int, size: CGSize)] = []
        var width: CGFloat = 0
        var height: CGFloat = 0
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let rows = rows(fitting: proposal.width ?? .infinity, subviews)
        return CGSize(width: rows.map(\.width).max() ?? 0, height: rows.map(\.height).reduce(0, +))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for row in rows(fitting: bounds.width, subviews) {
            var x = bounds.minX
            for (index, size) in row.pieces {
                subviews[index].place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
                x += size.width
            }
            y += row.height
        }
    }

    /// The first row's baseline, so that LabeledContent puts its label beside the first line of a wrapped address.
    func explicitAlignment(of guide: VerticalAlignment, in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGFloat? {
        guard guide == .firstTextBaseline, let first = rows(fitting: bounds.width, subviews).first?.pieces.first else { return nil }
        return bounds.minY + subviews[first.index].dimensions(in: ProposedViewSize(first.size))[.firstTextBaseline]
    }

    private func rows(fitting width: CGFloat, _ subviews: Subviews) -> [Row] {
        var rows: [Row] = []
        var row = Row()
        for index in subviews.indices {
            let natural = subviews[index].sizeThatFits(.unspecified)
            let size = natural.width > width ? subviews[index].sizeThatFits(ProposedViewSize(width: width, height: nil)) : natural
            if !row.pieces.isEmpty, row.width + size.width > width {
                rows.append(row)
                row = Row()
            }
            row.pieces.append((index, size))
            row.width += size.width
            row.height = max(row.height, size.height)
        }
        if !row.pieces.isEmpty { rows.append(row) }
        return rows
    }
}

/// A title whose words stay whole (cn-e2k). At the largest text sizes SwiftUI cuts a word that is wider than the line
/// inside it, with no hyphen ("Comproband / o"), so the title takes the largest of three text sizes at which its widest word
/// fits. While every word fits, it is the plain title. `style` sets the font, alike for what is shown and what is measured.
struct WholeWordsTitle<Styled: View>: View {
    let text: String
    var alignment: HorizontalAlignment = .leading
    let style: (Text) -> Styled

    var body: some View {
        ViewThatFits(in: .horizontal) {
            measured
            measured.dynamicTypeSize(...DynamicTypeSize.accessibility3)
            measured.dynamicTypeSize(...DynamicTypeSize.accessibility1)
        }
    }

    private var measured: some View {
        VStack(alignment: alignment, spacing: 0) {
            // No width of its own, so a title that can wrap between words counts as fitting.
            style(Text(verbatim: text)).frame(idealWidth: 0, alignment: Alignment(horizontal: alignment, vertical: .center))
            WholeWords.oneWordALine(text, style).modifier(WholeWords.OnlyItsWidth())
        }
    }
}

/// The measure of a title that keeps its words whole: WholeWordsTitle and the alert's title with its badge use it.
enum WholeWords {
    /// One word a line: as wide as the widest word.
    static func oneWordALine<Styled: View>(_ text: String, _ style: (Text) -> Styled) -> Styled {
        style(Text(verbatim: text.split(separator: " ").joined(separator: "\n")))
    }

    /// Takes part in the choice with its width, and is neither seen, read out nor as high as a line.
    struct OnlyItsWidth: ViewModifier {
        func body(content: Content) -> some View {
            // Hung from the top, its words start under the title, so a row lined up by the first text baseline keeps the
            // title's: centered, they started above it and the intro's icons rose 23 to 34 pt (cn-e2k). Their last baseline
            // still ends below the title's: nothing may line up by the last baseline with a measured title.
            content.fixedSize().frame(height: 0, alignment: .top).hidden()
        }
    }
}

/// The Canarito server's email and phone, each under its name: in a sentence iOS could hyphenate the email (cn-tec).
struct OperatorContact: View {
    let shared: SharedServer

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            line("Correo", shared.email)
            line("Teléfono", shared.phone)
        }
    }

    private func line(_ name: LocalizedStringKey, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(name).font(.subheadline).foregroundStyle(Brand.textSecondary)
            AddressText(text: value)
        }
        .accessibilityElement(children: .combine)
    }
}

/// Reduce Motion replaces every slide with a cross-fade.
struct AppMotion {
    let reduceMotion: Bool
    var bottomEntrance: AnyTransition { reduceMotion ? .opacity : .move(edge: .bottom).combined(with: .opacity) }
    var stateChange: Animation? { reduceMotion ? nil : .smooth(duration: 0.4) }
}

extension EnvironmentValues {
    var appMotion: AppMotion { AppMotion(reduceMotion: accessibilityReduceMotion) }
}

/// Content that scrolls, with the buttons pinned below it. At accessibility text sizes the text is taller
/// than the screen and a pinned button would cut a line of it, so the buttons scroll with the text there.
/// Pinned buttons stay last in VoiceOver's reading order.
/// `reason` is why the last tap on those buttons failed. It goes right above them: at the end of the text it is off
/// screen, and the person only sees the button come back (cn-31v.48).
struct ScreenWithFooter<Content: View, Footer: View>: View {
    var reason: LocalizedStringResource?
    @ViewBuilder let content: Content
    @ViewBuilder let footer: Footer
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    var body: some View {
        if dynamicTypeSize.isAccessibilitySize {
            ScrollViewReader { scroll in
                ScrollView {
                    VStack(alignment: .leading, spacing: 0) {
                        content
                        VStack(spacing: 10) { reasonText(scroll); footer }.padding(.top, 16)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .clearOfStatusBar()
            }
        } else {
            VStack(spacing: 0) {
                ScrollView {
                    VStack(alignment: .leading, spacing: 0) { content }.frame(maxWidth: .infinity, alignment: .leading)
                }
                .scrollBounceBehavior(.basedOnSize)
                .clearOfStatusBar()
                VStack(spacing: 10) { reasonText(nil); footer }.fixedSize(horizontal: false, vertical: true).padding(.top, 10)
            }
        }
    }

    @ViewBuilder private func reasonText(_ scroll: ScrollViewProxy?) -> some View {
        if let reason { ReasonText(reason: reason, identifier: "joinProblem", scroll: scroll) }
    }
}

/// Why something failed. Brings itself on screen and is read out by VoiceOver when it appears and when it changes.
struct ReasonText: View {
    let reason: LocalizedStringResource
    let identifier: String
    /// nil where it is pinned and needs no scrolling.
    let scroll: ScrollViewProxy?

    var body: some View {
        let words = String(localized: reason)
        Text(reason).font(.subheadline.weight(.semibold)).foregroundStyle(Brand.coral)
            .multilineTextAlignment(.leading)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityIdentifier(identifier)
            .id(identifier)
            .task(id: words) {
                scroll?.scrollTo(identifier, anchor: .top)
                AccessibilityNotification.Announcement(words).post()
            }
    }
}

/// The app's own page in the Settings app.
struct OpenSettingsButton: View {
    @Environment(\.openURL) private var openURL

    var body: some View {
        Button("Abrir Ajustes") { if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) } }
            .buttonStyle(.canaritoOutlined(Brand.accent))
            .accessibilityIdentifier("openSettings")
    }
}

extension View {
    /// For a ScrollView: scrolled text ends below the clock. One that touches the safe area draws its content
    /// under the status bar; one point away from it, it does not. No color here: the alert screens have their own.
    func clearOfStatusBar() -> some View { padding(.top, 1) }
}

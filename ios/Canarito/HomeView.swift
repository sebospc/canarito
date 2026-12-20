import CanaritoCore
import SwiftUI

/// One symbol, one line of state, one line of detail, a button only when the person must act.
struct HomeView: View {
    let model: AppModel
    let state: HomeState
    let locationNotice: LocationNotice?
    let showsNotificationsOff: Bool
    let onShowSettings: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @Environment(\.appMotion) private var motion
    @Environment(\.openURL) private var openURL
    @ScaledMetric(relativeTo: .largeTitle) private var symbolSize = 64
    @ScaledMetric(relativeTo: .headline) private var birdWidth = 26

    var body: some View {
        let isShared = model.isOnShared || Samples.isShared
        let look = Look(state, receptor: isShared ? nil : Samples.state != nil ? "casa" : model.pairing?.receptor)
        VStack(spacing: 0) {
            ScrollView {
                VStack(spacing: 0) {
                    header
                    VStack(spacing: 16) {
                        Image(systemName: look.symbol)
                            .font(.system(size: symbolSize, weight: .semibold))
                            .foregroundStyle(look.tint)
                            .contentTransition(.symbolEffect(.replace))
                            // Covered: one slow pulse says "alive". Nothing else moves.
                            .symbolEffect(.pulse, options: .repeat(.periodic(delay: 2.5)).speed(0.5), isActive: look.pulses && !reduceMotion)
                            .padding(.bottom, 16)
                            .accessibilityHidden(true)
                        VStack(spacing: 8) {
                            Text(look.title).displayTitle(size: 28, relativeTo: .title).accessibilityAddTraits(.isHeader)
                            if let detail = look.detail { Text(detail).font(.body) }
                        }
                        .accessibilityElement(children: .combine)
                        .accessibilityIdentifier("state")
                        if let action = look.action, dynamicTypeSize.isAccessibilitySize { actionButton(action).padding(.top, 8) }
                        if let pairing = model.pairing ?? Samples.pairing { serverCard(pairing, isShared: isShared) }
                        if showsNotificationsOff { notificationsOffCard }
                        if let locationNotice { locationCard(locationNotice) }
                    }
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: .infinity, minHeight: 480)
                }
                .padding(.horizontal, 28)
            }
            .scrollBounceBehavior(.basedOnSize)
            .clearOfStatusBar()
            // At accessibility sizes the text is taller than the screen: a pinned button would cut a
            // line of it, so the button scrolls with the text there.
            if let action = look.action, !dynamicTypeSize.isAccessibilitySize {
                actionButton(action).padding(.horizontal, 28).padding(.bottom, 12).transition(motion.bottomEntrance)
            }
        }
        .foregroundStyle(Brand.text)
        .sensoryFeedback(trigger: look.pulses) { _, covered in covered ? .success : .warning }
        .onChange(of: look.title) { _, title in
            AccessibilityNotification.Announcement("\(title). \(look.detail ?? "")").post()
        }
    }

    private var header: some View {
        HStack(spacing: 8) {
            Image("Bird").resizable().scaledToFit().frame(width: birdWidth, height: birdWidth * 0.77)
                .foregroundStyle(Brand.accent).accessibilityHidden(true)
            Text(verbatim: "Canarito").displayTitle(size: 20, relativeTo: .headline).lineLimit(1).minimumScaleFactor(0.6)
                .accessibilityAddTraits(.isHeader)
            Spacer()
            Button(action: onShowSettings) {
                Image(systemName: "gearshape").font(.title3).frame(width: 44, height: 44)
            }
            .accessibilityLabel("Ajustes")
            .accessibilityIdentifier("settings")
        }
        .padding(.top, 8)
    }

    private func serverCard(_ pairing: Pairing, isShared: Bool) -> some View {
        Button(action: onShowSettings) {
            Card {
                Text("Servidor").font(.footnote).foregroundStyle(Brand.textSecondary)
                if isShared {
                    Text("Servidor de Canarito").font(.headline)
                } else {
                    Text(verbatim: pairing.serverHost).font(.headline)
                    Text("Receptor: \(pairing.receptor)").font(.subheadline).foregroundStyle(Brand.textSecondary)
                }
            }
            .multilineTextAlignment(.leading)
        }
        .buttonStyle(.plain)
        .padding(.top, 16)
        .accessibilityHint("Abre los ajustes del servidor")
        .accessibilityIdentifier("serverCard")
    }

    @ViewBuilder private func locationCard(_ notice: LocationNotice) -> some View {
        Card {
            switch notice {
            case .travel:
                Text("Si viajas, Canarito no lo sabe").font(.headline)
                Text("Sin ubicación «Siempre», el servidor sigue la zona donde abriste la app por última vez. Si cambias de ciudad, podrías no recibir los avisos de tu zona.")
                    .font(.subheadline)
                Button("Permitir ubicación «Siempre»") { openSettings() }
                    .buttonStyle(.canaritoOutlined(Brand.accent))
                    .padding(.top, 4)
                    .accessibilityIdentifier("travelWarningButton")
            case .off:
                Text("El servidor no sabe dónde estás").font(.headline)
                Text("Sin tu ubicación, el servidor se queda con la última zona que tiene. Si estás en otro lugar, podrías no recibir los avisos de tu zona.")
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Permitir ubicación") { openSettings() }
                    .buttonStyle(.canaritoOutlined(Brand.accent))
                    .padding(.top, 4)
                    .accessibilityIdentifier("locationButton")
            }
        }
        .multilineTextAlignment(.leading)
        .padding(.top, 8)
    }

    /// Guideline 4.5.4: a card under the state, never a button that takes over home. The app still works open.
    private var notificationsOffCard: some View {
        Card {
            Text("Con la app cerrada no sonará").font(.headline)
            Text("Para que tu iPhone suene aunque no tengas Canarito abierto, activa las notificaciones.").font(.subheadline)
                .fixedSize(horizontal: false, vertical: true)
            Button("Activar notificaciones") { openSettings() }
                .buttonStyle(.canaritoOutlined(Brand.accent))
                .padding(.top, 4)
                .accessibilityIdentifier("notificationsButton")
        }
        .multilineTextAlignment(.leading)
        .padding(.top, 8)
    }

    private func actionButton(_ action: Look.Action) -> some View {
        Button {
            switch action.kind {
            case .openSettings: openSettings()
            case .retry: Task { await model.refresh() }
            case .pairAgain: Task { _ = await model.unpair(force: true) }
            }
        } label: { Text(action.title) }
            .buttonStyle(.canarito)
            .accessibilityIdentifier("action")
    }

    private func openSettings() {
        if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) }
    }
}

/// Words and symbol for each state. Tú, per the brand; no numbers on screen.
private struct Look {
    struct Action {
        enum Kind { case openSettings, retry, pairAgain }
        let kind: Kind
        let title: LocalizedStringKey
    }

    var symbol: String
    var tint: Color
    var title: LocalizedStringKey
    var detail: LocalizedStringKey?
    var action: Action?
    var pulses = false

    /// `receptor` nil: the shared server, which has no receptor name to show.
    init(_ state: HomeState, receptor: String?) {
        switch state {
        case .notSetUp, .checking:
            let detail: LocalizedStringKey = if receptor == nil { "Hablando con el servidor de Canarito." } else { "Hablando con tu servidor." }
            self.init(symbol: "arrow.triangle.2.circlepath", tint: Brand.textSecondary, title: "Comprobando", detail: detail)
        case .starting:
            self.init(symbol: "arrow.triangle.2.circlepath", tint: Brand.textSecondary, title: "Empezando a escuchar tu zona",
                      detail: "El servidor de Canarito tarda más o menos un minuto. Hasta entonces no te llegarán avisos. Esta pantalla cambia sola.")
        case .covered:
            let detail: LocalizedStringKey = if let receptor { "Te cubre el receptor «\(receptor)»." } else { "Te cubre el servidor de Canarito." }
            self.init(symbol: "checkmark.shield.fill", tint: Brand.accent, title: "Avisos activos", detail: detail, pulses: true)
        case .notCovered where receptor == nil:
            // Shared server: `listening` or `channel_ok` false (app-contract 4a).
            self.init(symbol: "shield.slash", tint: Brand.canary, title: "Los avisos pueden no llegar",
                      detail: "El servidor de Canarito aún no escucha tu zona, o su canal de avisos tiene un problema. Vuelve a mirar en unos minutos.",
                      action: .init(kind: .retry, title: "Reintentar"))
        case .notCovered:
            self.init(symbol: "shield.slash", tint: Brand.canary, title: "Tu zona no tiene cobertura",
                      detail: "Ningún receptor de tu servidor te cubre ahora. No te llegarán avisos.")
        case .alert:
            // Shown by AlertView; kept for completeness.
            self.init(symbol: "exclamationmark.triangle.fill", tint: Brand.coral, title: "Aviso de sismo")
        case .error(.notificationsOff):
            let detail: LocalizedStringKey = if let receptor {
                "Te cubre el receptor «\(receptor)». Mientras Canarito esté abierto, aquí verás y oirás los avisos."
            } else {
                "Te cubre el servidor de Canarito. Mientras Canarito esté abierto, aquí verás y oirás los avisos."
            }
            self.init(symbol: "checkmark.shield", tint: Brand.canary, title: "Avisos con la app abierta", detail: detail)
        case .error(.timeSensitiveOff):
            self.init(symbol: "exclamationmark.triangle.fill", tint: Brand.canary, title: "Los avisos pueden no sonar",
                      detail: "Con un modo de Concentración activo, el aviso puede llegar en silencio.",
                      action: .init(kind: .openSettings, title: "Abrir Ajustes"))
        case .error(.notRegistered):
            self.init(symbol: "wifi.exclamationmark", tint: Brand.coral, title: "Tu iPhone aún no está registrado",
                      detail: "Sin registro no te llegan avisos. Revisa tu conexión.", action: .init(kind: .retry, title: "Reintentar"))
        // On the shared server the person runs nothing: no text asks them to check a server or a receptor.
        case .error(.serverUnreachable) where receptor == nil:
            self.init(symbol: "antenna.radiowaves.left.and.right.slash", tint: Brand.coral, title: "No llegamos al servidor de Canarito",
                      detail: "Revisa tu conexión. Si funciona, el problema es del servidor: vuelve a intentarlo en unos minutos. Mientras tanto no sabemos si te llegarán avisos.",
                      action: .init(kind: .retry, title: "Reintentar"))
        case .error(.serverUnreachable):
            self.init(symbol: "antenna.radiowaves.left.and.right.slash", tint: Brand.coral, title: "No llegamos a tu servidor",
                      detail: "Revisa tu conexión y que el servidor esté encendido. Mientras tanto no sabemos si te llegarán avisos.",
                      action: .init(kind: .retry, title: "Reintentar"))
        case .error(.receptorDown) where receptor == nil:
            // `receptor_up` false there: no login of its listener is alive, so no alert can come in (app-contract 4a).
            self.init(symbol: "antenna.radiowaves.left.and.right.slash", tint: Brand.coral, title: "Los avisos pueden no llegar",
                      detail: "El servidor de Canarito no está recibiendo alertas ahora. Vuelve a mirar en unos minutos.",
                      action: .init(kind: .retry, title: "Reintentar"))
        case .error(.receptorDown):
            self.init(symbol: "antenna.radiowaves.left.and.right.slash", tint: Brand.coral, title: "Tu receptor no responde",
                      detail: "El receptor que te cubre está apagado. Avisa a quien administra el servidor.",
                      action: .init(kind: .retry, title: "Reintentar"))
        case .error(.relayDown) where receptor == nil:
            self.init(symbol: "bell.slash.fill", tint: Brand.coral, title: "Los avisos pueden no llegar",
                      detail: "El servidor de Canarito no logra enviar avisos a los iPhone. Vuelve a mirar en unos minutos.",
                      action: .init(kind: .retry, title: "Reintentar"))
        case .error(.relayDown):
            self.init(symbol: "bell.slash.fill", tint: Brand.coral, title: "Los avisos pueden no llegar",
                      detail: "Tu servidor no logra enviar avisos a tu iPhone. Avisa a quien lo administra.",
                      action: .init(kind: .retry, title: "Reintentar"))
        case .error(.removedByServer) where receptor == nil:
            // Unpairing here leads back to the consent screen, which joins again.
            self.init(symbol: "link.badge.plus", tint: Brand.coral, title: "El servidor de Canarito ya no te conoce",
                      detail: "Únete otra vez para volver a recibir avisos.", action: .init(kind: .pairAgain, title: "Unirme otra vez"))
        case .error(.removedByServer):
            self.init(symbol: "link.badge.plus", tint: Brand.coral, title: "Tu servidor ya no te conoce",
                      detail: "Vincula tu iPhone otra vez con un código nuevo.", action: .init(kind: .pairAgain, title: "Vincular de nuevo"))
        }
    }

    private init(symbol: String, tint: Color, title: LocalizedStringKey, detail: LocalizedStringKey? = nil, action: Action? = nil,
                 pulses: Bool = false) {
        self.symbol = symbol
        self.tint = tint
        self.title = title
        self.detail = detail
        self.action = action
        self.pulses = pulses
    }
}

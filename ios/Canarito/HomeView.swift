import CanaritoCore
import SwiftUI

/// One symbol, one line of state, one line of detail, a button only when the person must act.
struct HomeView: View {
    let model: AppModel
    let state: HomeState
    let locationNotice: LocationNotice?
    let showsNotificationsOff: Bool
    let week: ServerWeek?
    let hasServerProblem: Bool
    let onShowWeek: () -> Void
    let onShowSettings: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @Environment(\.appMotion) private var motion
    @Environment(\.openURL) private var openURL
    @ScaledMetric(relativeTo: .largeTitle) private var symbolSize = 64
    @ScaledMetric(relativeTo: .headline) private var birdWidth = 26

    var body: some View {
        let isShared = model.isOnShared || Samples.isShared
        let look = Look(state, receptor: Look.receptor(of: model), locationNotice: locationNotice)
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
                            WholeWordsTitle(text: look.title, alignment: .center) { $0.displayTitle(size: 28, relativeTo: .title) }
                                .accessibilityAddTraits(.isHeader)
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
        // The whole sentence, not the title: one problem can follow another with the same title, and only the detail differs.
        .onChange(of: ScreenText.announcement(title: look.title, detail: look.detail)) { _, words in
            AccessibilityNotification.Announcement(words).post()
            #if DDP
            AppDelegate.lastAnnouncement = words
            #endif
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
        let hint: LocalizedStringKey = week == nil ? "Abre los ajustes del servidor" : "Abre cómo le fue al servidor en los últimos 7 días"
        return Button(action: week == nil ? onShowSettings : onShowWeek) {
            Card {
                HStack(alignment: .firstTextBaseline) {
                    Text("Servidor").font(.footnote).foregroundStyle(Brand.textSecondary)
                    if week != nil {
                        Spacer()
                        Image(systemName: "chevron.right").font(.footnote.weight(.semibold)).foregroundStyle(Brand.accent).accessibilityHidden(true)
                    }
                }
                if isShared {
                    Text("Servidor de Canarito").font(.headline)
                } else {
                    AddressText(text: pairing.serverHost).font(.headline)
                    Text("Receptor: \(pairing.receptor)").font(.subheadline).foregroundStyle(Brand.textSecondary)
                }
                // A problem now goes first: "stable week" under it would read as if nothing was wrong.
                if let week {
                    if hasServerProblem {
                        Text("Problema ahora").font(.subheadline.weight(.semibold)).foregroundStyle(Brand.coral)
                    } else {
                        Text(week.label.cardText).font(.subheadline).foregroundStyle(Brand.text)
                    }
                }
            }
            .multilineTextAlignment(.leading)
        }
        .buttonStyle(.plain)
        .padding(.top, 16)
        .accessibilityHint(hint)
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

// The week's screen lives here, beside the words of home that it repeats: Canarito.xcodeproj is generated by XcodeGen,
// and a new file needs a regenerated project.
/// The server's last 7 days (app-contract 4d). What happens now goes first and in home's words: a good week never
/// makes a problem look smaller.
struct ServerWeekView: View {
    let state: HomeState
    /// nil: the shared server.
    let receptor: String?
    /// nil when the last answer came without it, or no answer came, while this was open.
    let week: (days: ServerWeek, asOf: Date)?
    let hasServerProblem: Bool
    let locationNotice: LocationNotice?
    @Environment(\.dismiss) private var dismiss
    @ScaledMetric(relativeTo: .body) private var symbolWidth = 28
    @ScaledMetric(relativeTo: .body) private var barHeight = 44

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 28) {
                    nowSection
                    if let (week, asOf) = week {
                        labelSection(week, asOf: asOf)
                        outagesSection(week, asOf: asOf)
                        evidenceSection(week)
                    } else {
                        Text("No sabemos cómo le fue al servidor en los últimos 7 días.").font(.body)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(24)
            }
            .background(Brand.page.ignoresSafeArea())
            .foregroundStyle(Brand.text)
            .navigationTitle("Estado del servidor")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Listo") { dismiss() } } }
            .toolbarBackground(Brand.page, for: .navigationBar)
            .toolbarBackgroundVisibility(.visible, for: .navigationBar)
            .tint(Brand.accent)
        }
        .preferredColorScheme(.dark)
    }

    private var nowSection: some View {
        let look = Look(state, receptor: receptor, locationNotice: locationNotice)
        return section("Ahora") {
            row(look.symbol, look.tint) {
                Text(look.title).font(.headline)
                if let detail = look.detail { Text(detail).font(.body).foregroundStyle(Brand.textSecondary) }
            }
            .accessibilityIdentifier("weekNow")
        }
    }

    private func labelSection(_ week: ServerWeek, asOf: Date) -> some View {
        section("Últimos 7 días") {
            VStack(alignment: .leading, spacing: 4) {
                Text(week.label.title).font(.headline)
                Text(week.label.meaning).font(.body).foregroundStyle(Brand.textSecondary)
            }
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("weekLabel")
            bar(week.days(until: asOf))
            if week.since > asOf - 7 * 24 * 60 * 60 {
                Text("El registro empieza el \(week.since.formatted(date: .long, time: .omitted)).").font(.subheadline).foregroundStyle(Brand.textSecondary)
            }
        }
    }

    /// Each day has its own symbol, so color is not the only sign. The sentence under it says the same to everyone, and
    /// it is what VoiceOver reads.
    private func bar(_ days: [ServerWeek.Day]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                ForEach(days.indices, id: \.self) { index in
                    let look = days[index].look
                    Image(systemName: look.symbol).font(.body.weight(.bold)).minimumScaleFactor(0.3).lineLimit(1)
                        .foregroundStyle(look.ink)
                        .frame(maxWidth: .infinity, minHeight: min(barHeight, 72))
                        .background(look.fill, in: .rect(cornerRadius: 6))
                        .overlay { RoundedRectangle(cornerRadius: 6).strokeBorder(look.border, lineWidth: 2) }
                }
            }
            .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
            .accessibilityHidden(true)
            Text("De los últimos 7 días, \(summary(of: days)). El de la derecha es el más reciente.")
                .font(.subheadline).foregroundStyle(Brand.textSecondary)
                .accessibilityIdentifier("weekBar")
        }
    }

    /// "5 sin cortes, 1 con cortes y 1 sin datos completos", without the ones that are zero.
    private func summary(of days: [ServerWeek.Day]) -> String {
        func count(_ day: ServerWeek.Day) -> Int { days.filter { $0 == day }.count }
        var parts: [String] = []
        if count(.fine) > 0 { parts.append(String(localized: "\(count(.fine)) sin cortes")) }
        if count(.outage) > 0 { parts.append(String(localized: "\(count(.outage)) con cortes")) }
        if count(.unknown) > 0 { parts.append(String(localized: "\(count(.unknown)) sin datos completos")) }
        return parts.formatted(.list(type: .and))
    }

    private func outagesSection(_ week: ServerWeek, asOf: Date) -> some View {
        section("Últimos cortes") {
            if week.outageCount == 0 {
                Text("No hay cortes registrados.").font(.body)
            }
            ForEach(Array(week.latestOutages.enumerated()), id: \.offset) { _, outage in
                let isMaintenance = outage.cause == .maintenance
                row(isMaintenance ? "wrench.and.screwdriver.fill" : "exclamationmark.triangle.fill", isMaintenance ? Brand.textSecondary : Brand.coral) {
                    Text(outage.cause.text).font(.headline)
                    Text(outage.start.formatted(date: .abbreviated, time: .shortened)).font(.subheadline)
                    Text(lengthText(outage.length(until: asOf, hasProblemNow: hasServerProblem))).font(.subheadline)
                }
            }
            if week.unlistedCount > 0 {
                Text("Cortes y reinicios que no están en la lista: \(week.unlistedCount).").font(.subheadline).foregroundStyle(Brand.textSecondary)
            }
        }
    }

    private func lengthText(_ length: ServerWeek.Outage.Length) -> LocalizedStringKey {
        switch length {
        case .lasted(let seconds): "Duró \(Self.words(seconds))."
        case .goingOn(let seconds): "Sigue ahora. Lleva \(Self.words(seconds))."
        case .atLeast(let seconds): "Duró al menos \(Self.words(seconds))."
        }
    }

    private static func words(_ seconds: TimeInterval) -> String {
        ScreenText.numbersKeptWithUnits(Duration.seconds(max(seconds, 60)).formatted(.units(allowed: [.days, .hours, .minutes], width: .wide, maximumUnitCount: 2)))
    }

    private func evidenceSection(_ week: ServerWeek) -> some View {
        section("Última alerta recibida") {
            Text(evidenceText(week.evidence(hasProblemNow: hasServerProblem))).font(.body)
                .accessibilityIdentifier("weekEvidence")
        }
    }

    private func evidenceText(_ evidence: ServerWeek.Evidence) -> LocalizedStringKey {
        switch evidence {
        case .proven(let proof):
            // No time: "9:50 a.m." at the end would put two periods together.
            let when = proof.at.formatted(date: .long, time: .omitted)
            return switch proof.source {
            case .alert: "El servidor recibió una alerta de sismo real. Fue el \(when)."
            case .canary, .witness: "Una conexión de prueba del servidor recibió una alerta, que puede no ser de sismo. Fue el \(when)."
            case .unknown: "El servidor recibió algo por su canal de alertas. Fue el \(when)."
            }
        case .unprovenWithNoFault: return "No hay señales de falla, pero una alerta real todavía no lo ha demostrado."
        case .unproven: return "Una alerta real todavía no ha demostrado que las alertas llegan al servidor."
        }
    }

    private func section<Content: View>(_ title: LocalizedStringKey, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(title).displayTitle(size: 22, relativeTo: .title2).accessibilityAddTraits(.isHeader)
            content()
        }
    }

    private func row<Content: View>(_ symbol: String, _ tint: Color, @ViewBuilder content: () -> Content) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Image(systemName: symbol).font(.body).foregroundStyle(tint).frame(width: symbolWidth).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) { content() }
        }
        .accessibilityElement(children: .combine)
    }
}

private extension ServerWeek.Label {
    /// On home's card: no number, two words.
    var cardText: LocalizedStringKey {
        switch self {
        case .stable: "Semana estable"
        case .intermittent: "Semana intermitente"
        case .unstable: "Semana inestable"
        case .new: "Servidor nuevo"
        case .unknown: "Semana desconocida"
        }
    }

    var title: LocalizedStringKey {
        switch self {
        case .stable: "Estable"
        case .intermittent: "Intermitente"
        case .unstable: "Inestable"
        case .new: "Nuevo"
        case .unknown: "Desconocido"
        }
    }

    var meaning: LocalizedStringKey {
        switch self {
        case .stable: "Pudo enviar avisos casi todo el tiempo."
        case .intermittent: "Tuvo varios cortes en poco tiempo. En un corte no puede enviar avisos."
        case .unstable: "Pasó demasiado tiempo sin poder enviar avisos."
        case .new: "Tiene menos de un día de registro. Todavía no sabemos cómo se comporta."
        case .unknown: "El servidor dio una respuesta que esta versión de la app no conoce."
        }
    }
}

private extension ServerWeek.Cause {
    /// True for the Canarito server and for an own one.
    var text: LocalizedStringKey {
        switch self {
        case .off: "El servidor estuvo apagado o en reposo"
        case .channel: "El servidor no recibía alertas"
        case .receptor: "El receptor no podía recibir alertas"
        case .relay: "El servidor no lograba enviar avisos"
        case .maintenance: "Mantenimiento: reinicio programado del receptor"
        case .unknown: "Causa desconocida"
        }
    }
}

private extension ServerWeek.Day {
    var look: (symbol: String, ink: Color, fill: Color, border: Color) {
        switch self {
        case .fine: ("checkmark", Brand.onAccent, Brand.accent, Brand.accent)
        case .outage: ("exclamationmark", Brand.page, Brand.coral, Brand.coral)
        case .unknown: ("questionmark", Brand.textSecondary, Brand.page, Brand.outline)
        }
    }
}

/// Words and symbol for each state. Tú, per the brand; no numbers on screen.
struct Look {
    /// The receptor's name to show, nil on the shared server.
    @MainActor static func receptor(of model: AppModel) -> String? {
        if model.isOnShared || Samples.isShared { return nil }
        return Samples.state != nil ? "casa" : model.pairing?.receptor
    }

    struct Action {
        enum Kind { case openSettings, retry, pairAgain }
        let kind: Kind
        let title: LocalizedStringKey
    }

    var symbol: String
    var tint: Color
    // Already in the phone's language: the title measures its words (cn-e2k), and VoiceOver gets both as on the screen (cn-9y1).
    var title: String
    var detail: String?
    var action: Action?
    var pulses = false

    /// `receptor` nil: the shared server, which has no receptor name to show.
    init(_ state: HomeState, receptor: String?, locationNotice: LocationNotice?) {
        switch state {
        case .notSetUp, .checking:
            let detail: LocalizedStringResource = if receptor == nil { "Hablando con el servidor de Canarito." } else { "Hablando con tu servidor." }
            self.init(symbol: "arrow.triangle.2.circlepath", tint: Brand.textSecondary, title: "Comprobando", detail: detail)
        case .starting:
            self.init(symbol: "arrow.triangle.2.circlepath", tint: Brand.textSecondary, title: "Empezando a escuchar tu zona",
                      detail: "El servidor de Canarito tarda más o menos un minuto. Hasta entonces no te llegarán avisos. Esta pantalla cambia sola.")
        case .covered:
            let detail: LocalizedStringResource = if let receptor { "Te cubre el receptor «\(receptor)»." } else { "Te cubre el servidor de Canarito." }
            // Location refused: the server keeps the last area it has, and the title says so. Still green, still home (guideline 5.1.1, cn-boz).
            let title: LocalizedStringResource = locationNotice == .off ? "Avisos activos en tu última zona" : "Avisos activos"
            self.init(symbol: "checkmark.shield.fill", tint: Brand.accent, title: title, detail: detail, pulses: true)
        case .noAlertsInCountry:
            self.init(symbol: "shield.slash", tint: Brand.canary, title: "Aquí no te llegarán avisos",
                      detail: "El servicio de alertas de sismo que usa Canarito no funciona en este país. No es una falla.")
        case .alertsHereUnknown:
            self.init(symbol: "shield.slash", tint: Brand.canary, title: "Los avisos pueden no llegar",
                      detail: "No se sabe si el servicio de alertas de sismo que usa Canarito funciona donde estás. Pasa junto a algunas fronteras y en el mar. Si llega una alerta, Canarito te avisa.")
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
            let detail: LocalizedStringResource = if let receptor {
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

    private init(symbol: String, tint: Color, title: LocalizedStringResource, detail: LocalizedStringResource? = nil, action: Action? = nil,
                 pulses: Bool = false) {
        self.symbol = symbol
        self.tint = tint
        self.title = String(localized: title)
        self.detail = detail.map { String(localized: $0) }
        self.action = action
        self.pulses = pulses
    }
}

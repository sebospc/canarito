import CanaritoCore
import SwiftUI

/// The server, what is sent to it, a test alert and the way out.
struct SettingsView: View {
    let model: AppModel
    @State private var confirmingUnpair = false
    @State private var unpairFailed = false
    @State private var confirmingLeave = false
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL

    var body: some View {
        NavigationStack {
            List {
                if let pairing = model.pairing ?? Samples.pairing {
                    Section {
                        if isShared {
                            LabeledContent("Servidor") { Text("Servidor de Canarito") }
                        } else {
                            LabeledContent("Servidor") { AddressText(text: pairing.serverHost) }
                            LabeledContent("Receptor") { Text(verbatim: pairing.receptor) }
                        }
                        if case .ok(let status, _) = model.status {
                            LabeledContent("Estado") { Text(status.covered ? "Te cubre" : "Sin cobertura") }
                        }
                    } header: { Text(isShared ? "Conexión" : "Tu servidor") }
                    .listRowBackground(Brand.surface)
                }
                Section {
                    if isShared, let shared = model.sharedServer {
                        Text("Al servidor de Canarito: tu posición redondeada a 1 km, al empezar y cuando te mueves, la versión de la app y del sistema y un identificador de tu iPhone que solo el relé de Canarito puede abrir para enviarte el aviso.")
                        Text("Al relé: el token que Apple da a tu iPhone para recibir avisos, al empezar y cada vez que cambia. El aviso pasa por él hacia Apple. No guarda nada.")
                        Text("Todo lo que la app envía pasa antes por Cloudflare, que lo reenvía y ve tu dirección IP y el contenido.")
                        Text("El responsable del servidor de Canarito es \(shared.operatorName), \(shared.operatorPlace).")
                        OperatorContact(shared: shared)
                        if let proof = model.consentLog.acceptance(of: shared) {
                            // The time goes first: "9:50 a.m." at the end would put two periods together.
                            Text("El \(proof.at.formatted(date: .long, time: .shortened)) aceptaste la política del \(proof.policyDate.formatted(date: .long, time: .omitted)).")
                                .accessibilityIdentifier("consentProof")
                        }
                    } else {
                        Text("A tu servidor: tu posición redondeada a 1 km, al vincularlo y cuando te mueves, el nombre genérico del dispositivo, la versión de la app y del sistema y un identificador de tu iPhone que solo el relé de Canarito puede abrir para enviarte el aviso.")
                        Text("Al relé: el token que Apple da a tu iPhone para recibir avisos, al empezar y cada vez que cambia. El aviso pasa por él hacia Apple. No guarda nada.")
                        Text("Lo que la app envía al relé pasa antes por Cloudflare, que lo reenvía y ve tu dirección IP y el contenido.")
                        Text("El responsable de lo que guarda el servidor es quien lo administra.")
                    }
                } header: { Text("Qué se envía") }
                .listRowBackground(Brand.surface)
                if model.sharedServer != nil, model.pairing != nil || Samples.pairing != nil {
                    Section {
                        if isShared {
                            Button("Usar mi propio servidor") { model.chooseOwnServer(); dismiss() }
                                .accessibilityIdentifier("useOwnServer")
                        } else {
                            Button("Usar el servidor por defecto") { model.chooseShared(); dismiss() }
                                .accessibilityIdentifier("useSharedServer")
                        }
                    } footer: {
                        Text(isShared ? "Si tienes un servidor propio, vincúlalo con su QR. Este iPhone sale del servidor de Canarito solo cuando el tuyo lo acepta."
                                      : "El servidor de Canarito funciona sin QR. Este iPhone deja tu servidor solo cuando el de Canarito lo acepta.")
                    }
                    .listRowBackground(Brand.surface)
                }
                Section {
                    Button { Task { await model.sendTestAlert() } } label: { Label("Enviar aviso de prueba", systemImage: "speaker.wave.2.fill") }
                        .disabled(model.testAlertStatus == .sending)
                        .accessibilityIdentifier("testAlert")
                    if let line = testLine { Text(line).font(.footnote).accessibilityIdentifier("testAlertStatus") }
                } footer: { Text("Te llega un aviso de prueba para que escuches cómo suena.") }
                .listRowBackground(Brand.surface)
                Section {
                    Button("Cómo se usan tus datos") { if let url = URL(string: IntroView.privacyLink) { openURL(url) } }
                    if isShared {
                        Button("Salir de este servidor", role: .destructive) { confirmingLeave = true }
                            .accessibilityIdentifier("leaveShared")
                            .confirmationDialog("¿Salir del servidor de Canarito?", isPresented: $confirmingLeave, titleVisibility: .visible) {
                                Button("Salir de este servidor", role: .destructive) {
                                    Task { await model.leaveShared(); dismiss() }
                                }
                            } message: {
                                Text("El servidor borra este iPhone y dejarás de recibir sus avisos. Si no responde ahora, Canarito lo intenta de nuevo cada vez que abras la app.")
                            }
                    } else {
                        Button("Desvincular este iPhone", role: .destructive) { confirmingUnpair = true }
                            .accessibilityIdentifier("unpair")
                            .confirmationDialog("¿Desvincular este iPhone?", isPresented: $confirmingUnpair, titleVisibility: .visible) {
                                Button("Desvincular", role: .destructive) {
                                    Task {
                                        if await model.unpair(force: false) { dismiss() } else { unpairFailed = true }
                                    }
                                }
                            } message: { Text("Dejarás de recibir avisos de este servidor.") }
                            .confirmationDialog("No pudimos avisar al servidor", isPresented: $unpairFailed, titleVisibility: .visible) {
                                Button("Desvincular de todos modos", role: .destructive) {
                                    Task { _ = await model.unpair(force: true); dismiss() }
                                }
                            } message: { Text("Si desvinculas ahora, el servidor seguirá creyendo que este iPhone existe hasta que su administrador lo quite.") }
                    }
                } footer: {
                    Text("Esta app no es un sistema oficial. Puede fallar o llegar tarde, y no reemplaza las indicaciones de las autoridades.")
                }
                .listRowBackground(Brand.surface)
            }
            .navigationTitle("Ajustes")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Listo") { dismiss() } } }
            .toolbarBackground(Brand.page, for: .navigationBar)
            .toolbarBackgroundVisibility(.visible, for: .navigationBar)
            .scrollContentBackground(.hidden)
            .background(Brand.page.ignoresSafeArea())
            .tint(Brand.accent)
        }
        .preferredColorScheme(.dark)
    }

    private var isShared: Bool { model.isOnShared || Samples.isShared }

    private var testLine: LocalizedStringKey? {
        switch model.testAlertStatus {
        case .idle, .sending: nil
        case .sent: "Enviado. Debería sonar en unos segundos."
        case .tooSoon: "Espera 10 minutos antes de pedir otra prueba."
        // The shared server counts a failed test too, so an earlier try is refused.
        case .failed where isShared: "No se pudo enviar. Vuelve a intentarlo en 10 minutos."
        case .failed: "No se pudo enviar. Revisa tu servidor."
        }
    }
}

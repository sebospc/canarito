import CanaritoCore
import SwiftUI

struct RootView: View {
    let model: AppModel
    @State private var showingSettings = false
    @Environment(\.appMotion) private var motion

    var body: some View {
        let state = Samples.state ?? model.state
        Group {
            if case .alert(let alert) = state {
                AlertView(alert: alert, now: model.now, playsSound: !model.alertCameFromTap, startsOnAfterScreen: Samples.startsOnAfterScreen, onClose: model.dismissAlert)
                    .transition(.opacity)
            // A sample home state (screenshots) wins over the real setup, as before.
            } else if let screen = Samples.showsSetup ?? (Samples.state == nil ? model.setupScreen : nil) {
                switch screen {
                case .intro: IntroView(model: model)
                case .pair: PairView(model: model)
                case .consent(let policyChanged): ConsentView(model: model, policyChanged: policyChanged)
                case .full: SharedFullView(model: model)
                }
            } else if state == .notSetUp {
                // Paired, but the first-run permissions were never asked (an older install): the intro asks them.
                IntroView(model: model)
            } else {
                HomeView(model: model, state: state, locationNotice: Samples.state != nil ? Samples.locationNotice : model.locationNotice,
                         showsNotificationsOff: Samples.state != nil ? Samples.showsNotificationsOff : model.notifications == .denied,
                         onShowSettings: { showingSettings = true })
            }
        }
        .animation(motion.stateChange, value: state)
        .animation(motion.stateChange, value: model.setupScreen)
        .sheet(isPresented: $showingSettings) { SettingsView(model: model) }
        // An alert must not open behind Settings: the test alert is sent from there, and with notifications
        // off there is no banner on top to see it by.
        .onChange(of: state) { _, newState in if case .alert = newState { showingSettings = false } }
        // A sheet presented in the first frame is dropped by SwiftUI: wait one beat (screenshots only).
        .task { if Samples.opensSettings { try? await Task.sleep(for: .milliseconds(600)); showingSettings = true } }
        .background(Brand.page.ignoresSafeArea())
        .preferredColorScheme(.dark)
    }
}

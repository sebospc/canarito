import CanaritoCore
import SwiftUI

struct RootView: View {
    let model: AppModel
    @State private var showingSettings = false
    @State private var showingWeek = false
    @Environment(\.appMotion) private var motion

    var body: some View {
        let state = Samples.state ?? model.state
        let week = Samples.state != nil ? Samples.week : model.week
        let hasServerProblem = state.isServerProblem(lastAnswer: Samples.state != nil ? .unknown : model.status)
        let locationNotice = Samples.state != nil ? Samples.locationNotice : model.locationNotice
        Group {
            if case .alert(let alert) = state {
                // Not inside the dark scheme below: each alert screen asks for its own (dark clock on the yellow),
                // and an outer preferredColorScheme wins over an inner one.
                AlertView(alert: alert, now: model.now, playsSound: !model.alertCameFromTap, startsOnAfterScreen: Samples.startsOnAfterScreen, onClose: model.dismissAlert)
                    .transition(.opacity)
            } else {
                Group {
                    // A sample home state (screenshots) wins over the real setup, as before.
                    if let screen = Samples.showsSetup ?? (Samples.state == nil ? model.setupScreen : nil) {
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
                        HomeView(model: model, state: state, locationNotice: locationNotice,
                                 showsNotificationsOff: Samples.state != nil ? Samples.showsNotificationsOff : model.notifications == .denied,
                                 week: week?.days, hasServerProblem: hasServerProblem, onShowWeek: { showingWeek = true }, onShowSettings: { showingSettings = true })
                    }
                }
                .preferredColorScheme(.dark)
            }
        }
        .animation(motion.stateChange, value: state)
        .animation(motion.stateChange, value: model.setupScreen)
        .sheet(isPresented: $showingSettings) { SettingsView(model: model).atTestWidth() }
        .sheet(isPresented: $showingWeek) { ServerWeekView(state: state, receptor: Look.receptor(of: model), week: week, hasServerProblem: hasServerProblem,
                                                              locationNotice: locationNotice).atTestWidth() }
        // An alert must not open behind Settings: the test alert is sent from there, and with notifications
        // off there is no banner on top to see it by.
        .onChange(of: state) { _, newState in if case .alert = newState { showingSettings = false; showingWeek = false } }
        // A sheet presented in the first frame is dropped by SwiftUI: wait one beat (screenshots only).
        .task {
            guard Samples.opensSettings || Samples.opensWeek else { return }
            try? await Task.sleep(for: .milliseconds(600))
            showingSettings = Samples.opensSettings
            showingWeek = Samples.opensWeek
        }
        .background(Brand.page.ignoresSafeArea())
    }
}

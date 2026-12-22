import BackgroundTasks
#if DDP
import AgentDDP
#endif
import CanaritoAdapters
import CanaritoCore
import SwiftUI
import UserNotifications

@main
struct CanaritoApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            RootView(model: appDelegate.model)
                // The camera can open a pairing QR straight into the app.
                .onOpenURL { _ = appDelegate.model.receive(link: $0.absoluteString) }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { appDelegate.model.becameActive() } else { appDelegate.model.resignedActive() }
        }
    }
}

/// Owns the model so it exists on background launches too (location wake-ups have no scene).
final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    @MainActor lazy var model = AppModel(service: Self.makeService(), store: UserDefaults.standard, secrets: Self.makeSecrets())

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        #if DDP
        AgentDDP.start()
        addDdpCommands()
        #endif
        UNUserNotificationCenter.current().delegate = self
        BGTaskScheduler.shared.register(forTaskWithIdentifier: AppModel.refreshTaskIdentifier, using: nil) { task in
            let work = Task { @MainActor in
                await self.model.backgroundRefresh()
                AppModel.scheduleBackgroundRefresh()
                task.setTaskCompleted(success: true)
            }
            task.expirationHandler = { work.cancel() }
        }
        AppModel.scheduleBackgroundRefresh()
        MainActor.assumeIsolated { model.launched() }
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        MainActor.assumeIsolated { model.tokenArrived(deviceToken) }
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        MainActor.assumeIsolated { model.tokenFailed(error) }
    }

    /// Guideline 4.5.4: with notifications off iOS shows no banner and skips `willPresent`, but the push's
    /// content-available still lands here, so the open app shows and sounds the alert anyway. With them on,
    /// `willPresent` sees the same alert id and stays quiet.
    func application(_ application: UIApplication, didReceiveRemoteNotification userInfo: [AnyHashable: Any],
                     fetchCompletionHandler completionHandler: @escaping (UIBackgroundFetchResult) -> Void) {
        if SilenceWarning.isWake(userInfo: userInfo) {
            #if DDP
            MainActor.assumeIsolated { wakePushes += 1 }
            #endif
            // The shared server's daily wake (app-contract 4c): read the status, move the silence warning.
            nonisolated(unsafe) let done = completionHandler
            Task { @MainActor in
                await model.backgroundRefresh()
                done(.newData)
            }
            return
        }
        MainActor.assumeIsolated {
            guard let alert = EarthquakeAlert(userInfo: userInfo) else { return completionHandler(.noData) }
            _ = model.received(alert)
            completionHandler(.newData)
        }
    }

    // The completion-handler forms on purpose: build 3 used the `async` forms, and iOS ran their generated
    // thunk off the main thread, where it touched UIApplication and aborted on tapping a push.
    /// In the foreground the app shows the alert screen itself; a repeat of the same alert id stays silent.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                            withCompletionHandler completionHandler: @escaping @Sendable (UNNotificationPresentationOptions) -> Void) {
        nonisolated(unsafe) let userInfo = notification.request.content.userInfo
        Task { @MainActor in
            guard let alert = EarthquakeAlert(userInfo: userInfo) else { return completionHandler([.banner, .list, .sound]) }
            let isNew = model.received(alert)
            // A real alert on screen plays its own sound (AlertView); a banner sound on top would overlap it.
            completionHandler(isNew ? (alert.isTest ? [.banner, .list, .sound] : [.banner, .list]) : [])
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                            withCompletionHandler completionHandler: @escaping @Sendable () -> Void) {
        nonisolated(unsafe) let userInfo = response.notification.request.content.userInfo
        Task { @MainActor in
            if let alert = EarthquakeAlert(userInfo: userInfo) { _ = model.received(alert, fromTap: true) }
            completionHandler()
        }
    }

    #if DDP
    @MainActor private var wakePushes = 0

    /// What ddp cannot do from outside, for tools/ddp_run.py: a status read that starts in the background fails, or iOS
    /// ends a background refresh early.
    nonisolated func addDdpCommands() {
        AgentDDP.command("fail-next-background-status") { _ in
            await self.failNextBackgroundStatus()
            return true
        }
        AgentDDP.state("failed-while-open", get: { FakeGateway.failedWhileOpen })
        AgentDDP.state("failing-read-began-away", get: { FakeGateway.failingReadBeganAway })
        AgentDDP.command("wake-pushes") { _ in await self.wakePushes }
        AgentDDP.command("cut-next-background-refresh") { params in
            let limit = params["after"] as? Double ?? 2
            await self.cutNextBackgroundRefresh(after: limit)
            return true
        }
    }

    /// Set only once the app is away: a read of the open app that is still starting must not take the failure.
    private func failNextBackgroundStatus() {
        let runningTime = UIApplication.shared.beginBackgroundTask()
        Task {
            await untilLeft()
            FakeGateway.failsNextStatus = true
            UIApplication.shared.endBackgroundTask(runningTime)
        }
    }

    private func untilLeft() async {
        while UIApplication.shared.applicationState != .background { try? await Task.sleep(for: .milliseconds(100)) }
    }

    /// The next time the app is left, a background refresh starts at once and its time is up after `limit` seconds.
    private func cutNextBackgroundRefresh(after limit: TimeInterval) {
        // iOS lets an app it woke run until its work is done, and freezes one that the person just left.
        let runningTime = UIApplication.shared.beginBackgroundTask()
        Task {
            await untilLeft()
            let work = Task { await model.backgroundRefresh() }
            try? await Task.sleep(for: .seconds(limit))
            work.cancel()
            await work.value
            UIApplication.shared.endBackgroundTask(runningTime)
        }
    }
    #endif

    private static func makeService() -> any CanaritoService {
        #if DEBUG
        if Samples.fakeGateway { return ServerClient(session: FakeGateway.makeSession()) }
        #endif
        return ServerClient()
    }

    private static func makeSecrets() -> any SecretStore {
        #if DEBUG
        if Samples.fakeGateway { return InMemoryStore() }
        #endif
        return KeychainSecretStore()
    }
}

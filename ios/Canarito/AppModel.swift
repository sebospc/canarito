import BackgroundTasks
import CanaritoAdapters
import CanaritoCore
import Observation
import OSLog
import SwiftUI
import UserNotifications

/// Why a pairing attempt did not finish, in words the screen can use.
enum PairingProblem: Equatable {
    case notCanarito, updateTheApp, insecure, malformed
    /// The pairing secret was wrong, used or expired.
    case badSecret
    /// Neither the relay nor the server answered.
    case unreachable
    /// The phone has no APNs token, so no alert could ever reach it.
    case noPushToken
    /// iOS refused the APNs registration; the text is the system's error, shown so a tester can report it.
    case pushRegistrationFailed(String)
    case other(String)
}

/// Why joining the shared server did not finish. `503 full` is not here: it has its own screen.
enum JoinProblem: Equatable {
    case noPushToken
    case pushRegistrationFailed(String)
    /// `/v1/register` needs a position, and the person or the phone's settings do not let the app read one.
    case locationRefused
    /// Location is on, but no reading came in time.
    case noPosition
    /// 429: more than 10 new phones in an hour from this network.
    case tooMany
    case unreachable
    case other(String)
}

enum TestAlertStatus: Equatable {
    case idle, sending, sent, tooSoon, failed
}

/// The composition root and the one place that holds app state. The rules live in CanaritoCore.
@MainActor @Observable
final class AppModel {
    static let refreshTaskIdentifier = "app.canarito.refresh"

    private enum Key {
        static let pairing = "pairing", deviceKey = "device-key", registeredToken = "registered-token"
        static let lastPosition = "last-sent-position", introDone = "intro-done", notifiedProblem = "notified-problem"
        static let leftShared = "left-shared-server", joinedAt = "joined-shared-at"
    }

    private let service: any CanaritoService
    private let store: any KeyValueStore
    private let secrets: any SecretStore
    private let seenAlerts: SeenAlerts
    private let pendingLeaves: PendingLeaves
    let consentLog: ConsentLog
    /// The project's server, nil until it exists (debug builds can fake one for screenshots and UI tests).
    let sharedServer = Samples.sharedServer ?? (Samples.isUsed ? nil : SharedServer.default)
    private let location = LocationService()
    private let log = Logger(subsystem: Bundle.main.bundleIdentifier ?? "Canarito", category: "app")

    private(set) var pairing: Pairing?
    private(set) var notifications: NotificationAccess = .notDetermined
    private(set) var timeSensitiveOn = true
    private(set) var locationAccess: LocationAccess = .notDetermined
    private(set) var apnsToken: String?
    private(set) var apnsFailed = false
    private(set) var apnsError: String?
    private(set) var status: StatusOutcome = .unknown
    private(set) var alert: EarthquakeAlert?
    private(set) var alertCameFromTap = false
    private(set) var now = Date()
    /// Stored, not read from the store on the fly, so the screen changes the moment the intro ends.
    private(set) var hasSeenIntro = false
    private(set) var testAlertStatus: TestAlertStatus = .idle
    /// A canarito://pair link that arrived by URL: the person confirms before the secret is spent.
    var pendingInvite: PairingInvite?
    private(set) var leftShared: Bool
    private(set) var wantsOwnServer = false
    private(set) var wantsShared = false
    private(set) var sharedFull = false
    /// Bumped when the consent log changes, so the screens that read it redraw.
    private(set) var consentVersion = 0

    /// Kept across launches: closing the app in the first minute must not turn a normal start into a warning.
    private var joinedAt: Date?
    private var registeredToken: String?
    private var lastSentPosition: RoundedPosition?
    private var pendingPosition: RoundedPosition?
    /// The last fix, rounded, even with no server yet: `/v1/register` needs one.
    private var latestPosition: RoundedPosition?
    private var pollTask: Task<Void, Never>?
    private var isOpen: Bool { pollTask?.isCancelled == false }
    /// How many times the app came to the front, to know a status read that started before the last one.
    private var returnCount = 0
    private var isSyncingToken = false

    init(service: any CanaritoService, store: any KeyValueStore, secrets: any SecretStore) {
        self.service = service
        self.store = store
        self.secrets = secrets
        seenAlerts = SeenAlerts(store: store)
        pendingLeaves = PendingLeaves(store: store, secrets: secrets, service: service)
        consentLog = ConsentLog(store: store)
        leftShared = store.string(forKey: Key.leftShared) != nil
        pairing = store.data(forKey: Key.pairing).flatMap { try? JSONDecoder().decode(Pairing.self, from: $0) }
        registeredToken = store.string(forKey: Key.registeredToken)
        joinedAt = store.data(forKey: Key.joinedAt).flatMap { try? JSONDecoder().decode(Date.self, from: $0) }
        hasSeenIntro = store.string(forKey: Key.introDone) != nil
        lastSentPosition = store.data(forKey: Key.lastPosition).flatMap { try? JSONDecoder().decode(RoundedPosition.self, from: $0) }
        location.onFix = { [unowned self] fix in gotFix(fix) }
        location.onAccess = { [unowned self] access in locationAccess = access }
    }

    // MARK: what the screen shows

    var state: HomeState {
        HomeState.derive(HomeInputs(pairing: pairing, notifications: notifications, timeSensitiveOn: timeSensitiveOn, location: locationAccess,
                                    registration: registration, status: status, joinedAt: joinedAt, alert: alert, now: now))
    }

    /// A token that has not arrived yet is not a mismatch; one that failed to arrive is.
    private var registration: Registration {
        guard let registeredToken, !apnsFailed, apnsToken == nil || apnsToken == registeredToken else { return .pending }
        return .registered
    }

    var setupScreen: SetupScreen? {
        _ = consentVersion
        guard let sharedServer else {
            return SetupScreen.derive(SetupInputs(hasSeenIntro: hasSeenIntro, pairing: pairing, shared: nil, consent: .none,
                                                  leftShared: leftShared, wantsOwnServer: wantsOwnServer))
        }
        return SetupScreen.derive(SetupInputs(hasSeenIntro: hasSeenIntro, pairing: pairing, shared: sharedServer,
                                              consent: consentLog.need(for: sharedServer), leftShared: leftShared,
                                              wantsOwnServer: wantsOwnServer, wantsShared: wantsShared, sharedFull: sharedFull))
    }

    /// How the server's last 7 days went, with the time of the answer that said it. nil: nothing is known about them.
    var week: (days: ServerWeek, asOf: Date)? {
        guard case .ok(let answer, let at) = status, let week = answer.week else { return nil }
        return (week, at)
    }

    var isOnShared: Bool { sharedServer?.isServer(of: pairing) == true }

    var locationNotice: LocationNotice? { HomeState.locationNotice(location: locationAccess, status: status) }
    var deviceKey: String? { secrets.secret(forKey: Key.deviceKey) }

    // MARK: lifecycle

    func launched() {
        // A leave that failed before (switch or «Salir de este servidor») is tried again at every launch.
        Task { await pendingLeaves.retry() }
        #if DEBUG
        if Samples.fakePosition { latestPosition = PositionPolicy.rounded(Fix(lat: 4.71, lon: -74.07, timestamp: Date())) }
        #endif
        location.start()
        refreshPermissions()
    }

    func becameActive() {
        pollTask?.cancel()
        returnCount += 1
        // Only here, not in the loop: a failure while the app is open stays on screen until an answer replaces it.
        status = status.onReturn(at: Date())
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refresh()
                let nextRefresh = Date() + 60
                // Just joined: only the server's answer is read, often, so home turns by itself when it is covered.
                while self?.state == .starting, Date() < nextRefresh, !Task.isCancelled {
                    try? await Task.sleep(for: .seconds(5))
                    await self?.refreshStatus()
                }
                try? await Task.sleep(for: .seconds(max(nextRefresh.timeIntervalSinceNow, 0)))
            }
        }
    }

    func resignedActive() { pollTask?.cancel() }

    func refresh(from reader: StatusReader = .openApp) async {
        now = Date()
        refreshPermissions()
        location.requestFreshFix()
        // Every launch, with notifications off too (alerts still reach the open app): Apple can change the token, and a
        // server left with the old one sends alerts to nobody. Asked again each minute until one comes.
        if hasSeenIntro, apnsToken == nil { askForPushToken() }
        await syncToken()
        await sendPendingPosition()
        await refreshStatus(from: reader)
    }

    // MARK: permissions

    func refreshPermissions() {
        Task {
            let settings = await UNUserNotificationCenter.current().notificationSettings()
            notifications = switch settings.authorizationStatus {
            case .notDetermined: .notDetermined
            case .authorized, .ephemeral: .granted
            // Provisional is quiet delivery: for an earthquake alert that is as bad as off.
            case .denied, .provisional: .denied
            @unknown default: .denied
            }
            timeSensitiveOn = settings.timeSensitiveSetting != .disabled
            locationAccess = location.access
        }
    }

    /// First run: notifications, then location. A refusal never blocks the next step; the home screen
    /// says what is off.
    func askPermissions() async {
        _ = try? await UNUserNotificationCenter.current().requestAuthorization(options: Self.notificationOptions)
        refreshPermissions()
        askForPushToken()
        location.requestWhenInUse()
        // iOS shows the "Always" offer by itself once "While using" is granted.
        for _ in 0..<120 where location.access == .notDetermined { try? await Task.sleep(for: .milliseconds(500)) }
        location.requestAlwaysOnce()
        store.set(string: "1", forKey: Key.introDone)
        hasSeenIntro = true
        refreshPermissions()
    }

    /// `.criticalAlert` only once Apple grants the entitlement (build flag CRITICAL_ALERTS). Never
    /// `.provisional`: provisional notifications arrive quietly, the opposite of an alert.
    static var notificationOptions: UNAuthorizationOptions {
        #if CRITICAL_ALERTS
        [.alert, .sound, .badge, .criticalAlert]
        #else
        [.alert, .sound, .badge]
        #endif
    }

    // MARK: push token

    /// The answer comes to `tokenArrived` or `tokenFailed`, or never.
    private func askForPushToken() {
        #if DEBUG
        if Samples.failingToken { return tokenFailed(URLError(.notConnectedToInternet)) }
        if Samples.fakeToken { return tokenArrived(Data(repeating: 0xAB, count: 32)) }
        #endif
        UIApplication.shared.registerForRemoteNotifications()
    }

    func tokenArrived(_ data: Data) {
        apnsToken = data.map { String(format: "%02x", $0) }.joined()
        apnsFailed = false
        apnsError = nil
        Task { await syncToken() }
    }

    func tokenFailed(_ error: any Error) {
        apnsFailed = true
        apnsError = error.localizedDescription
        log.error("APNs registration failed: \(error.localizedDescription, privacy: .public)")
    }

    private var pushEnvironment: PushEnvironment {
        #if DEBUG
        .sandbox
        #else
        .production
        #endif
    }

    /// A new APNs token gives a new handle (contract 2c). One attempt per call; the one-minute loop is the retry.
    private func syncToken() async {
        guard let pairing, let key = deviceKey, let token = apnsToken, token != registeredToken, !isSyncingToken else { return }
        isSyncingToken = true
        defer { isSyncingToken = false }
        do throws(ServerFailure) {
            let handle = try await service.handle(relay: pairing.relay, serverID: pairing.serverID, apnsToken: token, environment: pushEnvironment)
            try await service.updateHandle(handle, pairing: pairing, deviceKey: key)
            registeredToken = token
            store.set(string: token, forKey: Key.registeredToken)
        } catch {
            noteFailure(error)
        }
    }

    // MARK: pairing

    func pair(_ invite: PairingInvite) async -> PairingProblem? {
        guard let token = await waitForToken() else {
            return apnsError.map(PairingProblem.pushRegistrationFailed) ?? .noPushToken
        }
        do throws(ServerFailure) {
            let handle = try await service.handle(relay: invite.relay, serverID: invite.serverID, apnsToken: token, environment: pushEnvironment)
            let result = try await service.pair(invite: invite, handle: handle, deviceName: UIDevice.current.name)
            let paired = Pairing(server: invite.server, relay: invite.relay, serverID: invite.serverID, deviceID: result.deviceID,
                                 receptor: result.receptor, language: result.language)
            await leaveOldServer(for: paired)
            save(paired, deviceKey: result.deviceKey, token: token, sentPosition: nil)
            pendingInvite = nil
            wantsOwnServer = false
        } catch .rejected(let code) {
            return code == "bad_secret" ? .badSecret : .other(code)
        } catch {
            return .unreachable
        }
        // Contract section 3: one position right after pairing.
        location.start()
        location.requestFreshFix()
        await refreshStatus()
        return nil
    }

    func receive(link text: String) -> PairingProblem? {
        do throws(PairingCodeError) {
            pendingInvite = try PairingCode.parse(text, allowsLocalHTTP: Self.allowsLocalHTTP)
            return nil
        } catch {
            return switch error {
            case .notCanarito: .notCanarito
            case .updateTheApp: .updateTheApp
            case .insecure: .insecure
            case .malformed: .malformed
            }
        }
    }

    private static var allowsLocalHTTP: Bool {
        #if DEBUG
        true
        #else
        false
        #endif
    }

    /// Pairing can start before the first-run permissions did (or on a slow network), so it asks for the
    /// token itself instead of waiting for a registration nobody started. iOS may refuse once or never answer, so it
    /// asks up to three times, 10 s each. After a nil, `apnsError` is Apple's last refusal, or nil if none came.
    private func waitForToken() async -> String? {
        if apnsToken == nil { apnsError = nil }
        return await Polling.request(tries: 3, pause: .seconds(1), attempts: 40, interval: .milliseconds(250),
                                     start: { apnsFailed = false; askForPushToken() }, failed: { apnsFailed }, value: { apnsToken })
    }

    private func save(_ paired: Pairing, deviceKey: String, token: String, sentPosition: RoundedPosition?) {
        secrets.set(secret: deviceKey, forKey: Key.deviceKey)
        store.set(data: try? JSONEncoder().encode(paired), forKey: Key.pairing)
        store.set(string: token, forKey: Key.registeredToken)
        store.set(data: sentPosition.flatMap { try? JSONEncoder().encode($0) }, forKey: Key.lastPosition)
        pairing = paired
        registeredToken = token
        lastSentPosition = sentPosition
        status = .unknown
    }

    /// Make-before-break: called only once the new server took the phone. A leave that fails is retried at launch.
    private func leaveOldServer(for joined: Pairing) async {
        guard let old = pairing, old.server != joined.server, let key = deviceKey else { return }
        await pendingLeaves.leave(old, deviceKey: key)
        // Leaving the shared server for an own one withdraws the yes too: the proof must not say "accepted" for
        // a server the phone left.
        if let shared = sharedServer, shared.isServer(of: old) {
            consentLog.record(.withdrawn, to: shared, at: Date())
            consentVersion += 1
        }
    }

    // MARK: the shared server

    func chooseOwnServer() {
        wantsOwnServer = true
        wantsShared = false
        sharedFull = false
    }

    func chooseShared() {
        wantsShared = true
        wantsOwnServer = false
        sharedFull = false
    }

    /// Back to where the person was: their current server, or the first screen that applies.
    func cancelChoice() {
        wantsOwnServer = false
        wantsShared = false
        sharedFull = false
    }

    /// «Aceptar» on the consent screen: the yes is kept first, then the phone joins (contract 2a, 2e).
    func acceptAndJoin() async -> JoinProblem? {
        guard let shared = sharedServer else { return .unreachable }
        consentLog.record(.accepted, to: shared, at: Date())
        consentVersion += 1
        return await join(shared)
    }

    /// «Reintentar» on the full screen: the yes was already given and kept.
    func retryJoin() async -> JoinProblem? {
        guard let shared = sharedServer else { return .unreachable }
        return await join(shared)
    }

    private func join(_ shared: SharedServer) async -> JoinProblem? {
        guard await locationAllowed() else { return .locationRefused }
        // Before the token, so the two waits overlap.
        location.requestFreshFix()
        guard let token = await waitForToken() else {
            return apnsError.map(JoinProblem.pushRegistrationFailed) ?? .noPushToken
        }
        guard let position = await waitForPosition() else { return location.isAllowed ? .noPosition : .locationRefused }
        do throws(ServerFailure) {
            let handle = try await service.handle(relay: shared.relay, serverID: shared.serverID, apnsToken: token, environment: pushEnvironment)
            let credentials = try await service.register(server: shared.server, handle: handle, position: position)
            let joined = shared.pairing(credentials)
            await leaveOldServer(for: joined)
            joinedAt = Date()
            store.set(data: try? JSONEncoder().encode(joinedAt), forKey: Key.joinedAt)
            // The server keeps the position sent with /v1/register: it counts as sent.
            save(joined, deviceKey: credentials.deviceKey, token: token, sentPosition: position)
        } catch .full {
            sharedFull = true
            return nil
        } catch .tooMany {
            return .tooMany
        } catch .rejected(let code) {
            return .other(code)
        } catch {
            return .unreachable
        }
        leftShared = false
        store.set(string: nil, forKey: Key.leftShared)
        cancelChoice()
        location.start()
        await refreshStatus()
        // The loop may be in the middle of its minute: start it over, unless the app is not in front.
        if isOpen { becameActive() }
        return nil
    }

    /// iOS forgets an "Allow once" when the app closes, and a restored phone never had an answer: the question is asked
    /// here again. The person gets two minutes to answer, apart from the wait for a reading.
    private func locationAllowed() async -> Bool {
        location.requestWhenInUse()
        _ = await Polling.wait(attempts: 240, interval: .milliseconds(500)) { location.access == .notDetermined ? nil : true }
        return location.isAllowed
    }

    /// 45 s, because a phone that starts cold indoors needs more than one reading.
    private func waitForPosition() async -> RoundedPosition? {
        await Polling.wait(attempts: 90, interval: .milliseconds(500), giveUp: { !location.isAllowed },
                           retry: { if !location.isReading { location.requestFreshFix() } },
                           value: { Samples.noPosition ? nil : latestPosition ?? location.recentFix.map(PositionPolicy.rounded) })
    }

    /// «Aceptar» on a newer policy while already on the shared server: nothing to send, only the yes to keep.
    func acceptNewPolicy() {
        guard let shared = sharedServer else { return }
        consentLog.record(.accepted, to: shared, at: Date())
        consentVersion += 1
    }

    /// «Salir de este servidor»: deletes the phone there now or at a later launch, and withdraws the yes
    /// (privacy page, "Cómo ejercerlos"). Never fails for the person: the retry is the app's job.
    func leaveShared() async {
        guard let shared = sharedServer, let pairing, isOnShared else { return }
        if let key = deviceKey { await pendingLeaves.leave(pairing, deviceKey: key) }
        consentLog.record(.withdrawn, to: shared, at: Date())
        consentVersion += 1
        leftShared = true
        store.set(string: "1", forKey: Key.leftShared)
        cancelChoice()
        forgetPairing()
    }

    /// Returns false when the server could not be told; the caller may then forget the pairing anyway.
    func unpair(force: Bool) async -> Bool {
        if let pairing, let key = deviceKey, !force {
            do throws(ServerFailure) {
                try await service.removeDevice(pairing: pairing, deviceKey: key)
            } catch .unauthorized {
                // Already forgotten by the server.
            } catch {
                return false
            }
        }
        forgetPairing()
        return true
    }

    private func forgetPairing() {
        location.stop()
        secrets.set(secret: nil, forKey: Key.deviceKey)
        [Key.pairing, Key.registeredToken, Key.lastPosition].forEach { store.set(data: nil, forKey: $0) }
        pairing = nil
        registeredToken = nil
        lastSentPosition = nil
        pendingPosition = nil
        status = .unknown
        testAlertStatus = .idle
        UNUserNotificationCenter.current().removePendingNotificationRequests(withIdentifiers: [Self.deadManIdentifier])
    }

    // MARK: position

    private func gotFix(_ fix: Fix) {
        latestPosition = PositionPolicy.rounded(fix)
        guard pairing != nil else { return }
        pendingPosition = latestPosition
        Task { await sendPendingPosition() }
    }

    private func sendPendingPosition() async {
        guard let pairing, let key = deviceKey, let position = pendingPosition else { return }
        guard PositionPolicy.shouldSend(position, lastSent: lastSentPosition) else { pendingPosition = nil; return }
        // A location wake-up has seconds: ask iOS to keep the process until the request ends.
        let background = UIApplication.shared.beginBackgroundTask(withName: "send-position")
        defer { UIApplication.shared.endBackgroundTask(background) }
        do throws(ServerFailure) {
            try await service.sendPosition(position, pairing: pairing, deviceKey: key)
            lastSentPosition = position
            store.set(data: try? JSONEncoder().encode(position), forKey: Key.lastPosition)
            pendingPosition = nil
        } catch {
            // Kept as pending: a retryable failure goes out on the next loop, a rejected one is dropped.
            if case .rejected = error { pendingPosition = nil }
            noteFailure(error)
        }
    }

    // MARK: status

    func refreshStatus(from reader: StatusReader = .openApp) async {
        guard let pairing, let key = deviceKey else { status = .unknown; return }
        let returnCountAtStart = returnCount
        do throws(ServerFailure) {
            let answer = try await service.status(pairing: pairing, deviceKey: key)
            now = Date()
            status = .ok(answer, at: now)
        } catch .unauthorized {
            status = .notPaired
        } catch {
            guard StatusOutcome.countsAsFailure(reader: reader, wasCancelled: Task.isCancelled,
                                                startedBeforeReturn: returnCount != returnCountAtStart, appIsOpen: isOpen) else { return }
            status = .failed
        }
        await applySilenceWarning()
    }

    private func noteFailure(_ failure: ServerFailure) {
        if failure == .unauthorized { status = .notPaired }
    }

    // MARK: alerts

    /// True the first time this alert is seen: the caller shows the banner and the sound for it only then.
    func received(_ incoming: EarthquakeAlert, fromTap: Bool = false) -> Bool {
        let isNew = seenAlerts.markSeen(incoming.id)
        now = Date()
        guard incoming.isActive(at: now) else { return isNew }
        if isNew || fromTap {
            alert = incoming
            alertCameFromTap = fromTap
        }
        let remaining = incoming.sentAt.addingTimeInterval(EarthquakeAlert.lifetime).timeIntervalSinceNow
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(max(remaining, 0) + 0.5))
            self?.now = Date()
            if self?.alert == incoming { self?.alert = nil }
        }
        return isNew
    }

    func dismissAlert() { alert = nil }

    func sendTestAlert() async {
        guard let pairing, let key = deviceKey, testAlertStatus != .sending else { return }
        testAlertStatus = .sending
        do throws(TestAlertFailure) {
            try await service.requestTestAlert(pairing: pairing, deviceKey: key)
            testAlertStatus = .sent
        } catch {
            testAlertStatus = error == .tooSoon ? .tooSoon : .failed
            if case .failed(.unauthorized) = error { status = .notPaired }
        }
    }

    // MARK: safety nets

    private static let deadManIdentifier = "dead-man"

    /// After each status read (SilenceWarning, design §6). Any answer moves the "server went quiet" warning ahead,
    /// 30 h on the shared server and 8 days on an own one: its text says the server stopped answering, which is
    /// false while it answers, even with bad news. An answer that is not healthy says the problem now, once.
    private func applySilenceWarning() async {
        let shared = isOnShared
        if case .ok(_, let at) = status {
            scheduleDeadManReminder(at: at + (shared ? SilenceWarning.sharedDelay : SilenceWarning.ownDelay))
        }
        // Open, home already shows it; in the background (a wake push, a refresh) only a notification can.
        if SilenceWarning.after(status, shared: shared) == .warnNow, UIApplication.shared.applicationState != .active {
            await notifyProblemOnce()
        }
    }

    /// If the app has not heard from the server by `date` (it was never opened, or iOS stopped waking it), say so.
    /// Rescheduled after every healthy answer, so it only fires when the answers stopped.
    private func scheduleDeadManReminder(at date: Date) {
        let content = UNMutableNotificationContent()
        content.title = String(localized: "Comprueba tus avisos de sismo")
        content.body = isOnShared
            ? String(localized: "Hace más de un día que Canarito no sabe nada del servidor. Abre la app para comprobar que sigues cubierto.")
            : String(localized: "Hace 8 días que Canarito no habla con tu servidor. Abre la app para comprobar que sigues cubierto.")
        content.interruptionLevel = .timeSensitive
        content.sound = .default
        let request = UNNotificationRequest(identifier: Self.deadManIdentifier, content: content,
                                            trigger: UNTimeIntervalNotificationTrigger(timeInterval: max(date.timeIntervalSinceNow, 60), repeats: false))
        UNUserNotificationCenter.current().add(request)
    }

    static func scheduleBackgroundRefresh() {
        let request = BGAppRefreshTaskRequest(identifier: refreshTaskIdentifier)
        request.earliestBeginDate = Date(timeIntervalSinceNow: 2 * 3600)
        try? BGTaskScheduler.shared.submit(request)
    }

    /// iOS wakes the app now and then. When the server or the push path is broken, say it once with a
    /// local notification: silence must not look like safety.
    /// Also the daily wake push of a shared server (app-contract 4c): one status read.
    func backgroundRefresh() async {
        await refresh(from: .background)
        await notifyProblemOnce()
    }

    private func notifyProblemOnce() async {
        let serverProblems: [HomeState.Problem] = [.serverUnreachable, .receptorDown, .relayDown, .removedByServer, .notRegistered]
        let marker: String? = switch state {
        case .error(let problem) where serverProblems.contains(problem): String(describing: problem)
        // A shared server not listening on this cell, or its channel in doubt, reads as not covered (4a).
        case .notCovered: "notCovered"
        case .noAlertsInCountry: "noAlertsInCountry"
        case .alertsHereUnknown: "alertsHereUnknown"
        default: nil
        }
        guard let marker else { store.set(string: nil, forKey: Key.notifiedProblem); return }
        guard store.string(forKey: Key.notifiedProblem) != marker else { return }
        store.set(string: marker, forKey: Key.notifiedProblem)
        let content = UNMutableNotificationContent()
        if state == .noAlertsInCountry {
            content.title = String(localized: "Aquí no te llegarán avisos de sismo")
            content.body = String(localized: "El servicio de alertas de sismo que usa Canarito no funciona en este país.")
        } else {
            content.title = String(localized: "Tus avisos de sismo pueden no llegar")
            content.body = String(localized: "Abre Canarito para ver qué pasa.")
        }
        content.interruptionLevel = .timeSensitive
        content.sound = .default
        try? await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "server-problem", content: content, trigger: nil))
    }
}

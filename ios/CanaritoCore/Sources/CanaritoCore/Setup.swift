import Foundation

/// The screens before home. nil from `derive` means home (or the alert, which `RootView` checks first).
public enum SetupScreen: Equatable, Sendable {
    case intro
    /// The shared server's policy, with «Aceptar». `policyChanged`: already on it, the policy is newer.
    case consent(policyChanged: Bool)
    /// `/v1/register` answered 503 full.
    case full
    /// Scan or paste a QR from an own server.
    case pair
}

public struct SetupInputs: Sendable {
    public var hasSeenIntro: Bool
    public var pairing: Pairing?
    public var shared: SharedServer?
    public var consent: ConsentNeed
    /// The person left the shared server on purpose: never join it again by itself.
    public var leftShared: Bool
    /// Asked for in Settings or on the consent screen; not kept across launches.
    public var wantsOwnServer: Bool
    public var wantsShared: Bool
    public var sharedFull: Bool

    public init(hasSeenIntro: Bool, pairing: Pairing?, shared: SharedServer?, consent: ConsentNeed, leftShared: Bool,
                wantsOwnServer: Bool = false, wantsShared: Bool = false, sharedFull: Bool = false) {
        self.hasSeenIntro = hasSeenIntro
        self.pairing = pairing
        self.shared = shared
        self.consent = consent
        self.leftShared = leftShared
        self.wantsOwnServer = wantsOwnServer
        self.wantsShared = wantsShared
        self.sharedFull = sharedFull
    }
}

extension SetupScreen {
    public static func derive(_ inputs: SetupInputs) -> SetupScreen? {
        let onShared = inputs.shared?.isServer(of: inputs.pairing) == true
        // Before anything else: the change is told before it applies (privacy page, "Vigencia y cambios").
        if onShared && inputs.consent == .policyChanged { return .consent(policyChanged: true) }
        if inputs.pairing == nil && !inputs.hasSeenIntro { return .intro }
        if inputs.wantsOwnServer { return .pair }
        let offersShared = inputs.shared != nil && !onShared && (inputs.wantsShared || (inputs.pairing == nil && !inputs.leftShared))
        if offersShared { return inputs.sharedFull ? .full : .consent(policyChanged: false) }
        return inputs.pairing == nil ? .pair : nil
    }
}

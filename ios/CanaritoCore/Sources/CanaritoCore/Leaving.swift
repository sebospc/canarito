import Foundation

/// Leaving a server is `DELETE /v1/device` (2c). One that fails is kept and tried again at each launch, so
/// a server does not keep pushing to a phone that left it (design §1). The old device key waits in the
/// Keychain (`SecretStore`) until then.
public struct PendingLeaves: Sendable {
    static let key = "pending-leaves"
    private let store: any KeyValueStore
    private let secrets: any SecretStore
    private let service: any CanaritoService

    public init(store: any KeyValueStore, secrets: any SecretStore, service: any CanaritoService) {
        self.store = store
        self.secrets = secrets
        self.service = service
    }

    /// Servers still to be told.
    public var pending: [Pairing] {
        store.data(forKey: Self.key).flatMap { try? JSONDecoder().decode([Pairing].self, from: $0) } ?? []
    }

    /// Tells the server now. A failure that may pass is kept for `retry`.
    public func leave(_ pairing: Pairing, deviceKey: String) async {
        if await tell(pairing, deviceKey: deviceKey) { return }
        secrets.set(secret: deviceKey, forKey: Self.secretKey(pairing))
        save(pending.filter { $0 != pairing } + [pairing])
    }

    /// At launch.
    public func retry() async {
        for pairing in pending {
            let key = secrets.secret(forKey: Self.secretKey(pairing))
            // No key left means nothing can be sent: drop it rather than retry forever.
            if let key, await !tell(pairing, deviceKey: key) { continue }
            secrets.set(secret: nil, forKey: Self.secretKey(pairing))
            save(pending.filter { $0 != pairing })
        }
    }

    /// Make-before-break: join the new server first and leave the old one only after that worked, so the
    /// phone is never without a server. A failed join throws and leaves the old pairing as it was.
    public func switchServer<Joined>(from old: Pairing?, oldDeviceKey: String?,
                                     join: () async throws(ServerFailure) -> Joined) async throws(ServerFailure) -> Joined {
        let joined = try await join()
        if let old, let oldDeviceKey { await leave(old, deviceKey: oldDeviceKey) }
        return joined
    }

    /// True when there is nothing left to tell: the server removed the phone, already forgot it (401), or
    /// will never take the request (another 4xx).
    private func tell(_ pairing: Pairing, deviceKey: String) async -> Bool {
        do throws(ServerFailure) {
            try await service.removeDevice(pairing: pairing, deviceKey: deviceKey)
            return true
        } catch .unauthorized, .rejected {
            return true
        } catch {
            return false
        }
    }

    private func save(_ pairings: [Pairing]) {
        store.set(data: pairings.isEmpty ? nil : try? JSONEncoder().encode(pairings), forKey: Self.key)
    }

    private static func secretKey(_ pairing: Pairing) -> String { "leave-\(pairing.server.absoluteString)-\(pairing.deviceID)" }
}

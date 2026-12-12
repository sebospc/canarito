import Foundation

/// One answer to the shared server's policy. Ley 1581 art. 9 asks for consent that "pueda ser objeto de
/// consulta posterior": the tap on «Aceptar» is kept here, on the phone, with the policy it answered.
public struct ConsentRecord: Codable, Equatable, Sendable {
    public enum Answer: String, Codable, Sendable { case accepted, withdrawn }

    public let answer: Answer
    public let server: URL
    public let policyDate: Date
    public let at: Date

    public init(answer: Answer, server: URL, policyDate: Date, at: Date) {
        self.answer = answer
        self.server = server
        self.policyDate = policyDate
        self.at = at
    }
}

public enum ConsentNeed: Equatable, Sendable {
    case none, first
    /// Accepted before, but this build shows a newer policy: ask again before it applies.
    case policyChanged
}

/// Every answer, oldest first. Kept after leaving, too: the proof is of what was answered and when.
public struct ConsentLog: Sendable {
    static let key = "consent-log"
    private let store: any KeyValueStore

    public init(store: any KeyValueStore) { self.store = store }

    public var records: [ConsentRecord] {
        store.data(forKey: Self.key).flatMap { try? JSONDecoder().decode([ConsentRecord].self, from: $0) } ?? []
    }

    public func record(_ answer: ConsentRecord.Answer, to shared: SharedServer, at: Date) {
        let record = ConsentRecord(answer: answer, server: shared.server, policyDate: shared.policyDate, at: at)
        store.set(data: try? JSONEncoder().encode(records + [record]), forKey: Self.key)
    }

    /// The latest yes to this server's policy, if it still stands.
    public func acceptance(of shared: SharedServer) -> ConsentRecord? {
        records.last { $0.server == shared.server }.flatMap { $0.answer == .accepted ? $0 : nil }
    }

    // ponytail: the policy date ships with the app, so a policy change reaches phones with an app update.
    // A `policy` date in the server's /v1/status would reach them without one; add it if the policy ever
    // has to change faster than a release.
    public func need(for shared: SharedServer) -> ConsentNeed {
        guard let accepted = acceptance(of: shared) else { return .first }
        return accepted.policyDate == shared.policyDate ? .none : .policyChanged
    }
}

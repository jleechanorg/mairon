import Foundation

@main
struct RelayLoginBundleTests {
    static func main() throws {
        let scratch = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        defer { try? FileManager.default.removeItem(at: scratch) }
        let app = scratch.appendingPathComponent("Mairon.app")
        let job = app.appendingPathComponent(RelayLoginBundle.file)
        let executable = app.appendingPathComponent(RelayLoginBundle.helper)
        for entry in [job, executable] {
            try FileManager.default.createDirectory(at: entry.deletingLastPathComponent(), withIntermediateDirectories: true)
        }
        try write(["CFBundleIdentifier": "org.mairon.desktop", "CFBundlePackageType": "APPL"], app.appendingPathComponent("Contents/Info.plist"))
        precondition(RelayLoginBundle.inspect(app) == nil, "ordinary desktop app must not offer registration")
        try Data("fixture".utf8).write(to: executable)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: executable.path)
        var plist: [String: Any] = [
            "Label": RelayLoginBundle.label,
            "BundleProgram": RelayLoginBundle.helper,
            "ProgramArguments": ["mairon-chat-relay", "chat-relay-service"],
            "LimitLoadToSessionType": "Aqua", "KeepAlive": true,
            "RunAtLoad": true, "ThrottleInterval": 30, "ProcessType": "Background",
        ]
        try write(plist, job)
        precondition(RelayLoginBundle.inspect(app)?.plistName == RelayLoginBundle.label + ".plist")
        plist["EnvironmentVariables"] = ["HOME": "/wrong"]
        try write(plist, job)
        precondition(RelayLoginBundle.inspect(app) == nil, "unexpected environment must not be accepted")
        plist.removeValue(forKey: "EnvironmentVariables")
        plist["ProgramArguments"] = ["mairon-chat-relay", "chat-relay-service", "/wrong"]
        try write(plist, job)
        precondition(RelayLoginBundle.inspect(app) == nil, "login user must not be supplied by the job")
        print("Mac relay login bundle fixture: passed")
    }

    private static func write(_ data: [String: Any], _ url: URL) throws {
        try PropertyListSerialization.data(fromPropertyList: data, format: .xml, options: 0).write(to: url)
    }
}

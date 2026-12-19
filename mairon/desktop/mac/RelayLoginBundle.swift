import Foundation

struct RelayLoginBundle {
    static let label = "org.mairon.desktop.messages-relay"
    static let helper = "Contents/Library/Helpers/Mairon Messages Relay.app/Contents/MacOS/mairon-chat-relay"
    static let file = "Contents/Library/LaunchAgents/\(label).plist"
    var plistName: String { Self.label + ".plist" }

    // An ordinary desktop install has no job and no activation control. A
    // signed package carries the job at these exact in-bundle paths only.
    static func inspect(_ app: URL) -> Self? {
        let plist = app.appendingPathComponent(file)
        let executable = app.appendingPathComponent(helper)
        let home = app.resolvingSymlinksInPath().path + "/"
        guard plist.resolvingSymlinksInPath().path == home + file,
              executable.resolvingSymlinksInPath().path == home + helper,
              FileManager.default.isExecutableFile(atPath: executable.path),
              let size = try? plist.resourceValues(forKeys: [.fileSizeKey]).fileSize,
              size <= 8192,
              let bytes = try? Data(contentsOf: plist),
              let parsed = try? PropertyListSerialization.propertyList(from: bytes, format: nil),
              let values = parsed as? [String: Any],
              let bundle = Bundle(url: app), bundle.bundleIdentifier == "org.mairon.desktop",
              values["Label"] as? String == label,
              values["BundleProgram"] as? String == helper,
              values["ProgramArguments"] as? [String] == ["mairon-chat-relay", "chat-relay-service"],
              values["LimitLoadToSessionType"] as? String == "Aqua",
              values["RunAtLoad"] as? Bool == true,
              values["KeepAlive"] as? Bool == true,
              values["ThrottleInterval"] as? Int == 30,
              values["ProcessType"] as? String == "Background",
              Set(values.keys) == ["Label", "BundleProgram", "ProgramArguments", "LimitLoadToSessionType", "RunAtLoad", "KeepAlive", "ThrottleInterval", "ProcessType"] else { return nil }
        return Self()
    }
}

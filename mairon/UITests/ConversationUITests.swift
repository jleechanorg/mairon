import XCTest

final class ConversationUITests: XCTestCase {
    func testOperatingWorkspace() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launch()
        let tabs = app.tabBars.firstMatch
        XCTAssertTrue(tabs.waitForExistence(timeout: 12))
        if !tabs.buttons["Queue"].isSelected { tabs.buttons["Queue"].tap() }
        XCTAssertTrue(tabs.buttons["Queue"].isSelected)
        XCTAssertFalse(app.buttons["supervisor-submit"].exists)
        XCTAssertTrue(app.staticTexts["supervisor-queue-state"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["new-work"].exists)
        XCTAssertEqual(tabs.buttons.count, 4)
        let trackedTile = app.buttons["tracked-work-tile"]
        XCTAssertTrue(trackedTile.waitForExistence(timeout: 5))
        trackedTile.tap()
        XCTAssertTrue(app.navigationBars["Tracked work"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["tracked-work-status"].exists)
        XCTAssertTrue(app.buttons["refresh-tracked-work"].exists)
        app.navigationBars.buttons.firstMatch.tap()
        app.descendants(matching: .any)["catch-up"].firstMatch.tap()
        XCTAssertTrue(app.navigationBars["Catch up"].waitForExistence(timeout: 5))
        app.navigationBars.buttons.firstMatch.tap()
        for title in ["Cards", "Chat", "History", "Queue"] {
            let button = tabs.buttons[title]
            XCTAssertTrue(button.waitForExistence(timeout: 5))
            button.tap()
            XCTAssertTrue(button.isSelected)
            if title == "Chat" {
                XCTAssertTrue(app.buttons["lane-recipient-header"].waitForExistence(timeout: 6))
                XCTAssertFalse(app.buttons["supervisor-submit"].exists)
                XCTAssertFalse(app.buttons["Request stop"].exists)
                let input = app.descendants(matching: .any)["lane-composer"].firstMatch
                if input.waitForExistence(timeout: 5), input.isEnabled {
                    let marker = "Unsent draft for switching"
                    if (input.value as? String ?? "") == "" || (input.value as? String ?? "").hasPrefix("Message ") || (input.value as? String) == "iMessage" {
                        input.tap()
                        input.typeText(marker)
                        app.buttons["lane-recipient-header"].tap()
                        let mac = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Mac orchestrator")).firstMatch
                        if mac.waitForExistence(timeout: 4) {
                            mac.tap()
                            XCTAssertFalse((input.value as? String ?? "").contains(marker))
                            app.buttons["lane-recipient-header"].tap()
                            app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Instinct")).firstMatch.tap()
                            XCTAssertEqual(input.value as? String, marker)
                            input.tap()
                            input.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: marker.count))
                        } else { app.buttons["Cancel"].tap() }
                    }
                }
            }
            if title == "Cards" {
                XCTAssertTrue(app.staticTexts["cards-load-status"].waitForExistence(timeout: 5))
            }
            if title == "History" {
                XCTAssertTrue(app.staticTexts["review-history-status"].waitForExistence(timeout: 5))
            }
            let shot = XCTAttachment(screenshot: app.screenshot())
            shot.name = title
            shot.lifetime = .keepAlways
            add(shot)
        }
        tabs.buttons["Chat"].tap()
        XCTAssertFalse(app.buttons["start-tracked-task"].exists)
        XCTAssertFalse(app.buttons["Check"].exists)
        tabs.buttons["Queue"].tap()
        let taskEntry = app.buttons["new-work"]
        XCTAssertTrue(taskEntry.waitForExistence(timeout: 5))
        taskEntry.tap()
        let goal = app.descendants(matching: .any)["supervisor-goal"]
        XCTAssertTrue(goal.waitForExistence(timeout: 5))
        goal.tap()
        goal.typeText("Synthetic tracked request")
        let submit = app.buttons["supervisor-submit"]
        XCTAssertTrue(submit.waitForExistence(timeout: 5))
        XCTAssertTrue(submit.isEnabled)
        XCTAssertTrue(app.staticTexts["supervisor-submit-status"].waitForExistence(timeout: 5))
        app.buttons["Done"].tap()
        XCTAssertTrue(tabs.buttons["Queue"].isSelected)
    }

    private func launch(_ scenario: String) -> XCUIApplication {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_FIXTURE_SCENARIO"] = scenario
        app.launch()
        return app
    }

    func testEmptyChatOffersGoalEntry() {
        let app = launch("empty")
        XCTAssertTrue(app.staticTexts["chat-empty"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.textFields["chat-goal"].exists)
        XCTAssertEqual(app.textFields["chat-goal"].placeholderValue, "Fixture goal · local only")
        XCTAssertFalse(app.staticTexts["chat-denied"].exists)
    }

    func testAmbiguousRequestDoesNotSendAndRequiresAttachOrCreate() {
        let app = launch("ambiguity")
        XCTAssertTrue(app.staticTexts["chat-ambiguity"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["chat-attach"].exists)
        XCTAssertTrue(app.buttons["chat-create"].exists)
        XCTAssertFalse(app.buttons["chat-send"].exists)
        app.buttons["chat-attach"].tap()
        XCTAssertTrue(app.staticTexts["chat-work-id"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.staticTexts["chat-ambiguity"].exists)
    }

    func testDeniedChatDoesNotExposeGoalOrWorkControls() {
        let app = launch("denied")
        XCTAssertTrue(app.staticTexts["chat-denied"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.textFields["chat-goal"].exists)
        XCTAssertFalse(app.buttons["chat-send"].exists)
        XCTAssertFalse(app.staticTexts["chat-work-id"].exists)
    }

    // MARK: Fixture-backed UI proof. Data comes from MAIRON_UI_FIXTURE_STATE and MAIRON_UI_FIXTURE_LANES; no service is contacted.

    private let reviewSHA = "3f9c2a7e5b1d4c8a9e0f6b2d7a1c5e8f4b3a9d60"

    private func fixtureApp(_ state: String, lanes: Bool = false, chatLinks: Bool = false, thread: Bool = false, uncertainTurn: Bool = false, extraEnv: [String: String] = [:]) -> XCUIApplication {
        continueAfterFailure = false
        let app = XCUIApplication()
        for (k, v) in extraEnv { app.launchEnvironment[k] = v }
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = state
        if lanes { app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1" }
        if chatLinks { app.launchEnvironment["MAIRON_UI_FIXTURE_CHAT_LINKS"] = "1" }
        if thread { app.launchEnvironment["MAIRON_UI_FIXTURE_THREAD"] = uncertainTurn ? "uncertain" : "1" }
        app.launch()
        XCTAssertTrue(app.tabBars.firstMatch.waitForExistence(timeout: 15))
        return app
    }

    private func snap(_ name: String) {
        let screenshot = XCUIScreen.main.screenshot()
        let shot = XCTAttachment(screenshot: screenshot)
        shot.name = name
        shot.lifetime = .keepAlways
        add(shot)
        if let dir = ProcessInfo.processInfo.environment["MAIRON_SHOT_DIR"] {
            try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
            try? screenshot.pngRepresentation.write(to: URL(fileURLWithPath: dir).appendingPathComponent(name + ".png"))
        }
    }

    private func dump(_ app: XCUIApplication, _ name: String) {
        guard let dir = ProcessInfo.processInfo.environment["MAIRON_SHOT_DIR"] else { return }
        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        try? app.debugDescription.write(toFile: dir + "/" + name + ".txt", atomically: true, encoding: .utf8)
    }

    private func openTab(_ app: XCUIApplication, _ title: String) {
        let button = app.tabBars.firstMatch.buttons[title]
        XCTAssertTrue(button.waitForExistence(timeout: 5))
        button.tap()
    }

    private func label(_ app: XCUIApplication, _ id: String) -> String {
        let element = app.staticTexts[id]
        XCTAssertTrue(element.waitForExistence(timeout: 5), id)
        return element.label
    }

    func testCardsAndHistoryInAllFourStates() {
        let cardID = "review-card-row-example/review#42@" + reviewSHA
        let expected: [(state: String, cards: String, history: String, populated: Bool)] = [
            ("populated", "Showing review cards from the last successful refresh.",
             "Showing recorded review decisions from the last successful refresh.", true),
            ("empty", "No review cards were returned by the last successful refresh.",
             "No recorded review decisions were returned by the last successful refresh.", false),
            ("stale", "Refresh incomplete. Showing the last complete review cards snapshot.",
             "Refresh incomplete. Showing the last complete recorded review decisions snapshot.", true),
            ("offline", "Current review cards are unavailable. Waiting for the paired Mac.",
             "Current recorded review decisions are unavailable. Waiting for the paired Mac.", false)
        ]
        for item in expected {
            let app = fixtureApp(item.state)
            openTab(app, "Cards")
            XCTAssertTrue(label(app, "cards-load-status").hasPrefix(item.cards), item.state)
            XCTAssertEqual(app.buttons[cardID].exists || app.descendants(matching: .any)[cardID].exists, item.populated, item.state)
            snap("cards-" + item.state)
            openTab(app, "History")
            XCTAssertTrue(label(app, "review-history-status").hasPrefix(item.history), item.state)
            snap("history-" + item.state)
            app.terminate()
        }
    }

    func testChatIsFirstAndSelectedOnLaunch() {
        let app = fixtureApp("populated", lanes: true)
        let tabs = app.tabBars.firstMatch.buttons
        let orderedTabs = tabs.allElementsBoundByIndex
        XCTAssertEqual(orderedTabs.map(\.label), ["Chat", "Queue", "Cards", "History"])
        XCTAssertTrue(tabs["Chat"].isSelected)
        XCTAssertTrue(app.buttons["lane-recipient-header"].waitForExistence(timeout: 5))
        snap("chat-first-launch")
        // Reuse the tab element from the already validated ordered list.
        // A second label-based lookup inside a compound predicate can spend
        // the entire readiness timeout resolving the AX target before
        // checking enabled/hittable. Do not retry the tap or use coordinates.
        guard orderedTabs.count == 4 else { return XCTFail("Expected four tabs") }
        let queueTab = orderedTabs[1]
        let exists = queueTab.waitForExistence(timeout: 5)
        let correctTab = exists && queueTab.label == "Queue"
        let enabled = correctTab && queueTab.isEnabled
        let hittable = enabled && queueTab.isHittable
        if !hittable {
            print("QUEUE TAB NOT READY exists=\(exists) correctTab=\(correctTab) enabled=\(enabled) hittable=\(hittable)", app.debugDescription)
            snap("queue-tab-readiness-failure")
            return XCTFail("Queue tab was not ready for a single real tap")
        }
        queueTab.tap()

        // Selection, list content, and toolbar visibility are distinct
        // witnesses. Never retry the tap or mistake a hidden toolbar for a
        // failed selection. Keep the same bounded 5s + 8s transition budget.
        let queueSelected = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            queueTab.isSelected
        }, object: nil)
        let selection = XCTWaiter.wait(for: [queueSelected], timeout: 5)
        if selection != .completed {
            print("QUEUE SELECTION FAILURE", app.debugDescription)
            snap("queue-selection-failure")
        }
        XCTAssertEqual(selection, .completed, "Queue tab was not selected after tapping it")
        let queueContent = app.buttons["tracked-work-tile"]
        let newWork = app.buttons["new-work"]
        let destination = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            queueContent.exists && newWork.exists
        }, object: nil)
        let transition = XCTWaiter.wait(for: [destination], timeout: 8)
        if transition != .completed {
            print("QUEUE DESTINATION FAILURE selected=\(queueTab.isSelected) content=\(queueContent.exists) toolbar=\(newWork.exists)", app.debugDescription)
            snap("queue-destination-failure")
        }
        XCTAssertEqual(transition, .completed, "Queue was selected, but its content or toolbar was missing")
        XCTAssertTrue(queueTab.isSelected, "Queue selection changed while its destination loaded")
        app.terminate()
        app.launch()
        XCTAssertTrue(app.buttons["lane-recipient-header"].waitForExistence(timeout: 10))
        let chatSelected = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in tabs["Chat"].isSelected }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [chatSelected], timeout: 5), .completed,
                       "A fresh launch did not select Chat")
    }

    func testQueueCountsOnlyExplicitHumanDecisions() {
        let app = fixtureApp("populated")
        openTab(app, "Queue")
        let header = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@", "Needs your decision (1)")).firstMatch
        XCTAssertTrue(header.waitForExistence(timeout: 5))
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@", "Needs your decision (2)")).firstMatch.exists)
        snap("queue-populated")
    }

    func testTrackedTileOpensListInPopulatedAndEmptyStates() {
        for state in ["populated", "empty", "offline", "stale"] {
            let app = fixtureApp(state)
            openTab(app, "Queue")
            let tile = app.buttons["tracked-work-tile"]
            XCTAssertTrue(tile.waitForExistence(timeout: 5), state)
            tile.tap()
            XCTAssertTrue(app.navigationBars["Tracked work"].waitForExistence(timeout: 5), state)
            let status = label(app, "tracked-work-status")
            let rows = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH %@", "tracked-work-row-"))
            switch state {
            case "populated": XCTAssertGreaterThanOrEqual(rows.count, 3)
            case "empty": XCTAssertEqual(rows.count, 0); XCTAssertTrue(status.contains("No supervisor-tracked"), status)
            case "stale": XCTAssertGreaterThanOrEqual(rows.count, 3)
            default: XCTAssertEqual(rows.count, 0)
            }
            snap("tracked-" + state)
            app.terminate()
        }
    }

    func testStaleCompactReviewDoesNotClaimDecisionOrEvidence() {
        let app = fixtureApp("stale")
        openTab(app, "Cards")
        let row = app.descendants(matching: .any)["review-card-row-example/review#42@" + reviewSHA].firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 5))
        let decision = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Decision unavailable")).firstMatch
        XCTAssertTrue(decision.waitForExistence(timeout: 5) || row.label.contains("Decision unavailable"))
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Decision requested")).firstMatch.exists)
        XCTAssertFalse(row.label.contains("Decision requested"))
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Evidence supplied · see review details")).firstMatch.exists)
        XCTAssertFalse(row.label.contains("Evidence supplied · see review details"))
        row.tap()
        XCTAssertEqual(label(app, "review-card-revision"), reviewSHA)
        XCTAssertTrue(app.staticTexts["review-card-evidence-unavailable"].exists)
        XCTAssertFalse(app.buttons["Approve this revision"].exists)
        XCTAssertFalse(app.buttons["Request changes"].exists)
    }

    func testReviewCardBindsLinkEvidenceAndDecisionToHeadSHA() {
        let app = fixtureApp("populated")
        openTab(app, "Cards")
        let row = app.descendants(matching: .any)["review-card-row-example/review#42@" + reviewSHA].firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 5))
        row.tap()
        XCTAssertEqual(label(app, "review-card-revision"), reviewSHA)
        XCTAssertTrue(app.links["example/review #42"].exists || app.buttons["example/review #42"].exists)
        XCTAssertTrue(app.staticTexts["Unit tests passed at this revision"].exists)
        XCTAssertTrue(app.buttons["Approve this revision"].exists)
        XCTAssertTrue(app.buttons["Request changes"].exists)
        snap("review-card-detail")
        app.navigationBars.buttons.firstMatch.tap()
        let readOnly = app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH %@", "review-card-row-example/review#43@")).firstMatch
        readOnly.tap()
        XCTAssertTrue(app.staticTexts["No decision available for this revision."].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["Approve this revision"].exists)
    }

    func testChatRendersSyntheticMessageAndReplyLinks() {
        let app = fixtureApp("populated", lanes: true, chatLinks: true)
        openTab(app, "Chat")
        let sent = app.buttons["https://example.invalid/message"].firstMatch
        let reply = app.buttons["https://example.invalid/reply"].firstMatch
        XCTAssertTrue(sent.waitForExistence(timeout: 5))
        XCTAssertTrue(reply.waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["file:///tmp/demo"].exists)
        let receipt = app.staticTexts["chat-link-open-receipt"]
        XCTAssertEqual(receipt.label, "No link opened")
        reply.tap()
        let opened = NSPredicate(format: "label == %@", "https://example.invalid/reply")
        expectation(for: opened, evaluatedWith: receipt)
        waitForExpectations(timeout: 5)
        snap("chat-tappable-links")
    }

    /// Run only in a new disposable simulator paired to the fixture TLS relay.
    /// The runner starts negotiated or legacy fixture mode before launching this test.
    func testVerifiedSyncedIncomingReplyOnLoopback() throws {
        let env = ProcessInfo.processInfo.environment
        guard let mode = env["MAIRON_SCOPED_LOOPBACK_UI"], ["verified", "legacy"].contains(mode) else {
            throw XCTSkip("Requires a disposable simulator paired to a synthetic loopback relay.")
        }
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launch()
        XCTAssertTrue(app.tabBars.firstMatch.waitForExistence(timeout: 15))
        openTab(app, "Chat")
        let all = app.descendants(matching: .any)
        let b = all["thread-item-fixture-answer-b"].firstMatch
        let replyB = app.buttons["verified-thread-reply-fixture-answer-b"].firstMatch
        let genericReply = app.buttons["verified-thread-reply-fixture-generic-incoming"].firstMatch
        let child = all["thread-item-fixture-child"].firstMatch
        XCTAssertTrue(b.waitForExistence(timeout: 12))
        if mode == "legacy" {
            XCTAssertTrue(child.waitForExistence(timeout: 8))
            XCTAssertFalse(replyB.exists)
            XCTAssertFalse(genericReply.exists)
            snap("synced-reply-incoming-legacy")
            return
        }
        XCTAssertTrue(replyB.waitForExistence(timeout: 12))
        XCTAssertFalse(genericReply.exists)
        let editor = app.textViews["verified-thread-draft"].firstMatch
        let text = "Exact synthetic draft"
        for attempt in 0..<2 {
            XCTAssertTrue(replyB.waitForExistence(timeout: 8))
            if attempt == 0 {
                replyB.tap()
            } else {
                b.press(forDuration: 0.8)
                let menuReply = app.buttons["verified-thread-context-reply-fixture-answer-b"].firstMatch
                XCTAssertTrue(menuReply.waitForExistence(timeout: 6))
                menuReply.tap()
            }
            XCTAssertTrue(editor.waitForExistence(timeout: 8))
            XCTAssertTrue(child.waitForExistence(timeout: 8))
            XCTAssertTrue(all["verified-thread-original-fixture-answer-b"].firstMatch.exists)
            XCTAssertFalse(all["verified-thread-original-fixture-answer-a"].firstMatch.exists)
            XCTAssertFalse(app.buttons["Send threaded reply"].exists)
            if attempt == 0 {
                editor.tap()
                editor.typeText(text)
            }
            XCTAssertTrue((editor.value as? String ?? "").contains(text))
            snap("synced-reply-incoming-verified-\(attempt)")
            app.buttons["Close"].firstMatch.tap()
        }
    }

    @MainActor func testVerifiedSyncedReplyIgnoresHeldOldTimelineOnLoopback() async throws {
        let env = ProcessInfo.processInfo.environment
        guard let fault = env["MAIRON_SCOPED_LOOPBACK_HOLD"], ["clean", "stale", "reset"].contains(fault),
              let origin = env["MAIRON_SCOPED_LOOPBACK_ORIGIN"], let url = URL(string: origin),
              url.scheme == "https", url.host == "127.0.0.1", url.port != nil,
              url.user == nil, url.password == nil, url.path.isEmpty, url.query == nil, url.fragment == nil,
              let token = env["MAIRON_SCOPED_LOOPBACK_SYNTHETIC_BEARER"], token.count >= 32 else {
            throw XCTSkip("Requires a disposable simulator and a synthetic loopback hold fixture.")
        }
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launch()
        XCTAssertTrue(app.tabBars.firstMatch.waitForExistence(timeout: 15))
        openTab(app, "Chat")
        let reply = app.buttons["verified-thread-reply-fixture-answer-b"].firstMatch
        XCTAssertTrue(reply.waitForExistence(timeout: 12))
        let session = URLSession(configuration: .ephemeral)
        defer { session.invalidateAndCancel() }
        func control(_ op: String) async throws -> [String: Any] {
            var request = URLRequest(url: url.appendingPathComponent("fixture/timeline"))
            request.timeoutInterval = 5
            request.httpMethod = "POST"
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
            request.httpBody = try JSONSerialization.data(withJSONObject: ["op": op])
            let (bytes, response) = try await session.data(for: request)
            XCTAssertEqual((response as? HTTPURLResponse)?.statusCode, 200)
            return try XCTUnwrap(JSONSerialization.jsonObject(with: bytes) as? [String: Any])
        }
        func waitForState(_ required: (Dictionary<String, Any>) -> Bool) async throws -> [String: Any] {
            for _ in 0..<50 {
                let state = try await control("status")
                if required(state) { return state }
                try await Task.sleep(for: .milliseconds(120))
            }
            XCTFail("The loopback fixture did not reach the required state")
            return [:]
        }
        _ = try await control("arm")
        _ = try await waitForState { $0["held"] as? Bool == true }
        _ = try await control("rotate")
        app.buttons["lane-recipient-header"].tap()
        let refresh = app.buttons["Refresh destinations"]
        XCTAssertTrue(refresh.waitForExistence(timeout: 5))
        refresh.tap()
        // The title is a fixture-only marker that the app, not just the server, has installed the new binding.
        let newTitle = app.staticTexts.matching(NSPredicate(format: "identifier == %@ AND label == %@", "lane-recipient", "Messages (fixture rotated)"))
        XCTAssertTrue(newTitle.firstMatch.waitForExistence(timeout: 7))
        XCTAssertFalse(reply.exists)
        _ = try await control("release")
        let recovered = try await waitForState {
            ($0["newest"] as? Int ?? 0) > 0 && ($0["verified"] as? Int ?? 0) > 0 && $0["first_after_preserved"] as? Bool != nil
        }
        XCTAssertEqual(recovered["first_after_preserved"] as? Bool, true)
        XCTAssertTrue(reply.waitForExistence(timeout: 8))
        XCTAssertFalse(app.descendants(matching: .any)["thread-item-fixture-late-old-binding"].exists)
        snap("synced-timeline-old-\(fault)-ignored")
    }

    @MainActor func testSyncedTimelineRecoversStaleBurstAndQuoteJump() async throws {
        let env = ProcessInfo.processInfo.environment
        guard env["MAIRON_SCOPED_LOOPBACK_HOLD"] == "burst",
              let origin = env["MAIRON_SCOPED_LOOPBACK_ORIGIN"], let url = URL(string: origin),
              url.scheme == "https", url.host == "127.0.0.1", url.port != nil,
              url.user == nil, url.password == nil, url.path.isEmpty, url.query == nil, url.fragment == nil,
              let token = env["MAIRON_SCOPED_LOOPBACK_SYNTHETIC_BEARER"], token.count >= 32 else {
            throw XCTSkip("Requires the isolated stale-burst loopback fixture.")
        }
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launch()
        XCTAssertTrue(app.tabBars.firstMatch.waitForExistence(timeout: 15))
        openTab(app, "Chat")
        let reply = app.buttons["verified-thread-reply-fixture-answer-b"].firstMatch
        XCTAssertTrue(reply.waitForExistence(timeout: 12))
        let session = URLSession(configuration: .ephemeral)
        defer { session.invalidateAndCancel() }
        func control(_ op: String) async throws -> [String: Any] {
            var request = URLRequest(url: url.appendingPathComponent("fixture/timeline"))
            request.timeoutInterval = 5
            request.httpMethod = "POST"
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
            request.httpBody = try JSONSerialization.data(withJSONObject: ["op": op])
            let (data, response) = try await session.data(for: request)
            XCTAssertEqual((response as? HTTPURLResponse)?.statusCode, 200)
            return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        }
        _ = try await control("arm")
        var recovered: [String: Any] = [:]
        for _ in 0..<50 {
            recovered = try await control("status")
            if recovered["first_after_preserved"] as? Bool == false || recovered["rows_served"] as? Int == 130 { break }
            try await Task.sleep(for: .milliseconds(120))
        }
        XCTAssertEqual(recovered["newest"] as? Bool, true)
        XCTAssertEqual(recovered["first_after_preserved"] as? Bool, true)
        XCTAssertEqual(recovered["rows_served"] as? Int, 130)
        XCTAssertEqual(recovered["send_attempts"] as? Int, 0)
        let quote = app.buttons["thread-quote-fixture-flat-quote"].firstMatch
        XCTAssertTrue(quote.waitForExistence(timeout: 8))
        quote.tap()
        XCTAssertTrue(app.staticTexts["Original message"].waitForExistence(timeout: 8))
        let child = app.descendants(matching: .any)["thread-item-fixture-child"].firstMatch
        XCTAssertTrue(child.waitForExistence(timeout: 5))
        XCTAssertTrue(child.isHittable)
        snap("stale-burst-quote-jump")
    }

    func testSyncedChatLinkOpensOnlyWhenTapped() {
        let app = fixtureApp("populated", lanes: true, chatLinks: true, thread: true)
        openTab(app, "Chat")
        let syncedRow = app.descendants(matching: .any)["thread-item-fx-link-reply"].firstMatch
        let reply = syncedRow.buttons["https://example.invalid/reply"].firstMatch
        XCTAssertTrue(reply.waitForExistence(timeout: 10))
        let truncated = app.staticTexts["Truncated https://example.invalid/truncated"].firstMatch
        XCTAssertTrue(truncated.exists)
        XCTAssertFalse(app.buttons["https://example.invalid/truncated"].exists)
        let receipt = app.staticTexts["chat-link-open-receipt"]
        XCTAssertEqual(receipt.label, "No link opened")
        reply.tap()
        expectation(for: NSPredicate(format: "label == %@", "https://example.invalid/reply"), evaluatedWith: receipt)
        waitForExpectations(timeout: 5)
        snap("chat-synced-tappable-link")
    }

    func testStartTrackedTaskWorkerSelectionAndStatus() {
        let app = fixtureApp("populated", lanes: true, thread: true, uncertainTurn: true)
        openTab(app, "Chat")
        XCTAssertTrue(app.staticTexts["Unconfirmed message from Mairon"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts["Delivery uncertain"].exists)
        XCTAssertFalse(app.buttons["start-tracked-task"].exists)
        XCTAssertFalse(app.buttons["lane-check-0A1B2C3D-0000-4000-8000-000000000002"].exists)
        XCTAssertFalse(app.buttons["Check"].exists)
        openTab(app, "Queue")
        app.buttons["new-work"].tap()
        let worker = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Worker")).firstMatch
        XCTAssertTrue(worker.waitForExistence(timeout: 5))
        snap("tracked-task-form-initial")
        worker.tap()
        let mac = app.buttons["Mac"].firstMatch
        XCTAssertTrue(mac.waitForExistence(timeout: 5))
        mac.tap()
        XCTAssertTrue(app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@ AND label CONTAINS %@", "Worker", "Mac")).firstMatch.waitForExistence(timeout: 5))
        let goal = app.descendants(matching: .any)["supervisor-goal"].firstMatch
        goal.tap()
        goal.typeText("Synthetic tracked request")
        let submit = app.buttons["supervisor-submit"]
        XCTAssertTrue(submit.isEnabled)
        snap("tracked-task-form")
        submit.tap()
        XCTAssertTrue(label(app, "supervisor-submit-status").contains("HTTPS origin"))
    }

    func testRelayDowngradeKeepsLatestSyncedConversation() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
        app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
        app.launchEnvironment["MAIRON_UI_FIXTURE_CHAT_LINKS"] = "1"
        app.launchEnvironment["MAIRON_UI_FIXTURE_THREAD"] = "relay-downgrade"
        app.launch()
        openTab(app, "Chat")
        let latest = app.staticTexts["Latest synced fixture reply"]
        XCTAssertTrue(latest.waitForExistence(timeout: 10), "The initial canonical history must render")
        snap("before-relay-downgrade")
        let disappears = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: latest)
        let outcome = XCTWaiter.wait(for: [disappears], timeout: 16)
        snap("after-relay-downgrade")
        XCTAssertEqual(outcome, .timedOut, "An unsupported history response must not drop already-synced rows and fall back to old local turns")
    }

    func testThreadRecoversAfterOneUnsupportedPollAndCanPageEarlier() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
        app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
        app.launchEnvironment["MAIRON_UI_FIXTURE_THREAD"] = "relay-recovers"
        app.launch()
        openTab(app, "Chat")
        let cached = app.staticTexts["Latest cached fixture reply"]
        let warning = app.descendants(matching: .any)["thread-stale-banner"].firstMatch
        let recovered = app.staticTexts.matching(NSPredicate(format: "label == %@", "Recovered fixture reply"))
        XCTAssertTrue(cached.waitForExistence(timeout: 8))
        XCTAssertTrue(warning.waitForExistence(timeout: 13), "The one-shot failure must visibly mark history stale")
        XCTAssertTrue(cached.exists, "The last synced reply must remain while the relay is unavailable")
        XCTAssertEqual(recovered.count, 0)
        snap("history-recovery-warning")
        XCTAssertTrue(recovered.firstMatch.waitForExistence(timeout: 12))
        XCTAssertTrue(cached.exists)
        XCTAssertEqual(recovered.count, 1)
        XCTAssertFalse(warning.exists)
        snap("history-recovery-current")
        let earlier = app.buttons["thread-load-earlier"]
        XCTAssertTrue(earlier.exists)
        earlier.tap()
        XCTAssertTrue(app.staticTexts["Earlier fixture reply"].waitForExistence(timeout: 5))
        XCTAssertEqual(recovered.count, 1)
        snap("history-recovery-earlier")
    }

    func testInstinctThreadShowsMessagesSentOutsideMaironAndPagesEarlier() {
        let app = fixtureApp("populated", lanes: true, thread: true)
        openTab(app, "Chat")
        func text(_ value: String) -> XCUIElement { app.staticTexts[value].firstMatch }
        XCTAssertTrue(text("Typed directly in Messages").waitForExistence(timeout: 10))
        XCTAssertTrue(text("Sent from another device").exists)
        XCTAssertTrue(text("Question sent by Mairon").exists)
        XCTAssertTrue(text("Answer from Instinct").exists)
        XCTAssertTrue(text("Message unsent").exists)
        XCTAssertTrue(text("Edited").exists)
        let chips = app.descendants(matching: .any)["thread-reactions-fx-external"].firstMatch
        XCTAssertTrue(chips.exists)
        XCTAssertTrue(chips.label.contains("2"), chips.label)
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", "Typed directly in Messages")).count, 1)
        XCTAssertFalse(text("Earlier note typed on my phone").exists)
        snap("thread-newest")
        let earlier = app.buttons["thread-load-earlier"]
        XCTAssertTrue(earlier.waitForExistence(timeout: 5))
        earlier.tap()
        XCTAssertTrue(text("Earlier note typed on my phone").waitForExistence(timeout: 5))
        XCTAssertTrue(text("Earlier message from my watch").exists)
        XCTAssertFalse(app.buttons["thread-load-earlier"].exists)
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", "Typed directly in Messages")).count, 1)
        snap("thread-earlier")
    }

    private func openPlus(_ app: XCUIApplication) {
        let plus = app.buttons["attachment-add"]
        XCTAssertTrue(plus.waitForExistence(timeout: 8))
        plus.tap()
        sleep(1)
        dump(app, "after-plus")
    }

    private func chooseLane(_ app: XCUIApplication, _ name: String) {
        app.buttons["lane-recipient-header"].tap()
        let target = app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", name)).firstMatch
        XCTAssertTrue(target.waitForExistence(timeout: 5))
        target.tap()
    }

    func testAttachmentButtonSharesMessageRow() {
        let app = fixtureApp("populated", lanes: true, thread: true)
        openTab(app, "Chat")
        let plus = app.buttons["attachment-add"]
        let field = app.descendants(matching: .any)["lane-composer"].firstMatch
        let send = app.buttons["lane-send"]
        XCTAssertTrue(plus.waitForExistence(timeout: 8))
        XCTAssertTrue(field.exists)
        XCTAssertTrue(send.exists)
        XCTAssertLessThan(plus.frame.midX, field.frame.midX)
        XCTAssertLessThan(field.frame.midX, send.frame.midX)
        XCTAssertEqual(plus.frame.midY, field.frame.midY, accuracy: 16)
        XCTAssertEqual(plus.frame.midY, send.frame.midY, accuracy: 12)
        snap("attachment-inline-composer")
    }

    func testAttachmentMenuRowsAndCameraAvailability() {
        let app = fixtureApp("populated", lanes: true)
        openTab(app, "Chat")
        openPlus(app)
        for title in ["Camera", "Photos", "Files"] {
            XCTAssertTrue(app.buttons[title].waitForExistence(timeout: 5), title)
        }
        XCTAssertTrue(app.buttons["Photos"].isEnabled)
        XCTAssertTrue(app.buttons["Files"].isEnabled)
        snap("attachment-menu")
        // Camera permission and availability handling: the row reports either a system prompt or an in-app message.
        app.buttons["Camera"].tap()
        // The menu closes and the app either asks for permission, shows an in-app message, or opens the capture sheet.
        let error = app.staticTexts["attachment-import-error"]
        let alert = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.firstMatch
        _ = alert.waitForExistence(timeout: 4) || error.waitForExistence(timeout: 2)
        XCTAssertFalse(app.buttons["Camera"].exists)
        dump(app, "camera-outcome")
        snap("camera-permission-handling")
        if error.exists {
            XCTAssertTrue(error.label == "Camera is unavailable on this device." || error.label == "Allow camera access in Settings to take a photo.", error.label)
        }
    }

    func testPhotosMultiSelectPreviewRemoveAndSendOnce() {
        let app = fixtureApp("populated", lanes: true)
        openTab(app, "Chat")
        openPlus(app)
        app.buttons["Photos"].tap()
        sleep(2)
        dump(app, "photos-picker")
        snap("photos-picker-open")
        let cells = app.images.matching(identifier: "PXGGridLayout-Info")
        XCTAssertTrue(cells.firstMatch.waitForExistence(timeout: 10))
        XCTAssertGreaterThanOrEqual(cells.count, 3)
        // The first item is the video, so the selection mixes a video with two photos.
        XCTAssertTrue(cells.element(boundBy: 0).label.hasPrefix("Video"))
        for index in 0..<3 {
            cells.element(boundBy: index).coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        }
        sleep(1)
        dump(app, "photos-picker-selected")
        snap("photos-picker-multiselect")
        let addButton = app.buttons["Add"]
        XCTAssertTrue(addButton.waitForExistence(timeout: 5))
        addButton.tap()
        let previews = app.descendants(matching: .any)["attachment-previews"].firstMatch
        XCTAssertTrue(previews.waitForExistence(timeout: 15))
        let removes = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "attachment-remove-"))
        XCTAssertTrue(removes.firstMatch.waitForExistence(timeout: 10))
        XCTAssertEqual(removes.count, 3)
        snap("attachment-previews")
        removes.element(boundBy: 2).tap()
        XCTAssertEqual(removes.count, 2)
        app.buttons["lane-send"].tap()
        sleep(2)
        dump(app, "after-send")
        snap("attachment-sent-once")
        // One send creates exactly one queued message, and the draft previews are cleared.
        XCTAssertTrue(app.staticTexts["Queued for Instinct"].waitForExistence(timeout: 5))
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", "Queued for Instinct")).count, 1)
        XCTAssertEqual(app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "attachment-remove-")).count, 0)
        snap("attachment-sent-once")
    }

    func testSingleAttachmentDestinationShowsLimitMessage() {
        let app = fixtureApp("populated", lanes: true)
        openTab(app, "Chat")
        chooseLane(app, "Mac orchestrator")
        XCTAssertTrue(app.staticTexts["One attachment per message."].waitForExistence(timeout: 5))
        snap("attachment-limit-single")
        chooseLane(app, "Instinct")
        XCTAssertFalse(app.staticTexts["One attachment per message."].exists)
    }

    func testHttpsTwentyDoesNotChangeTheInstinctAttachmentLimit() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
        app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
        app.launchEnvironment["MAIRON_UI_ATTACHMENT_CAP_FIXTURE"] = "1"
        app.launch()
        openTab(app, "Chat")
        XCTAssertTrue(app.staticTexts["One attachment per message."].waitForExistence(timeout: 5))
        snap("attachment-cap-instinct-unchanged")
        chooseLane(app, "Mac orchestrator")
        XCTAssertTrue(app.staticTexts["Up to 20 attachments per message. Images only."].waitForExistence(timeout: 5))
        XCTAssertFalse(app.staticTexts["One attachment per message."].exists)
        snap("attachment-cap-https-twenty")
    }

    func testThreadsStayIsolatedWhenSwitchingRecipients() {
        let app = fixtureApp("populated", lanes: true)
        openTab(app, "Chat")
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        XCTAssertTrue(input.waitForExistence(timeout: 8))
        input.tap()
        input.typeText("alpha thread only")
        app.buttons["lane-send"].tap()
        XCTAssertTrue(app.staticTexts["alpha thread only"].waitForExistence(timeout: 5))
        chooseLane(app, "Mac orchestrator")
        XCTAssertTrue(app.descendants(matching: .any)["lane-empty-thread"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.staticTexts["alpha thread only"].exists)
        snap("thread-mac-empty")
        chooseLane(app, "Instinct")
        XCTAssertTrue(app.staticTexts["alpha thread only"].waitForExistence(timeout: 5))
        snap("thread-instinct-restored")
        chooseLane(app, "Linux orchestrator")
        XCTAssertTrue(app.descendants(matching: .any)["lane-offline"].waitForExistence(timeout: 5))
    }

    func testForegroundRelayRecoveryWithoutSendingOrManualRetry() throws {
        continueAfterFailure = false
        guard let directory = ProcessInfo.processInfo.environment["MAIRON_COLD_CACHE_RELAY_DIR"],
              !directory.isEmpty else {
            throw XCTSkip("Requires the isolated TLS relay and disposable simulator")
        }
        let root = URL(fileURLWithPath: directory, isDirectory: true)
        func write(_ name: String, _ contents: String = "") throws {
            try Data(contents.utf8).write(to: root.appendingPathComponent(name), options: .atomic)
        }
        func exists(_ name: String) -> Bool {
            FileManager.default.fileExists(atPath: root.appendingPathComponent(name).path)
        }
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "empty"
        defer { app.terminate() }
        try write("release-discovery-offline")
        try write("phase", "discovery-offline")
        app.launch()
        openTab(app, "Chat")
        let offline = app.descendants(matching: .any)["lane-offline"]
        XCTAssertTrue(offline.waitForExistence(timeout: 8), "initial API explicitly reports offline")
        snap("foreground-recovery-verified-offline")
        try write("phase", "discovery-stale")
        let checking = app.descendants(matching: .any)["lane-checking"]
        XCTAssertTrue(checking.waitForExistence(timeout: 22), "foreground retry must happen without a send")
        XCTAssertFalse(offline.exists, "checking must not be displayed as confirmed offline")
        snap("foreground-recovery-checking-without-send")
        try write("release-discovery-stale")
        let stale = app.descendants(matching: .any)["lane-stale"]
        XCTAssertTrue(stale.waitForExistence(timeout: 5), "network failure is not server-reported offline")
        snap("foreground-recovery-unverified")
        try write("release-discovery-recovered")
        try write("phase", "discovery-recovered")
        // History and destination discovery are separate requests. A fresh row
        // can render before the 15-second discovery retry has cleared the badge.
        XCTAssertTrue(app.staticTexts["assistant · available"].waitForExistence(timeout: 23),
                      "the destination badge should recover without outbox activity")
        let readback = app.staticTexts["Fresh row after automatic recovery"]
        XCTAssertTrue(readback.waitForExistence(timeout: 7), "the recovered thread should show the fresh row")
        XCTAssertFalse(stale.exists)
        XCTAssertFalse(offline.exists)
        XCTAssertTrue(exists("lanes-served-discovery-recovered"))
        XCTAssertTrue(exists("thread-requested-discovery-recovered"))
        XCTAssertFalse(exists("unexpected-operation"), "a verification run must send no chat action")
        snap("foreground-recovery-before-any-send")
    }

    /// Runs only on a disposable simulator paired to the loopback TLS fixture. Uses the
    /// real destination and thread clients; the fixture branch never seeds the app cache.
    func testColdLaunchShowsDiskCacheBeforeDestinationDiscovery() throws {
        continueAfterFailure = false
        guard let directory = ProcessInfo.processInfo.environment["MAIRON_COLD_CACHE_RELAY_DIR"],
              !directory.isEmpty else {
            throw XCTSkip("Requires the isolated TLS cold-start relay and a disposable simulator")
        }
        let root = URL(fileURLWithPath: directory, isDirectory: true)
        let files = FileManager.default
        let app = XCUIApplication()
        // Suppress unrelated work/review requests without turning on fixture lanes or threads.
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "empty"
        defer { app.terminate() }

        func write(_ name: String, _ text: String = "") throws {
            try Data(text.utf8).write(to: root.appendingPathComponent(name), options: .atomic)
        }
        func exists(_ name: String) -> Bool { files.fileExists(atPath: root.appendingPathComponent(name).path) }
        func begin(_ phase: String) throws -> TimeInterval {
            try write("phase", phase)
            let started = ProcessInfo.processInfo.systemUptime
            app.launch()
            openTab(app, "Chat")
            let holdDeadline = ProcessInfo.processInfo.systemUptime + 10
            while !exists("lanes-held-\(phase)"), ProcessInfo.processInfo.systemUptime < holdDeadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            XCTAssertTrue(exists("lanes-held-\(phase)"), "ordinary discovery did not reach fixture")
            XCTAssertFalse(exists("release-\(phase)"), "discovery release was not ours")
            XCTAssertFalse(exists("lanes-served-\(phase)"), "discovery returned prematurely")
            XCTAssertFalse(exists("lanes-timeout-\(phase)"), "discovery is not still held")
            return started
        }
        func assertHeld(_ phase: String) {
            XCTAssertFalse(exists("release-\(phase)"))
            XCTAssertFalse(exists("lanes-served-\(phase)"))
            XCTAssertFalse(exists("lanes-timeout-\(phase)"))
            XCTAssertFalse(exists("thread-while-held-\(phase)"))
        }
        func assertInViewport(_ row: XCUIElement, _ reason: String) {
            XCTAssertTrue(row.isHittable, reason)
            let frame = row.frame
            let visible = frame.intersection(app.frame)
            XCTAssertFalse(visible.isEmpty, reason)
            XCTAssertGreaterThanOrEqual(visible.height, frame.height * 0.9, reason)
        }
        func assertReadOnly() {
            let composer = app.descendants(matching: .any)["lane-composer"].firstMatch
            let send = app.buttons["lane-send"]
            XCTAssertTrue(composer.exists)
            XCTAssertFalse(composer.isEnabled, "cold cache must not enable the composer")
            XCTAssertTrue(send.exists)
            XCTAssertFalse(send.isEnabled, "cold cache must not enable Send")
        }
        let old = app.staticTexts["Cold launch seed row"]
        let appended = app.staticTexts["Same revision appended row"]
        let changed = app.staticTexts["Changed revision fresh row"]

        _ = try begin("seed")
        XCTAssertFalse(old.exists, "fresh pairing control must have no cached row while held")
        assertHeld("seed")
        snap("cold-start-control-before-release")
        try write("release-seed")
        XCTAssertTrue(old.waitForExistence(timeout: 8), "live seed did not render and persist normally")
        app.terminate()

        let started = try begin("same")
        XCTAssertTrue(old.waitForExistence(timeout: 3), "persisted row must render before discovery returns")
        assertInViewport(old, "persisted row must be visible in the transcript viewport without scrolling")
        let firstRowMs = Int((ProcessInfo.processInfo.systemUptime - started) * 1_000)
        let timing = XCTAttachment(string: "launch-call-to-first-observed-row-ms=\(firstRowMs)")
        timing.name = "cold-start-first-observed-row"
        timing.lifetime = .keepAlways
        add(timing)
        XCTAssertFalse(appended.exists, "new upstream content cannot arrive from disk")
        assertReadOnly()
        assertHeld("same")
        snap("cold-start-cached-before-release")
        try write("release-same")
        XCTAssertTrue(appended.waitForExistence(timeout: 8), "same revision did not reconcile")
        XCTAssertEqual(app.staticTexts.matching(identifier: "Cold launch seed row").count, 1)
        XCTAssertTrue(exists("same-cursor-verified"), "same revision did not resume the persisted cursor")
        snap("cold-start-same-revision-reconciled")
        app.terminate()

        _ = try begin("changed")
        XCTAssertTrue(appended.waitForExistence(timeout: 3), "previous verified scope may still render while held")
        assertInViewport(appended, "most recently cached row must remain in the transcript viewport while held")
        XCTAssertFalse(changed.exists)
        assertReadOnly()
        assertHeld("changed")
        try write("release-changed")
        XCTAssertTrue(changed.waitForExistence(timeout: 8), "new revision's own thread did not render")
        XCTAssertTrue(old.waitForNonExistence(timeout: 5))
        XCTAssertFalse(appended.exists, "old revision rows leaked into the verified new scope")
        XCTAssertFalse(exists("unexpected-operation"), "fixture received a send or unexpected mutation")
        snap("cold-start-changed-revision-isolated")
    }

    func testColdRelaunchPlacesLatestAfterFirstAuthoritativeThread() throws {
        guard let directory = ProcessInfo.processInfo.environment["MAIRON_COLD_CACHE_RELAY_DIR"] else {
            throw XCTSkip("Requires the paired disposable TLS simulator fixture")
        }
        let root = URL(fileURLWithPath: directory, isDirectory: true)
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "empty"
        defer { app.terminate() }
        func write(_ name: String, _ value: String = "") throws {
            try Data(value.utf8).write(to: root.appendingPathComponent(name), options: .atomic)
        }
        func wait(_ marker: String, seconds: Double = 8) -> Bool {
            let end = ProcessInfo.processInfo.systemUptime + seconds
            let file = root.appendingPathComponent(marker).path
            while !FileManager.default.fileExists(atPath: file), ProcessInfo.processInfo.systemUptime < end {
                Thread.sleep(forTimeInterval: 0.05)
            }
            return FileManager.default.fileExists(atPath: file)
        }
        func visible(_ row: XCUIElement, in viewport: XCUIElement) -> Bool {
            guard row.exists, row.isHittable else { return false }
            let intersection = row.frame.intersection(viewport.frame)
            return !intersection.isEmpty && intersection.height >= row.frame.height * 0.9
        }
        let cachedTail = app.staticTexts["Cached startup tail 40"]
        let currentTail = app.staticTexts["Authoritative startup tail 52"]
        let viewport = app.scrollViews.firstMatch
        func assertChatIsSelectedAtLaunch() {
            let chat = app.tabBars.firstMatch.buttons["Chat"]
            XCTAssertTrue(chat.waitForExistence(timeout: 5))
            XCTAssertTrue(chat.isSelected, "a cold launch should not require tapping the selected tab")
        }
        try write("phase", "tail-seed")
        try write("release-tail-seed")
        app.launch()
        assertChatIsSelectedAtLaunch()
        XCTAssertTrue(wait("thread-requested-tail-seed"))
        XCTAssertTrue(cachedTail.waitForExistence(timeout: 8), "fixture seed did not hydrate")
        app.terminate()

        try write("phase", "tail-relaunch")
        app.launch()
        assertChatIsSelectedAtLaunch()
        XCTAssertTrue(wait("lanes-held-tail-relaunch"))
        XCTAssertTrue(cachedTail.waitForExistence(timeout: 5), "disk cache did not hydrate before discovery")
        XCTAssertFalse(currentTail.exists, "the authoritative reply is still held")
        XCTAssertFalse(app.keyboards.firstMatch.exists, "no interaction on cold startup")
        snap("tail-01-cold-cached-before-first-read")
        XCTAssertTrue(visible(cachedTail, in: viewport), "cold cache should be placed at its newest visible row")
        try write("release-tail-relaunch")
        XCTAssertTrue(wait("tail-thread-started"))
        try write("release-tail-thread")
        XCTAssertTrue(wait("tail-authoritative-served"))
        let end = ProcessInfo.processInfo.systemUptime + 5
        while !visible(currentTail, in: viewport), ProcessInfo.processInfo.systemUptime < end {
            Thread.sleep(forTimeInterval: 0.12)
        }
        snap("tail-02-after-first-authoritative-page")
        XCTAssertTrue(visible(currentTail, in: viewport), "cold open stayed in older history after authoritative first sync")
        XCTAssertFalse(wait("unexpected-operation", seconds: 0))
    }

    /// The test runner can replace the installed app container during setup.
    /// Resolve the two real paths from the signed, launch-scoped fixture app.
    private func fixtureContainerPaths(_ receipt: URL) throws -> [String] {
        let paths = try JSONDecoder().decode([String].self, from: Data(contentsOf: receipt))
        guard paths.count == 2, paths[0].contains("/Containers/Data/Application/"),
              paths[0].hasSuffix("/Library/Caches"), paths[1].hasSuffix("/tmp"),
              paths[1].dropLast(4) == paths[0].dropLast("/Library/Caches".count) else {
            throw CocoaError(.fileNoSuchFile)
        }
        return paths
    }

    func testCachedMediaWaitsForDiscoveryAndRejectsOldPairingCompletion() throws {
        continueAfterFailure = false
        let env = ProcessInfo.processInfo.environment
        guard let dir = env["MAIRON_COLD_CACHE_RELAY_DIR"] else {
            throw XCTSkip("Requires the isolated TLS relay and its disposable app container")
        }
        let root = URL(fileURLWithPath: dir, isDirectory: true)
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "empty"
        app.launchEnvironment["MAIRON_UI_MUTABLE_FIXTURE"] = "media-paths"
        app.launchEnvironment["MAIRON_COLD_CACHE_RELAY_DIR"] = dir
        defer { app.terminate() }
        func marker(_ name: String) -> URL { root.appendingPathComponent(name) }
        func write(_ name: String, _ text: String = "") throws {
            try Data(text.utf8).write(to: marker(name), options: .atomic)
        }
        func exists(_ name: String) -> Bool { FileManager.default.fileExists(atPath: marker(name).path) }
        func wait(_ name: String) {
            let deadline = ProcessInfo.processInfo.systemUptime + 10
            while !exists(name), ProcessInfo.processInfo.systemUptime < deadline { Thread.sleep(forTimeInterval: 0.05) }
            XCTAssertTrue(exists(name), "Missing expected receipt: \(name)")
        }
        func paths() throws -> [String] {
            try fixtureContainerPaths(marker("actual-test-container-paths"))
        }
        func stagedTemporaryMedia() throws -> Set<String> {
            Set(try FileManager.default.contentsOfDirectory(atPath: paths()[1])
                .filter { $0.hasPrefix("mairon-thread-") })
        }
        func coldOpen(_ phase: String) throws {
            try write("phase", phase)
            app.launch()
            openTab(app, "Chat")
            wait("lanes-held-\(phase)")
        }
        let row = app.staticTexts["Cached attachment fixture row"]
        let placeholder = app.descendants(matching: .any)["thread-media-placeholder-fixture-media-id"].firstMatch
        let image = app.images["thread-image-fixture-media-id"]

        try coldOpen("media-seed")
        try write("release-media-seed")
        XCTAssertTrue(row.waitForExistence(timeout: 8))
        wait("media-request-media-seed-old")
        XCTAssertFalse(image.exists)
        app.terminate()
        let before = try stagedTemporaryMedia()

        try coldOpen("media-held")
        XCTAssertTrue(row.waitForExistence(timeout: 5))
        XCTAssertTrue(placeholder.exists)
        XCTAssertFalse(image.exists)
        XCTAssertFalse(exists("media-before-discovery-media-held"))
        XCTAssertFalse(exists("media-request-media-held-old"))
        XCTAssertEqual(try stagedTemporaryMedia(), before)
        snap("cold-media-inert-until-verified")
        try write("release-media-held")
        wait("media-request-media-held-old")
        XCTAssertFalse(image.exists)

        try write("phase", "media-repaired")
        try Data(contentsOf: marker("replacement-pairing.json")).write(
            to: URL(fileURLWithPath: try paths()[0], isDirectory: true).appendingPathComponent("mairon-chat.json"), options: .atomic)
        XCUIDevice.shared.press(.home)
        app.activate()
        wait("lanes-held-media-repaired")
        try write("release-media-repaired")
        wait("media-request-media-repaired-new")
        try write("release-bytes-media-held-old")
        wait("media-response-attempted-media-held-old")
        XCTAssertFalse(image.waitForExistence(timeout: 2), "late old-pair media must not render in identical row identity")
        XCTAssertEqual(try stagedTemporaryMedia(), before, "late old-pair media must not stage bytes")
        XCTAssertFalse(exists("media-before-discovery-media-repaired"))
        snap("cold-media-stale-completion-discarded")
        try write("release-bytes-media-repaired-new")
        XCTAssertTrue(image.waitForExistence(timeout: 8), "valid new-pair completion should render")
        XCTAssertNotEqual(try stagedTemporaryMedia(), before, "positive control exercises actual temp writes")
    }

    func testColdFailurePreservesOutboxAndSameOriginRepairCannotReplayIt() throws {
        continueAfterFailure = false
        let env = ProcessInfo.processInfo.environment
        guard let directory = env["MAIRON_COLD_CACHE_RELAY_DIR"] else {
            throw XCTSkip("Requires the disposable signed app and its controlled loopback relay")
        }
        let root = URL(fileURLWithPath: directory, isDirectory: true)
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "empty"
        app.launchEnvironment["MAIRON_COLD_CACHE_RELAY_DIR"] = directory
        defer { app.terminate() }
        func file(_ name: String) -> URL { root.appendingPathComponent(name) }
        func exists(_ name: String) -> Bool { FileManager.default.fileExists(atPath: file(name).path) }
        func write(_ name: String, _ string: String = "") throws {
            try Data(string.utf8).write(to: file(name), options: .atomic)
        }
        func wait(_ name: String, seconds: TimeInterval = 11) {
            let deadline = ProcessInfo.processInfo.systemUptime + seconds
            while !exists(name), ProcessInfo.processInfo.systemUptime < deadline { Thread.sleep(forTimeInterval: 0.05) }
            XCTAssertTrue(exists(name), "Missing expected receipt: \(name)")
        }
        func read(_ name: String) throws -> String {
            wait(name)
            return try String(contentsOf: file(name), encoding: .utf8)
        }
        func launch(_ phase: String, _ mode: String) throws {
            try write("phase", phase)
            app.launchEnvironment["MAIRON_UI_MUTABLE_FIXTURE"] = mode
            app.launch()
            openTab(app, "Chat")
            wait("lanes-held-\(phase)")
            XCTAssertFalse(exists("release-\(phase)"))
        }
        let composer = app.descendants(matching: .any)["lane-composer"].firstMatch
        let queued = app.staticTexts["Synthetic original-pair queued row"]
        let uncertain = app.staticTexts["Synthetic original-pair uncertain row"]
        let outgoing = app.buttons["lane-send"]
        let originalDraft = "Synthetic original-pair draft"

        try launch("mutable-seed", "seed")
        try write("release-mutable-seed")
        wait("mutable-seed-nonce")
        XCTAssertTrue(queued.waitForExistence(timeout: 8))
        XCTAssertTrue(uncertain.exists)
        XCTAssertEqual(composer.value as? String, originalDraft)
        app.terminate()

        try launch("mutable-failure", "failure")
        XCTAssertEqual(try read("mutable-failure-starting"), "preserved/readonly")
        XCTAssertTrue(composer.exists)
        XCTAssertFalse(composer.isEnabled)
        XCTAssertFalse(outgoing.isEnabled)
        XCTAssertFalse(queued.exists)
        XCTAssertFalse(uncertain.exists)
        XCTAssertNotEqual(composer.value as? String, originalDraft)
        if app.buttons["lane-choose-recipient"].firstMatch.isHittable {
            app.buttons["lane-choose-recipient"].firstMatch.tap()
            let coldLane = app.buttons.containing(NSPredicate(format: "label CONTAINS[c] 'Instinct' AND label CONTAINS[c] 'offline'")).firstMatch
            if coldLane.isHittable { coldLane.tap() }
            let cancel = app.buttons["Cancel"]
            if cancel.isHittable { cancel.tap() }
        }
        try write("release-mutable-failure")
        wait("mutable-failure-returned")
        XCTAssertEqual(try read("mutable-failure-failed"), "preserved/readonly")
        XCTAssertFalse(queued.exists)
        XCTAssertFalse(uncertain.exists)
        app.terminate()

        try launch("mutable-recovery", "recovered")
        XCTAssertEqual(try read("mutable-recovered-starting"), "preserved/readonly")
        try write("release-mutable-recovery")
        XCTAssertEqual(try read("mutable-recovered-verified"), "preserved/verified")
        XCTAssertTrue(queued.waitForExistence(timeout: 8))
        XCTAssertTrue(uncertain.exists)
        XCTAssertEqual(composer.value as? String, originalDraft)
        snap("mutable-original-scope-restored")
        app.terminate()

        // Same loopback URL and same server lane revision, but a different real
        // transfer nonce and Keychain bearer for this disposable simulator app.
        let paths = try fixtureContainerPaths(file("actual-test-container-paths"))
        let transfer = URL(fileURLWithPath: paths[0], isDirectory: true).appendingPathComponent("mairon-chat.json")
        try Data(contentsOf: file("replacement-pairing.json")).write(to: transfer, options: .atomic)
        try launch("mutable-repaired", "repaired")
        XCTAssertEqual(try read("mutable-repaired-starting"), "preserved/readonly")
        try write("release-mutable-repaired")
        wait("mutable-new-pair-lanes")
        XCTAssertEqual(try read("mutable-repaired-verified"), "preserved/verified")
        wait("mutable-new-pair-thread")
        XCTAssertFalse(queued.exists)
        XCTAssertFalse(uncertain.exists)
        XCTAssertNotEqual(composer.value as? String, originalDraft)
        XCTAssertFalse(exists("mutable-new-pair-send"))
        XCTAssertFalse(exists("mutable-new-pair-status"))
        XCTAssertFalse(exists("unexpected-operation"))
        snap("mutable-repaired-scope-isolated")
    }

    func testPassiveTailUpdateKeepsUnfocusedReaderUntilPillTap() {
        let app = fixtureApp("populated", lanes: true, extraEnv: [
            "MAIRON_UI_EDITOR_REFRESH_PROOF": "1", "MAIRON_UI_PASSIVE_ARRIVAL_PROOF": "1",
            "MAIRON_UI_FIXTURE_SESSION": UUID().uuidString
        ])
        openTab(app, "Chat")
        let prepare = app.buttons["editor-proof-prepare"]
        XCTAssertTrue(prepare.waitForExistence(timeout: 12))
        prepare.tap()
        let transcript = app.scrollViews.firstMatch
        XCTAssertTrue(transcript.exists)
        transcript.swipeDown(velocity: .fast)
        XCTAssertFalse(app.keyboards.firstMatch.exists, "control must exercise passive update with no focused editor")
        let oldRows = (1...10).map { app.staticTexts["Synthetic history \($0). A fixed scroll reference in the conversation."] }
        guard let anchor = oldRows.first(where: { $0.isHittable && transcript.frame.contains($0.frame) }) else {
            XCTFail("test setup did not put an older message inside the viewport")
            return
        }
        let before = anchor.frame.minY
        snap("passive-01-older-row-before")
        let deliver = app.buttons["editor-proof-passive-arrival"]
        XCTAssertTrue(deliver.exists)
        deliver.tap()
        XCTAssertEqual(deliver.label, "Refresh applied")
        let after = anchor.frame.minY
        snap("passive-02-after-arrival")
        continueAfterFailure = true
        XCTAssertTrue(anchor.isHittable, "an incoming message must not pull an unfocused reader to the bottom")
        XCTAssertEqual(after, before, accuracy: 3, "the same older message must stay in place")
        let pill = app.buttons["lane-new-content"]
        XCTAssertTrue(pill.exists, "new content should be announced without moving the transcript")
        guard pill.exists else { return }
        pill.tap()
        let latest = app.staticTexts["New synthetic tail update 4. This was inserted while editing."]
        XCTAssertTrue(latest.waitForExistence(timeout: 5))
        XCTAssertTrue(latest.isHittable, "the explicit tap takes the reader to the latest update")
        XCTAssertFalse(pill.exists)
        snap("passive-03-reader-tapped-pill")
    }

    func testFocusedEditorAndViewportSurviveRealRefreshHandlers() {
        let app = fixtureApp("populated", lanes: true, extraEnv: [
            "MAIRON_UI_EDITOR_REFRESH_PROOF": "1", "MAIRON_UI_FIXTURE_SESSION": UUID().uuidString
        ])
        openTab(app, "Chat")
        let prepare = app.buttons["editor-proof-prepare"]
        XCTAssertTrue(prepare.waitForExistence(timeout: 12))
        prepare.tap()
        let field = app.descendants(matching: .any)["lane-composer"].firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 8))
        field.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))
        let anchor = app.staticTexts["Viewport reference row"].firstMatch
        XCTAssertTrue(anchor.waitForExistence(timeout: 5))
        let before = anchor.frame.minY
        XCTAssertTrue(anchor.isHittable, "the baseline must include a visible reading reference")
        field.typeText("Fresh live draft")
        snap("phase-a-focused-before")
        XCTAssertTrue(app.staticTexts["Refresh applied"].firstMatch.waitForExistence(timeout: 12))
        sleep(1)
        let after = anchor.frame.minY
        let value = field.value as? String
        let focused = app.keyboards.firstMatch.exists
        let visible = anchor.isHittable
        snap("phase-a-focused-after")
        print("PHASE-A-METRICS draft=\(value ?? "missing") keyboard=\(focused) visible=\(visible) anchorBefore=\(before) anchorAfter=\(after)")
        continueAfterFailure = true
        XCTAssertEqual(value, "Fresh live draft", "same-lane refresh must not hydrate the focused editor")
        XCTAssertTrue(focused, "refresh must not dismiss the active editor")
        XCTAssertTrue(visible, "tail insertion must not scroll the reading reference away")
        XCTAssertEqual(after, before, accuracy: 2, "the active reading reference must not jump to the tail")
    }

    func testChatHeaderIsOneRowAndRecipientChooserStaysReachable() {
        let app = fixtureApp("populated", lanes: true)
        openTab(app, "Chat")
        let header = app.buttons["lane-recipient-header"].firstMatch
        XCTAssertTrue(header.waitForExistence(timeout: 8))
        XCTAssertFalse(app.navigationBars.firstMatch.exists, "no second header row above the recipient row")
        snap("header-one-row")
        chooseLane(app, "Mac orchestrator")
        XCTAssertTrue(app.descendants(matching: .any)["lane-empty-thread"].waitForExistence(timeout: 5))
    }

    private func sendWithFixture(_ mode: String, _ text: String) -> XCUIApplication {
        let app = fixtureApp("populated", lanes: true, extraEnv: ["MAIRON_UI_FIXTURE_SEND": mode])
        openTab(app, "Chat")
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        XCTAssertTrue(input.waitForExistence(timeout: 8))
        input.tap()
        input.typeText(text)
        XCTAssertTrue(app.keyboards.firstMatch.exists)
        app.buttons["lane-send"].tap()
        XCTAssertTrue(app.staticTexts[text].waitForExistence(timeout: 5))
        return app
    }

    func testRejectedMessagesHandoffKeepsDraftAndDoesNotRecordSent() {
        let draft = "handoff draft recovery"
        let app = fixtureApp("empty", lanes: true, extraEnv: ["MAIRON_UI_HANDOFF_OPEN": "reject"])
        defer { app.terminate() }
        let field = app.descendants(matching: .any)["lane-composer"].firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 8))
        field.tap()
        field.typeText(draft)
        let handoff = app.buttons["lane-messages-fallback"]
        XCTAssertTrue(handoff.waitForExistence(timeout: 5))
        handoff.tap()
        let observed = app.staticTexts["handoff-fixture-open-result"]
        XCTAssertTrue(observed.waitForExistence(timeout: 5), "the test opener did not receive the SMS URL")
        XCTAssertEqual(observed.label, "reject")
        snap("rejected-handoff-draft")
        XCTAssertEqual(field.value as? String, draft, "a refused composer open must not clear the draft")
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "Sent with Messages")).firstMatch.exists,
                       "a refused composer open must not add a sent row")
        XCTAssertTrue(app.staticTexts["lane-messages-handoff-notice"].waitForExistence(timeout: 3))
        XCTAssertFalse(app.staticTexts[draft].exists)
        chooseLane(app, "Mac orchestrator")
        chooseLane(app, "Instinct")
        XCTAssertEqual(field.value as? String, draft, "the stored draft must also survive rejection")
    }

    func testAcceptedMessagesHandoffDoesNotClaimSentOrDelivered() {
        let app = fixtureApp("empty", lanes: true, extraEnv: ["MAIRON_UI_HANDOFF_OPEN": "accept"])
        defer { app.terminate() }
        let field = app.descendants(matching: .any)["lane-composer"].firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 8))
        field.tap()
        field.typeText("handoff proof only")
        let handoff = app.buttons["lane-messages-fallback"]
        XCTAssertTrue(handoff.waitForExistence(timeout: 5))
        handoff.tap()
        let observed = app.staticTexts["handoff-fixture-open-result"]
        XCTAssertTrue(observed.waitForExistence(timeout: 5))
        XCTAssertEqual(observed.label, "accept")
        snap("accepted-handoff-is-not-sent")
        let id = app.staticTexts["handoff-fixture-open-id"].label
        XCTAssertNotNil(UUID(uuidString: id))
        let label = app.staticTexts["lane-messages-handoff-" + id]
        XCTAssertTrue(label.waitForExistence(timeout: 3), "the stored row must use the URL UUID")
        XCTAssertEqual(label.label, "Opened in Messages · delivery unconfirmed")
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "Sent with Messages")).firstMatch.exists)
        XCTAssertEqual(field.value as? String, "handoff proof only", "opening a composer must not clear the draft")
    }

    func testHeldMessagesHandoffCompletionDoesNotReplaceNewDraftOrPermitSecondTap() {
        let app = fixtureApp("empty", lanes: true, extraEnv: ["MAIRON_UI_HANDOFF_OPEN": "hold"])
        defer { app.terminate() }
        let field = app.descendants(matching: .any)["lane-composer"].firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 8))
        field.tap()
        field.typeText("first draft")
        let handoff = app.buttons["lane-messages-fallback"]
        XCTAssertTrue(handoff.waitForExistence(timeout: 5))
        handoff.tap()
        let finish = app.buttons["handoff-fixture-finish"]
        XCTAssertTrue(finish.waitForExistence(timeout: 3))
        XCTAssertFalse(handoff.isEnabled, "same-scope double tap is blocked while waiting")
        let id = app.staticTexts["handoff-fixture-open-id"].label
        XCTAssertNotNil(UUID(uuidString: id))
        field.tap()
        field.typeText(" now newer")
        finish.tap()
        XCTAssertEqual(field.value as? String, "first draft now newer")
        XCTAssertTrue(app.staticTexts["lane-messages-handoff-" + id].waitForExistence(timeout: 3))
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", "Opened in Messages · delivery unconfirmed")).count, 1)
        XCTAssertFalse(finish.exists)
        chooseLane(app, "Mac orchestrator")
        chooseLane(app, "Instinct")
        XCTAssertEqual(field.value as? String, "first draft now newer", "the newer stored draft is untouched")
    }

    func testStaleMessagesHandoffCompletionCannotAffectReenteredScopeOrNewAttempt() {
        let app = fixtureApp("empty", lanes: true, extraEnv: ["MAIRON_UI_HANDOFF_OPEN": "hold"])
        defer { app.terminate() }
        let field = app.descendants(matching: .any)["lane-composer"].firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 8))
        field.tap()
        field.typeText("scope reentry draft")
        let handoff = app.buttons["lane-messages-fallback"]
        XCTAssertTrue(handoff.waitForExistence(timeout: 5))
        handoff.tap()
        let finish = app.buttons["handoff-fixture-finish"]
        XCTAssertTrue(finish.waitForExistence(timeout: 3))
        let oldID = app.staticTexts["handoff-fixture-open-id"].label
        chooseLane(app, "Mac orchestrator")
        chooseLane(app, "Instinct")
        XCTAssertEqual(field.value as? String, "scope reentry draft")
        XCTAssertTrue(handoff.isEnabled, "leaving a scope invalidates its retained request")
        handoff.tap()
        let newID = app.staticTexts["handoff-fixture-open-id"].label
        XCTAssertNotEqual(oldID, newID)
        finish.tap()
        XCTAssertTrue(finish.exists)
        XCTAssertFalse(handoff.isEnabled, "the old close cannot clear the new attempt")
        XCTAssertFalse(app.staticTexts["lane-messages-handoff-" + oldID].exists)
        XCTAssertFalse(app.staticTexts["lane-messages-handoff-notice"].exists)
        finish.tap()
        XCTAssertTrue(app.staticTexts["lane-messages-handoff-" + newID].waitForExistence(timeout: 3))
        XCTAssertFalse(app.staticTexts["lane-messages-handoff-" + oldID].exists)
        XCTAssertEqual(field.value as? String, "scope reentry draft")
    }

    func testKeyboardStaysUntilRelayAcceptThenDismisses() {
        let app = sendWithFixture("accept", "kb accept check")
        // Local enqueue alone must not dismiss: still up shortly after tap, before the fixture accept.
        XCTAssertTrue(app.keyboards.firstMatch.exists, "enqueue is not success")
        let gone = NSPredicate(format: "exists == false")
        expectation(for: gone, evaluatedWith: app.keyboards.firstMatch)
        waitForExpectations(timeout: 8)
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", "kb accept check")).count, 1)
        snap("keyboard-dismissed-after-accept")
    }

    func testDefiniteNotSentRestoresDraftAndKeyboard() {
        let app = sendWithFixture("notsent", "kb retry text")
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        let restored = NSPredicate(format: "value == %@", "kb retry text")
        expectation(for: restored, evaluatedWith: input)
        waitForExpectations(timeout: 8)
        XCTAssertTrue(app.keyboards.firstMatch.exists)
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", "kb retry text")).count, 0,
                       "one recoverable copy only: the failed bubble is removed")
        snap("notsent-draft-restored")
        chooseLane(app, "Mac orchestrator")
        chooseLane(app, "Instinct")
        let back = app.descendants(matching: .any)["lane-composer"].firstMatch
        XCTAssertTrue(back.waitForExistence(timeout: 5))
        XCTAssertEqual(back.value as? String, "kb retry text", "restored draft is persisted across lane switch")
    }

    func testDelayedReceiptDoesNotBlurOrClearNewerDraft() {
        let app = sendWithFixture("delayed", "first message")
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        input.typeText("second draft")
        sleep(7) // first send's receipt lands while the second draft is open
        XCTAssertTrue(app.keyboards.firstMatch.exists, "late receipt must not dismiss the keyboard")
        XCTAssertEqual(input.value as? String, "second draft")
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", "first message")).count, 1)
        snap("delayed-receipt-keeps-new-draft")
    }

    func testUncertainSendKeepsOriginalAndDoesNotRestoreDuplicate() {
        let app = sendWithFixture("uncertain", "kb uncertain text")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] %@", "uncertain")).firstMatch.waitForExistence(timeout: 8))
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        XCTAssertNotEqual(input.value as? String, "kb uncertain text")
        sleep(1)
        XCTAssertTrue(app.keyboards.firstMatch.exists, "an uncertain receipt must not dismiss the keyboard")
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", "kb uncertain text")).count, 1)
    }

    func testReplyRendersAsThreadUnderParentNotAsQuote() {
        let app = fixtureApp("populated", lanes: true, extraEnv: ["MAIRON_UI_FIXTURE_REPLY_THREAD": "1"])
        openTab(app, "Chat")
        let child = app.descendants(matching: .any)["lane-thread-child"].firstMatch
        if !child.waitForExistence(timeout: 8) { print("DEBUGTREE", app.debugDescription) }
        XCTAssertTrue(child.exists)
        XCTAssertTrue(app.staticTexts["Parent question"].firstMatch.exists)
        XCTAssertTrue(app.staticTexts["1 reply in thread"].exists)
        // Child sits directly under its parent, ahead of the earlier-created unrelated message.
        let parent = app.staticTexts["Parent question"].firstMatch.frame
        let kid = app.staticTexts["Child follow-up"].firstMatch.frame
        let other = app.staticTexts["Unrelated later message"].firstMatch.frame
        XCTAssertLessThan(parent.minY, kid.minY)
        XCTAssertLessThan(kid.minY, other.minY)
        XCTAssertGreaterThan(app.descendants(matching: .any)["lane-thread-child"].firstMatch.frame.minX, -1)
        snap("reply-rendered-as-thread")
    }

    func testMixedChronologyKeepsNativeNestedReplyWithParent() {
        let app = fixtureApp("populated", lanes: true, extraEnv: [
            "MAIRON_UI_FIXTURE_REPLY_THREAD": "1", "MAIRON_UI_FIXTURE_THREAD": "mixed-local-layout"
        ])
        openTab(app, "Chat")
        let parent = app.staticTexts["Parent question"].firstMatch
        let kid = app.staticTexts["Child follow-up"].firstMatch
        let synced = app.staticTexts["Independent synced row"].firstMatch
        let other = app.staticTexts["Unrelated later message"].firstMatch
        XCTAssertTrue(synced.waitForExistence(timeout: 8))
        XCTAssertTrue(parent.exists && kid.exists && other.exists)
        XCTAssertTrue(app.staticTexts["1 reply in thread"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["lane-thread-child"].firstMatch.exists)
        let positions = [parent, kid, synced, other].map { $0.frame.midY }
        print("Mixed order y(parent, child, synced, next root)=\(positions)")
        XCTAssertTrue(zip(positions, positions.dropFirst()).allSatisfy { $0.0 < $0.1 },
                      "keep the subtree intact while placing the synced row before the next root")
        snap("ordering-hotfix-keeps-native-subtree")
    }

    func testReplyActionFocusesIntendedComposerWithoutTap() {
        let app = fixtureApp("populated", lanes: true, extraEnv: [
            "MAIRON_UI_FIXTURE_REPLY_THREAD": "1",
            "MAIRON_UI_FIXTURE_SESSION": "reply-focus-" + UUID().uuidString
        ])
        defer { app.terminate() }
        XCTAssertTrue(app.tabBars.firstMatch.buttons["Chat"].isSelected)
        let keyboard = app.keyboards.firstMatch
        XCTAssertFalse(keyboard.exists, "Control: no keyboard before choosing Reply")
        let composers = app.textFields.matching(identifier: "lane-composer")
        let input = composers.firstMatch
        XCTAssertTrue(input.waitForExistence(timeout: 5))
        XCTAssertEqual(composers.count, 1)
        func emptyDraft() -> Bool {
            let value = input.value as? String
            return value != nil && (value == "" || value == input.placeholderValue)
        }
        XCTAssertTrue(emptyDraft(), "Control: new fixture draft is empty")
        let send = app.buttons["lane-send"]
        XCTAssertTrue(send.exists)
        XCTAssertFalse(send.isEnabled)

        // Observed Xcode 16.4 simulator AX diagnostic. The focus annotation
        // belongs to this exact TextField line, not merely to the keyboard
        // tree. Fail closed if a future AX snapshot format cannot witness it.
        func composerLine(_ tree: String) -> String? {
            let matches = tree.split(separator: "\n").map(String.init).filter {
                $0.contains("TextField,") && $0.contains("identifier: 'lane-composer'")
            }
            return matches.count == 1 ? matches[0].trimmingCharacters(in: .whitespaces) : nil
        }
        let beforeTree = app.debugDescription
        guard let before = composerLine(beforeTree), !before.contains("Keyboard Focused") else {
            print("REPLY AUTOFOCUS CONTROL FAILURE", beforeTree)
            snap("reply-autofocus-control-failure")
            return XCTFail("Expected one unfocused lane-composer in the initial AX snapshot")
        }
        print("REPLY AUTOFOCUS BEFORE:", before)

        let roots = app.descendants(matching: .any).matching(identifier: "lane-thread-root")
        let parent = roots.containing(.staticText, identifier: "Parent answer").firstMatch
        let reply = parent.buttons["reply-incoming"]
        let viewport = app.scrollViews.firstMatch
        XCTAssertTrue(viewport.waitForExistence(timeout: 8))
        for _ in 0..<3 where !reply.isHittable { viewport.swipeDown() }
        XCTAssertTrue(reply.isHittable, "Reply must address the intended Parent answer")
        XCTAssertTrue(parent.staticTexts["1 reply in thread"].exists)
        reply.tap()
        let banner = app.staticTexts["Replying to Parent answer"]
        XCTAssertTrue(banner.waitForExistence(timeout: 5))
        XCTAssertTrue(keyboard.waitForExistence(timeout: 5), "Reply itself must open the keyboard")
        XCTAssertEqual(app.keyboards.count, 1, "Reply must show one system keyboard")

        let afterTree = app.debugDescription
        guard let after = composerLine(afterTree), after.hasSuffix(", Keyboard Focused") else {
            print("REPLY AUTOFOCUS AX FAILURE", afterTree)
            snap("reply-autofocus-ax-failure")
            return XCTFail("One Reply tap must give keyboard focus to the intended lane-composer")
        }
        print("REPLY AUTOFOCUS AFTER:", after)
        XCTAssertTrue(emptyDraft())
        XCTAssertFalse(send.isEnabled)
        XCTAssertTrue(banner.exists, "The original Reply association must remain intact")
        XCTAssertTrue(parent.staticTexts["1 reply in thread"].exists)
        XCTAssertFalse(app.staticTexts["Sending…"].exists)
        print("REPLY AUTOFOCUS WITNESS: single Reply tap, exact AX keyboard focus, no draft input or send")
        snap("reply-autofocus-witness")
        // Actual typing/delivery remains the separate send smoke. This
        // witness never taps the composer or a key, and never sends.
    }

    func testReplyActionSendsFlatAndKeepsAssociationOnLane() {
        continueAfterFailure = false
        let app = fixtureApp("populated", lanes: true, extraEnv: ["MAIRON_UI_FIXTURE_REPLY_THREAD": "1", "MAIRON_UI_FIXTURE_SEND": "accept"])
        openTab(app, "Chat")
        let roots = app.descendants(matching: .any).matching(identifier: "lane-thread-root")
        let parent = roots.containing(.staticText, identifier: "Parent answer").firstMatch
        let reply = parent.buttons["reply-incoming"]
        let initialViewport = app.scrollViews.firstMatch
        XCTAssertTrue(initialViewport.waitForExistence(timeout: 8))
        for _ in 0..<3 where !reply.isHittable { initialViewport.swipeDown() }
        if !reply.isHittable { print("REPLY TARGET DEBUG", app.debugDescription); snap("reply-target-failure") }
        XCTAssertTrue(reply.isHittable, "The selected reply action must belong to Parent answer")
        reply.tap()
        let cancel = app.buttons["cancel-reply"]
        XCTAssertTrue(cancel.waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["Replying to Parent answer"].exists)
        let keyboard = app.keyboards.firstMatch
        XCTAssertTrue(keyboard.waitForExistence(timeout: 5), "Reply itself must focus the composer")
        // Reply must already have presented the keyboard. Now target the
        // actual composer once, independently of transient AX focus during
        // the keyboard animation. Never retype or send an unverified draft.
        let composers = app.textFields.matching(identifier: "lane-composer")
        XCTAssertEqual(composers.count, 1, "Reply must expose one composer")
        let input = composers.firstMatch
        XCTAssertTrue(input.exists && input.isEnabled && input.isHittable)
        input.tap()
        input.typeText("answer in thread")
        let entered = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", "answer in thread"), object: input)
        let entry = XCTWaiter.wait(for: [entered], timeout: 15)
        if entry != .completed {
            print("REPLY INPUT FAILURE", app.debugDescription)
            snap("reply-input-failure")
        }
        XCTAssertEqual(entry, .completed, "One typing action must populate the exact reply draft")
        let send = app.buttons["lane-send"]
        let readyToSend = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            send.exists && send.isEnabled && send.isHittable
        }, object: nil)
        let readiness = XCTWaiter.wait(for: [readyToSend], timeout: 5)
        if readiness != .completed {
            print("REPLY SEND NOT READY", app.debugDescription)
            snap("reply-send-readiness-failure")
        }
        XCTAssertEqual(readiness, .completed, "Send must become enabled for the entered draft")
        XCTAssertEqual(input.value as? String, "answer in thread")
        send.tap()

        // Check submission independently of the lazy transcript's viewport.
        let cleared = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == true AND value != %@", "answer in thread"), object: input)
        let bannerGone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: cancel)
        let keyboardGone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: keyboard)
        let submission = XCTWaiter.wait(for: [cleared, bannerGone, keyboardGone], timeout: 8)
        if submission != .completed { print("REPLY SUBMISSION DEBUG", app.debugDescription); snap("reply-submission-failure") }
        XCTAssertEqual(submission, .completed, "One tap must clear the draft and reply target, then the accepted receipt must dismiss the keyboard")
        XCTAssertFalse(app.staticTexts["Sending…"].exists)

        func verifyNestedReply() {
            let children = app.descendants(matching: .any).matching(identifier: "lane-thread-child")
            let answer = children.containing(.staticText, identifier: "answer in thread").firstMatch
            let viewport = app.scrollViews.firstMatch
            XCTAssertTrue(viewport.exists)
            // A reply is inserted below its parent, not necessarily at the live tail.
            // Search the bounded synthetic transcript only after acceptance.
            for _ in 0..<3 where !answer.exists { viewport.swipeDown() }
            for _ in 0..<3 where !answer.exists { viewport.swipeUp() }
            if !answer.waitForExistence(timeout: 5) {
                print("REPLY VIEWPORT DEBUG", app.debugDescription)
                snap("reply-nested-row-failure")
            }
            XCTAssertTrue(answer.exists, "The sent text must belong to a nested child")
            XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label == %@", "answer in thread")).count, 1)
            XCTAssertEqual(children.count, 2)
            XCTAssertTrue(parent.staticTexts["2 replies in thread"].exists, "Both replies must belong to the selected parent")
        }

        verifyNestedReply()
        snap("reply-sent-in-thread")
        func waitForRecipient(_ name: String) {
            let label = app.staticTexts.matching(NSPredicate(format: "identifier == %@ AND label == %@", "lane-recipient", name)).firstMatch
            XCTAssertTrue(label.waitForExistence(timeout: 8), "The selected recipient must actually change")
        }
        chooseLane(app, "Mac orchestrator")
        waitForRecipient("Mac orchestrator")
        XCTAssertTrue(app.descendants(matching: .any)["lane-empty-thread"].firstMatch.waitForExistence(timeout: 8),
                      "The other recipient's conversation must be empty")
        XCTAssertFalse(app.staticTexts["answer in thread"].exists, "association stays on its lane")
        snap("reply-isolated-from-other-lane")
        chooseLane(app, "Instinct")
        waitForRecipient("Instinct")
        verifyNestedReply()
    }

    func testOwnerReplyAssociationSurvivesLocalRelaunch() {
        let app = fixtureApp("populated", lanes: true, extraEnv: ["MAIRON_UI_FIXTURE_REPLY_THREAD": "1", "MAIRON_UI_FIXTURE_SEND": "accept",
                                                                  "MAIRON_UI_FIXTURE_SESSION": UUID().uuidString.lowercased()])
        openTab(app, "Chat")
        let reply = app.buttons["reply-incoming"].firstMatch
        XCTAssertTrue(reply.waitForExistence(timeout: 8))
        reply.tap()
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        input.typeText("answer in thread")
        app.buttons["lane-send"].tap()
        XCTAssertTrue(app.staticTexts["answer in thread"].waitForExistence(timeout: 5))
        XCTAssertEqual(app.descendants(matching: .any).matching(identifier: "lane-thread-child").count, 2)
        app.terminate()
        app.launch()
        openTab(app, "Chat")
        XCTAssertTrue(app.staticTexts["answer in thread"].waitForExistence(timeout: 10),
                      "owner reply survives relaunch")
        XCTAssertEqual(app.descendants(matching: .any).matching(identifier: "lane-thread-child").count, 2,
                       "owner reply stays nested under its original after reopening the same local store")
    }

    func testDuplicateLocalReplyIDLeavesBothParentsAndReplyFlat() {
        let app = fixtureApp("populated", lanes: true, extraEnv: ["MAIRON_UI_FIXTURE_REPLY_THREAD": "1",
                                                                  "MAIRON_UI_FIXTURE_DUPLICATE_PARENT": "1"])
        openTab(app, "Chat")
        let first = app.staticTexts["Parent question"].firstMatch
        let second = app.staticTexts["Unrelated later message"].firstMatch
        let reply = app.staticTexts["Child follow-up"].firstMatch
        XCTAssertTrue(reply.waitForExistence(timeout: 10))
        XCTAssertTrue(first.exists)
        XCTAssertTrue(second.exists)
        XCTAssertLessThan(first.frame.minY, second.frame.minY)
        XCTAssertLessThan(second.frame.minY, reply.frame.minY)
        XCTAssertFalse(app.descendants(matching: .any)["lane-thread-child"].firstMatch.exists)
        XCTAssertFalse(app.buttons["reply-incoming"].firstMatch.exists)
    }

    func testReplyShowsTrackedCaption() {
        let app = fixtureApp("populated", lanes: true, thread: true)
        openTab(app, "Chat")
        let caption = app.descendants(matching: .any)["thread-track-fx-answer"].firstMatch
        XCTAssertTrue(caption.waitForExistence(timeout: 10))
        XCTAssertEqual(caption.label, "Tracked bd-abc1")
        let captions = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "Tracked "))
        XCTAssertEqual(captions.count, 1, "only the tracked Instinct answer has a caption")
    }

    func testHistoricalMessagesStayFlatInTransportOrder() {
        let app = fixtureApp("populated", lanes: true, thread: true)
        openTab(app, "Chat")
        let question = app.staticTexts["Question sent by Mairon"].firstMatch
        let between = app.staticTexts["Between note typed in Messages"].firstMatch
        let answer = app.staticTexts["Answer from Instinct"].firstMatch
        XCTAssertTrue(question.waitForExistence(timeout: 10))
        XCTAssertTrue(between.exists)
        XCTAssertTrue(answer.exists)
        XCTAssertLessThan(question.frame.minY, between.frame.minY)
        XCTAssertLessThan(between.frame.minY, answer.frame.minY)
        XCTAssertFalse(app.staticTexts["1 reply in thread"].exists)
    }

    func testOutgoingBubbleSurvivesRelayRefreshAndRelaunch() {
        checkOutgoingBubble(mixed: false)
    }

    func testMixedOutgoingBubbleIsNotDuplicatedWhenOnlyRelayTextIsPresent() {
        checkOutgoingBubble(mixed: true)
    }

    func testUncorrelatedRetractionRemovesMixedOutgoingBubbleAcrossRelaunch() {
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
        app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
        app.launchEnvironment["MAIRON_UI_OUTGOING_REGRESSION"] = UUID().uuidString.lowercased() + "-retract-mixed"
        app.launch()
        openTab(app, "Chat")
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        let step = app.buttons["outgoing-fixture-step"]
        let text = "Disposable outgoing visibility fixture"
        let bubbles = app.staticTexts.matching(NSPredicate(format: "label == %@", text))
        guard input.waitForExistence(timeout: 10), step.waitForExistence(timeout: 5) else {
            XCTFail("Fixture Chat did not open"); return
        }
        input.tap()
        input.typeText(text)
        app.buttons["lane-send"].tap()
        XCTAssertTrue(bubbles.firstMatch.waitForExistence(timeout: 5))
        step.tap()
        step.tap()
        XCTAssertEqual(bubbles.count, 1, "incomplete matching row leaves local attachment bubble")
        step.tap()
        XCTAssertEqual(step.label, "Fixture stage 3 · sends 1")
        XCTAssertEqual(bubbles.count, 0, "same-GUID retraction removes local fallback")
        XCTAssertFalse(app.staticTexts["Sent · awaiting reply"].exists, "unsent row must not claim it is awaiting reply")
        snap("uncorrelated-retraction")
        app.terminate()
        app.launch()
        openTab(app, "Chat")
        XCTAssertTrue(step.waitForExistence(timeout: 5))
        XCTAssertEqual(step.label, "Fixture stage 3 · sends 1")
        XCTAssertEqual(bubbles.count, 0, "relaunch cannot resurrect unsent text")
        XCTAssertFalse(app.staticTexts["Sent · awaiting reply"].exists, "unsent row must not claim it is awaiting reply")
        snap("uncorrelated-retraction-relaunch")
    }

    func testCorrelatedPendingRetractionDoesNotShowSentFooter() {
        checkCorrelatedLedgerRetraction(state: "pending", forbidden: "Accepted · awaiting reply")
    }

    func testCorrelatedUncertainRetractionDoesNotShowDeliveryUncertain() {
        checkCorrelatedLedgerRetraction(state: "uncertain", forbidden: "Delivery uncertain")
    }

    private func checkCorrelatedLedgerRetraction(state: String, forbidden: String) {
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
        app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
        app.launchEnvironment["MAIRON_UI_OUTGOING_REGRESSION"] = UUID().uuidString.lowercased() + "-ledger-\(state)-mixed"
        app.launch()
        openTab(app, "Chat")
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        let step = app.buttons["outgoing-fixture-step"]
        let body = app.staticTexts.matching(NSPredicate(format: "label == %@", "Disposable outgoing visibility fixture"))
        guard input.waitForExistence(timeout: 10), step.waitForExistence(timeout: 5) else {
            XCTFail("Fixture Chat did not open"); return
        }
        input.tap()
        input.typeText("Disposable outgoing visibility fixture")
        app.buttons["lane-send"].tap()
        XCTAssertTrue(body.firstMatch.waitForExistence(timeout: 5))
        step.tap()
        step.tap()
        step.tap()
        XCTAssertEqual(step.label, "Fixture stage 3 · sends 1")
        XCTAssertTrue(app.staticTexts["thread-retracted-fx-registered-outbound"].exists, "correlated tombstone is shown")
        XCTAssertEqual(body.count, 0, "unsent body stays hidden")
        snap("correlated-\(state)-tombstone")
        XCTAssertEqual(app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", forbidden)).count, 0,
                       "correlated tombstone has no \(state) delivery footer")
    }

    func testFailedTurnShowsNotDeliveredAndTombstoneStaysQuiet() {
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
        app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
        app.launchEnvironment["MAIRON_UI_OUTGOING_REGRESSION"] = UUID().uuidString.lowercased() + "-ledger-failed-mixed"
        app.launch()
        openTab(app, "Chat")
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        let step = app.buttons["outgoing-fixture-step"]
        guard input.waitForExistence(timeout: 10), step.waitForExistence(timeout: 5) else {
            XCTFail("Fixture Chat did not open"); return
        }
        input.tap()
        input.typeText("Disposable outgoing visibility fixture")
        app.buttons["lane-send"].tap()
        var guardCount = 0
        while !step.label.hasPrefix("Fixture stage 2 ·") && guardCount < 5 {
            step.tap()
            guardCount += 1
        }
        XCTAssertTrue(step.label.hasPrefix("Fixture stage 2 · sends 1"),
                      "reached visible fixture stage, got \(step.label)")
        XCTAssertTrue(app.staticTexts["thread-item-fx-relay-failed"].waitForExistence(timeout: 5)
                      || app.descendants(matching: .any)["thread-item-fx-relay-failed"].waitForExistence(timeout: 2),
                      "relay failed fixture row is visible")
        XCTAssertTrue(app.staticTexts["Not delivered"].waitForExistence(timeout: 5),
                      "a failed turn must say it was not delivered")
        step.tap()
        XCTAssertTrue(step.label.hasPrefix("Fixture stage 3 ·"), "reached tombstone stage, got \(step.label)")
        XCTAssertTrue(app.staticTexts["thread-retracted-fx-registered-outbound"].exists,
                      "correlated tombstone is shown")
        let tombstoneRow = app.descendants(matching: .any)["thread-item-fx-registered-outbound"]
        XCTAssertFalse(tombstoneRow.staticTexts["Not delivered"].exists,
                       "tombstone carries no failure footer")
        XCTAssertEqual(tombstoneRow.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "awaiting reply")).count, 0,
                       "tombstone carries no pending footer")
        XCTAssertTrue(app.staticTexts["Not delivered"].exists,
                      "the unaffected failed row keeps its honest label")
    }

    func testStaleLocalWaitingRowShowsItsAge() {
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
        app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
        app.launchEnvironment["MAIRON_UI_FIXTURE_REPLY_THREAD"] = "1"
        app.launch()
        openTab(app, "Chat")
        XCTAssertTrue(app.staticTexts["Child follow-up"].waitForExistence(timeout: 10),
                      "fixture local waiting row is visible")
        let aged = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "no reply yet"))
        XCTAssertTrue(aged.firstMatch.waitForExistence(timeout: 5),
                      "a stale local waiting row shows its age")
        XCTAssertFalse(app.staticTexts["Sent"].exists,
                       "a stale local waiting row is not labeled a bare Sent")
    }

    func testStalePendingTurnShowsItsAge() {
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
        app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
        app.launchEnvironment["MAIRON_UI_OUTGOING_REGRESSION"] = UUID().uuidString.lowercased() + "-ledger-age-mixed"
        app.launch()
        openTab(app, "Chat")
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        let step = app.buttons["outgoing-fixture-step"]
        guard input.waitForExistence(timeout: 10), step.waitForExistence(timeout: 5) else {
            XCTFail("Fixture Chat did not open"); return
        }
        input.tap()
        input.typeText("Disposable outgoing visibility fixture")
        app.buttons["lane-send"].tap()
        var taps = 0
        while !step.label.hasPrefix("Fixture stage 2 ·") && taps < 5 {
            step.tap()
            taps += 1
        }
        XCTAssertTrue(step.label.hasPrefix("Fixture stage 2 · sends 1"),
                      "reached visible fixture stage, got \(step.label)")
        XCTAssertTrue(app.descendants(matching: .any)["thread-item-fx-relay-aged"].waitForExistence(timeout: 5),
                      "relay aged fixture row is visible")
        let aged = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "no reply yet"))
        XCTAssertTrue(aged.firstMatch.waitForExistence(timeout: 5),
                      "an old pending turn shows its age instead of implying delivery")
    }

    func testCanonicalReplyDoesNotDuplicateReplyInMixedLocalFallback() {
        checkIndependentReplyVisibility(retainsAfterRetraction: false)
    }

    func testRetractionKeepsCachedReplyAndMediaUntilCanonicalAnswer() {
        checkIndependentReplyVisibility(retainsAfterRetraction: true)
    }

    private func checkIndependentReplyVisibility(retainsAfterRetraction: Bool) {
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
        app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
        app.launchEnvironment["MAIRON_UI_OUTGOING_REGRESSION"] = UUID().uuidString.lowercased()
            + (retainsAfterRetraction ? "-retain-reply-mixed" : "-dupe-reply-mixed")
        app.launch()
        openTab(app, "Chat")
        let step = app.buttons["outgoing-fixture-step"]
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        let reply = app.staticTexts.matching(NSPredicate(format: "label == %@", "Disposable reply"))
        let oldText = app.staticTexts.matching(NSPredicate(format: "label == %@", "Disposable outgoing visibility fixture"))
        let localMedia = app.staticTexts.matching(NSPredicate(format: "label == %@", "Fixture Reply Attachment"))
        guard input.waitForExistence(timeout: 10), step.waitForExistence(timeout: 5) else {
            XCTFail("Fixture Chat did not open"); return
        }
        input.tap()
        input.typeText("Disposable outgoing visibility fixture")
        app.buttons["lane-send"].tap()
        step.tap()
        XCTAssertEqual(reply.count, 1, "cached reply first")
        XCTAssertEqual(localMedia.count, 1, "cached reply owns its attachment metadata")
        snap("reply-01-local-fallback")
        step.tap()
        XCTAssertEqual(step.label, "Fixture stage 2 · sends 1")
        if retainsAfterRetraction {
            XCTAssertEqual(oldText.count, 0, "unsent content and its old quote are both hidden")
            XCTAssertEqual(reply.count, 1, "outgoing unsend cannot remove the cached incoming reply")
            XCTAssertEqual(localMedia.count, 1, "outgoing unsend keeps cached incoming reply media")
            snap("reply-02-after-tombstone")
            app.terminate()
            app.launch()
            openTab(app, "Chat")
            XCTAssertTrue(step.waitForExistence(timeout: 5))
            XCTAssertEqual(oldText.count, 0, "relaunch cannot restore a quote of unsent text")
            XCTAssertEqual(reply.count, 1, "cached incoming reply survives relaunch")
            XCTAssertEqual(localMedia.count, 1, "cached incoming reply media survives relaunch")
            snap("reply-03-relaunch")
            step.tap()
            XCTAssertEqual(reply.count, 1, "canonical incoming answer replaces the fallback exactly once")
            XCTAssertEqual(localMedia.count, 0, "canonical replacement removes cached media duplicate")
            XCTAssertEqual(oldText.count, 0, "canonical answer does not restore unsent content")
            XCTAssertEqual(step.label, "Fixture stage 3 · sends 1")
            snap("reply-04-canonical-only")
        } else {
            XCTAssertEqual(reply.count, 1, "canonical incoming reply must not duplicate the local one")
            XCTAssertEqual(localMedia.count, 0, "complete canonical reply supersedes local reply attachment")
            XCTAssertGreaterThan(oldText.count, 0, "outgoing attachment fallback stays independently visible")
            let outgoingFile = app.staticTexts["fixture.txt"]
            XCTAssertTrue(outgoingFile.exists, "outgoing local file remains visible")
            XCTAssertLessThan(outgoingFile.frame.midY, reply.firstMatch.frame.midY,
                              "the outgoing message must precede its canonical answer")
            snap("reply-02-no-duplicate")
        }
    }

    private func checkOutgoingBubble(mixed: Bool) {
        continueAfterFailure = true
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
        app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
        app.launchEnvironment["MAIRON_UI_OUTGOING_REGRESSION"] = UUID().uuidString.lowercased() + (mixed ? "-mixed" : "")
        app.launch()
        openTab(app, "Chat")
        let input = app.descendants(matching: .any)["lane-composer"].firstMatch
        let step = app.buttons["outgoing-fixture-step"]
        let text = "Disposable outgoing visibility fixture"
        let priorIncoming = app.staticTexts.matching(NSPredicate(format: "label == %@", "Disposable incoming before reset"))
        let resumedIncoming = app.staticTexts.matching(NSPredicate(format: "label == %@", "Disposable incoming after resume"))
        let bubbles = app.staticTexts.matching(NSPredicate(format: "label == %@", text))
        guard input.waitForExistence(timeout: 10), step.waitForExistence(timeout: 5) else {
            XCTFail("Fixture Chat did not open"); return
        }
        input.tap()
        input.typeText(text)
        app.buttons["lane-send"].tap()
        func check(_ label: String, _ stage: Int) {
            XCTAssertEqual(step.label, "Fixture stage \(stage) · sends 1", "no resend: \(label)")
            snap("outgoing-\(label)")
            XCTAssertEqual(bubbles.count, 1, "one visible outgoing bubble: \(label)")
            if stage >= 3 { XCTAssertEqual(priorIncoming.count, 1, "same-chat incoming history survives: \(label)") }
            if stage == 5 { XCTAssertEqual(resumedIncoming.count, 1, "new incoming on resume appears exactly once") }
        }
        XCTAssertTrue(bubbles.firstMatch.waitForExistence(timeout: 5), "optimistic row before refresh")
        check("01-ack", 0)
        step.tap()
        check("02-empty-stale", 1)
        step.tap()
        check("03-matching-uuid-blank", 2)
        XCTAssertFalse(app.staticTexts["Sent · awaiting reply"].exists, "blank relay row does not duplicate delivery status")
        step.tap()
        check("04-canonical-and-answer", 3)
        step.tap()
        check("05-same-epoch-reset-empty", 4)
        app.terminate()
        app.launch()
        openTab(app, "Chat")
        XCTAssertTrue(step.waitForExistence(timeout: 5))
        check("06-relaunch-before-rehydrate", 4)
        step.tap()
        check("07-rehydrated-no-duplicate", 5)
        step.tap()
        check("08-delayed-incomplete-canonical-row", 6)
        app.terminate()
        app.launch()
        openTab(app, "Chat")
        XCTAssertTrue(step.waitForExistence(timeout: 5))
        check("09-relaunch-after-delayed-incomplete-canonical-row", 6)
    }
}

extension ConversationUITests {
    func testAppHistoryReopen() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
        app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
        app.launchEnvironment["MAIRON_UI_SAVED_HISTORY"] = UUID().uuidString
        func openSaved() {
            app.launch()
            app.tabBars.buttons["Chat"].tap()
            let picker = app.segmentedControls["saved-history-view-picker"]
            XCTAssertTrue(picker.waitForExistence(timeout: 9))
            picker.buttons["Mairon"].tap()
        }
        openSaved()
        XCTAssertTrue(app.staticTexts["Saved synthetic nested child"].waitForExistence(timeout: 6))
        XCTAssertTrue(app.staticTexts["Reply to answer"].exists)
        snap("saved-history-before-removal")
        app.buttons["Remove message: Saved synthetic parent"].tap()
        app.buttons["Cancel"].tap()
        XCTAssertTrue(app.staticTexts["Saved synthetic parent"].exists)
        app.buttons["Remove message: Saved synthetic parent"].tap()
        app.buttons["Remove from Mairon"].tap()
        XCTAssertTrue(app.staticTexts["Message removed"].waitForExistence(timeout: 6))
        XCTAssertFalse(app.staticTexts["Saved synthetic parent"].exists)
        XCTAssertFalse(app.staticTexts["Saved synthetic answer"].exists)
        XCTAssertTrue(app.staticTexts["Saved synthetic nested child"].exists)
        let screenshot = XCTAttachment(screenshot: app.screenshot())
        screenshot.name = "Saved Mairon after removal"
        screenshot.lifetime = .keepAlways
        add(screenshot)
        app.terminate()
        openSaved()
        XCTAssertTrue(app.staticTexts["Message removed"].waitForExistence(timeout: 6))
        XCTAssertTrue(app.staticTexts["Saved synthetic nested child"].exists)
        XCTAssertFalse(app.staticTexts["Saved synthetic parent"].exists)
    }

    func testIPhoneKeyboardDismissesOnlyAfterSuccessfulChatSend() {
        for accepted in [true, false] {
            let app = XCUIApplication()
            app.launchEnvironment["MAIRON_UI_FIXTURE_STATE"] = "populated"
            app.launchEnvironment["MAIRON_UI_FIXTURE_LANES"] = "1"
            app.launchEnvironment["MAIRON_UI_KEYBOARD_OUTCOME"] = accepted ? "accepted" : "not-sent"
            app.launchEnvironment["MAIRON_UI_FIXTURE_SESSION"] = UUID().uuidString
            app.launch()
            XCTAssertTrue(app.tabBars.firstMatch.waitForExistence(timeout: 15))
            openTab(app, "Chat")
            let input = app.descendants(matching: .any)["lane-composer"].firstMatch
            let message = accepted ? "Synthetic successful keyboard send" : "Synthetic unsent draft"
            XCTAssertTrue(input.waitForExistence(timeout: 8))
            input.tap(); input.typeText(message)
            let keyboard = app.keyboards.firstMatch
            XCTAssertTrue(keyboard.waitForExistence(timeout: 7))
            app.buttons["lane-send"].tap()
            if accepted {
                XCTAssertTrue(app.staticTexts[message].waitForExistence(timeout: 7))
                let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: keyboard)
                XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: 5), .completed)
            } else {
                XCTAssertTrue(app.staticTexts["Fixture: Nothing was sent."].waitForExistence(timeout: 7))
                XCTAssertTrue(keyboard.exists)
                XCTAssertEqual(input.value as? String, message)
                XCTAssertFalse(app.staticTexts[message].exists)
            }
            app.terminate()
        }
    }
}

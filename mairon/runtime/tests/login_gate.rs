#[cfg(target_os = "macos")]
#[test]
fn incomplete_production_login_command_exits_without_listener() {
    let output = std::process::Command::new(env!("CARGO_BIN_EXE_mairon"))
        .arg("chat-relay-service")
        .output()
        .expect("native relay entrypoint");
    assert_eq!(output.status.code(), Some(1));
    let gate: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(gate["listener"], "not_started");
    assert_eq!(gate["reason"], "wire_parity_incomplete");
    assert!(!gate["missing"].as_array().unwrap().is_empty());
    assert!(output.stderr.is_empty());
}

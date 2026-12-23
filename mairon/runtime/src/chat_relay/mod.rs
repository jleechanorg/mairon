mod app_history;
mod app_parent;
mod automation;
mod chat_upload;
mod destinations;
mod dot_lane;
mod dot_reply;
mod external_caps;
mod external_read;
mod external_send;
mod external_status;
mod history;
mod http;
mod https_lane;
mod imsg_contract;
mod imsg_process;
mod lane_cache;
mod ledger;
mod lifecycle;
mod login;
mod messages;
mod native_history;
mod native_media;
mod native_projection;
mod native_send;
mod native_status;
mod production;
mod reconciliation;
mod reply_assets;
mod review_cards;
mod review_links;
mod review_delivery;
#[cfg(target_os = "macos")]
mod review_github;
mod review_state;
mod send_receipt;
mod staged_service;
mod status;
mod status_wait;
mod thread_assets;
mod thread_codec;
mod verification;
mod wire;

#[cfg(test)]
mod tests;

#[cfg(target_os = "macos")]
pub(crate) fn verify_current_profile(state: &std::path::Path) -> Result<i32, String> {
    let login = login::LoginProfile::current().map_err(|_| "The login home is unavailable")?;
    let (code, payload) = verification::profile_readiness(state, &login.database);
    println!("{payload}");
    Ok(if code == 200 { 0 } else { 1 })
}

/// Run only an explicitly marked fixture. No live profile, listener port or write adapter.
#[cfg(target_os = "macos")]
pub(crate) fn serve_isolated_replay(state: &std::path::Path) -> Result<i32, String> {
    let relay = staged_service::StagedService::prepare(state)?;
    run_bounded_relay(relay, "isolated-replay")
}

/// Static packaging input, independent of the login home, state and TCC.
#[cfg(target_os = "macos")]
pub(crate) fn print_login_service_plan() -> i32 {
    let missing = production::require().err().unwrap_or_default();
    println!(
        "{}",
        serde_json::json!({"contract":"mairon-macos-login-relay-v1","ready":missing.is_empty(),"missing":missing,"listener":"not_started"})
    );
    0
}

/// A login-job command, not a developer shortcut. Refuse before opening the
/// account profile while the complete wire and deployment gates are open.
#[cfg(target_os = "macos")]
pub(crate) fn serve_login() -> Result<i32, String> {
    let permit = match production::require() {
        Ok(permit) => permit,
        Err(missing) => {
            println!(
                "{}",
                serde_json::json!({"listener":"not_started","reason":"wire_parity_incomplete","missing":missing})
            );
            return Ok(1);
        }
    };
    let login = login::LoginProfile::current().map_err(|_| "The login home is unavailable")?;
    let relay = staged_service::StagedService::prepare_login(permit, login)?;
    run_bounded_relay(relay, "login-service")
}

#[cfg(target_os = "macos")]
fn run_bounded_relay(
    relay: staged_service::StagedService,
    mode: &'static str,
) -> Result<i32, String> {
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .max_blocking_threads(8)
        .build()
        .map_err(|_| "relay runtime unavailable")?;
    runtime.block_on(async {
        use tokio::signal::unix::{signal, SignalKind};
        let mut term = signal(SignalKind::terminate()).map_err(|_| "signal registration failed")?;
        let mut interrupt =
            signal(SignalKind::interrupt()).map_err(|_| "signal registration failed")?;
        relay
            .serve(
                |address| {
                    println!(
                        "{}",
                        serde_json::json!({"mode":mode,"listener":address.to_string()})
                    )
                },
                async {
                    tokio::select! { _ = term.recv() => {}, _ = interrupt.recv() => {}, }
                },
            )
            .await
    })?;
    Ok(0)
}

#[cfg(target_os = "macos")]
pub(crate) fn verify_automation() -> Result<i32, String> {
    automation::probe_in_responsible_process()
}

#[cfg(target_os = "macos")]
pub(crate) fn verify_login_profile() -> Result<i32, String> {
    let login = login::LoginProfile::current().map_err(|_| "The login home is unavailable")?;
    if let Err(problem) = login.existing() {
        let state = if problem == login::Error::Registry {
            "destination_configuration_invalid"
        } else {
            "existing_pairing_unavailable"
        };
        println!(
            "{}",
            serde_json::json!({"listener":"not_started","messages":state})
        );
        return Ok(1);
    }
    let (status, mut payload) = verification::profile_readiness(&login.state, &login.database);
    payload["expected_loopback_port"] = serde_json::json!(login::LOOPBACK_PORT);
    payload["expected_private_serve_port"] = serde_json::json!(login::PRIVATE_SERVE_PORT);
    println!("{payload}");
    Ok(i32::from(status != 200))
}

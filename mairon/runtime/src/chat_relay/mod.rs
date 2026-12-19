mod app_history;
mod app_parent;
mod automation;
mod destinations;
mod dot_lane;
mod dot_reply;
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
mod native_media;
mod native_send;
mod native_status;
mod reconciliation;
mod send_receipt;
mod staged_service;
mod status;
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
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .max_blocking_threads(8)
        .build()
        .map_err(|_| "isolated replay runtime unavailable")?;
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
                        serde_json::json!({"mode":"isolated-replay","listener":address.to_string()})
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

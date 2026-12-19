mod app_history;
mod destinations;
mod dot_lane;
mod history;
mod http;
mod https_lane;
mod imsg_contract;
mod imsg_process;
mod lane_cache;
mod ledger;
mod lifecycle;
mod messages;
mod reconciliation;
mod send_receipt;
mod status;
mod thread_codec;
mod verification;
mod wire;

#[cfg(test)]
mod tests;

#[cfg(target_os = "macos")]
pub(crate) fn verify_current_profile(state: &std::path::Path) -> Result<i32, String> {
    let home = std::env::home_dir()
        .filter(|p| p.is_absolute())
        .ok_or("The login home is unavailable")?;
    let db = home.join("Library/Messages/chat.db");
    let (code, payload) = verification::profile_readiness(state, &db);
    println!("{payload}");
    Ok(if code == 200 { 0 } else { 1 })
}

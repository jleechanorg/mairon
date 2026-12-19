use serde_json::Value;
use std::{future::Future, time::Duration};
use tokio::{
    sync::watch,
    time::{self, Instant},
};

const ROW_POLL: Duration = Duration::from_millis(240);
const MIN_CHANGE_GAP: Duration = Duration::from_millis(35);

/// Wake on a committed receipt without waiting for the periodic native read.
/// A short physical row recheck also covers replies which have not been seen
/// by the idle background watcher. The HTTP waiter never dispatches a send.
pub(crate) async fn poll<F, R>(
    budget: Duration,
    mut changes: watch::Receiver<u64>,
    mut check: F,
) -> (u16, Value)
where
    F: FnMut() -> R,
    R: Future<Output = (u16, Value)>,
{
    let deadline = Instant::now() + budget;
    let mut last = None;
    loop {
        let _ = *changes.borrow_and_update();
        let started = Instant::now();
        let response = if let Some(previous) = last.take() {
            match time::timeout_at(deadline, check()).await {
                Ok(next) => next,
                Err(_) => return previous,
            }
        } else {
            check().await
        };
        if response.0 != 200
            || !matches!(response.1["state"].as_str(), Some("pending" | "uncertain"))
            || Instant::now() >= deadline
        {
            return response;
        }
        last = Some(response);
        tokio::select! {
            biased;
            _=time::sleep_until(deadline)=>return last.take().unwrap(),
            result=changes.changed()=>{
                // Bound churn from traffic on entirely unrelated turns.
                if result.is_err(){time::sleep(ROW_POLL).await;}
                else {time::sleep_until((started+MIN_CHANGE_GAP).min(deadline)).await;}
            },
            _=time::sleep(ROW_POLL)=>{},
        }
        if Instant::now() >= deadline {
            return last.take().unwrap();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::{
        future::ready,
        sync::atomic::{AtomicBool, Ordering},
    };
    #[tokio::test(start_paused = true)]
    async fn a_durable_notification_wakes_without_waiting_for_row_poll() {
        let (tx, rx) = watch::channel(0_u64);
        let adopted = AtomicBool::new(false);
        let start = Instant::now();
        let receive = poll(Duration::from_secs(1), rx, || {
            ready((
                200,
                json!({"state":if adopted.load(Ordering::SeqCst){"replied"}else{"pending"}}),
            ))
        });
        let signal = async {
            time::sleep(Duration::from_millis(80)).await;
            adopted.store(true, Ordering::SeqCst);
            tx.send_modify(|n| *n += 1);
        };
        let ((code, item), ()) = tokio::join!(receive, signal);
        assert_eq!((code, item["state"].as_str()), (200, Some("replied")));
        assert_eq!(start.elapsed(), Duration::from_millis(80));
    }
}

use super::{
    http::Routes,
    lifecycle::{Owner, Profile},
    native_media, wire,
};
use http_body_util::{BodyExt, Full};
use hyper::{
    body::{Body, Bytes, Incoming},
    header::{AUTHORIZATION, CACHE_CONTROL, CONTENT_TYPE},
    server::conn::http1,
    service::service_fn,
    Request, Response, StatusCode,
};
use hyper_util::rt::{TokioIo, TokioTimer};
use serde_json::{json, Value};
use std::{
    convert::Infallible,
    future::Future,
    net::{Ipv4Addr, SocketAddr, TcpListener},
    path::{Path, PathBuf},
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::{
    sync::{OwnedSemaphorePermit, Semaphore},
    task::JoinSet,
    time::timeout,
};

const MARKER: &[u8] = b"mairon-isolated-relay-replay-v1\n";
const MAX_CONNECTIONS: usize = 8;
const MAX_MEDIA_READS: usize = 2;
const MAX_LONG_POLLS: usize = 4;
const MAX_STATUS_POLLS: usize = 4;
const HEAD_TIMEOUT: Duration = Duration::from_secs(2);
const BODY_TIMEOUT: Duration = Duration::from_secs(2);
const UPLOAD_BODY_TIMEOUT: Duration = Duration::from_secs(15);
const CONNECTION_TIMEOUT: Duration = Duration::from_secs(6);
#[cfg(target_os = "macos")]
const LOGIN_CONNECTION_TIMEOUT: Duration = Duration::from_secs(125);
// Keep the isolated replay deliberately read-only and small. Login requests
// may cross this threshold only under the single large-body permit.
const READ_ONLY_LIMIT: usize = 64 * 1024;

#[derive(Clone)]
enum Context {
    Isolated(Arc<PathBuf>, bool),
    #[cfg(test)]
    NativeSendProof {
        database: Arc<PathBuf>,
        program: Arc<PathBuf>,
    },
    #[cfg(target_os = "macos")]
    Login(Arc<super::login::LoginProfile>),
}

impl Context {
    fn database(&self) -> &Path {
        match self {
            Self::Isolated(path, _) => path,
            #[cfg(test)]
            Self::NativeSendProof { database, .. } => database,
            #[cfg(target_os = "macos")]
            Self::Login(login) => &login.database,
        }
    }

    fn home(&self) -> Option<&Path> {
        match self {
            Self::Isolated(path, _) => path.parent(),
            #[cfg(test)]
            Self::NativeSendProof { database, .. } => database.parent(),
            #[cfg(target_os = "macos")]
            Self::Login(login) => Some(&login.home),
        }
    }

    fn scans_replies(&self) -> bool {
        match self {
            Self::Isolated(..) => false,
            #[cfg(test)]
            Self::NativeSendProof { .. } => false,
            #[cfg(target_os = "macos")]
            Self::Login(_) => true,
        }
    }

    fn native_status_enabled(&self) -> bool {
        match self {
            Self::Isolated(_, explicitly_testing_native_status) => {
                *explicitly_testing_native_status
            }
            #[cfg(test)]
            Self::NativeSendProof { .. } => true,
            #[cfg(target_os = "macos")]
            Self::Login(_) => true,
        }
    }

    fn thread_wait_limit(&self) -> u64 {
        match self {
            Self::Isolated(..) => 1500,
            #[cfg(test)]
            Self::NativeSendProof { .. } => 1500,
            #[cfg(target_os = "macos")]
            Self::Login(_) => 10_000,
        }
    }

    fn timeout(&self) -> Duration {
        match self {
            Self::Isolated(..) => CONNECTION_TIMEOUT,
            #[cfg(test)]
            Self::NativeSendProof { .. } => CONNECTION_TIMEOUT,
            #[cfg(target_os = "macos")]
            Self::Login(_) => LOGIN_CONNECTION_TIMEOUT,
        }
    }

    #[cfg(any(target_os = "macos", test))]
    fn native_send_paths(&self) -> Option<(&Path, &Path, &Path)> {
        match self {
            Self::Isolated(..) => None,
            #[cfg(test)]
            Self::NativeSendProof { database, program } => {
                Some((database, database.parent()?, program))
            }
            #[cfg(target_os = "macos")]
            Self::Login(login) => Some((
                &login.database,
                &login.state,
                super::native_send::installed_program(),
            )),
        }
    }
}

pub(crate) struct StagedService {
    listener: TcpListener,
    routes: Arc<Routes>,
    context: Context,
}

impl StagedService {
    pub(crate) fn prepare(state: &Path) -> Result<Self, &'static str> {
        if !state.is_absolute()
            || !state
                .file_name()
                .and_then(|s| s.to_str())
                .is_some_and(|s| s.starts_with("mairon-relay-fixture-"))
        {
            return Err("isolated replay profile required");
        }
        let preflight = Profile::open(state).map_err(|_| "isolated replay profile required")?;
        check_marker(&preflight)?;
        let owner = Owner::acquire(state).map_err(|_| "isolated replay profile unavailable")?;
        check_marker(owner.profile())?;
        let routes = Routes::from_owner(owner, state)
            .map_err(|_| "isolated replay configuration unavailable")?;
        // Never select the live port or consume live Messages.db from this command.
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))
            .map_err(|_| "loopback listener unavailable")?;
        if listener
            .local_addr()
            .map_err(|_| "loopback listener unavailable")?
            .port()
            == 18796
        {
            return Err("live relay port is reserved");
        }
        listener
            .set_nonblocking(true)
            .map_err(|_| "loopback listener unavailable")?;
        Ok(Self {
            listener,
            routes: Arc::new(routes),
            context: Context::Isolated(Arc::new(state.join("fixture-messages.sqlite")), false),
        })
    }

    /// No first-run provisioning, fallback state or listener address override.
    #[cfg(target_os = "macos")]
    pub(crate) fn prepare_login(
        _: super::production::WirePermit,
        login: super::login::LoginProfile,
    ) -> Result<Self, &'static str> {
        login
            .existing()
            .map_err(|_| "existing login profile unavailable")?;
        let readiness = super::verification::profile_readiness(&login.state, &login.database);
        if readiness.0 != 200 {
            return Err("login-context Messages access unavailable");
        }
        let owner = Owner::acquire(&login.state)
            .map_err(|_| "login relay already owned or state unavailable")?;
        let routes = Routes::from_owner(owner, &login.state)
            .map_err(|_| "login relay configuration unavailable")?;
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, super::login::LOOPBACK_PORT))
            .map_err(|_| "login relay listener occupied or unavailable")?;
        listener
            .set_nonblocking(true)
            .map_err(|_| "loopback listener unavailable")?;
        super::chat_upload::reap_orphans(&login.state, std::time::SystemTime::now());
        routes.refresh_instinct_presence(&login.database, || 0);
        Ok(Self {
            listener,
            routes: Arc::new(routes),
            context: Context::Login(Arc::new(login)),
        })
    }

    /// The listener and owner lease exist before the caller can claim readiness.
    /// Connections and blocking read workers are bounded and use no write adapter.
    pub(crate) async fn serve(
        self,
        ready: impl FnOnce(SocketAddr),
        stop: impl Future<Output = ()>,
    ) -> Result<(), &'static str> {
        let listener = tokio::net::TcpListener::from_std(self.listener)
            .map_err(|_| "loopback listener unavailable")?;
        let capacity = Arc::new(Semaphore::new(MAX_CONNECTIONS));
        let media_capacity = Arc::new(Semaphore::new(MAX_MEDIA_READS));
        let thread_capacity = Arc::new(Semaphore::new(MAX_LONG_POLLS));
        let status_capacity = Arc::new(Semaphore::new(MAX_STATUS_POLLS));
        let large_body_capacity = Arc::new(Semaphore::new(1));
        let mut workers = JoinSet::new();
        let mut reply_work = JoinSet::new();
        let mut external_work: JoinSet<()> = JoinSet::new();
        let mut scan = Some(super::native_status::Scan::default());
        let mut reply_tick = tokio::time::interval(Duration::from_secs(2));
        reply_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        let reply_scan_enabled = self.context.scans_replies();
        let connection_timeout = self.context.timeout();
        let started = Instant::now();
        let address = listener
            .local_addr()
            .map_err(|_| "loopback listener unavailable")?;
        ready(address);
        let mut stop = std::pin::pin!(stop);
        let result = loop {
            tokio::select! {
                biased;
                _ = &mut stop => break Ok(()),
                _ = workers.join_next(), if !workers.is_empty() => {},
                _ = external_work.join_next(), if !external_work.is_empty() => {},
                _ = self.routes.external_refresh_requested(), if reply_scan_enabled && external_work.is_empty()=>{
                    #[cfg(target_os="macos")]
                    if let Context::Login(login)=&self.context {
                        let routes=Arc::clone(&self.routes);
                        let login=Arc::clone(login);
                        external_work.spawn_blocking(move||routes.probe_external_presence(&login.home,||started.elapsed().as_secs()));
                    }
                }
                completed = reply_work.join_next(), if !reply_work.is_empty() => {
                    scan = Some(completed.and_then(Result::ok).unwrap_or_default());
                }
                _ = reply_tick.tick(), if reply_scan_enabled && scan.is_some() => {
                    #[cfg(target_os = "macos")]
                    if let Some(mut batch) = scan.take() {
                        let routes = Arc::clone(&self.routes);
                        let context = self.context.clone();
                        reply_work.spawn_blocking(move || {
                            routes.refresh_instinct_presence(context.database(),||started.elapsed().as_secs());
                            routes.scan_login_replies(&mut batch, context.database());
                            batch
                        });
                    }
                }
                accepted = listener.accept() => {
                    let Ok((socket, _)) = accepted else { break Err("loopback listener unavailable"); };
                    let Ok(permit) = Arc::clone(&capacity).try_acquire_owned() else { drop(socket); continue; };
                    let routes = Arc::clone(&self.routes);
                    let context = self.context.clone();
                    let media_capacity = Arc::clone(&media_capacity);
                    let thread_capacity = Arc::clone(&thread_capacity);
                    let status_capacity=Arc::clone(&status_capacity);
                    let large_body_capacity = Arc::clone(&large_body_capacity);
                    workers.spawn(async move {
                        let permit = Arc::new(permit);
                        let handler = service_fn(move |request| respond(request, Arc::clone(&routes), context.clone(), Arc::clone(&permit), Arc::clone(&media_capacity), Arc::clone(&thread_capacity),Arc::clone(&status_capacity), Arc::clone(&large_body_capacity), started));
                        let mut protocol = http1::Builder::new();
                        protocol.timer(TokioTimer::new()).header_read_timeout(HEAD_TIMEOUT).keep_alive(false).max_buf_size(16 * 1024);
                        let _ = timeout(connection_timeout, protocol.serve_connection(TokioIo::new(socket), handler)).await;
                    });
                }
            }
        };
        drop(listener);
        // Requests may already have reached the bounded local read pool. Drain
        // them before releasing this process's top-level ownership reference.
        let _ = timeout(connection_timeout, async {
            tokio::join!(
                async { while workers.join_next().await.is_some() {} },
                async { while reply_work.join_next().await.is_some() {} },
                async { while external_work.join_next().await.is_some() {} },
            );
        })
        .await;
        workers.abort_all();
        reply_work.abort_all();
        external_work.abort_all();
        result
    }
}

fn check_marker(profile: &Profile) -> Result<(), &'static str> {
    if profile
        .read_private_file(c"synthetic-fixture", MARKER.len())
        .ok()
        .flatten()
        .as_deref()
        == Some(MARKER)
    {
        Ok(())
    } else {
        Err("isolated replay profile required")
    }
}

async fn respond(
    req: Request<Incoming>,
    routes: Arc<Routes>,
    context: Context,
    permit: Arc<OwnedSemaphorePermit>,
    media_capacity: Arc<Semaphore>,
    thread_capacity: Arc<Semaphore>,
    status_capacity: Arc<Semaphore>,
    large_body_capacity: Arc<Semaphore>,
    started: Instant,
) -> Result<Response<Full<Bytes>>, Infallible> {
    let (parts, body) = req.into_parts();
    if parts.uri.scheme().is_some() || parts.uri.authority().is_some() {
        return Ok(reply(404, json!({"error":"not found"})));
    }
    let path = parts
        .uri
        .path_and_query()
        .map(|part| part.as_str())
        .unwrap_or("");
    let auth = parts.headers.get_all(AUTHORIZATION);
    let mut headers = auth.iter();
    let first = headers.next().and_then(|value| value.to_str().ok());
    let bearer = if headers.next().is_none() {
        first
    } else {
        None
    };
    let method = parts.method.as_str();
    let readiness = match wire::authorize(method, path, bearer, routes.bearer()) {
        Ok(value) => value,
        Err(wire::Rejection(code, reason)) => return Ok(reply(code, json!({"error":reason}))),
    };
    let login = context.scans_replies();
    let body_and_permit = if readiness {
        Ok((Vec::new(), None))
    } else {
        let time = if login {
            UPLOAD_BODY_TIMEOUT
        } else {
            BODY_TIMEOUT
        };
        timeout(time, collect(body, login.then_some(large_body_capacity)))
            .await
            .unwrap_or(Err(wire::Rejection(400, "invalid request")))
    };
    let (bytes, body_permit) = match body_and_permit {
        Ok(body) => body,
        Err(wire::Rejection(code, reason)) => return Ok(reply(code, json!({"error":reason}))),
    };
    // Hold the single large-body permit through parse and write or rejection;
    // dropping a disconnected client's task must not free capacity while its
    // detached blocking worker still owns the payload.
    let body_permit = body_permit.map(Arc::new);
    let request = if let Some(large) = body_permit.as_ref() {
        let large = Arc::clone(large);
        let path = path.to_owned();
        let method = method.to_owned();
        let bearer = bearer.map(str::to_owned);
        let routes = Arc::clone(&routes);
        tokio::task::spawn_blocking(move || {
            let _large = large;
            wire::decode(&method, &path, bearer.as_deref(), routes.bearer(), |_| {
                Some(bytes)
            })
        })
        .await
        .unwrap_or(Err(wire::Rejection(503, "relay unavailable")))
    } else {
        wire::decode(method, path, bearer, routes.bearer(), |_| Some(bytes))
    };
    let request = match request {
        Ok(request) => request,
        Err(wire::Rejection(code, reason)) => return Ok(reply(code, json!({"error":reason}))),
    };
    if body_permit.is_some() && request.operation != wire::Operation::Send {
        return Ok(reply(400, json!({"error":"invalid request"})));
    }
    if request.operation == wire::Operation::Media {
        let Ok(media_permit) = media_capacity.try_acquire_owned() else {
            return Ok(reply(503, json!({"error":"media temporarily unavailable"})));
        };
        let result = tokio::task::spawn_blocking(move || {
            let _work_permit = permit;
            let result = match &context {
                Context::Isolated(path, _) => routes.direct_fixture_media(&request.payload, path),
                #[cfg(test)]
                Context::NativeSendProof { database, .. } => routes.direct_fixture_media(&request.payload, database),
                #[cfg(target_os = "macos")]
                Context::Login(login) => routes.login_media(&request.payload, login),
            };
            (result, media_permit)
        })
        .await;
        return Ok(match result {
            Ok((Ok(media), media_permit)) => binary(media, media_permit),
            Ok((Err(native_media::Error::Invalid), _)) => {
                reply(400, json!({"error":"invalid request"}))
            }
            Ok((Err(native_media::Error::Unknown), _)) => {
                reply(404, json!({"error":"attachment not found"}))
            }
            _ => reply(503, json!({"error":"media unavailable"})),
        });
    }
    if request.operation == wire::Operation::Thread {
        return Ok(thread_response(request, &context, routes, permit, thread_capacity).await);
    }
    if request.operation == wire::Operation::Status
        && context.native_status_enabled()
        && request
            .payload
            .get("lane")
            .is_none_or(|lane| lane == "instinct")
    {
        let wait = request
            .payload
            .get("wait_ms")
            .and_then(Value::as_u64)
            .filter(|ms| *ms <= 10_000)
            .unwrap_or_default();
        let wait_slot = if wait == 0 {
            None
        } else {
            Arc::clone(&status_capacity)
                .try_acquire_owned()
                .ok()
                .map(Arc::new)
        };
        let max = if wait_slot.is_some() {
            Duration::from_millis(wait)
        } else {
            Duration::ZERO
        };
        let change = routes.status_changes();
        let (code, body) = super::status_wait::poll(max, change, || {
            let routes = Arc::clone(&routes);
            let context = context.clone();
            let permit = Arc::clone(&permit);
            let wait_slot = wait_slot.clone();
            let payload = request.payload.clone();
            async move {
                tokio::task::spawn_blocking(move || {
                    let _permit = permit;
                    let _wait_slot = wait_slot;
                    routes.native_status_snapshot(&payload, context.database(), context.home())
                })
                .await
                .unwrap_or((503, json!({"error":"relay unavailable"})))
            }
        })
        .await;
        return Ok(reply(code, body));
    }
    #[cfg(target_os = "macos")]
    if let Context::Login(login) = &context {
        if matches!(
            request.operation,
            wire::Operation::Ping | wire::Operation::Status | wire::Operation::Send
        ) && request
            .payload
            .get("lane")
            .is_some_and(|lane| lane != "instinct")
        {
            let login = Arc::clone(login);
            let response = tokio::task::spawn_blocking(move || {
                let _permit = permit;
                let _body_permit = body_permit;
                routes.respond_login_external(request, &login)
            })
            .await;
            let (code, body) = response.unwrap_or((503, json!({"error":"relay unavailable"})));
            return Ok(reply(code, body));
        }
        if matches!(
            request.operation,
            wire::Operation::Reviews | wire::Operation::Decide
        ) {
            let response = tokio::task::spawn_blocking(move || {
                let _permit = permit;
                routes.respond_login_review(&request.payload)
            })
            .await;
            let (code, body) = response.unwrap_or((503, json!({"error":"review unavailable"})));
            return Ok(reply(code, body));
        }
        if request.operation == wire::Operation::AppRemove {
            let response = tokio::task::spawn_blocking(move || {
                let _permit = permit;
                routes.native_app_remove(&request.payload)
            })
            .await;
            let (code, body) = response.unwrap_or((503, json!({"error":"relay unavailable"})));
            return Ok(reply(code, body));
        }
    }
    #[cfg(any(target_os = "macos", test))]
    if matches!(request.operation, wire::Operation::Send | wire::Operation::AppSend)
        && context.native_send_paths().is_some()
    {
        let response = tokio::task::spawn_blocking(move || {
            let _permit = permit;
            let _body_permit = body_permit;
            let (database, state, program) = context.native_send_paths().expect("native send context checked");
            routes.respond_native_send(request, database, state, program)
        })
        .await;
        let (code, body) = response.unwrap_or((503, json!({"error":"relay unavailable"})));
        return Ok(reply(code, body));
    }
    if context.scans_replies() && request.operation == wire::Operation::Lanes {
        let now = started.elapsed().as_secs();
        let (code, body) = tokio::task::spawn_blocking(move || {
            let _permit = permit;
            routes.lane_snapshot(now, context.home())
        })
        .await
        .unwrap_or((503, json!({"error":"relay unavailable"})));
        return Ok(reply(code, body));
    }
    if !matches!(
        request.operation,
        wire::Operation::Readiness
            | wire::Operation::Ping
            | wire::Operation::Thread
            | wire::Operation::Status
            | wire::Operation::AppHistory
    ) {
        return Ok(reply(
            501,
            json!({"error":"operation not implemented in fixture"}),
        ));
    }
    let now = started.elapsed().as_secs();
    let result = tokio::task::spawn_blocking(move || {
        let _permit = permit;
        routes.respond_to_fixture_action(request, context.database(), now, None)
    })
    .await;
    let (code, body) = result.unwrap_or((503, json!({"error":"relay unavailable"})));
    Ok(reply(code, body))
}

async fn thread_response(
    request: wire::Request,
    context: &Context,
    routes: Arc<Routes>,
    permit: Arc<OwnedSemaphorePermit>,
    thread_capacity: Arc<Semaphore>,
) -> Response<Full<Bytes>> {
    let query = match super::thread_codec::ThreadQuery::parse(&request.payload) {
        Ok(q) => q,
        Err(_) => {
            return reply(
                400,
                json!({"error":"invalid thread request","code":"thread_invalid"}),
            )
        }
    };
    let possible_wait = if query.wait_ms > 0 {
        thread_capacity.try_acquire_owned().ok()
    } else {
        None
    };
    if let (Some(_wait), Some(after)) = (possible_wait, query.after.as_ref()) {
        let limit = query.wait_ms.min(context.thread_wait_limit());
        let ends = tokio::time::Instant::now() + Duration::from_millis(limit);
        while tokio::time::Instant::now() < ends {
            let job_context = context.clone();
            let owner = Arc::clone(&routes);
            let work = Arc::clone(&permit);
            let now = tokio::task::spawn_blocking(move || {
                let _permit = work;
                owner.native_thread_probe(job_context.database())
            })
            .await;
            match now {
                Ok(Ok(cursor)) if &cursor == after => (),
                Ok(Ok(_)) => break,
                _ => return reply(503, json!({"error":"chat unavailable"})),
            }
            tokio::time::sleep_until(
                ends.min(tokio::time::Instant::now() + Duration::from_millis(500)),
            )
            .await;
        }
    }
    let context = context.clone();
    let result = tokio::task::spawn_blocking(move || {
        let _permit = permit;
        context
            .home()
            .map_or((503, json!({"error":"chat unavailable"})), |home| {
                routes.native_thread_page(context.database(), home, &query)
            })
    })
    .await;
    let (code, body) = result.unwrap_or((503, json!({"error":"chat unavailable"})));
    reply(code, body)
}

async fn collect<B: Body<Data = Bytes> + Unpin>(
    mut incoming: B,
    large_capacity: Option<Arc<Semaphore>>,
) -> Result<(Vec<u8>, Option<OwnedSemaphorePermit>), wire::Rejection> {
    let invalid = || wire::Rejection(400, "invalid request");
    let mut large = None;
    let mut bytes = Vec::new();
    while let Some(frame) = incoming.frame().await {
        let data = frame
            .map_err(|_| invalid())?
            .into_data()
            .map_err(|_| invalid())?;
        let received = bytes.len() + data.len();
        if received > wire::MAX_BODY {
            return Err(invalid());
        }
        if received > READ_ONLY_LIMIT && large.is_none() {
            let capacity = large_capacity.as_ref().ok_or_else(invalid)?;
            large = Some(
                Arc::clone(capacity)
                    .try_acquire_owned()
                    .map_err(|_| wire::Rejection(503, "another upload is being read"))?,
            );
            bytes
                .try_reserve_exact(wire::MAX_BODY - bytes.len())
                .map_err(|_| wire::Rejection(503, "upload temporarily unavailable"))?;
        }
        bytes.extend_from_slice(&data);
    }
    Ok((bytes, large))
}

struct AssetBody {
    data: Vec<u8>,
    _permit: OwnedSemaphorePermit,
}
impl AsRef<[u8]> for AssetBody {
    fn as_ref(&self) -> &[u8] {
        &self.data
    }
}

fn binary(media: native_media::Media, permit: OwnedSemaphorePermit) -> Response<Full<Bytes>> {
    // Retain the media memory permit through response transmission, not only
    // the file read. No slow or disconnected client can multiply the budget.
    let payload = Bytes::from_owner(AssetBody {
        data: media.data,
        _permit: permit,
    });
    Response::builder()
        .status(StatusCode::OK)
        .header(CONTENT_TYPE, media.mime)
        .header(CACHE_CONTROL, "no-store")
        .header("x-content-type-options", "nosniff")
        .body(Full::new(payload))
        .unwrap()
}

fn reply(code: u16, body: Value) -> Response<Full<Bytes>> {
    Response::builder()
        .status(StatusCode::from_u16(code).unwrap_or(StatusCode::SERVICE_UNAVAILABLE))
        .header(CONTENT_TYPE, "application/json")
        .header(CACHE_CONTROL, "no-store")
        .body(Full::new(Bytes::from(body.to_string())))
        .unwrap()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::{
        fs,
        io::Write,
        os::unix::fs::{DirBuilderExt, OpenOptionsExt},
    };
    use tokio::{
        io::{AsyncReadExt, AsyncWriteExt},
        net::TcpStream,
        sync::oneshot,
    };

    const STUB_TOKEN: &str = "synthetic-credential-not-for-deployment";

    struct ProfileFixture(PathBuf);
    impl ProfileFixture {
        fn new() -> Self {
            static NEXT: AtomicUsize = AtomicUsize::new(0);
            let nonce = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let path = crate::chat_relay::tests::fixture_temp_root().join(format!(
                "mairon-relay-fixture-{}-{nonce}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
            Self(path)
        }
        fn write(&self, name: &str, bytes: &[u8]) {
            fs::OpenOptions::new()
                .mode(0o600)
                .write(true)
                .create_new(true)
                .open(self.0.join(name))
                .unwrap()
                .write_all(bytes)
                .unwrap();
        }
    }
    impl Drop for ProfileFixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn unmarked_or_symlinked_profile_never_claims_owner() {
        let profile = ProfileFixture::new();
        assert!(StagedService::prepare(&profile.0).is_err());
        assert!(!profile.0.join(".relay-owner.lock").exists());
        profile.write("other", MARKER);
        std::os::unix::fs::symlink("other", profile.0.join("synthetic-fixture")).unwrap();
        assert!(StagedService::prepare(&profile.0).is_err());
        assert!(!profile.0.join(".relay-owner.lock").exists());
    }

    #[tokio::test]
    async fn only_one_login_request_can_hold_a_large_upload_body() {
        let capacity = Arc::new(Semaphore::new(1));
        let input = || Full::new(Bytes::from(vec![b'x'; READ_ONLY_LIMIT + 1]));
        let (first, held) = collect(input(), Some(Arc::clone(&capacity))).await.unwrap();
        assert_eq!(first.len(), READ_ONLY_LIMIT + 1);
        assert!(held.is_some());
        assert_eq!(
            collect(input(), Some(Arc::clone(&capacity))).await.err(),
            Some(wire::Rejection(503, "another upload is being read"))
        );
        assert_eq!(
            collect(input(), None).await.err(),
            Some(wire::Rejection(400, "invalid request"))
        );
        let (small, no_permit) = collect(
            Full::new(Bytes::from_static(b"{}")),
            Some(Arc::clone(&capacity)),
        )
        .await
        .unwrap();
        assert_eq!(small, b"{}");
        assert!(no_permit.is_none());
        drop((first, held));
        assert!(collect(input(), Some(capacity)).await.is_ok());
    }

    #[tokio::test]
    async fn authenticated_status_wire_waits_until_a_native_pair_reply_is_durable() {
        let fixture = ProfileFixture::new();
        let peer = "+12025550103";
        let id = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
        let revision = super::super::app_history::instinct_revision(STUB_TOKEN.as_bytes(), peer);
        fixture.write("synthetic-fixture", MARKER);
        fixture.write("bearer", STUB_TOKEN.as_bytes());
        fixture.write("peer", peer.as_bytes());
        let database = fixture.0.join("fixture-messages.sqlite");
        let db = rusqlite::Connection::open(&database).unwrap();
        db.execute_batch("CREATE TABLE chat(chat_identifier,service_name,style,guid); CREATE TABLE handle(id);
            CREATE TABLE message(guid,handle_id,is_from_me,date_retracted,associated_message_type,date,text,attributedBody,thread_originator_guid,cache_has_attachments,date_edited,service);
            CREATE TABLE chat_message_join(chat_id,message_id);
            INSERT INTO chat VALUES ('+12025550103','iMessage',45,'fixture-chat');
            INSERT INTO handle VALUES ('+12025550103');
            INSERT INTO message VALUES ('fixture-out',NULL,1,0,0,3,'Fixture outbound',NULL,NULL,0,0,'iMessage');
            INSERT INTO chat_message_join VALUES (1,1);").unwrap();
        let initial = json!({(format!("instinct:{id}")):{"id":id,"lane":"instinct","state":"pending","app_history":true,"text":"Fixture pending","reply_revision":revision,"lane_config":{"kind":"imessage","endpoint":null},"message_guid":"fixture-out","media":[],"timeline":{"dispatch":978307201,"accepted":978307204}}});
        fixture.write("chat-ledger.json", initial.to_string().as_bytes());
        let mut service = StagedService::prepare(&fixture.0).unwrap();
        // Only compiled in this test. The replay CLI does not enable writes.
        service.context = Context::Isolated(Arc::new(database), true);
        let (ready, listen) = oneshot::channel();
        let (stop, stopping) = oneshot::channel();
        let worker = tokio::spawn(
            service.serve(|address| ready.send(address).unwrap(), async {
                let _ = stopping.await;
            }),
        );
        let address = listen.await.unwrap();
        let payload =
            json!({"op":"status","lane":"instinct","id":id,"revision":revision,"wait_ms":1800})
                .to_string();
        let mut stream = TcpStream::connect(address).await.unwrap();
        stream.write_all(format!("POST /v1/chat HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {STUB_TOKEN}\r\nContent-Length: {}\r\n\r\n{payload}",payload.len()).as_bytes()).await.unwrap();
        let mut body = Vec::new();
        let mut wait = std::pin::pin!(stream.read_to_end(&mut body));
        assert!(timeout(Duration::from_millis(110), &mut wait)
            .await
            .is_err());
        db.execute("INSERT INTO message VALUES ('fixture-reply',1,0,0,0,7,?1,NULL,'fixture-out',0,0,'iMessage')",[format!("MAIRON {id} | Wire fixture response")]).unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,2)", [])
            .unwrap();
        timeout(Duration::from_secs(1), wait)
            .await
            .unwrap()
            .unwrap();
        let wire = std::str::from_utf8(&body).unwrap();
        assert!(wire.starts_with("HTTP/1.1 200"));
        let receipt: Value = serde_json::from_str(wire.split_once("\r\n\r\n").unwrap().1).unwrap();
        assert_eq!(receipt["state"], "replied");
        assert_eq!(receipt["message_id"], id);
        assert_eq!(receipt["sent_at"], 978307204);
        assert!(receipt.get("message_guid").is_none());
        let saved: Value =
            serde_json::from_slice(&fs::read(fixture.0.join("chat-ledger.json")).unwrap()).unwrap();
        assert_eq!(
            saved[&format!("instinct:{id}")]["reply_guid"],
            "fixture-reply"
        );
        assert_eq!(
            saved[&format!("instinct:{id}")]["reply"],
            "Wire fixture response"
        );
        stop.send(()).unwrap();
        worker.await.unwrap().unwrap();
    }

    #[tokio::test]
    async fn app_send_restart_and_reply_use_the_same_native_wire_without_resend() {
        use std::os::unix::fs::PermissionsExt;
        let fixture = ProfileFixture::new();
        let peer = "+12025550103";
        let id = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
        let text = "Fixture draft, exactly once";
        let revision = super::super::app_history::instinct_revision(STUB_TOKEN.as_bytes(), peer);
        fixture.write("synthetic-fixture", MARKER);
        fixture.write("bearer", STUB_TOKEN.as_bytes());
        fixture.write("peer", peer.as_bytes());
        let database = Arc::new(fixture.0.join("fixture-messages.sqlite"));
        let program = Arc::new(fixture.0.join("fixture-imsg"));
        fixture.write("fixture-imsg", br#"#!/bin/sh
set -eu
[ "$#" -eq 8 ] && [ "$1" = send ] && [ "$2" = --chat-id ] && [ "$3" = 1 ] && [ "$4" = --service ] && [ "$5" = imessage ] && [ "$6" = --text ] && [ "$8" = --json ] || exit 23
root=$(dirname "$0")
printf '%s\n' dispatched >> "$root/count"
printf '%s' "$7" > "$root/outbound"
printf '%s\n' '{"status":"sent"}'
"#);
        fs::set_permissions(program.as_ref(), fs::Permissions::from_mode(0o700)).unwrap();
        let db = rusqlite::Connection::open(database.as_ref()).unwrap();
        db.execute_batch("CREATE TABLE chat(chat_identifier,service_name,style,guid); CREATE TABLE handle(id);
            CREATE TABLE message(guid,handle_id,is_from_me,date_retracted,associated_message_type,date,text,attributedBody,thread_originator_guid,cache_has_attachments,date_edited,service,is_sent,error);
            CREATE TABLE chat_message_join(chat_id,message_id);
            INSERT INTO chat VALUES ('+12025550103','iMessage',45,'fixture-chat');
            INSERT INTO handle VALUES ('+12025550103');").unwrap();
        let start = || async {
            let mut service = StagedService::prepare(&fixture.0).unwrap();
            service.context = Context::NativeSendProof {
                database: Arc::clone(&database),
                program: Arc::clone(&program),
            };
            let (ready, listen) = oneshot::channel();
            let (stop, stopping) = oneshot::channel();
            let task = tokio::spawn(
                service.serve(|address| ready.send(address).unwrap(), async {
                    let _ = stopping.await;
                }),
            );
            (listen.await.unwrap(), stop, task)
        };
        async fn post(address: SocketAddr, bearer: &str, body: Value) -> (u16, Value) {
            let payload = body.to_string();
            let mut stream = TcpStream::connect(address).await.unwrap();
            let message = format!("POST /v1/chat HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {bearer}\r\nContent-Length: {}\r\n\r\n{payload}", payload.len());
            stream.write_all(message.as_bytes()).await.unwrap();
            let mut response = String::new();
            timeout(Duration::from_secs(5), stream.read_to_string(&mut response))
                .await
                .unwrap()
                .unwrap();
            let (header, body) = response.split_once("\r\n\r\n").unwrap();
            (
                header.split_whitespace().nth(1).unwrap().parse().unwrap(),
                serde_json::from_str(body).unwrap(),
            )
        }
        let send =
            json!({"op":"app_send","lane":"instinct","id":id,"revision":revision,"text":text});
        let status =
            json!({"op":"status","lane":"instinct","revision":revision,"id":id,"wait_ms":1500});
        let (address, stop, task) = start().await;
        assert_ne!(address.port(), super::super::login::LOOPBACK_PORT);
        assert_eq!(
            post(address, "invalid-fixture-token", send.clone()).await.0,
            401
        );
        let mut stale = send.clone();
        stale["revision"] = json!("old-fixture-revision");
        assert_eq!(post(address, STUB_TOKEN, stale).await.0, 409);
        assert!(!fixture.0.join("count").exists());
        let (code, accepted) = post(address, STUB_TOKEN, send.clone()).await;
        assert_eq!(code, 200, "{accepted}");
        assert_eq!(accepted["state"], "pending");
        assert_eq!(accepted["message_id"], id);
        assert!(accepted["sent_at"].is_number());
        assert!(accepted.get("message_guid").is_none());
        assert!(StagedService::prepare(&fixture.0).is_err());
        stop.send(()).unwrap();
        task.await.unwrap().unwrap();
        assert!(TcpStream::connect(address).await.is_err());
        let (address, stop, task) = start().await;
        assert_eq!(
            post(address, STUB_TOKEN, send.clone()).await,
            (200, accepted.clone())
        );
        assert_eq!(
            fs::read_to_string(fixture.0.join("count")).unwrap(),
            "dispatched\n"
        );
        let outgoing = fs::read_to_string(fixture.0.join("outbound")).unwrap();
        assert!(super::super::native_send::matches_outgoing(
            id, text, &outgoing
        ));
        let timestamp = || {
            (std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
                - 978307200_000_000_000) as i64
        };
        let first = timestamp();
        db.execute(
            "INSERT INTO message VALUES ('wire-out',NULL,1,0,0,?1,?2,NULL,NULL,0,0,'iMessage',1,0)",
            rusqlite::params![first, outgoing],
        )
        .unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,1)", [])
            .unwrap();
        let pending = tokio::spawn(post(address, STUB_TOKEN, status));
        tokio::time::sleep(Duration::from_millis(80)).await;
        assert!(!pending.is_finished());
        let next = timestamp();
        db.execute("INSERT INTO message VALUES ('wire-reply',1,0,0,0,?1,?2,NULL,'wire-out',0,0,'iMessage',1,0)", rusqlite::params![next,format!("MAIRON {id} | One fixture reply")]).unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,2)", [])
            .unwrap();
        let (code, result) = pending.await.unwrap();
        assert_eq!(code, 200, "{result}");
        assert_eq!(result["state"], "replied");
        assert_eq!(result["reply_id"], format!("{id}:reply"));
        assert!(result.get("reply").is_none());
        let (code, history) = post(
            address,
            STUB_TOKEN,
            json!({"op":"app_history","lane":"instinct","revision":revision}),
        )
        .await;
        assert_eq!(code, 200);
        assert_eq!(history["entries"][0]["text"], text);
        assert_eq!(history["entries"][0]["answer"], "One fixture reply");
        assert_eq!(post(address, STUB_TOKEN, send).await, (200, result));
        assert_eq!(
            fs::read_to_string(fixture.0.join("count")).unwrap(),
            "dispatched\n"
        );
        stop.send(()).unwrap();
        task.await.unwrap().unwrap();
    }

    #[tokio::test]
    async fn authenticates_before_body_and_drains_listener_before_restart() {
        let fixture = ProfileFixture::new();
        fixture.write("synthetic-fixture", MARKER);
        fixture.write("bearer", STUB_TOKEN.as_bytes());
        fixture.write("peer", b"+12025550103");
        let db = rusqlite::Connection::open(fixture.0.join("fixture-messages.sqlite")).unwrap();
        db.execute_batch(
            "CREATE TABLE chat(chat_identifier, service_name, style, guid);
            INSERT INTO chat VALUES ('+12025550103','iMessage',45,'iMessage;-;+12025550103');",
        )
        .unwrap();
        db.execute_batch("CREATE TABLE handle(id);
            CREATE TABLE message(guid,handle_id,is_from_me,date_retracted,associated_message_type,date,text,attributedBody,thread_originator_guid,cache_has_attachments,date_edited,associated_message_guid,service,is_sent,error);
            CREATE TABLE chat_message_join(chat_id,message_id);
            CREATE TABLE attachment(filename,mime_type,transfer_name,total_bytes);
            CREATE TABLE message_attachment_join(attachment_id,message_id);
            INSERT INTO handle VALUES ('+12025550103');
            INSERT INTO message VALUES ('fixture-guid',1,0,0,0,5,'Synthetic paired wire row',NULL,NULL,1,0,NULL,'iMessage',1,0);
            INSERT INTO chat_message_join VALUES (1,1);
            INSERT INTO attachment VALUES ('~/Library/Messages/Attachments/fixture.png','image/png','fixture.png',21);
            INSERT INTO message_attachment_join VALUES (1,1);").unwrap();
        drop(db);
        let path = fixture.0.join("Library/Messages/Attachments");
        fs::create_dir_all(&path).unwrap();
        fs::write(path.join("fixture.png"), b"fixture image payload").unwrap();
        let service = StagedService::prepare(&fixture.0).unwrap();
        assert!(StagedService::prepare(&fixture.0).is_err());
        let (ready, listen) = oneshot::channel();
        let (stop, stopping) = oneshot::channel();
        let handle = tokio::spawn(
            service.serve(|address| ready.send(address).unwrap(), async {
                let _ = stopping.await;
            }),
        );
        let address = listen.await.unwrap();
        assert!(address.ip().is_loopback());
        assert_ne!(address.port(), 18796);
        let mut buffer = Vec::new();
        let mut rejected = TcpStream::connect(address).await.unwrap();
        rejected
            .write_all(
                b"POST /v1/chat HTTP/1.1\r\nHost: localhost\r\nContent-Length: 60000\r\n\r\n",
            )
            .await
            .unwrap();
        // No request bytes follow the headers. A handler that reads first waits
        // for the longer body timeout rather than returning 401 immediately.
        timeout(Duration::from_secs(1), rejected.read_to_end(&mut buffer))
            .await
            .unwrap()
            .unwrap();
        assert!(buffer.starts_with(b"HTTP/1.1 401"));
        let probe = format!("GET /v1/readiness HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {STUB_TOKEN}\r\n\r\n");
        assert_ready(address, &probe).await;
        let token =
            super::super::thread_codec::attachment_token(STUB_TOKEN.as_bytes(), "fixture-guid", 1);
        let thread_body = json!({"op":"thread","lane":"instinct","limit":10}).to_string();
        let mut thread = TcpStream::connect(address).await.unwrap();
        thread.write_all(format!("POST /v1/chat HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {STUB_TOKEN}\r\nContent-Length: {}\r\n\r\n{thread_body}",thread_body.len()).as_bytes()).await.unwrap();
        buffer.clear();
        timeout(Duration::from_secs(2), thread.read_to_end(&mut buffer))
            .await
            .unwrap()
            .unwrap();
        let thread_response = std::str::from_utf8(&buffer).unwrap();
        assert!(
            thread_response.starts_with("HTTP/1.1 200"),
            "{thread_response}"
        );
        let (_, json_body) = thread_response.split_once("\r\n\r\n").unwrap();
        let thread_page: Value = serde_json::from_str(json_body).unwrap();
        assert_eq!(thread_page["items"][0]["text"], "Synthetic paired wire row");
        assert_eq!(thread_page["items"][0]["attachments"][0]["id"], token);
        let cursor = thread_page["next_after"].as_str().unwrap();
        let delta =
            json!({"op":"thread","lane":"instinct","after":cursor,"wait_ms":200}).to_string();
        let start = Instant::now();
        let mut waiting = TcpStream::connect(address).await.unwrap();
        waiting.write_all(format!("POST /v1/chat HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {STUB_TOKEN}\r\nContent-Length: {}\r\n\r\n{delta}",delta.len()).as_bytes()).await.unwrap();
        let mut waited = Vec::new();
        timeout(Duration::from_secs(3), waiting.read_to_end(&mut waited))
            .await
            .unwrap()
            .unwrap();
        assert!(start.elapsed() >= Duration::from_millis(175));
        let (_, reported) = std::str::from_utf8(&waited)
            .unwrap()
            .split_once("\r\n\r\n")
            .unwrap();
        let delta: Value = serde_json::from_str(reported).unwrap();
        assert_eq!(delta["next_after"], cursor);
        assert_eq!(delta["items"], json!([]));

        let body = json!({"op":"media","lane":"instinct","guid":"fixture-guid","attachment":token})
            .to_string();
        let mut media = TcpStream::connect(address).await.unwrap();
        media.write_all(format!("POST /v1/chat HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {STUB_TOKEN}\r\nContent-Length: {}\r\n\r\n{body}",body.len()).as_bytes()).await.unwrap();
        buffer.clear();
        timeout(Duration::from_secs(1), media.read_to_end(&mut buffer))
            .await
            .unwrap()
            .unwrap();
        let response = std::str::from_utf8(&buffer).unwrap();
        assert!(response.starts_with("HTTP/1.1 200"));
        assert!(response.contains("content-type: image/png\r\n"));
        assert!(response.contains("cache-control: no-store\r\n"));
        assert!(response.ends_with("\r\n\r\nfixture image payload"));
        buffer.clear();
        let body = r#"{"op":"app_send"}"#;
        let mut denied_write = TcpStream::connect(address).await.unwrap();
        denied_write.write_all(format!("POST /v1/chat HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {STUB_TOKEN}\r\nContent-Length: {}\r\n\r\n{body}", body.len()).as_bytes()).await.unwrap();
        timeout(
            Duration::from_secs(1),
            denied_write.read_to_end(&mut buffer),
        )
        .await
        .unwrap()
        .unwrap();
        assert!(buffer.starts_with(b"HTTP/1.1 501"));
        assert!(StagedService::prepare(&fixture.0).is_err());
        let mut idle = TcpStream::connect(address).await.unwrap();
        stop.send(()).unwrap();
        timeout(CONNECTION_TIMEOUT + Duration::from_secs(1), handle)
            .await
            .unwrap()
            .unwrap()
            .unwrap();
        // Another test may bind the same ephemeral port after shutdown. The
        // existing connection, rather than a new connect, proves this listener
        // went away. An unaccepted socket may reset instead of yielding EOF.
        let mut byte = [0u8; 1];
        let closed = timeout(Duration::from_secs(1), idle.read(&mut byte))
            .await
            .unwrap();
        assert!(matches!(closed, Ok(0)) || closed.is_err());
        let restarted = StagedService::prepare(&fixture.0).unwrap();
        assert_eq!(restarted.routes.bearer(), STUB_TOKEN);
        let (ready, listen) = oneshot::channel();
        let (stop, stopping) = oneshot::channel();
        let handle = tokio::spawn(
            restarted.serve(|address| ready.send(address).unwrap(), async {
                let _ = stopping.await;
            }),
        );
        assert_ready(listen.await.unwrap(), &probe).await;
        stop.send(()).unwrap();
        handle.await.unwrap().unwrap();
    }

    async fn assert_ready(address: SocketAddr, probe: &str) {
        let mut stream = TcpStream::connect(address).await.unwrap();
        let mut buffer = Vec::new();
        stream.write_all(probe.as_bytes()).await.unwrap();
        timeout(Duration::from_secs(1), stream.read_to_end(&mut buffer))
            .await
            .unwrap()
            .unwrap();
        let text = std::str::from_utf8(&buffer).unwrap();
        assert!(text.starts_with("HTTP/1.1 200"), "{text}");
        assert!(text.contains(r#""messages":"ready""#), "{text}");
    }
}

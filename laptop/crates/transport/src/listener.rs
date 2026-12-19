//! The one listener a phone needs: HTTPS and WebSocket on one port, TLS 1.3 only
//! (`docs/ARCHITECTURE.md`, section 11; ADR 0008).
//!
//! It carries frames and decides nothing. Each WebSocket connection is a link of the core: the
//! text of every message goes to [`Runtime::link_frame`], and what the core answers or pushes
//! goes back out.

use std::net::{Ipv4Addr, SocketAddr};
use std::pin::Pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::task::{Context, Poll};
use std::time::{Duration, Instant};

use tokio::io::{AsyncRead, AsyncWrite, ReadBuf};

use axum::Router;
use axum::extract::State;
use axum::extract::ws::{Message, WebSocket, WebSocketUpgrade};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use geeg_core::{LinkId, Push, Runtime};
use geeg_protocol::messages::{Frame, MAX_FRAME_BYTES};
use hyper::body::Incoming;
use hyper_util::rt::{TokioIo, TokioTimer};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::{Semaphore, mpsc, watch};
use tokio_rustls::TlsAcceptor;
use tower_service::Service;

use crate::{Identity, TransportError};

/// The port of the listener unless the owner sets another.
pub const DEFAULT_PORT: u16 = 47611;

/// Where a phone opens its WebSocket.
pub const SESSION_PATH: &str = "/v1/session";

/// The laptop this long to hand a phone a message before it gives the phone up.
const SLOW: Duration = Duration::from_secs(10);

/// What the listener allows a connection before it knows who is on it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Limits {
    /// A connection has this long for the TLS handshake, and may then be silent this long at
    /// most before it is closed, so that connections which say nothing cannot hold every place
    /// and keep the phones out. A WebSocket, once open, is the core's to watch.
    pub slow: Duration,
    /// The most connections at once: this many that have not asked for a WebSocket yet, and
    /// this many WebSockets. One owner has a handful of phones.
    pub connections: usize,
    /// The longest one request may take, an artifact's transfer included.
    pub request: Duration,
}

impl Default for Limits {
    fn default() -> Limits {
        Limits {
            slow: SLOW,
            connections: 64,
            request: crate::artifacts::REQUEST_MAX,
        }
    }
}

/// Where the listener takes connections.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Bind {
    /// This laptop only. The listener stays here until the owner first opens pairing.
    Loopback(u16),
    /// The network. Windows asks the owner once whether to allow it.
    Network(u16),
}

impl Bind {
    fn address(self) -> SocketAddr {
        match self {
            Bind::Loopback(port) => SocketAddr::from((Ipv4Addr::LOCALHOST, port)),
            Bind::Network(port) => SocketAddr::from((Ipv4Addr::UNSPECIFIED, port)),
        }
    }
}

/// The running listener. Dropping it stops it.
pub struct Listener {
    address: SocketAddr,
    fingerprint: [u8; 32],
    stop: watch::Sender<bool>,
    runtime: Option<tokio::runtime::Runtime>,
}

impl Listener {
    /// Starts taking connections. A port that is in use is reported, never replaced by
    /// another one.
    pub fn start(
        core: Arc<Runtime>,
        identity: &Identity,
        bind: Bind,
    ) -> Result<Listener, TransportError> {
        Listener::start_with(core, identity, bind, Limits::default())
    }

    /// As [`Listener::start`], with other limits. Tests use it, so they need not wait.
    pub fn start_with(
        core: Arc<Runtime>,
        identity: &Identity,
        bind: Bind,
        limits: Limits,
    ) -> Result<Listener, TransportError> {
        let tls = TlsAcceptor::from(identity.tls_config()?);
        let fingerprint = identity.fingerprint();
        let address = bind.address();
        let socket = std::net::TcpListener::bind(address).map_err(|error| match error.kind() {
            std::io::ErrorKind::AddrInUse => TransportError::PortTaken {
                port: address.port(),
            },
            kind => TransportError::Io {
                what: "open the listener's port",
                kind,
            },
        })?;
        let io = |what: &'static str| {
            move |error: std::io::Error| TransportError::Io {
                what,
                kind: error.kind(),
            }
        };
        socket
            .set_nonblocking(true)
            .map_err(io("prepare the listener's port"))?;
        let address = socket
            .local_addr()
            .map_err(io("read the listener's port"))?;

        // Pairing and signing in both need the fingerprint, so it is set before any phone can
        // reach the core.
        core.call(|engine, _| engine.set_fingerprint(fingerprint));

        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .thread_name("geeg-listener")
            .enable_all()
            .build()
            .map_err(io("start the listener's threads"))?;
        let (stop, stopping) = watch::channel(false);
        let app = Router::new()
            .route(SESSION_PATH, get(upgrade))
            .route(
                crate::artifacts::ARTIFACT_PATH,
                get(crate::artifacts::get)
                    .head(crate::artifacts::head)
                    .put(crate::artifacts::put),
            )
            .with_state(Shared {
                core,
                stopping: stopping.clone(),
                room: Arc::new(Semaphore::new(limits.connections)),
                slow: limits.slow,
            });
        let socket = {
            let _inside = runtime.enter();
            TcpListener::from_std(socket).map_err(io("hand the port to the listener"))?
        };
        runtime.spawn(accept(socket, tls, app, stopping, limits));
        Ok(Listener {
            address,
            fingerprint,
            stop,
            runtime: Some(runtime),
        })
    }

    /// The address the listener is on. With port 0 asked for, this says which port it got.
    pub fn local_addr(&self) -> SocketAddr {
        self.address
    }

    /// The fingerprint of the certificate it shows.
    pub fn fingerprint(&self) -> [u8; 32] {
        self.fingerprint
    }

    /// Stops taking connections and closes the ones that are open.
    pub fn stop(mut self) {
        self.shut_down();
    }

    fn shut_down(&mut self) {
        let _ = self.stop.send(true);
        if let Some(runtime) = self.runtime.take() {
            // Each connection sees the signal, tells the core it is gone, and ends.
            runtime.shutdown_timeout(Duration::from_secs(2));
        }
    }
}

impl Drop for Listener {
    fn drop(&mut self) {
        self.shut_down();
    }
}

#[derive(Clone)]
pub(crate) struct Shared {
    pub(crate) core: Arc<Runtime>,
    stopping: watch::Receiver<bool>,
    /// Room for WebSocket connections that are open.
    room: Arc<Semaphore>,
    /// How long a part of an artifact may keep the laptop waiting.
    pub(crate) slow: Duration,
}

/// A connection that notes when bytes last moved on it, either way.
struct Watched<S> {
    inner: S,
    /// Milliseconds since `since` when bytes last moved.
    last: Arc<AtomicU64>,
    since: Instant,
}

impl<S> Watched<S> {
    fn touch(&self) {
        let elapsed = u64::try_from(self.since.elapsed().as_millis()).unwrap_or(u64::MAX);
        self.last.store(elapsed, Ordering::Relaxed);
    }
}

impl<S: AsyncRead + Unpin> AsyncRead for Watched<S> {
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<std::io::Result<()>> {
        let before = buf.filled().len();
        let polled = Pin::new(&mut self.inner).poll_read(cx, buf);
        if matches!(polled, Poll::Ready(Ok(()))) && buf.filled().len() > before {
            self.touch();
        }
        polled
    }
}

impl<S: AsyncWrite + Unpin> AsyncWrite for Watched<S> {
    fn poll_write(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        data: &[u8],
    ) -> Poll<std::io::Result<usize>> {
        let polled = Pin::new(&mut self.inner).poll_write(cx, data);
        if matches!(polled, Poll::Ready(Ok(written)) if written > 0) {
            self.touch();
        }
        polled
    }

    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<std::io::Result<()>> {
        Pin::new(&mut self.inner).poll_flush(cx)
    }

    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<std::io::Result<()>> {
        Pin::new(&mut self.inner).poll_shutdown(cx)
    }
}

async fn accept(
    socket: TcpListener,
    tls: TlsAcceptor,
    app: Router,
    mut stopping: watch::Receiver<bool>,
    limits: Limits,
) {
    let room = Arc::new(Semaphore::new(limits.connections));
    loop {
        let accepted = tokio::select! {
            _ = stopping.changed() => break,
            accepted = socket.accept() => accepted,
        };
        let Ok((stream, _)) = accepted else {
            // Out of handles, most likely. Give the system a moment.
            tokio::time::sleep(Duration::from_millis(100)).await;
            continue;
        };
        // Past the limit a connection is dropped at once.
        let Ok(permit) = room.clone().try_acquire_owned() else {
            continue;
        };
        let (tls, app, stopping) = (tls.clone(), app.clone(), stopping.clone());
        tokio::spawn(async move {
            serve(stream, tls, app, stopping, limits).await;
            drop(permit);
        });
    }
}

/// One TCP connection: the TLS handshake, then HTTP: one request, an artifact's transfer, or
/// the request for a WebSocket.
async fn serve(
    stream: TcpStream,
    tls: TlsAcceptor,
    app: Router,
    mut stopping: watch::Receiver<bool>,
    limits: Limits,
) {
    let _ = stream.set_nodelay(true);
    let Ok(Ok(stream)) = tokio::time::timeout(limits.slow, tls.accept(stream)).await else {
        return;
    };
    let last = Arc::new(AtomicU64::new(0));
    let since = Instant::now();
    let watched = Watched {
        inner: stream,
        last: last.clone(),
        since,
    };
    let service = hyper::service::service_fn(move |request: hyper::Request<Incoming>| {
        app.clone().call(request)
    });
    let connection = hyper::server::conn::http1::Builder::new()
        .timer(TokioTimer::new())
        .header_read_timeout(limits.slow)
        .keep_alive(false)
        .serve_connection(TokioIo::new(watched), service)
        .with_upgrades();
    tokio::pin!(connection);
    // This ends when the phone has its WebSocket, which then lives on by itself, or when its one
    // request is answered. A connection on which nothing moves for the time allowed is closed
    // and gives its place back; so is a request that takes longer than any should.
    let deadline = tokio::time::sleep(limits.request);
    tokio::pin!(deadline);
    let look = (limits.slow / 4).max(Duration::from_millis(10));
    loop {
        tokio::select! {
            _ = &mut connection => break,
            _ = stopping.changed() => break,
            _ = &mut deadline => break,
            _ = tokio::time::sleep(look) => {
                let quiet = since
                    .elapsed()
                    .saturating_sub(Duration::from_millis(last.load(Ordering::Relaxed)));
                if quiet >= limits.slow {
                    break;
                }
            }
        }
    }
}

async fn upgrade(ws: WebSocketUpgrade, State(shared): State<Shared>) -> Response {
    let Ok(permit) = shared.room.clone().try_acquire_owned() else {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    };
    ws.max_message_size(MAX_FRAME_BYTES)
        .max_frame_size(MAX_FRAME_BYTES)
        .on_upgrade(move |socket| async move {
            session(socket, shared).await;
            drop(permit);
        })
}

/// Tells the core that the connection is gone, however the task that owns it ends.
struct LinkGuard {
    core: Arc<Runtime>,
    link: LinkId,
}

impl Drop for LinkGuard {
    fn drop(&mut self) {
        self.core.link_closed(self.link);
    }
}

/// One WebSocket connection of a phone, from its first message to its close.
async fn session(mut socket: WebSocket, shared: Shared) {
    let Shared {
        core, mut stopping, ..
    } = shared;
    let (pushes, mut pushed) = mpsc::unbounded_channel::<Push>();
    // The core must never wait for a phone: a push only goes into this queue.
    let link = core.link_open(Box::new(move |push| pushes.send(push).is_ok()));
    let guard = LinkGuard {
        core: core.clone(),
        link,
    };
    // The highest outbox number sent on this connection, so nothing is sent on it twice.
    let mut sent = 0i64;
    loop {
        tokio::select! {
            _ = stopping.changed() => break,
            message = socket.recv() => {
                let text = match message {
                    Some(Ok(Message::Text(text))) => text,
                    // The WebSocket layer answers a ping by itself.
                    Some(Ok(Message::Ping(_) | Message::Pong(_))) => continue,
                    // Closed, broken, or binary, which version 1 does not use.
                    _ => break,
                };
                let reply = tokio::task::block_in_place(|| core.link_frame(link, text.as_str()));
                let mut failed = false;
                for frame in &reply.frames {
                    failed |= !send(&mut socket, frame).await;
                }
                if failed || reply.close {
                    break;
                }
            }
            push = pushed.recv() => match push {
                Some(Push::Frame(frame)) => {
                    if !send(&mut socket, &frame).await {
                        break;
                    }
                }
                Some(Push::Outbox) => {
                    if !send_outbox(&mut socket, &core, link, &mut sent).await {
                        break;
                    }
                }
                Some(Push::Close) | None => break,
            },
        }
    }
    let _ = tokio::time::timeout(Duration::from_secs(2), socket.send(Message::Close(None))).await;
    tokio::task::block_in_place(|| drop(guard));
}

/// Sends what waits in the outbox for this connection's device. False when the phone is gone.
async fn send_outbox(socket: &mut WebSocket, core: &Runtime, link: LinkId, sent: &mut i64) -> bool {
    loop {
        let waiting = tokio::task::block_in_place(|| core.link_outbox(link, *sent));
        if waiting.is_empty() {
            return true;
        }
        for (seq, frame) in waiting {
            if !send(socket, &frame).await {
                return false;
            }
            *sent = seq;
        }
    }
}

/// Sends one frame. False when the phone is gone or does not take it in time.
async fn send(socket: &mut WebSocket, frame: &Frame) -> bool {
    let message = Message::Text(frame.to_text().into());
    matches!(
        tokio::time::timeout(SLOW, socket.send(message)).await,
        Ok(Ok(()))
    )
}

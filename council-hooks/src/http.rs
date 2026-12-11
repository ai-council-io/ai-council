//! The program's one HTTP client. A call cannot be made without a budget, and it ends inside that
//! budget: each attempt's limit is the configured timeout shortened to what the hook has left.
//!
//! Two calls retry, `post_json_retrying` and `get_retrying`, on `hook_curl_with_retry`'s schedule (curl's `--retry`):
//! on what curl calls transient — a timeout, or HTTP 408, 429, 500, 502, 503, 504 — `retry_delay`
//! apart, while a whole attempt still fits what the budget left when the call began. A refused
//! connection or a name that does not resolve is not retried, as curl does not without
//! `--retry-connrefused`. The other calls do not retry: their hooks decide for themselves.
//!
//! A Council service found away — not reached, a timeout or reset after connecting, or HTTP 502,
//! 503, 504 — is remembered on the machine (`crate::away`), and any other answer of it forgets
//! that. While the memory is fresh, a client the agent waits for (`Http::new`) does not ask that
//! service at all and answers `Failure::Unreached` with the remembered cause; it never retries an
//! answer that says the service is away, which would only hold the agent (HK-7.44). A `patient`
//! client — work the agent does not wait for, and the installer — asks anyway and retries as curl
//! does; it remembers a service away only when it was not reached or said so itself.
//!
//! What it does not do: curl's default backoff for a `retry_delay` of 0 — a 0 here means no wait.

use std::time::{Duration, Instant};

use ureq::tls::{RootCerts, TlsConfig};
use ureq::{Agent, RequestBuilder};

use crate::away::{Away, REMEMBERED};
use crate::budget::Budget;
use crate::config::Config;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Answer {
    pub status: u16,
    pub body: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Failure {
    /// Too little of the budget was left to start the call; nothing was sent.
    NoTimeLeft,
    /// No connection was made — the name did not resolve, or the connection was refused or timed
    /// out — so the request never left: a retry cannot make it arrive twice.
    Unreached(String),
    /// The call was made and did not produce an answer: the transport's own words. The request may
    /// have arrived.
    Transport(String),
}

pub struct Http {
    agent: Agent,
    call_cap: Duration,
    connect_cap: Duration,
    retries: u32,
    retry_delay: Duration,
    token: Option<String>,
    patient: bool,
    state_root: std::path::PathBuf,
}

impl Http {
    pub fn new(config: &Config) -> Self {
        let tls = TlsConfig::builder()
            .root_certs(RootCerts::from(crate::tls::trust_anchors()))
            .build();
        let agent = Agent::config_builder()
            .tls_config(tls)
            .http_status_as_error(false)
            .build()
            .into();
        Self {
            agent,
            call_cap: config.timeout,
            connect_cap: config.connect_timeout,
            retries: config.retries,
            retry_delay: config.retry_delay,
            token: config.token.clone(),
            patient: false,
            state_root: config.state_root.clone(),
        }
    }

    /// The same client for work the agent does not wait for, and for the installer: it asks even
    /// while the machine remembers the service away, and retries as curl does.
    #[must_use]
    pub fn patient(mut self) -> Self {
        self.patient = true;
        self
    }

    /// The same client, sending no key: for files Council serves to anyone (the hooks archive's
    /// digest, the installer). In a chat this process's token is the dialog user's.
    #[must_use]
    pub fn anonymous(mut self) -> Self {
        self.token = None;
        self
    }

    pub fn get(&self, url: &str, budget: &Budget) -> Result<Answer, Failure> {
        self.get_within(url, budget, self.call_cap)
    }

    /// A GET whose own limit is `cap` rather than the configured timeout — still inside the budget.
    pub fn get_within(&self, url: &str, budget: &Budget, cap: Duration) -> Result<Answer, Failure> {
        let limit = budget.wait(cap).ok_or(Failure::NoTimeLeft)?;
        self.once(
            url,
            |answer: &Answer| answer.status,
            || {
                let request = self.authorised(self.agent.get(url));
                let request = request
                    .config()
                    .timeout_global(Some(limit))
                    .timeout_connect(Some(self.connect_cap.min(limit)))
                    .build();
                answer(request.call())
            },
        )
    }

    /// A GET whose body is written into `file` as it arrives — a file Council serves, such as the
    /// hooks archive, which is larger than a body held in memory should be. The status; `file` is
    /// written only for a 2xx answer.
    pub fn download_within(
        &self,
        url: &str,
        budget: &Budget,
        cap: Duration,
        file: &std::path::Path,
    ) -> Result<u16, Failure> {
        let limit = budget.wait(cap).ok_or(Failure::NoTimeLeft)?;
        self.once(
            url,
            |status: &u16| *status,
            || {
                let request = self.authorised(self.agent.get(url));
                let request = request
                    .config()
                    .timeout_global(Some(limit))
                    .timeout_connect(Some(self.connect_cap.min(limit)))
                    .build();
                let mut response = request.call().map_err(failure)?;
                let status = response.status().as_u16();
                if (200..300).contains(&status) {
                    let broke = |error: std::io::Error| Failure::Transport(error.to_string());
                    let mut out = std::fs::File::create(file).map_err(broke)?;
                    std::io::copy(&mut response.body_mut().as_reader(), &mut out).map_err(broke)?;
                }
                Ok(status)
            },
        )
    }

    pub fn post_json(&self, url: &str, body: &str, budget: &Budget) -> Result<Answer, Failure> {
        self.post_json_within(url, body, budget, self.call_cap)
    }

    /// A JSON POST whose own limit is `cap` rather than the configured timeout — still inside the budget.
    pub fn post_json_within(
        &self,
        url: &str,
        body: &str,
        budget: &Budget,
        cap: Duration,
    ) -> Result<Answer, Failure> {
        let limit = budget.wait(cap).ok_or(Failure::NoTimeLeft)?;
        self.once(
            url,
            |answer: &Answer| answer.status,
            || {
                let request = self.authorised(self.agent.post(url));
                let request = request
                    .header("Content-Type", "application/json")
                    .config()
                    .timeout_global(Some(limit))
                    .timeout_connect(Some(self.connect_cap.min(limit)))
                    .build();
                answer(request.send(body))
            },
        )
    }

    /// A JSON PUT, once, within `cap` and the budget: for a write that replaces what it names, so a
    /// lost answer is mended by the next one rather than by a retry.
    pub fn put_json_within(
        &self,
        url: &str,
        body: &str,
        budget: &Budget,
        cap: Duration,
    ) -> Result<Answer, Failure> {
        let limit = budget.wait(cap).ok_or(Failure::NoTimeLeft)?;
        self.once(
            url,
            |answer: &Answer| answer.status,
            || {
                let request = self.authorised(self.agent.put(url));
                let request = request
                    .header("Content-Type", "application/json")
                    .config()
                    .timeout_global(Some(limit))
                    .timeout_connect(Some(self.connect_cap.min(limit)))
                    .build();
                answer(request.send(body))
            },
        )
    }

    /// A JSON POST retried on `hook_curl_with_retry`'s schedule (the module's first paragraph).
    pub fn post_json_retrying(
        &self,
        url: &str,
        body: &str,
        budget: &Budget,
    ) -> Result<Answer, Failure> {
        self.retrying(url, budget, |limit| {
            let request = self.authorised(self.agent.post(url));
            let request = request
                .header("Content-Type", "application/json")
                .config()
                .timeout_global(Some(limit))
                .timeout_connect(Some(self.connect_cap.min(limit)))
                .build();
            request.send(body)
        })
    }

    /// A GET retried on the same schedule.
    pub fn get_retrying(&self, url: &str, budget: &Budget) -> Result<Answer, Failure> {
        self.retrying(url, budget, |limit| {
            let request = self.authorised(self.agent.get(url));
            let request = request
                .config()
                .timeout_global(Some(limit))
                .timeout_connect(Some(self.connect_cap.min(limit)))
                .build();
            request.call()
        })
    }

    /// `send` with the attempt's limit, again while the answer is transient and a whole attempt
    /// still fits curl's `--retry-max-time`: what was left after one attempt, in whole seconds. A
    /// client the agent waits for stops at an answer that says the service is away.
    fn retrying<F>(&self, url: &str, budget: &Budget, send: F) -> Result<Answer, Failure>
    where
        F: Fn(Duration) -> Result<ureq::http::Response<ureq::Body>, ureq::Error>,
    {
        let away = Away::of(&self.state_root, url);
        self.spare(&away)?;
        let window = budget
            .left()
            .map(|left| Duration::from_secs(left.saturating_sub(self.call_cap).as_secs()));
        let started = Instant::now();
        let mut attempt = 0;
        loop {
            let Some(limit) = budget.wait(self.call_cap) else {
                return Err(Failure::NoTimeLeft);
            };
            let sent = send(limit);
            let transient = is_transient(&sent);
            let result = answer(sent);
            let away_now = self.heard(&away, result.as_ref().map(|answer| answer.status));
            let in_window = window.is_none_or(|w| !w.is_zero() && started.elapsed() < w);
            let spared = away_now && !self.patient;
            if !transient || spared || attempt >= self.retries || !in_window {
                return result;
            }
            std::thread::sleep(self.retry_delay);
            attempt += 1;
        }
    }

    /// One request to `url`, guarded by the machine's memory of its service.
    fn once<T>(
        &self,
        url: &str,
        status: impl Fn(&T) -> u16,
        send: impl FnOnce() -> Result<T, Failure>,
    ) -> Result<T, Failure> {
        let away = Away::of(&self.state_root, url);
        self.spare(&away)?;
        let result = send();
        self.heard(&away, result.as_ref().map(status));
        result
    }

    /// A client the agent waits for does not ask a service the machine remembers away.
    fn spare(&self, away: &Away) -> Result<(), Failure> {
        match away.recalled().filter(|_| !self.patient) {
            Some(cause) => Err(Failure::Unreached(format!(
                "{cause} (remembered on this machine: not asked again for up to {} s)",
                REMEMBERED.as_secs()
            ))),
            None => Ok(()),
        }
    }

    /// What an answer tells the machine about the service; whether it now remembers it away.
    fn heard(&self, away: &Away, heard: Result<u16, &Failure>) -> bool {
        let cause = match heard {
            Ok(status @ 502..=504) => Some(format!("AI Council answered HTTP {status}")),
            Err(Failure::Unreached(why)) => Some(format!("AI Council could not be reached: {why}")),
            Err(Failure::Transport(why)) if !self.patient => {
                Some(format!("AI Council did not answer: {why}"))
            }
            Ok(_) => {
                away.forget();
                None
            }
            Err(_) => None,
        };
        if let Some(cause) = &cause {
            away.remember(cause);
        }
        cause.is_some()
    }

    fn authorised<B>(&self, request: RequestBuilder<B>) -> RequestBuilder<B> {
        match &self.token {
            Some(token) => request.header("Authorization", format!("Bearer {token}")),
            None => request,
        }
    }
}

/// What curl calls transient: a timeout, or HTTP 408, 429, 500, 502, 503, 504.
fn is_transient(sent: &Result<ureq::http::Response<ureq::Body>, ureq::Error>) -> bool {
    match sent {
        Ok(response) => matches!(
            response.status().as_u16(),
            408 | 429 | 500 | 502 | 503 | 504
        ),
        Err(ureq::Error::Timeout(_)) => true,
        Err(ureq::Error::Io(io)) => io.kind() == std::io::ErrorKind::TimedOut,
        Err(_) => false,
    }
}

fn answer(sent: Result<ureq::http::Response<ureq::Body>, ureq::Error>) -> Result<Answer, Failure> {
    let mut response = sent.map_err(failure)?;
    let status = response.status().as_u16();
    let body = response
        .body_mut()
        .read_to_string()
        .map_err(|error| Failure::Transport(error.to_string()))?;
    Ok(Answer { status, body })
}

fn failure(error: ureq::Error) -> Failure {
    use std::io::ErrorKind;
    use ureq::Timeout;
    let unreached = match &error {
        ureq::Error::HostNotFound | ureq::Error::ConnectionFailed => true,
        ureq::Error::Timeout(Timeout::Resolve | Timeout::Connect) => true,
        ureq::Error::Io(io) => matches!(
            io.kind(),
            ErrorKind::ConnectionRefused
                | ErrorKind::AddrNotAvailable
                | ErrorKind::NetworkUnreachable
                | ErrorKind::HostUnreachable
        ),
        _ => false,
    };
    if unreached {
        Failure::Unreached(error.to_string())
    } else {
        Failure::Transport(error.to_string())
    }
}

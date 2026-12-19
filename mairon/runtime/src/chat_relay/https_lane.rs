use super::{destinations::Destination, ledger::canonical_uuid, lifecycle::Profile};
use reqwest::{
    blocking::{Client, Request, Response},
    header::{HeaderValue, AUTHORIZATION, CONTENT_TYPE},
    redirect::Policy,
    Url,
};
use serde_json::{json, Value};
use std::{io::Read, time::Duration};

const MAX_REPLY: usize = 65_536;
const TIMEOUT: Duration = Duration::from_secs(8);

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Error {
    Scope,
    Unavailable,
    InvalidReply,
}

/// A transport bound to one server-chosen registry entry and revision. This
/// paired route uses this client for bounded reads and the guarded plain-send path.
pub(crate) struct HttpsLane<'a> {
    client: Client,
    id: &'a str,
    url: Url,
    authorization: HeaderValue,
}

impl<'a> HttpsLane<'a> {
    pub(crate) fn from_registry(
        lane: &'a Destination,
        profile: &Profile,
        paired_bearer: &[u8],
        expected_revision: &str,
    ) -> Result<Self, Error> {
        if lane.revision(paired_bearer) != expected_revision {
            return Err(Error::Scope);
        }
        let (origin, token) = lane.https_pair(profile).map_err(|_| Error::Unavailable)?;
        let url = Url::parse(&format!("{origin}/v1/chat")).map_err(|_| Error::Unavailable)?;
        let mut authorization =
            HeaderValue::from_str(&format!("Bearer {token}")).map_err(|_| Error::Unavailable)?;
        authorization.set_sensitive(true);
        Ok(Self {
            client: client()?,
            id: lane.id(),
            url,
            authorization,
        })
    }

    fn request(&self, body: &Value) -> Result<Request, Error> {
        // The app routes by stable lane id, never a caller-provided origin.
        let Some(fields) = body.as_object() else {
            return Err(Error::Scope);
        };
        let safe_shape = match body["op"].as_str() {
            Some("ping") => fields.len() == 2,
            Some("status") => fields.len() == 3 && body["id"].as_str().is_some_and(canonical_uuid),
            Some("send") => {
                fields.len() == 4
                    && body["id"].as_str().is_some_and(canonical_uuid)
                    && body["text"].as_str().is_some_and(|text| {
                        !text.trim().is_empty()
                            && text.chars().count() <= 12_000
                            && !text.contains('\0')
                    })
            }
            _ => false,
        };
        if body["lane"] != self.id || !safe_shape {
            return Err(Error::Scope);
        }
        self.client
            .post(self.url.clone())
            .header(AUTHORIZATION, self.authorization.clone())
            .header(CONTENT_TYPE, "application/json")
            .body(body.to_string())
            .build()
            .map_err(|_| Error::Unavailable)
    }

    fn read(&self, body: &Value) -> Result<Value, Error> {
        let request = self.request(body)?;
        let response = self
            .client
            .execute(request)
            .map_err(|_| Error::Unavailable)?;
        decode_json(response, &self.url)
    }

    pub(crate) fn ping(&self) -> Result<Value, Error> {
        let result = self.read(&json!({"op":"ping","lane":self.id}))?;
        if result["ok"] != true {
            return Err(Error::Unavailable);
        }
        Ok(result)
    }

    pub(crate) fn same_credential(&self, lane: &Destination, profile: &Profile) -> bool {
        lane.id() == self.id
            && lane.https_pair(profile).is_ok_and(|(origin, token)| {
                format!("{origin}/v1/chat") == self.url.as_str()
                    && HeaderValue::from_str(&format!("Bearer {token}"))
                        .is_ok_and(|header| header == self.authorization)
            })
    }

    pub(crate) fn send_text(
        &self,
        lane: &Destination,
        profile: &Profile,
        draft: &super::external_send::Draft<'_>,
    ) -> Result<Value, Error> {
        if !self.same_credential(lane, profile) {
            return Err(Error::Scope);
        }
        let result =
            self.read(&json!({"op":"send","lane":self.id,"id":draft.id(),"text":draft.text()}))?;
        scoped_status(&result, self.id, draft.id(), draft.text())
    }

    /// Only an already-held, exact lane/id/draft may consume a remote receipt.
    pub(crate) fn status(&self, id: &str, original_text: &str) -> Result<Value, Error> {
        let result = self.read(&json!({"op":"status","lane":self.id,"id":id}))?;
        scoped_status(&result, self.id, id, original_text)
    }
}

fn scoped_status(
    result: &Value,
    lane: &str,
    id: &str,
    original_text: &str,
) -> Result<Value, Error> {
    if result["id"] != id
        || (!result["lane"].is_null() && result["lane"] != lane)
        || result["text"] != original_text
        || !matches!(
            result["state"].as_str(),
            Some("pending" | "replied" | "uncertain")
        )
        || (result["state"] == "replied" && !result["reply"].is_string())
    {
        return Err(Error::InvalidReply);
    }
    // Media payloads require their own scoped reader. Do not report a
    // partial receipt as complete or copy unknown attachment descriptors.
    if !result["media"].is_null() && !result["media"].as_array().is_some_and(Vec::is_empty) {
        return Err(Error::InvalidReply);
    }
    for key in ["message_id", "reply_id"] {
        if !result[key].is_null()
            && !result[key]
                .as_str()
                .is_some_and(|s| !s.trim().is_empty() && s.chars().count() <= 512)
        {
            return Err(Error::InvalidReply);
        }
    }
    let mut receipt = json!({"id":id,"lane":lane,"state":result["state"],"text":original_text});
    for key in ["reply", "media", "message_id", "reply_id"] {
        if let Some(value) = result.get(key) {
            receipt[key] = value.clone();
        }
    }
    if let Some(track) = result["track"].as_str() {
        let mut chars = track.bytes();
        if (2..=81).contains(&track.len())
            && chars.next().is_some_and(|b| b.is_ascii_alphanumeric())
            && chars.all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
        {
            receipt["track"] = json!(track);
        }
    }
    Ok(receipt)
}

fn client() -> Result<Client, Error> {
    pinned_client_builder()
        .https_only(true)
        .build()
        .map_err(|_| Error::Unavailable)
}

fn pinned_client_builder() -> reqwest::blocking::ClientBuilder {
    Client::builder()
        .no_proxy()
        .redirect(Policy::none())
        .connect_timeout(TIMEOUT)
        .timeout(TIMEOUT)
}

fn decode_json(response: Response, expected: &Url) -> Result<Value, Error> {
    if response.url() != expected || response.status() != reqwest::StatusCode::OK {
        return Err(Error::Unavailable);
    }
    if response
        .content_length()
        .is_some_and(|len| len > MAX_REPLY as u64)
    {
        return Err(Error::InvalidReply);
    }
    let mut bytes = Vec::new();
    response
        .take((MAX_REPLY + 1) as u64)
        .read_to_end(&mut bytes)
        .map_err(|_| Error::Unavailable)?;
    if bytes.len() > MAX_REPLY {
        return Err(Error::InvalidReply);
    }
    serde_json::from_slice::<Value>(&bytes)
        .ok()
        .filter(Value::is_object)
        .ok_or(Error::InvalidReply)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn external_requests_can_only_use_the_exact_bound_origin_and_valid_shape() {
        let mut auth = HeaderValue::from_static("Bearer synthetic-fixture-only");
        auth.set_sensitive(true);
        let lane = HttpsLane {
            client: client().unwrap(),
            id: "fixture",
            url: Url::parse("https://example.invalid:10000/v1/chat").unwrap(),
            authorization: auth,
        };
        assert_eq!(
            lane.request(&json!({"op":"ping","lane":"another"})).err(),
            Some(Error::Scope)
        );
        assert_eq!(
            lane.request(&json!({"op":"send","lane":"fixture"})).err(),
            Some(Error::Scope)
        );
        assert_eq!(
            lane.request(&json!({"op":"ping","lane":"fixture","origin":"https://wrong.invalid"}))
                .err(),
            Some(Error::Scope)
        );
        assert_eq!(
            lane.request(&json!({"op":"status","lane":"fixture","id":"bad"}))
                .err(),
            Some(Error::Scope)
        );
        let id = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
        let draft =
            json!({"op":"send","lane":"fixture","id":id,"text":"Exact fileless fixture draft"});
        let send = lane.request(&draft).unwrap();
        assert_eq!(send.method(), reqwest::Method::POST);
        assert_eq!(send.url().as_str(), "https://example.invalid:10000/v1/chat");
        assert!(send.headers()[AUTHORIZATION].is_sensitive());
        assert_eq!(
            serde_json::from_slice::<Value>(send.body().unwrap().as_bytes().unwrap()).unwrap(),
            draft
        );
        let mut reroute = draft.clone();
        reroute["origin"] = json!("https://unconfigured.invalid");
        assert_eq!(lane.request(&reroute).err(), Some(Error::Scope));
        reroute.as_object_mut().unwrap().remove("origin");
        reroute["lane"] = json!("another");
        assert_eq!(lane.request(&reroute).err(), Some(Error::Scope));
        let ask = lane
            .request(&json!({"op":"ping","lane":"fixture"}))
            .unwrap();
        assert_eq!(ask.url().as_str(), "https://example.invalid:10000/v1/chat");
        assert!(ask.headers()[AUTHORIZATION].is_sensitive());
    }

    #[test]
    fn redirect_is_not_followed_and_never_receives_the_scoped_bearer() {
        use std::{
            io::{BufRead, BufReader, Write},
            net::TcpListener,
        };
        // This is a raw loopback-only transport-policy replay. Production also
        // requires HTTPS and therefore cannot submit to either fixture socket.
        let source = TcpListener::bind("127.0.0.1:0").unwrap();
        let sink = TcpListener::bind("127.0.0.1:0").unwrap();
        sink.set_nonblocking(true).unwrap();
        let original =
            Url::parse(&format!("http://{}/v1/chat", source.local_addr().unwrap())).unwrap();
        let redirect = format!("http://{}/v1/chat", sink.local_addr().unwrap());
        let handle = std::thread::spawn(move || {
            let (mut con, _) = source.accept().unwrap();
            con.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
            let mut reader = BufReader::new(&con);
            let mut got_auth = false;
            loop {
                let mut line = String::new();
                if reader.read_line(&mut line).unwrap() == 0 || line == "\r\n" {
                    break;
                }
                got_auth |= line
                    .trim_end()
                    .eq_ignore_ascii_case("authorization: Bearer synthetic-fixture-only");
            }
            write!(con, "HTTP/1.1 307 Temporary Redirect\r\nLocation: {redirect}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").unwrap();
            got_auth
        });
        let response = pinned_client_builder()
            .build()
            .unwrap()
            .post(original.clone())
            .bearer_auth("synthetic-fixture-only")
            .send()
            .unwrap();
        assert_eq!(response.status(), reqwest::StatusCode::TEMPORARY_REDIRECT);
        assert_eq!(decode_json(response, &original), Err(Error::Unavailable));
        assert!(handle.join().unwrap());
        assert_eq!(
            sink.accept().err().map(|e| e.kind()),
            Some(std::io::ErrorKind::WouldBlock)
        );
    }

    #[test]
    fn status_must_match_the_original_turn_and_cannot_echo_private_transport_fields() {
        let mut remote = json!({"id":"expected","state":"replied","text":"same draft","reply":"reply","message_id":"receipt","endpoint":"private"});
        let got = scoped_status(&remote, "fixture", "expected", "same draft").unwrap();
        assert_eq!(got["lane"], "fixture");
        assert!(got.get("endpoint").is_none());
        assert_eq!(
            scoped_status(&remote, "fixture", "other", "same draft"),
            Err(Error::InvalidReply)
        );
        assert_eq!(
            scoped_status(&remote, "fixture", "expected", "changed draft"),
            Err(Error::InvalidReply)
        );
        remote["lane"] = json!("other");
        assert_eq!(
            scoped_status(&remote, "fixture", "expected", "same draft"),
            Err(Error::InvalidReply)
        );
    }
}

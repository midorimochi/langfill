//! LangFill の翻訳サーバーの「配る側」。`mctl serve`（Python。`mctl/server.py`）と同じ API を、同じ DB で出す。
//!
//!     GET  /v1/bundle/{言語}/{jar の SHA1}.json   その jar の束
//!     POST /v1/lookup                             (名前空間, キー, 原文のハッシュ) で訳を引く
//!     POST /v1/request                            訳の依頼を列に入れる（訳すのはワーカー。`mctl work`）
//!     GET  /v1/health                             動いているかの確認
//!
//! サーバーは訳さない。DB（SQLite。作るのは `mctl`）を読んで配り、依頼を列（`requests` 表）に入れるだけ。
//! 答えの本文・ETag は Python の版と 1 バイトも違わないようにしてある（`tools/compare_servers.py` で確かめる）。
//! 配る訳の選び方・検査する形・上限を変える時は、`mctl/server.py`・`mctl/bundle.py`・`mctl/export.py` と一緒に直す。
//!
//! 受け取る値は、形を確かめてから使う。SQL には値を埋め込まず、必ず引数で渡す。IP は記録に残さない。

mod api;
mod db;
mod json;

use std::collections::{HashMap, HashSet, VecDeque};
use std::convert::Infallible;
use std::net::SocketAddr;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use bytes::Bytes;
use http_body_util::{BodyExt, Full, Limited};
use hyper::body::Incoming;
use hyper::header::{HeaderName, HeaderValue};
use hyper::server::conn::http1;
use hyper::service::service_fn;
use hyper::{Method, Request, Response};
use hyper_util::rt::{TokioIo, TokioTimer};
use tokio::net::TcpListener;

/// 配る時のラベルの優先の順の既定（`mctl/__main__.py` の SERVE_LABELS と同じにする）
const SERVE_LABELS: &[&str] = &["pack-human", "claude-code", "pack-machine", "claude-haiku-5-5", "tr→nano→mini", "sarashina3.2-mini-thinking", "nano→mini"];
/// MOD 単位で切り替えるラベルの既定（SERVE_WHOLE と同じにする）
const SERVE_WHOLE: &[&str] = &["claude-code"];
/// 何も送ってこない接続を持ち続けない
const IDLE: Duration = Duration::from_secs(30);
/// DB を読むスレッドの数（1 つずつ接続を持つ）
const DB_THREADS: usize = 2;

/// サーバーの設定。数字は引数で変えられる（名前と既定は `mctl serve` と同じ）。
pub struct Config {
	pub db_path: String,
	pub host: String,
	pub port: u16,
	/// 配る時のラベルの優先の順
	pub labels: Vec<String>,
	/// MOD 単位で切り替えるラベル
	pub whole: Vec<String>,
	pub locales: HashSet<String>,
	/// CF-Connecting-IP を信じるか（トンネルの後ろに置く時だけ）
	pub trust_cf: bool,
	// 1 つの IP が 1 分にできる回数
	pub bundle_per_min: u64,
	pub lookup_per_min: u64,
	pub request_per_min: u64,
	// 1 回の呼び出しの大きさ
	pub max_body: usize,
	pub max_lookup_items: usize,
	pub max_request_jars: usize,
	// 列の長さ。1 つの IP が 1 日に新しく列に入れられる数と、待っている依頼の全体の上限
	pub new_jars_per_day: u64,
	pub max_queued: i64,
	/// 処理の済んだ jar を、もう一度列に入れるまでの時間
	pub requeue_hours: i64,
	/// jar が無かった依頼を、頼まれた時にもう一度列に入れるまでの日数
	pub retry_unavailable_days: i64,
	// キャッシュの期限（秒）。そろった束・途中の束
	pub cache_complete: u64,
	pub cache_partial: u64,
}

impl Config {
	fn defaults() -> Config {
		Config {
			db_path: String::new(),
			host: "127.0.0.1".into(),
			port: 8787,
			labels: SERVE_LABELS.iter().map(|s| s.to_string()).collect(),
			whole: SERVE_WHOLE.iter().map(|s| s.to_string()).collect(),
			locales: ["ja_jp".to_string()].into_iter().collect(),
			trust_cf: false,
			bundle_per_min: 600,
			lookup_per_min: 30,
			request_per_min: 6,
			max_body: 1_000_000,
			max_lookup_items: 2000,
			max_request_jars: 500,
			new_jars_per_day: 600,
			max_queued: 5000,
			requeue_hours: 24,
			retry_unavailable_days: 7,
			cache_complete: 3600,
			cache_partial: 300,
		}
	}

	fn from_args(args: &[String]) -> Result<Config, String> {
		let mut cfg = Config::defaults();
		let mut i = 0;
		// 値を 1 つ取る
		fn one<'a>(args: &'a [String], i: &mut usize) -> Result<&'a str, String> {
			*i += 1;
			args.get(*i).map(|s| s.as_str()).ok_or_else(|| format!("{} に値が無い", args[*i - 1]))
		}
		// 次の `--` で始まる引数の前までを取る
		fn many(args: &[String], i: &mut usize) -> Vec<String> {
			let mut out = Vec::new();
			while *i + 1 < args.len() && !args[*i + 1].starts_with("--") {
				*i += 1;
				out.push(args[*i].clone());
			}
			out
		}
		fn number<T: std::str::FromStr>(name: &str, value: &str) -> Result<T, String> {
			value.parse().map_err(|_| format!("{name} の値が数字でない: {value}"))
		}
		while i < args.len() {
			let name = args[i].as_str();
			match name {
				"--db" => cfg.db_path = one(args, &mut i)?.to_string(),
				"--host" => cfg.host = one(args, &mut i)?.to_string(),
				"--port" => cfg.port = number(name, one(args, &mut i)?)?,
				"--labels" => {
					cfg.labels = many(args, &mut i);
					if cfg.labels.is_empty() {
						return Err("--labels に値が無い".into());
					}
				}
				"--whole" => cfg.whole = many(args, &mut i),
				"--trust-cf" => cfg.trust_cf = true,
				"--bundle-per-min" => cfg.bundle_per_min = number(name, one(args, &mut i)?)?,
				"--lookup-per-min" => cfg.lookup_per_min = number(name, one(args, &mut i)?)?,
				"--request-per-min" => cfg.request_per_min = number(name, one(args, &mut i)?)?,
				"--new-jars-per-day" => cfg.new_jars_per_day = number(name, one(args, &mut i)?)?,
				"--max-queued" => cfg.max_queued = number(name, one(args, &mut i)?)?,
				_ => return Err(format!("知らない引数: {name}")),
			}
			i += 1;
		}
		if cfg.db_path.is_empty() {
			return Err("--db <SQLite のファイル> が要る".into());
		}
		Ok(cfg)
	}
}

/// IP ごとの回数の制限。メモリーの中にだけ持ち、時間が過ぎた分は捨てる（IP を保存しない）。
pub struct Limiter {
	hits: Mutex<HashMap<(&'static str, String), VecDeque<(Instant, u64)>>>,
}

impl Limiter {
	pub fn new() -> Limiter {
		Limiter { hits: Mutex::new(HashMap::new()) }
	}

	/// その IP の、window の中の合計が limit を越えなければ数えて true。越えるなら数えずに false。
	pub fn allow(&self, name: &'static str, ip: &str, limit: u64, window: Duration) -> bool {
		let now = Instant::now();
		let mut hits = self.hits.lock().unwrap_or_else(|e| e.into_inner());
		if hits.len() > 20000 {
			// 古い記録を掃除する
			hits.retain(|_, log| log.back().is_some_and(|last| now.duration_since(last.0) <= Duration::from_secs(86400)));
		}
		let log = hits.entry((name, ip.to_string())).or_default();
		while log.front().is_some_and(|first| now.duration_since(first.0) > window) {
			log.pop_front();
		}
		if log.iter().map(|hit| hit.1).sum::<u64>() + 1 > limit {
			return false;
		}
		log.push_back((now, 1));
		true
	}
}

/// 呼び出しを断る。(HTTP の状態, 理由の名前)。
pub struct Refuse(pub u16, pub &'static str);

/// 答え。(状態, 本文の JSON（無ければ None）, ヘッダー)。
pub struct Reply {
	pub status: u16,
	pub body: Option<String>,
	pub headers: Vec<(&'static str, String)>,
}

/// 処理の失敗。断る（Refuse）か、中の失敗（外には種類の名前も出さない）。
pub enum Fail {
	Refuse(Refuse),
	Internal(String),
}

impl From<Refuse> for Fail {
	fn from(r: Refuse) -> Fail {
		Fail::Refuse(r)
	}
}

impl From<rusqlite::Error> for Fail {
	fn from(e: rusqlite::Error) -> Fail {
		// 手元に出すのは種類の名前だけ（中身に値が入ることがある）
		let kind = match &e {
			rusqlite::Error::SqliteFailure(code, _) => format!("SqliteFailure({:?})", code.code),
			other => format!("{other:?}").split(['(', ' ', '{']).next().unwrap_or("Error").to_string(),
		};
		Fail::Internal(kind)
	}
}

struct App {
	cfg: Config,
	limiter: Limiter,
	pool: db::Pool,
}

fn no_store() -> Vec<(&'static str, String)> {
	vec![("Cache-Control", "no-store".to_string())]
}

/// 本文を読む。長さが書いていなければ 411、大きすぎれば 413、JSON のオブジェクトでなければ 400。
async fn read_json(req: Request<Incoming>, max_body: usize) -> Result<serde_json::Value, Refuse> {
	let length = req.headers().get("content-length").and_then(|v| v.to_str().ok()).unwrap_or("").trim().to_string();
	if length.is_empty() || !length.bytes().all(|b| b.is_ascii_digit()) {
		return Err(Refuse(411, "length_required"));
	}
	if length.len() > 12 || length.parse::<usize>().map_or(true, |n| n > max_body) {
		return Err(Refuse(413, "too_large"));
	}
	let body = match tokio::time::timeout(IDLE, Limited::new(req.into_body(), max_body).collect()).await {
		Ok(Ok(body)) => body.to_bytes(),
		_ => return Err(Refuse(400, "bad_json")),
	};
	match serde_json::from_slice::<serde_json::Value>(&body) {
		Ok(value) if value.is_object() => Ok(value),
		_ => Err(Refuse(400, "bad_json")),
	}
}

/// 束の URL（`/v1/bundle/{言語}/{SHA1}.json`）から、言語と SHA1 の所を取る。形が違えば None。
fn bundle_path(path: &str) -> Option<(&str, &str)> {
	let rest = path.strip_prefix("/v1/bundle/")?;
	let (locale, file) = rest.split_once('/')?;
	let sha1 = file.strip_suffix(".json")?;
	if locale.is_empty() || sha1.is_empty() || file.contains('/') {
		return None;
	}
	Some((locale, sha1))
}

async fn work(app: &Arc<App>, req: Request<Incoming>, ip: &str) -> Result<Reply, Fail> {
	let path = req.uri().path().to_string();
	let etag = req.headers().get("if-none-match").and_then(|v| v.to_str().ok()).map(|s| s.trim().to_string());
	let minute = Duration::from_secs(60);
	match *req.method() {
		Method::GET | Method::HEAD => {
			if path == "/v1/health" {
				return Ok(Reply { status: 200, body: Some("{\"ok\":true}".into()), headers: no_store() });
			}
			let Some((locale, sha1)) = bundle_path(&path) else {
				return Err(Refuse(404, "not_found").into());
			};
			if !app.limiter.allow("bundle", ip, app.cfg.bundle_per_min, minute) {
				return Err(Refuse(429, "rate_limited").into());
			}
			let (locale, sha1, shared) = (locale.to_string(), sha1.to_string(), app.clone());
			app.pool.run(move |db| api::handle_bundle(&shared.cfg, db, &locale, &sha1, etag.as_deref())).await
		}
		Method::POST => match path.as_str() {
			"/v1/lookup" => {
				if !app.limiter.allow("lookup", ip, app.cfg.lookup_per_min, minute) {
					return Err(Refuse(429, "rate_limited").into());
				}
				let body = read_json(req, app.cfg.max_body).await?;
				let shared = app.clone();
				app.pool.run(move |db| api::handle_lookup(&shared.cfg, db, &body, etag.as_deref())).await
			}
			"/v1/request" => {
				if !app.limiter.allow("request", ip, app.cfg.request_per_min, minute) {
					return Err(Refuse(429, "rate_limited").into());
				}
				let body = read_json(req, app.cfg.max_body).await?;
				let (shared, ip) = (app.clone(), ip.to_string());
				app.pool.run(move |db| api::handle_request(&shared.cfg, db, &shared.limiter, &ip, &body)).await
			}
			_ => Err(Refuse(404, "not_found").into()),
		},
		_ => Err(Refuse(501, "unsupported_method").into()),
	}
}

async fn serve(app: Arc<App>, req: Request<Incoming>, peer: SocketAddr) -> Result<Response<Full<Bytes>>, Infallible> {
	let method = req.method().clone();
	let shown: String = req.uri().path().chars().take(80).collect();
	let ip = match req.headers().get("cf-connecting-ip").and_then(|v| v.to_str().ok()) {
		Some(value) if app.cfg.trust_cf && !value.is_empty() => value.chars().take(64).collect(),
		_ => peer.ip().to_string(),
	};
	let reply = match work(&app, req, &ip).await {
		Ok(reply) => reply,
		Err(Fail::Refuse(Refuse(status, reason))) => {
			let mut headers = no_store();
			if method == Method::POST {
				// 本文を読まずに断った時、同じ接続を使い回すと、残った本文が次の要求として読まれる。
				// 断った POST の後は接続を閉じる
				headers.push(("Connection", "close".into()));
			}
			if status == 429 {
				headers.push(("Retry-After", "60".into()));
			}
			Reply { status, body: Some(format!("{{\"error\":{}}}", json::string(reason))), headers }
		}
		Err(Fail::Internal(kind)) => {
			// 中の失敗は外に出さない（種類の名前だけを手元に出す）
			eprintln!("[server] {method} {shown}: {kind}");
			Reply { status: 500, body: Some("{\"error\":\"internal\"}".into()), headers: no_store() }
		}
	};
	let mut response = Response::new(Full::new(Bytes::from(reply.body.unwrap_or_default())));
	*response.status_mut() = hyper::StatusCode::from_u16(reply.status).unwrap_or(hyper::StatusCode::INTERNAL_SERVER_ERROR);
	let headers = response.headers_mut();
	headers.insert("server", HeaderValue::from_static("mctl"));
	for (name, value) in reply.headers {
		if let (Ok(name), Ok(value)) = (HeaderName::from_bytes(name.as_bytes()), HeaderValue::from_str(&value)) {
			headers.insert(name, value);
		}
	}
	if reply.status != 304 {
		headers.insert("content-type", HeaderValue::from_static("application/json; charset=utf-8"));
	}
	Ok(response)
}

fn main() {
	let args: Vec<String> = std::env::args().skip(1).collect();
	if args.iter().any(|a| a == "--help" || a == "-h") {
		println!(
			"langfill-server --db <SQLite のファイル> [--host 127.0.0.1] [--port 8787] [--labels <ラベル>…] [--whole <ラベル>…]\n\
			 \x20   [--trust-cf] [--bundle-per-min 600] [--lookup-per-min 30] [--request-per-min 6]\n\
			 \x20   [--new-jars-per-day 600] [--max-queued 5000]\n\
			 引数の意味と既定は `mctl serve` と同じ。DB は `mctl` が作った物を使う（このサーバーは表を作らない）。"
		);
		return;
	}
	let cfg = match Config::from_args(&args) {
		Ok(cfg) => cfg,
		Err(message) => {
			eprintln!("{message}（--help で使い方）");
			std::process::exit(2);
		}
	};
	if let Err(message) = db::check(&cfg.db_path) {
		eprintln!("DB を開けない（{}）: {message}", cfg.db_path);
		std::process::exit(1);
	}
	let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build().expect("runtime");
	runtime.block_on(async move {
		let address = format!("{}:{}", cfg.host, cfg.port);
		let listener = match TcpListener::bind(&address).await {
			Ok(listener) => listener,
			Err(e) => {
				eprintln!("{address} で待てない: {e}");
				std::process::exit(1);
			}
		};
		println!("http://{address}/ で待っている。配るラベルの順: {}", cfg.labels.join("、"));
		let pool = db::Pool::start(&cfg.db_path, DB_THREADS);
		let app = Arc::new(App { cfg, limiter: Limiter::new(), pool });
		loop {
			let (stream, peer) = match listener.accept().await {
				Ok(pair) => pair,
				Err(_) => {
					tokio::time::sleep(Duration::from_millis(50)).await;
					continue;
				}
			};
			let app = app.clone();
			tokio::spawn(async move {
				let service = service_fn(move |req| serve(app.clone(), req, peer));
				let mut builder = http1::Builder::new();
				builder.timer(TokioTimer::new()).header_read_timeout(IDLE).title_case_headers(true);
				let _ = builder.serve_connection(TokioIo::new(stream), service).await;
			});
		}
	});
}

#[cfg(test)]
mod tests {
	use super::*;

	#[test]
	fn bundle_path_takes_locale_and_sha1() {
		assert_eq!(bundle_path("/v1/bundle/ja_jp/abc.json"), Some(("ja_jp", "abc")));
		assert_eq!(bundle_path("/v1/bundle/ja_jp/a.json.json"), Some(("ja_jp", "a.json")));
		assert_eq!(bundle_path("/v1/bundle/ja_jp/.json"), None);
		assert_eq!(bundle_path("/v1/bundle//abc.json"), None);
		assert_eq!(bundle_path("/v1/bundle/ja_jp/x/abc.json"), None);
		assert_eq!(bundle_path("/v1/bundle/ja_jp/abc"), None);
		assert_eq!(bundle_path("/v1/health"), None);
	}

	#[test]
	fn limiter_counts_per_name_and_ip() {
		let limiter = Limiter::new();
		let minute = Duration::from_secs(60);
		assert!(limiter.allow("a", "1.1.1.1", 2, minute));
		assert!(limiter.allow("a", "1.1.1.1", 2, minute));
		assert!(!limiter.allow("a", "1.1.1.1", 2, minute));
		assert!(limiter.allow("a", "2.2.2.2", 2, minute));
		assert!(limiter.allow("b", "1.1.1.1", 2, minute));
		assert!(!limiter.allow("c", "1.1.1.1", 0, minute));
	}

	#[test]
	fn args_follow_mctl_serve() {
		let args: Vec<String> = ["--db", "x.sqlite", "--labels", "a", "b", "--whole", "--port", "9000", "--trust-cf"].iter().map(|s| s.to_string()).collect();
		let cfg = Config::from_args(&args).ok().unwrap();
		assert_eq!(cfg.labels, vec!["a", "b"]);
		assert!(cfg.whole.is_empty());
		assert_eq!(cfg.port, 9000);
		assert!(cfg.trust_cf);
		assert_eq!(cfg.lookup_per_min, 30);
		assert!(Config::from_args(&["--port".to_string(), "x".to_string()]).is_err());
		assert!(Config::from_args(&[]).is_err());
	}
}

//! API の中身（`mctl/server.py` の handle_bundle・handle_lookup・handle_request と `mctl/bundle.py`）。

use std::collections::HashSet;
use std::time::Duration;

use serde_json::Value;
use sha1::{Digest, Sha1};

use crate::db::Db;
use crate::json;
use crate::{Config, Fail, Limiter, Refuse, Reply};

/// 束の形の番号（`bundle.FORMAT`）
const FORMAT: u32 = 1;

fn sha1_hex(text: &str) -> String {
	Sha1::digest(text.as_bytes()).iter().map(|b| format!("{b:02x}")).collect()
}

/// Python の正規表現の `$` は、終わりの改行 1 つの前にも合う。同じ値を通すために、その改行を外して確かめる。
fn before_dollar(text: &str) -> &str {
	text.strip_suffix('\n').unwrap_or(text)
}

fn is_hex(text: &str, len: usize) -> bool {
	let text = before_dollar(text);
	text.len() == len && text.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// `^[0-9a-f]{40}$`
fn is_sha1(text: &str) -> bool {
	is_hex(text, 40)
}

/// `^[0-9a-f]{64}$`
fn is_hash(text: &str) -> bool {
	is_hex(text, 64)
}

/// `^[a-z]{2,3}_[a-z]{2,4}$`
fn is_locale(text: &str) -> bool {
	let Some((lang, region)) = before_dollar(text).split_once('_') else { return false };
	let lower = |part: &str| part.bytes().all(|b| b.is_ascii_lowercase());
	(2..=3).contains(&lang.len()) && (2..=4).contains(&region.len()) && lower(lang) && lower(region)
}

fn check_locale<'a>(cfg: &Config, value: Option<&'a str>) -> Result<&'a str, Refuse> {
	let Some(value) = value.filter(|v| is_locale(v)) else { return Err(Refuse(400, "bad_locale")) };
	if !cfg.locales.contains(value) {
		return Err(Refuse(404, "unsupported_locale"));
	}
	Ok(value)
}

/// その jar の束。jar を取り込んでいなければ 404。
///
/// 中身: 名前空間 → キー → {"h": 原文のハッシュ, "t": 訳}。クライアントは手元の英語のハッシュが同じ時だけ当てる。
/// version は中身から作る（訳が増える・替わると変わる）。complete は片付いた割合（0〜1）。
pub fn handle_bundle(cfg: &Config, db: &mut Db, locale: &str, sha1: &str, etag: Option<&str>) -> Result<Reply, Fail> {
	check_locale(cfg, Some(locale))?;
	if !is_sha1(sha1) {
		return Err(Refuse(400, "bad_sha1").into());
	}
	let Some(source) = db.source_of(sha1)? else {
		// まだ無い。キャッシュさせない
		return Ok(Reply { status: 404, body: Some("{\"error\":\"unknown_jar\"}".into()), headers: vec![("Cache-Control", "no-store".into())] });
	};
	let best = db.served_where(
		&cfg.labels, locale, &cfg.whole,
		"s.kind = 'lang' AND s.id IN (SELECT string_id FROM string_sources WHERE source_id = :source)", Some(source),
	)?;
	// 名前空間・キーの順に並んでいる（BTreeMap）。Python の sort_keys と同じ順
	let mut entries = String::from("{");
	let mut current: Option<&str> = None;
	for ((ns, key), served) in &best {
		if current != Some(ns.as_str()) {
			if current.is_some() {
				entries.push_str("},");
			}
			json::push_string(&mut entries, ns);
			entries.push_str(":{");
			current = Some(ns.as_str());
		} else {
			entries.push(',');
		}
		json::push_string(&mut entries, key);
		entries.push_str(":{\"h\":");
		json::push_string(&mut entries, &served.src_hash);
		entries.push_str(",\"t\":");
		json::push_string(&mut entries, &served.text);
		entries.push('}');
	}
	if current.is_some() {
		entries.push('}');
	}
	entries.push('}');
	let version = &sha1_hex(&entries)[..16];
	let (total, done) = db.counts(source, &cfg.labels, locale)?;
	let complete = json::ratio(done, total);
	let whole = complete.parse::<f64>().map_or(false, |c| c >= 1.0);
	let tag = format!("\"{version}-{done}\"");
	let age = if whole { cfg.cache_complete } else { cfg.cache_partial };
	let headers = vec![("ETag", tag.clone()), ("Cache-Control", format!("public, max-age={age}"))];
	if etag == Some(tag.as_str()) {
		return Ok(Reply { status: 304, body: None, headers });
	}
	let body = format!(
		"{{\"format\":{FORMAT},\"locale\":{},\"jar\":{},\"version\":\"{version}\",\"total\":{total},\"done\":{done},\"complete\":{complete},\"entries\":{entries}}}",
		json::string(locale), json::string(sha1),
	);
	Ok(Reply { status: 200, body: Some(body), headers })
}

struct Ask<'a> {
	ns: &'a str,
	key: &'a str,
	h: &'a str,
}

/// 訳を引く。答えには ETag を付ける。同じ中身の要求に、前と同じ答えを返す時は、本文なしの 304 にする
/// （クライアントが、手元に保存した訳が変わっていないかを確かめ直すのに使う）。
pub fn handle_lookup(cfg: &Config, db: &mut Db, body: &Value, etag: Option<&str>) -> Result<Reply, Fail> {
	let locale = check_locale(cfg, body.get("locale").and_then(Value::as_str))?;
	let bad = || Fail::Refuse(Refuse(400, "bad_items"));
	let items = body.get("items").and_then(Value::as_array).filter(|items| items.len() <= cfg.max_lookup_items).ok_or_else(bad)?;
	let mut clean = Vec::with_capacity(items.len());
	for item in items {
		let text = |name: &str| item.as_object().and_then(|o| o.get(name)).and_then(Value::as_str);
		let (Some(ns), Some(key), Some(h)) = (text("ns"), text("key"), text("h")) else { return Err(bad()) };
		let (ns_len, key_len) = (ns.chars().count(), key.chars().count());
		if !is_hash(h) || ns_len == 0 || ns_len > 64 || key_len == 0 || key_len > 400 {
			return Err(bad());
		}
		clean.push(Ask { ns, key, h });
	}
	// 原文のハッシュが合うものだけを探す
	let mut ids: Vec<i64> = Vec::new();
	for part in clean.chunks(300) {
		let condition = vec!["(s.ns = ? AND s.key = ? AND s.src_hash = ?)"; part.len()].join(" OR ");
		let mut stmt = db.conn.prepare_cached(&format!("SELECT s.id FROM strings s WHERE {condition}"))?;
		let values = part.iter().flat_map(|ask| [ask.ns, ask.key, ask.h]);
		let rows = stmt.query_map(rusqlite::params_from_iter(values), |r| r.get::<_, i64>(0))?;
		for id in rows {
			ids.push(id?);
		}
	}
	// 訳を選ぶのは 1 回にまとめる。名前空間・キーの順に並んで返る
	let best = if ids.is_empty() {
		Default::default()
	} else {
		let list = ids.iter().map(|id| id.to_string()).collect::<Vec<_>>().join(",");
		db.served_where(&cfg.labels, locale, &cfg.whole, &format!("s.id IN ({list})"), None)?
	};
	let mut found = String::from("[");
	for (i, ((ns, key), served)) in best.iter().enumerate() {
		if i > 0 {
			found.push(',');
		}
		found.push_str("{\"ns\":");
		json::push_string(&mut found, ns);
		found.push_str(",\"key\":");
		json::push_string(&mut found, key);
		found.push_str(",\"h\":");
		json::push_string(&mut found, &served.src_hash);
		found.push_str(",\"t\":");
		json::push_string(&mut found, &served.text);
		found.push('}');
	}
	found.push(']');
	// ETag には聞かれた中身も混ぜる（別のことを聞いて、たまたま同じ訳が返る時に 304 にしない）
	let mut mixed = String::from("[[");
	for (i, ask) in clean.iter().enumerate() {
		if i > 0 {
			mixed.push(',');
		}
		mixed.push_str("{\"ns\":");
		json::push_string(&mut mixed, ask.ns);
		mixed.push_str(",\"key\":");
		json::push_string(&mut mixed, ask.key);
		mixed.push_str(",\"h\":");
		json::push_string(&mut mixed, ask.h);
		mixed.push('}');
	}
	mixed.push_str("],");
	mixed.push_str(&found);
	mixed.push(']');
	let tag = format!("\"{}\"", &sha1_hex(&mixed)[..16]);
	let headers = vec![("ETag", tag.clone()), ("Cache-Control", "no-store".to_string())];
	if etag == Some(tag.as_str()) {
		return Ok(Reply { status: 304, body: None, headers });
	}
	Ok(Reply { status: 200, body: Some(format!("{{\"found\":{found},\"asked\":{}}}", clean.len())), headers })
}

/// 依頼を列に入れる。返す状態は jar ごとに:
/// ready（束がそろっている）・partial（束はあるが訳が途中。列に入れた）・queued（列に入れた、または入っている）・
/// unavailable（jar が無かった、または取らないと決めた。何日かたつまで試し直さない）・
/// failed（少し前に処理に失敗して、束が無い。時間がたつまで入れ直さない）・refused（上限で入れなかった）。
pub fn handle_request(cfg: &Config, db: &mut Db, limiter: &Limiter, ip: &str, body: &Value) -> Result<Reply, Fail> {
	let locale = check_locale(cfg, body.get("locale").and_then(Value::as_str))?;
	let jars = body.get("jars").and_then(Value::as_array).filter(|jars| !jars.is_empty() && jars.len() <= cfg.max_request_jars);
	let Some(jars) = jars else { return Err(Refuse(400, "bad_jars").into()) };
	let mut wanted: Vec<&str> = Vec::with_capacity(jars.len());
	for jar in jars {
		match jar.as_str().filter(|j| is_sha1(j)) {
			Some(sha1) => wanted.push(sha1),
			None => return Err(Refuse(400, "bad_sha1").into()),
		}
	}
	let mut writing = false;
	let result = request_jars(cfg, db, limiter, ip, locale, &wanted, &mut writing);
	if writing {
		// 書いた分は、全部の jar が済んでからまとめて確定する。途中で失敗した時は取り消す
		let end = if result.is_ok() { "COMMIT" } else { "ROLLBACK" };
		if let Err(e) = db.conn.execute_batch(end) {
			let _ = db.conn.execute_batch("ROLLBACK");
			return Err(e.into());
		}
	}
	let out = result?;
	let mut text = String::from("{\"jars\":{");
	for (i, (sha1, state)) in out.iter().enumerate() {
		if i > 0 {
			text.push(',');
		}
		json::push_string(&mut text, sha1);
		text.push(':');
		json::push_string(&mut text, state);
	}
	text.push_str("}}");
	Ok(Reply { status: 200, body: Some(text), headers: vec![("Cache-Control", "no-store".into())] })
}

fn request_jars<'a>(
	cfg: &Config, db: &mut Db, limiter: &Limiter, ip: &str, locale: &str, wanted: &[&'a str], writing: &mut bool,
) -> rusqlite::Result<Vec<(&'a str, &'static str)>> {
	let mut out: Vec<(&str, &'static str)> = Vec::new();
	let mut seen: HashSet<&str> = HashSet::new();
	let mut queued_now: i64 = db.conn.query_row("SELECT COUNT(*) FROM requests WHERE state = 'queued'", [], |r| r.get(0))?;
	let (requeue, retry) = (format!("-{} hours", cfg.requeue_hours), format!("-{} days", cfg.retry_unavailable_days));
	for &sha1 in wanted {
		if !seen.insert(sha1) {
			continue;
		}
		let row: Option<(i64, String, bool, bool)> = {
			let mut stmt = db.conn.prepare_cached(
				"SELECT id, state, updated > datetime('now', ?) AS recent,
                        updated > datetime('now', ?) AS missed_lately FROM requests
                  WHERE jar_sha1 = ? AND locale = ?",
			)?;
			let mut rows = stmt.query([requeue.as_str(), retry.as_str(), sha1, locale])?;
			match rows.next()? {
				Some(r) => Some((r.get(0)?, r.get(1)?, r.get::<_, Option<bool>>(2)?.unwrap_or(false), r.get::<_, Option<bool>>(3)?.unwrap_or(false))),
				None => None,
			}
		};
		let source = db.source_of(sha1)?;
		let left = match source {
			Some(id) => {
				let (total, done) = db.counts(id, &cfg.labels, locale)?;
				Some(total - done)
			}
			None => None,
		};
		if left == Some(0) {
			out.push((sha1, "ready"));
			continue;
		}
		let waiting = if source.is_some() { "partial" } else { "queued" };
		if let Some((id, state, recent, missed_lately)) = &row {
			if state == "unavailable" && *missed_lately {
				out.push((sha1, "unavailable"));
				continue;
			}
			if state == "queued" || state == "working" {
				begin(db, writing)?;
				db.conn.execute("UPDATE requests SET hits = hits + 1 WHERE id = ?", [id])?;
				out.push((sha1, waiting));
				continue;
			}
			if (state == "done" || state == "failed") && *recent {
				// 少し前に処理した jar。検査を通らない原文が残っているだけなので、すぐには列に入れ直さない。
				// 取り込む前に失敗した jar は束が無いので、partial とは答えない
				out.push((sha1, if source.is_some() { "partial" } else { "failed" }));
				continue;
			}
		}
		// 新しく列に入れる（前に done・failed・unavailable になったものは、時間がたっていれば入れ直す）
		if queued_now >= cfg.max_queued || !limiter.allow("newjar", ip, cfg.new_jars_per_day, Duration::from_secs(86400)) {
			out.push((sha1, "refused"));
			continue;
		}
		begin(db, writing)?;
		match &row {
			Some((id, ..)) => db.conn.execute(
				"UPDATE requests SET state = 'queued', hits = hits + 1, tries = 0, note = NULL,
                        updated = datetime('now') WHERE id = ?",
				[id],
			)?,
			None => db.conn.execute("INSERT INTO requests(jar_sha1, locale, state) VALUES (?, ?, 'queued')", [sha1, locale])?,
		};
		queued_now += 1;
		out.push((sha1, waiting));
	}
	Ok(out)
}

/// 最初に書く直前に、書き込みをまとめる区切りを始める。
fn begin(db: &Db, writing: &mut bool) -> rusqlite::Result<()> {
	if !*writing {
		db.conn.execute_batch("BEGIN IMMEDIATE")?;
		*writing = true;
	}
	Ok(())
}

#[cfg(test)]
mod tests {
	use super::*;

	#[test]
	fn shapes_follow_the_python_patterns() {
		let sha1 = "0123456789abcdef0123456789abcdef01234567";
		assert!(is_sha1(sha1));
		assert!(is_sha1(&format!("{sha1}\n")));
		assert!(!is_sha1(&format!("{sha1}\n\n")));
		assert!(!is_sha1(&sha1.to_uppercase()));
		assert!(!is_sha1(&sha1[1..]));
		assert!(is_hash(&format!("{sha1}{}", &sha1[..24])));
		assert!(!is_hash(sha1));
		for ok in ["ja_jp", "fil_ph", "zh_hans", "ja_jp\n"] {
			assert!(is_locale(ok), "{ok}");
		}
		for bad in ["ja", "ja_JP", "j_jp", "japa_jp", "ja_japan", "ja-jp", "ja_j", "ja_jp_x", ""] {
			assert!(!is_locale(bad), "{bad}");
		}
	}

	#[test]
	fn sha1_is_lower_hex() {
		assert_eq!(sha1_hex("abc"), "a9993e364706816aba3e25717850c26c9cd0d89d");
	}
}

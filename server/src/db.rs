//! DB（SQLite）を読む所。接続は DB のスレッド（2 本）ごとに 1 つ持ち、ワーカー（`mctl work`）と同時に使える設定（WAL）で開く。
//! 表を作るのは `mctl`（`mctl/store.py`）。このサーバーは作らず、要る表が無ければ起動の時に止まる。

use std::collections::{BTreeMap, HashMap, HashSet};
use std::rc::Rc;
use std::sync::mpsc;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use rusqlite::{named_params, params_from_iter, Connection, OpenFlags};

use crate::{Fail, Reply};

/// 訳が要る原文: 飛ばす印が無く、人の訳（MOD 自身の ja_jp）が無いか、人の訳が英語のまま（`store.NEEDS_SQL` と同じにする）。
/// 人の訳は、その原文が入っている jar が持っている訳だけを見る。取り込み元を決めずに見る時は、
/// その原文が入っている取り込み元のどれか 1 つで訳が要れば、訳が要る。取り込み元の無い原文は、同じキーの訳があれば訳不要
const NEEDS_SQL: &str = "s.skip IS NULL AND CASE WHEN EXISTS (SELECT 1 FROM string_sources x0 WHERE x0.string_id = s.id)
        THEN EXISTS (
            SELECT 1 FROM string_sources x0 WHERE x0.string_id = s.id AND NOT EXISTS (
                SELECT 1 FROM existing e
                WHERE e.key = s.key AND e.locale = :locale AND e.source_id = x0.source_id AND e.text <> s.src_text))
        ELSE NOT EXISTS (
            SELECT 1 FROM existing e
            WHERE e.key = s.key AND e.locale = :locale AND e.text <> s.src_text) END";

/// その取り込み元（jar）で訳が要る原文の条件（`store.needs_in` と同じ）。source は取り込み元の id を表す SQL の式
fn needs_in(source: &str) -> String {
	format!(
		"s.skip IS NULL AND NOT EXISTS (
        SELECT 1 FROM existing e
        WHERE e.key = s.key AND e.locale = :locale AND e.source_id = {source} AND e.text <> s.src_text)"
	)
}

pub struct Db {
	pub conn: Connection,
	/// ほかの接続が DB を書き換えると変わる番号（`PRAGMA data_version`）
	version: i64,
	/// (ラベル, 言語) → そのラベルの訳がそろっていない所。DB が書き換わるまで使い回す
	unfinished: HashMap<(String, String), Rc<Unfinished>>,
}

/// あるラベルの訳が、まだそろっていない所
struct Unfinished {
	/// 単位（取り込み元の id, 名前空間）。`store.unfinished_units` と同じ
	units: HashSet<(i64, String)>,
	/// 名前空間の全体で見た時。`store.unfinished_namespaces` と同じ。取り込み元の無い原文に使う
	namespaces: HashSet<String>,
}

/// 配ると決まった訳（原文 1 つ分）
pub struct Served {
	pub src_hash: String,
	pub text: String,
	/// ラベルの優先の順（小さいほど優先）
	order: usize,
}

/// 訳の候補（検査を通った訳 1 つ）
struct Candidate {
	/// `translations.id`（入った順）
	id: i64,
	/// `strings.id`
	string: i64,
	ns: String,
	key: String,
	src_hash: String,
	text: String,
	model: Option<String>,
}

impl Candidate {
	fn read(row: &rusqlite::Row) -> rusqlite::Result<Candidate> {
		Ok(Candidate {
			id: row.get(0)?,
			ns: row.get(1)?,
			key: row.get(2)?,
			src_hash: row.get(3)?,
			text: row.get(4)?,
			model: row.get(5)?,
			string: row.get(6)?,
		})
	}
}

/// 訳の候補を読む文の頭（後ろに条件を付ける）
const CANDIDATES: &str = "SELECT t.id, s.ns, s.key, s.src_hash, t.text, t.model, s.id FROM strings s
            JOIN translations t ON t.string_id = s.id AND t.locale = :locale AND t.status = 'ok'";

fn open(path: &str) -> rusqlite::Result<Connection> {
	// 無いファイルは作らない（DB を作るのは mctl）
	let conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX)?;
	conn.busy_timeout(Duration::from_secs(30))?;
	conn.query_row("PRAGMA journal_mode=WAL", [], |_| Ok(()))?;
	conn.execute_batch("PRAGMA synchronous=NORMAL")?;
	// 接続ごとのページのキャッシュは小さくする（常駐させた時のメモリーを抑える。読んだページは OS が覚えている）
	conn.execute_batch("PRAGMA cache_size=-512")?;
	Ok(conn)
}

/// 起動の時に、DB が開けて、要る表があることを確かめる。
pub fn check(path: &str) -> Result<(), String> {
	let conn = open(path).map_err(|e| e.to_string())?;
	let mut tables = HashSet::new();
	let mut stmt = conn.prepare("SELECT name FROM sqlite_master WHERE type = 'table'").map_err(|e| e.to_string())?;
	let rows = stmt.query_map([], |r| r.get::<_, String>(0)).map_err(|e| e.to_string())?;
	for name in rows {
		tables.insert(name.map_err(|e| e.to_string())?);
	}
	for need in ["sources", "strings", "string_sources", "existing", "translations", "requests"] {
		if !tables.contains(need) {
			return Err(format!("表 {need} が無い（DB は mctl で作る）"));
		}
	}
	let mut stmt = conn.prepare("SELECT name FROM pragma_table_info('requests')").map_err(|e| e.to_string())?;
	let rows = stmt.query_map([], |r| r.get::<_, String>(0)).map_err(|e| e.to_string())?;
	let columns: Vec<String> = rows.filter_map(|r| r.ok()).collect();
	if !columns.iter().any(|c| c == "tries") {
		return Err("requests 表が前の形（列 tries が無い）。mctl で一度開くと直る".into());
	}
	// 原文から取り込み元を引くインデックス。無いと、配る訳を選ぶたびに表の全部を読むことになる
	let indexed: i64 = conn
		.query_row("SELECT COUNT(*) FROM sqlite_master WHERE type = 'index' AND name = 'string_sources_string'", [], |r| r.get(0))
		.map_err(|e| e.to_string())?;
	if indexed == 0 {
		return Err("インデックス string_sources_string が無い。mctl で一度開くと直る".into());
	}
	Ok(())
}

impl Db {
	fn open(path: &str) -> rusqlite::Result<Db> {
		Ok(Db { conn: open(path)?, version: -1, unfinished: HashMap::new() })
	}

	/// ほかの接続が DB を書き換えていたら、使い回している「そろっていない名前空間」を捨てる。
	fn refresh(&mut self) -> rusqlite::Result<()> {
		let version: i64 = self.conn.query_row("PRAGMA data_version", [], |r| r.get(0))?;
		if version != self.version {
			self.unfinished.clear();
			self.version = version;
		}
		Ok(())
	}

	/// label の訳がまだそろっていない所（`store.unfinished_units` と `store.unfinished_namespaces` と同じ）。
	///
	/// 訳が要る原文のうち、label で検査を通った訳が無く、試した回数が 2 回より少ないものが 1 つでも残っていれば、
	/// その原文が入っている単位（取り込み元ごとの名前空間）と、その名前空間は「そろっていない」。
	fn unfinished(&mut self, label: &str, locale: &str) -> rusqlite::Result<Rc<Unfinished>> {
		let key = (label.to_string(), locale.to_string());
		if let Some(found) = self.unfinished.get(&key) {
			return Ok(found.clone());
		}
		// まだ片付いていない原文（s）の条件。needs は「訳が要る」の条件
		let open = |needs: &str| {
			format!(
				"s.kind IN ('lang', 'quest') AND {needs}
              AND NOT EXISTS (SELECT 1 FROM translations t WHERE t.string_id = s.id AND t.locale = :locale
                              AND t.model = :label AND t.status IN ('ok', 'same'))
              AND (SELECT COUNT(*) FROM translations t WHERE t.string_id = s.id AND t.locale = :locale
                   AND t.model = :label) < 2"
			)
		};
		let mut namespaces = HashSet::new();
		{
			let mut stmt =
				self.conn.prepare_cached(&format!("SELECT DISTINCT s.ns FROM strings s\n            WHERE {}", open(NEEDS_SQL)))?;
			let rows = stmt.query_map(named_params! {":locale": locale, ":label": label}, |r| r.get::<_, String>(0))?;
			for ns in rows {
				namespaces.insert(ns?);
			}
		}
		let mut units = HashSet::new();
		{
			let mut stmt = self.conn.prepare_cached(&format!(
				"SELECT DISTINCT x.source_id, s.ns FROM strings s JOIN string_sources x ON x.string_id = s.id\n            WHERE {}",
				open(&needs_in("x.source_id"))
			))?;
			let rows =
				stmt.query_map(named_params! {":locale": locale, ":label": label}, |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))?;
			for unit in rows {
				units.insert(unit?);
			}
		}
		let found = Rc::new(Unfinished { units, namespaces });
		self.unfinished.insert(key, found.clone());
		Ok(found)
	}

	/// 配る訳を選ぶ（`export.served_where` と同じ）。返すのは (名前空間, キー) → 訳。
	///
	/// 検査を通った訳だけを、ラベルの優先の順で選ぶ。同じ順位なら後から入った訳。
	/// whole に入れたラベルは MOD 単位で切り替える: その MOD の訳が全部そろうまでは、その MOD に使わない。
	/// 「MOD」の単位は、取り込み元（jar・クエストのパック）ごとの名前空間。原文がいくつかの取り込み元に入っている時は、
	/// そのどれか 1 つでそろっていれば使う。取り込み元の無い原文は、名前空間の全体で見る。
	/// rows は、訳の候補を入った順（`translations.id` の順）に並べたもの。
	fn pick(
		&mut self, labels: &[String], locale: &str, whole: &[String], rows: Vec<Candidate>,
	) -> rusqlite::Result<BTreeMap<(String, String), Served>> {
		let mut unfinished = HashMap::new();
		for label in whole {
			unfinished.insert(label.as_str(), self.unfinished(label, locale)?);
		}
		// 原文 → それが入っている取り込み元（MOD 単位のラベルの候補の分だけ引く）
		let mut homes: HashMap<i64, Vec<i64>> = HashMap::new();
		let mut best: BTreeMap<(String, String), Served> = BTreeMap::new();
		for row in rows {
			let Some(model) = row.model else { continue };
			let Some(order) = labels.iter().position(|l| *l == model) else { continue };
			if let Some(open) = unfinished.get(model.as_str()) {
				if !homes.contains_key(&row.string) {
					let mut stmt = self.conn.prepare_cached("SELECT source_id FROM string_sources WHERE string_id = ?")?;
					let sources = stmt.query_map([row.string], |r| r.get::<_, i64>(0))?.collect::<rusqlite::Result<Vec<_>>>()?;
					homes.insert(row.string, sources);
				}
				let sources = &homes[&row.string];
				let held = if sources.is_empty() {
					open.namespaces.contains(&row.ns)
				} else {
					sources.iter().all(|source| open.units.contains(&(*source, row.ns.clone())))
				};
				if held {
					continue;
				}
			}
			let key = (row.ns, row.key);
			if best.get(&key).is_none_or(|cur| order <= cur.order) {
				best.insert(key, Served { src_hash: row.src_hash, text: row.text, order });
			}
		}
		Ok(best)
	}

	/// その jar の lang の原文に配る訳（束の中身）。
	pub fn served_of_source(
		&mut self, labels: &[String], locale: &str, whole: &[String], source: i64,
	) -> rusqlite::Result<BTreeMap<(String, String), Served>> {
		let rows = {
			let mut stmt = self.conn.prepare_cached(&format!(
				"{CANDIDATES}
            WHERE s.kind = 'lang' AND s.id IN (SELECT string_id FROM string_sources WHERE source_id = :source)
              AND {} ORDER BY t.id",
				needs_in(":source")
			))?;
			let rows = stmt.query_map(named_params! {":locale": locale, ":source": source}, Candidate::read)?;
			rows.collect::<rusqlite::Result<Vec<_>>>()?
		};
		self.pick(labels, locale, whole, rows)
	}

	/// (名前空間, キー, 原文のハッシュ) が合う原文の id。無ければ None。
	pub fn string_id(&self, ns: &str, key: &str, src_hash: &str) -> rusqlite::Result<Option<i64>> {
		let mut stmt = self.conn.prepare_cached("SELECT s.id FROM strings s WHERE s.ns = ? AND s.key = ? AND s.src_hash = ?")?;
		let mut rows = stmt.query([ns, key, src_hash])?;
		match rows.next()? {
			Some(row) => Ok(Some(row.get(0)?)),
			None => Ok(None),
		}
	}

	/// その id の原文に配る訳（訳を引く答え）。
	///
	/// Python の版は `s.id IN (…)` の 1 つの文で読む。ここでは、小さい文を原文ごとに繰り返して、入った順に並べ直す
	/// （選ばれる訳は同じ。大きな文を毎回作ると、常駐させた時のメモリーが増える）。
	pub fn served_of_strings(
		&mut self, labels: &[String], locale: &str, whole: &[String], ids: &[i64],
	) -> rusqlite::Result<BTreeMap<(String, String), Served>> {
		let mut rows = Vec::new();
		{
			let mut stmt = self.conn.prepare_cached(&format!("{CANDIDATES}\n            WHERE s.id = :id AND {NEEDS_SQL}"))?;
			for id in ids {
				for row in stmt.query_map(named_params! {":locale": locale, ":id": id}, Candidate::read)? {
					rows.push(row?);
				}
			}
		}
		rows.sort_by_key(|row| row.id);
		self.pick(labels, locale, whole, rows)
	}

	/// その SHA1 の jar を取り込んであれば、その id。
	pub fn source_of(&self, sha1: &str) -> rusqlite::Result<Option<i64>> {
		let mut stmt = self.conn.prepare_cached("SELECT id FROM sources WHERE kind = 'jar' AND sha1 = ?")?;
		let mut rows = stmt.query([sha1])?;
		match rows.next()? {
			Some(row) => Ok(Some(row.get(0)?)),
			None => Ok(None),
		}
	}

	/// その jar の、訳が要る原文の数え上げ（`bundle.counts` と同じ）。返すのは (訳が要る数, 片付いた数)。
	///
	/// 片付いた = 配る訳がある、または「英語のままが正しい」と答えが出ている（配る物には入れない）。
	pub fn counts(&self, source: i64, labels: &[String], locale: &str) -> rusqlite::Result<(i64, i64)> {
		let marks = vec!["?"; labels.len()].join(",");
		let sql = format!(
			"SELECT COUNT(*) AS total,
                   SUM(EXISTS (SELECT 1 FROM translations t WHERE t.string_id = s.id AND t.locale = ?
                               AND t.status IN ('ok', 'same') AND t.model IN ({marks}))) AS done
            FROM strings s JOIN string_sources x ON x.string_id = s.id AND x.source_id = ?
            WHERE s.kind = 'lang' AND {}",
			needs_in("x.source_id").replace(":locale", "?")
		);
		let mut values: Vec<rusqlite::types::Value> = vec![locale.to_string().into()];
		values.extend(labels.iter().map(|l| rusqlite::types::Value::from(l.clone())));
		values.push(source.into());
		values.push(locale.to_string().into());
		let mut stmt = self.conn.prepare_cached(&sql)?;
		stmt.query_row(params_from_iter(values), |r| Ok((r.get::<_, i64>(0)?, r.get::<_, Option<i64>>(1)?.unwrap_or(0))))
	}
}

type Job = Box<dyn FnOnce(&mut Option<Db>, &str) + Send>;

/// DB を読むスレッドの集まり。仕事を渡すと、空いているスレッドが自分の接続で動かす。
pub struct Pool {
	jobs: Mutex<mpsc::Sender<Job>>,
}

impl Pool {
	pub fn start(path: &str, threads: usize) -> Pool {
		let (tx, rx) = mpsc::channel::<Job>();
		let rx = Arc::new(Mutex::new(rx));
		for _ in 0..threads {
			let (rx, path) = (rx.clone(), path.to_string());
			std::thread::spawn(move || {
				let mut db: Option<Db> = None;
				loop {
					let job = match rx.lock().unwrap_or_else(|e| e.into_inner()).recv() {
						Ok(job) => job,
						Err(_) => return,
					};
					// 仕事が panic しても、スレッドは残す（接続は開き直す）
					if std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| job(&mut db, &path))).is_err() {
						db = None;
					}
				}
			});
		}
		Pool { jobs: Mutex::new(tx) }
	}

	/// 仕事を DB のスレッドで動かして、答えを待つ。中で失敗した時は、その接続を捨てる（次の仕事で開き直す）。
	pub async fn run<F>(&self, work: F) -> Result<Reply, Fail>
	where
		F: FnOnce(&mut Db) -> Result<Reply, Fail> + Send + 'static,
	{
		let (done, wait) = tokio::sync::oneshot::channel();
		let job: Job = Box::new(move |slot, path| {
			let result = (|| {
				if slot.is_none() {
					*slot = Some(Db::open(path)?);
				}
				let db = slot.as_mut().expect("opened");
				db.refresh()?;
				work(db)
			})();
			if matches!(result, Err(Fail::Internal(_))) {
				*slot = None;
			}
			let _ = done.send(result);
		});
		if self.jobs.lock().unwrap_or_else(|e| e.into_inner()).send(job).is_err() {
			return Err(Fail::Internal("PoolClosed".into()));
		}
		wait.await.unwrap_or_else(|_| Err(Fail::Internal("WorkerPanicked".into())))
	}
}

#[cfg(test)]
mod tests {
	use super::*;

	/// 前のバージョンの jar（1）と新しいバージョンの jar（2）が同じ名前空間を持つ DB。
	/// 原文 1・2 は両方の jar に、3・4 は新しい jar にだけ入っている。5 は取り込み元の無い原文。
	fn sample() -> Db {
		let conn = Connection::open_in_memory().unwrap();
		conn.execute_batch(
			"CREATE TABLE sources(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, sha1 TEXT NOT NULL UNIQUE, name TEXT NOT NULL);
			CREATE TABLE strings(id INTEGER PRIMARY KEY, ns TEXT NOT NULL, key TEXT NOT NULL, src_hash TEXT NOT NULL,
				src_text TEXT NOT NULL, kind TEXT NOT NULL, skip TEXT);
			CREATE TABLE string_sources(source_id INTEGER NOT NULL, string_id INTEGER NOT NULL, seq INTEGER NOT NULL,
				PRIMARY KEY(source_id, string_id));
			CREATE INDEX string_sources_string ON string_sources(string_id, source_id);
			CREATE TABLE existing(key TEXT NOT NULL, locale TEXT NOT NULL, text TEXT NOT NULL, source_id INTEGER NOT NULL);
			CREATE TABLE translations(id INTEGER PRIMARY KEY, string_id INTEGER NOT NULL, locale TEXT NOT NULL, text TEXT NOT NULL,
				origin TEXT NOT NULL, model TEXT, status TEXT NOT NULL);
			INSERT INTO sources VALUES (1, 'jar', 'a', 'v1'), (2, 'jar', 'b', 'v2');
			INSERT INTO strings VALUES (1, 'demo', 'k1', 'h1', 'One', 'lang', NULL), (2, 'demo', 'k2', 'h2', 'Two', 'lang', NULL),
				(3, 'demo', 'k3', 'h3', 'Three', 'lang', NULL), (4, 'demo', 'k4', 'h4', 'Four', 'lang', NULL),
				(5, 'demo', 'k5', 'h5', 'Five', 'term', NULL);
			INSERT INTO string_sources VALUES (1, 1, 0), (1, 2, 1), (2, 1, 0), (2, 2, 1), (2, 3, 2), (2, 4, 3);
			INSERT INTO translations(string_id, locale, text, origin, model, status) VALUES
				(1, 'ja_jp', '一', 'model', 'whole', 'ok'), (2, 'ja_jp', '二', 'model', 'whole', 'ok'),
				(3, 'ja_jp', '三', 'model', 'whole', 'ok'), (3, 'ja_jp', 'さん', 'model', 'base', 'ok'),
				(5, 'ja_jp', '五', 'model', 'whole', 'ok');",
		)
		.unwrap();
		Db { conn, version: -1, unfinished: HashMap::new() }
	}

	fn texts(served: BTreeMap<(String, String), Served>) -> Vec<(String, String)> {
		served.into_iter().map(|((_, key), s)| (key, s.text)).collect()
	}

	fn pairs(items: &[(&str, &str)]) -> Vec<(String, String)> {
		items.iter().map(|(k, t)| (k.to_string(), t.to_string())).collect()
	}

	#[test]
	fn whole_label_is_switched_per_source() {
		let mut db = sample();
		let labels = vec!["whole".to_string(), "base".to_string()];
		let whole = vec!["whole".to_string()];
		// 前の jar はそろっている
		assert_eq!(texts(db.served_of_source(&labels, "ja_jp", &whole, 1).unwrap()), pairs(&[("k1", "一"), ("k2", "二")]));
		// 新しい jar: 前の jar にもある原文は使う。新しい jar にしか無い原文は、そろうまでほかのラベルの訳を配る
		assert_eq!(
			texts(db.served_of_source(&labels, "ja_jp", &whole, 2).unwrap()),
			pairs(&[("k1", "一"), ("k2", "二"), ("k3", "さん")])
		);
		assert_eq!(texts(db.served_of_strings(&labels, "ja_jp", &whole, &[1, 3]).unwrap()), pairs(&[("k1", "一"), ("k3", "さん")]));
		// 取り込み元の無い原文は、名前空間の全体で見る（まだそろっていない）
		assert!(db.served_of_strings(&labels, "ja_jp", &whole, &[5]).unwrap().is_empty());
		// 新しい jar もそろった
		db.conn
			.execute_batch("INSERT INTO translations(string_id, locale, text, origin, model, status) VALUES (4, 'ja_jp', '四', 'model', 'whole', 'ok')")
			.unwrap();
		db.unfinished.clear();
		assert_eq!(
			texts(db.served_of_source(&labels, "ja_jp", &whole, 2).unwrap()),
			pairs(&[("k1", "一"), ("k2", "二"), ("k3", "三"), ("k4", "四")])
		);
		assert_eq!(texts(db.served_of_strings(&labels, "ja_jp", &whole, &[5]).unwrap()), pairs(&[("k5", "五")]));
	}

	#[test]
	fn own_japanese_counts_only_for_its_own_jar() {
		let mut db = sample();
		let labels = vec!["whole".to_string(), "base".to_string()];
		let whole: Vec<String> = Vec::new();
		// 新しい jar（2）だけが、k1 の日本語を自分で持っている
		db.conn.execute_batch("INSERT INTO existing VALUES ('k1', 'ja_jp', 'いち', 2)").unwrap();
		// 前の jar の束は変わらない
		assert_eq!(texts(db.served_of_source(&labels, "ja_jp", &whole, 1).unwrap()), pairs(&[("k1", "一"), ("k2", "二")]));
		assert_eq!(db.counts(1, &labels, "ja_jp").unwrap(), (2, 2));
		// 新しい jar の束には k1 を入れない（数にも入れない）
		assert_eq!(texts(db.served_of_source(&labels, "ja_jp", &whole, 2).unwrap()), pairs(&[("k2", "二"), ("k3", "三")]));
		assert_eq!(db.counts(2, &labels, "ja_jp").unwrap(), (3, 2));
		// jar を決めずに引く時は、どれかの jar で要れば要る
		assert_eq!(texts(db.served_of_strings(&labels, "ja_jp", &whole, &[1]).unwrap()), pairs(&[("k1", "一")]));
		// 両方の jar が持てば、訳不要
		db.conn.execute_batch("INSERT INTO existing VALUES ('k1', 'ja_jp', 'いち', 1)").unwrap();
		assert!(db.served_of_strings(&labels, "ja_jp", &whole, &[1]).unwrap().is_empty());
		assert_eq!(db.counts(1, &labels, "ja_jp").unwrap(), (1, 1));
	}
}

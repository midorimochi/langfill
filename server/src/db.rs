//! DB（SQLite）を読む所。接続は DB のスレッド（2 本）ごとに 1 つ持ち、ワーカー（`mctl work`）と同時に使える設定（WAL）で開く。
//! 表を作るのは `mctl`（`mctl/store.py`）。このサーバーは作らず、要る表が無ければ起動の時に止まる。

use std::collections::{BTreeMap, HashMap, HashSet};
use std::rc::Rc;
use std::sync::mpsc;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use rusqlite::{named_params, params_from_iter, Connection, OpenFlags};

use crate::{Fail, Reply};

/// 訳が要る原文: 飛ばす印が無く、人の訳が無いか、人の訳が英語のまま（`store.NEEDS_SQL` と同じにする）
const NEEDS_SQL: &str = "s.skip IS NULL AND NOT EXISTS (
        SELECT 1 FROM existing e
        WHERE e.key = s.key AND e.locale = :locale AND e.text <> s.src_text)";

pub struct Db {
	pub conn: Connection,
	/// ほかの接続が DB を書き換えると変わる番号（`PRAGMA data_version`）
	version: i64,
	/// (ラベル, 言語) → そのラベルの訳がそろっていない名前空間。DB が書き換わるまで使い回す
	unfinished: HashMap<(String, String), Rc<HashSet<String>>>,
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
	ns: String,
	key: String,
	src_hash: String,
	text: String,
	model: Option<String>,
}

impl Candidate {
	fn read(row: &rusqlite::Row) -> rusqlite::Result<Candidate> {
		Ok(Candidate { id: row.get(0)?, ns: row.get(1)?, key: row.get(2)?, src_hash: row.get(3)?, text: row.get(4)?, model: row.get(5)? })
	}
}

/// 訳の候補を読む文の頭（後ろに条件を付ける）
const CANDIDATES: &str = "SELECT t.id, s.ns, s.key, s.src_hash, t.text, t.model FROM strings s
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

	/// label の訳がまだそろっていない名前空間の集まり（`store.unfinished_namespaces` と同じ）。
	///
	/// 訳が要る原文のうち、label で検査を通った訳が無く、試した回数が 2 回より少ないものが 1 つでも残っていれば、
	/// その名前空間は「そろっていない」。label の訳が 1 つも無い名前空間もここに入る。
	fn unfinished(&mut self, label: &str, locale: &str) -> rusqlite::Result<Rc<HashSet<String>>> {
		let key = (label.to_string(), locale.to_string());
		if let Some(found) = self.unfinished.get(&key) {
			return Ok(found.clone());
		}
		let sql = format!(
			"SELECT DISTINCT s.ns FROM strings s
            WHERE s.kind IN ('lang', 'quest') AND {NEEDS_SQL}
              AND NOT EXISTS (SELECT 1 FROM translations t WHERE t.string_id = s.id AND t.locale = :locale
                              AND t.model = :label AND t.status IN ('ok', 'same'))
              AND (SELECT COUNT(*) FROM translations t WHERE t.string_id = s.id AND t.locale = :locale
                   AND t.model = :label) < 2"
		);
		let mut stmt = self.conn.prepare_cached(&sql)?;
		let rows = stmt.query_map(named_params! {":locale": locale, ":label": label}, |r| r.get::<_, String>(0))?;
		let mut set = HashSet::new();
		for ns in rows {
			set.insert(ns?);
		}
		drop(stmt);
		let set = Rc::new(set);
		self.unfinished.insert(key, set.clone());
		Ok(set)
	}

	/// 配る訳を選ぶ（`export.served_where` と同じ）。返すのは (名前空間, キー) → 訳。
	///
	/// 検査を通った訳だけを、ラベルの優先の順で選ぶ。同じ順位なら後から入った訳。
	/// whole に入れたラベルは MOD 単位で切り替える: その MOD の訳が全部そろうまでは、その MOD に使わない。
	/// rows は、訳の候補を入った順（`translations.id` の順）に並べたもの。
	fn pick(
		&mut self, labels: &[String], locale: &str, whole: &[String], rows: Vec<Candidate>,
	) -> rusqlite::Result<BTreeMap<(String, String), Served>> {
		let mut unfinished = HashMap::new();
		for label in whole {
			unfinished.insert(label.as_str(), self.unfinished(label, locale)?);
		}
		let mut best: BTreeMap<(String, String), Served> = BTreeMap::new();
		for row in rows {
			let Some(model) = row.model else { continue };
			let Some(order) = labels.iter().position(|l| *l == model) else { continue };
			if unfinished.get(model.as_str()).is_some_and(|set| set.contains(&row.ns)) {
				continue;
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
              AND {NEEDS_SQL} ORDER BY t.id"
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
			NEEDS_SQL.replace(":locale", "?")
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

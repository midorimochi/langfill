package midorimoti.langfill;

import java.lang.ref.WeakReference;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;

import midorimoti.langfill.core.QuestCache;
import midorimoti.langfill.core.QuestFiller;
import net.minecraft.client.Minecraft;

/**
 * FTB Quests のクエストの文に訳を当てる（Forge 1.20.1。FTB Quests 2001 系）。
 * FTB Quests に触るのは、このクラスと {@code mixin.ftbquests} の mixin だけ。
 *
 * この版の FTB Quests は、翻訳の表を持たない。文はクエストのファイルに直接入っていて、クライアントは
 * 遊ぶ先のサーバー（シングルプレイなら中のサーバー）から、クエストごと受け取る。
 * そこで、文を画面に出す形（Component）に変える直前で、元の文を訳に差し替える（mixin）。
 *
 * <ul>
 * <li>クエストが持っている元の文は書き換えない。書き換えると、編集モードで何かを直した時に、
 *     訳がサーバーへ送られてパックのファイルに保存されてしまう</li>
 * <li>訳を引くキーは、新しい版（2101 系）の翻訳の表と同じ形にする（{@code quest.<ID>.title} など）。
 *     サーバーの側も、同じ形で原文を取り込む。リスト（説明文・チャプターのサブタイトル）は行ごとに訳を当て、
 *     行の数と順番は変えない（FTB Quests がページの区切りと画像の行を、元の行の番号で数えるため）</li>
 * <li>FTB Quests はビルドの時に要らないように、公開されているメソッドをリフレクションで呼ぶ。
 *     版が違ってメソッドが見つからない時は、何もしない（ログに 1 回出す）</li>
 * <li>訳を当てるのは、クライアントの側のクエストだけ。シングルプレイでは中のサーバーのクエストも同じ JVM にあるが、
 *     そちらには触らない（サーバーの側はタイトルから ID を作る所がある）</li>
 * <li>ここ（ゲームのメインのスレッド）では通信も保存もしない。訳を持っていない文は、裏のスレッドでサーバーに聞く</li>
 * </ul>
 */
public final class QuestHook {
	private static final AtomicBoolean ASKING = new AtomicBoolean();
	private static volatile boolean broken;
	/** 最後に同期で届いた、クライアントの側のクエストのファイル */
	private static WeakReference<Object> clientFile = new WeakReference<>(null);
	/** その時の元の文（キー → String か List&lt;String&gt;）。キーは 2101 系の翻訳の表と同じ形 */
	private static volatile Map<String, Object> english = Map.of();
	/** 今当てる訳（キー → String か List&lt;String&gt;。リストは元と同じ長さ） */
	private static volatile Map<String, Object> additions = Map.of();

	private QuestHook() {
	}

	// ---------------------------------------------------------------- 同期の後

	/** FTB Quests のクライアントが、サーバーからクエストを受け取って入れ替えた直後に呼ばれる（{@code ClientQuestFileMixin}）。 */
	public static void onSynced() {
		if (broken) {
			return;
		}
		Minecraft mc = Minecraft.getInstance();
		if (!mc.isSameThread()) {
			mc.execute(QuestHook::onSynced);
			return;
		}
		try {
			Object file = Ftb.clientFile();
			clientFile = new WeakReference<>(file);
			additions = Map.of();
			english = file == null || !Config.quests() ? Map.of() : collect(file);  // 設定がオフの時は、クエストの中身を読まない
			apply(true);
		} catch (Throwable t) {  // FTB Quests の版が違う時など。クエストの画面は止めない
			fail(t);
		}
	}

	/**
	 * 画面の「更新を確認」から呼ばれる。クエストがもう届いていれば（ワールドの中にいれば）、今すぐサーバーに聞き直す。
	 * 届いていなければ何もしない（次に届いた時に聞く）。
	 */
	static void refresh() {
		if (broken || !Config.quests()) {
			return;
		}
		try {
			Object file = clientFile.get();
			if (file != null && file == Ftb.clientFile()) {
				if (english.isEmpty()) {  // 起動の時は設定がオフで、後から画面でオンにした
					english = collect(file);
				}
				apply(true);
			}
		} catch (Throwable t) {
			fail(t);
		}
	}

	/**
	 * 画面で FTB Quests の切り替えを変えた時に呼ばれる。クエストがもう届いていれば（ワールドの中にいれば）、その場で効かせる。
	 * FTB Quests は表示用の文を作って覚えているので、捨てさせないと前の文（訳か英語）が残る。
	 */
	static void settingChanged() {
		if (broken) {
			return;
		}
		try {
			Object file = clientFile.get();
			if (file == null || file != Ftb.clientFile()) {
				return;
			}
			if (Config.quests()) {
				if (english.isEmpty()) {  // 起動の時は設定がオフで、後から画面でオンにした
					english = collect(file);
				}
				apply(true);
			}
			Ftb.REFRESH_GUI.invoke(file);  // オフにした時は、差し替えをやめた（lookup が設定を見る）文で作り直させる
		} catch (Throwable t) {
			fail(t);
		}
	}

	private static void apply(boolean mayAsk) {
		Map<String, Object> source = english;
		LangFill.Session session = LangFill.questSession(Minecraft.getInstance().options.languageCode);
		if (session == null || source.isEmpty()) {
			additions = Map.of();
			return;
		}
		QuestCache cache = session.quests();
		if (cache == null) {  // 手元の保存をまだ読んでいる。読めたら当て直す
			session.whenQuestsReady(() -> Minecraft.getInstance().execute(QuestHook::reapply));
			return;
		}
		long t0 = System.nanoTime();
		QuestFiller.Plan plan = QuestFiller.plan(source, Map.of(), cache);
		additions = plan.additions;
		// 全部を確かめ直してから時間がたっていたら、訳を持っているものも聞き直す（サーバーの訳が増えた・直された分を取る）
		boolean recheck = !cache.fresh(System.currentTimeMillis() / 1000);
		List<QuestFiller.Ask> asks = new ArrayList<>(recheck ? plan.all : plan.unknown);
		LangFill.LOGGER.info("LangFill: クエスト: 当てた {}、サーバーに聞く {}{}（{} ms）", plan.applied, asks.size(),
				recheck ? "（全部を確かめ直す）" : "", (System.nanoTime() - t0) / 1_000_000);
		if (mayAsk && !asks.isEmpty() && ASKING.compareAndSet(false, true)) {
			session.askQuests(asks, recheck, changed -> {
				ASKING.set(false);
				if (changed > 0) {
					Minecraft.getInstance().execute(QuestHook::reapply);
				}
			});
		}
	}

	/** 訳が増えた後に、当て直して画面を作り直す。受け取った時と同じクエストのファイルがまだ生きている時だけ。 */
	private static void reapply() {
		if (broken) {
			return;
		}
		try {
			Object file = clientFile.get();
			if (file == null || file != Ftb.clientFile()) {
				return;
			}
			apply(false);
			Ftb.REFRESH_GUI.invoke(file);  // 作ってあった表示用の文を捨てて、開いていればクエストの画面を作り直す
		} catch (Throwable t) {
			fail(t);
		}
	}

	private static void fail(Throwable t) {
		broken = true;
		additions = Map.of();
		LangFill.LOGGER.error("LangFill: クエストに訳を当てられない（これ以降は何もしない）", t);
	}

	/** クエストのファイルの中の、表示される文を集める（キー → String か List&lt;String&gt;）。 */
	private static Map<String, Object> collect(Object file) throws ReflectiveOperationException {
		Map<String, Object> out = new LinkedHashMap<>();
		title(out, file);
		for (Object group : (Collection<?>) Ftb.GET_GROUPS.invoke(file)) {
			title(out, group);
			for (Object chapter : (Collection<?>) Ftb.GET_CHAPTERS.invoke(group)) {
				title(out, chapter);
				list(out, chapter, "chapter_subtitle", (List<?>) Ftb.CHAPTER_SUBTITLE.invoke(chapter));
				for (Object quest : (Collection<?>) Ftb.GET_QUESTS.invoke(chapter)) {
					title(out, quest);
					String subtitle = (String) Ftb.QUEST_SUBTITLE.invoke(quest);
					if (subtitle != null && !subtitle.isEmpty()) {
						out.put(key(quest, "quest_subtitle"), subtitle);
					}
					list(out, quest, "quest_desc", (List<?>) Ftb.QUEST_DESCRIPTION.invoke(quest));
					for (Object task : (Collection<?>) Ftb.GET_TASKS.invoke(quest)) {
						title(out, task);
					}
					for (Object reward : (Collection<?>) Ftb.GET_REWARDS.invoke(quest)) {
						title(out, reward);
					}
				}
			}
		}
		// 報酬テーブルの中の報酬は ID が無い（全部 0）ので、扱わない
		for (Object table : (Collection<?>) Ftb.GET_REWARD_TABLES.invoke(file)) {
			title(out, table);
		}
		return out;
	}

	private static void title(Map<String, Object> out, Object object) throws ReflectiveOperationException {
		String raw = (String) Ftb.GET_RAW_TITLE.invoke(object);
		if (raw != null && !raw.isEmpty()) {
			out.put(key(object, "title"), raw);
		}
	}

	private static void list(Map<String, Object> out, Object object, String name, List<?> lines) throws ReflectiveOperationException {
		if (lines != null && !lines.isEmpty()) {
			List<String> copy = new ArrayList<>(lines.size());
			lines.forEach(line -> copy.add(String.valueOf(line)));
			out.put(key(object, name), copy);
		}
	}

	/** 2101 系の翻訳の表と同じ形のキー（種類.ID.名前。ID は 16 桁の大文字の 16 進）。 */
	private static String key(Object object, String name) throws ReflectiveOperationException {
		return Ftb.TYPE_ID.invoke(Ftb.GET_TYPE.invoke(object)) + "." + Ftb.GET_CODE.invoke(object) + "." + name;
	}

	// ---------------------------------------------------------------- 表示の直前（mixin から呼ばれる）

	/** タイトル（どの種類のオブジェクトでも）。訳が無ければ raw をそのまま返す。 */
	public static String title(Object object, String raw) {
		return text(object, "title", raw);
	}

	/** クエストのサブタイトル。 */
	public static String questSubtitle(Object quest, String raw) {
		return text(quest, "quest_subtitle", raw);
	}

	/** クエストの説明文（行のリスト）。返すリストは raw と同じ長さ。 */
	public static List<String> questDescription(Object quest, List<String> raw) {
		return lines(quest, "quest_desc", raw);
	}

	/** チャプターのサブタイトル（行のリスト）。chapter から元の行を取って、訳を当てた物を返す。 */
	@SuppressWarnings("unchecked")
	public static List<String> chapterSubtitle(Object chapter) throws ReflectiveOperationException {
		List<String> raw = (List<String>) Ftb.CHAPTER_SUBTITLE.invoke(chapter);
		return lines(chapter, "chapter_subtitle", raw);
	}

	private static String text(Object object, String name, String raw) {
		Object value = lookup(object, name, raw);
		return value instanceof String text ? text : raw;
	}

	@SuppressWarnings("unchecked")
	private static List<String> lines(Object object, String name, List<String> raw) {
		Object value = lookup(object, name, raw);
		return value instanceof List<?> list && list.size() == raw.size() ? (List<String>) list : raw;
	}

	/** 当てる訳。無い時・クライアントの側のクエストでない時・元の文が集めた時から変わっている時は null。 */
	private static Object lookup(Object object, String name, Object raw) {
		Map<String, Object> current = additions;
		if (current.isEmpty() || broken || raw == null || !Config.quests()) {
			return null;
		}
		try {
			if (Ftb.GET_FILE.invoke(object) != clientFile.get()) {
				return null;
			}
			String key = key(object, name);
			Object value = current.get(key);
			// 編集で元の文が変わっていたら、前の文の訳は当てない
			return value != null && raw.equals(english.get(key)) ? value : null;
		} catch (Throwable t) {
			fail(t);
			return null;
		}
	}

	/** FTB Quests のクラスとメソッド（最初に使う時に探す。見つからなければ例外で、呼んだ側が止める）。 */
	private static final class Ftb {
		static final Class<?> CLIENT_FILE;
		static final Method REFRESH_GUI;
		static final Method GET_GROUPS;
		static final Method GET_REWARD_TABLES;
		static final Method GET_CHAPTERS;
		static final Method GET_QUESTS;
		static final Method CHAPTER_SUBTITLE;
		static final Method GET_TASKS;
		static final Method GET_REWARDS;
		static final Method QUEST_SUBTITLE;
		static final Method QUEST_DESCRIPTION;
		static final Method GET_RAW_TITLE;
		static final Method GET_CODE;
		static final Method GET_TYPE;
		static final Method GET_FILE;
		static final Method TYPE_ID;

		static {
			try {
				String quest = "dev.ftb.mods.ftbquests.quest.";
				CLIENT_FILE = Class.forName("dev.ftb.mods.ftbquests.client.ClientQuestFile");
				REFRESH_GUI = CLIENT_FILE.getMethod("refreshGui");
				Class<?> file = Class.forName(quest + "BaseQuestFile");
				GET_GROUPS = file.getMethod("getChapterGroups");
				GET_REWARD_TABLES = file.getMethod("getRewardTables");
				GET_CHAPTERS = Class.forName(quest + "ChapterGroup").getMethod("getChapters");
				Class<?> chapter = Class.forName(quest + "Chapter");
				GET_QUESTS = chapter.getMethod("getQuests");
				CHAPTER_SUBTITLE = chapter.getMethod("getRawSubtitle");
				Class<?> questClass = Class.forName(quest + "Quest");
				GET_TASKS = questClass.getMethod("getTasks");
				GET_REWARDS = questClass.getMethod("getRewards");
				QUEST_SUBTITLE = questClass.getMethod("getRawSubtitle");
				QUEST_DESCRIPTION = questClass.getMethod("getRawDescription");
				Class<?> base = Class.forName(quest + "QuestObjectBase");
				GET_RAW_TITLE = base.getMethod("getRawTitle");
				GET_CODE = base.getMethod("getCodeString");
				GET_TYPE = base.getMethod("getObjectType");
				GET_FILE = base.getMethod("getQuestFile");
				TYPE_ID = Class.forName(quest + "QuestObjectType").getMethod("getId");
			} catch (ReflectiveOperationException e) {
				throw new ExceptionInInitializerError(e);
			}
		}

		static Object clientFile() throws ReflectiveOperationException {
			return CLIENT_FILE.getField("INSTANCE").get(null);
		}
	}
}

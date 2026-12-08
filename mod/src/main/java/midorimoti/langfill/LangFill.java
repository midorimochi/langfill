package midorimoti.langfill;

import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.function.IntConsumer;

import com.mojang.logging.LogUtils;
import midorimoti.langfill.core.Fetcher;
import midorimoti.langfill.core.Index;
import midorimoti.langfill.core.QuestCache;
import midorimoti.langfill.core.QuestFiller;
import midorimoti.langfill.core.Store;
import net.minecraft.client.Minecraft;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.ModContainer;
import net.neoforged.fml.common.Mod;
import net.neoforged.fml.config.ModConfig;
import net.neoforged.fml.loading.FMLPaths;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import net.neoforged.neoforge.common.NeoForge;
import org.slf4j.Logger;

/**
 * LangFill: ほかの MOD の日本語が無い所を、翻訳サーバーから取ってきた訳で埋める（クライアントだけで動く）。
 *
 * 流れ:
 * <ol>
 * <li>起動の時に、裏のスレッドで、入っている jar の SHA-1 を計算して、手元に保存してある束を読む</li>
 * <li>ゲームが言語を読み込む時に、束の訳を言語の表に当てる（{@link LanguageHook}）。ここでは通信もディスクの書き込みもしない</li>
 * <li>裏のスレッドで、サーバーに束を確かめに行く。束が増えたら保存して、言語だけを読み込み直す</li>
 * </ol>
 */
@Mod(value = LangFill.MOD_ID, dist = Dist.CLIENT)
public final class LangFill {
	public static final String MOD_ID = "langfill";
	static final Logger LOGGER = LogUtils.getLogger();
	/** サーバーが訳を持っている言語。これ以外の言語では何もしない（サーバーにもつながない）。 */
	static final Set<String> LOCALES = Set.of("ja_jp");

	private static final ExecutorService WORKER = Executors.newSingleThreadExecutor(r -> {
		Thread thread = new Thread(r, "LangFill");
		thread.setDaemon(true);
		return thread;
	});
	private static volatile Session session;
	private static volatile boolean reloadWanted;
	private static String version = "dev";

	public LangFill(IEventBus modBus, ModContainer container) {
		container.registerConfig(ModConfig.Type.STARTUP, Config.SPEC);
		version = container.getModInfo().getVersion().toString();
		NeoForge.EVENT_BUS.addListener(LangFill::onClientTick);
		if (!Config.enabled()) {
			LOGGER.info("LangFill: 設定で切ってある");
			return;
		}
		session(Minecraft.getInstance().options.languageCode);
	}

	/** その言語の用意（束の読み込みと取得）。まだなら始める。対応していない言語・切ってある時は null。 */
	static synchronized Session session(String locale) {
		if (!Config.enabled() || !LOCALES.contains(locale)) {
			return null;
		}
		Session current = session;
		if (current == null || !current.locale.equals(locale)) {
			current = new Session(locale);
			session = current;
			WORKER.execute(current::run);
		}
		return current;
	}

	/** クエストの訳を使う時の用意。設定で切ってある時・対応していない言語の時は null。 */
	static Session questSession(String locale) {
		return Config.quests() ? session(locale) : null;
	}

	/** 次に画面が空いた時に、言語だけを読み込み直す。 */
	static void requestReload() {
		reloadWanted = true;
	}

	private static void onClientTick(ClientTickEvent.Post event) {
		if (!reloadWanted) {
			return;
		}
		Minecraft mc = Minecraft.getInstance();
		if (mc.getOverlay() != null) {  // リソースの読み込みの途中。終わってからにする
			return;
		}
		reloadWanted = false;
		LOGGER.info("LangFill: 言語を読み込み直す");
		mc.getLanguageManager().onResourceManagerReload(mc.getResourceManager());
	}

	/** 1 つの言語の分の用意。 */
	static final class Session {
		final String locale;
		private final CountDownLatch ready = new CountDownLatch(1);
		private volatile Index index = new Index();
		/** 言語の読み込みが、束の用意より先に来た。用意ができたら読み込み直す */
		private volatile boolean missedLoad;
		/** 最後の言語の読み込みが使った束（まだ読み込みが来ていなければ null） */
		private volatile Index used;
		private volatile Store store;
		private volatile Fetcher fetcher;
		/** クエストの訳の手元の保存（読めるまでは null） */
		private volatile QuestCache quests;
		private final List<Runnable> questWaiters = new ArrayList<>();

		Session(String locale) {
			this.locale = locale;
		}

		/** 束の用意ができていれば、それを返す。できていなければ少しだけ待ち、だめなら null（後で読み込み直す）。 */
		Index index(long waitMillis) {
			try {
				if (ready.await(waitMillis, TimeUnit.MILLISECONDS)) {
					return use();
				}
			} catch (InterruptedException e) {
				Thread.currentThread().interrupt();
			}
			missedLoad = true;
			if (ready.getCount() == 0) {  // 待つのをやめた直後に用意ができた
				return use();
			}
			return null;
		}

		/** 今の束を「言語の読み込みが使った束」として覚えて返す。束の差し替え（{@link #replace}）と同時には動かない。 */
		private synchronized Index use() {
			used = index;
			return used;
		}

		/** 束を新しい物に差し替える。言語の読み込みがもう前の束を使っていたら true（読み込み直しが要る）。 */
		private synchronized boolean replace(Index fresh) {
			index = fresh;
			return missedLoad || used != null && used != fresh;
		}

		QuestCache quests() {
			return quests;
		}

		/** クエストの訳の手元の保存が読めた時に呼ぶ（もう読めていれば、すぐ呼ぶ）。 */
		void whenQuestsReady(Runnable then) {
			synchronized (questWaiters) {
				if (quests == null) {
					questWaiters.add(then);
					return;
				}
			}
			then.run();
		}

		/**
		 * 裏のスレッドで、クエストの訳をサーバーに聞く。終わったら done に、訳が変わった数（増えた・直された・無くなった）を渡す。
		 *
		 * @param everything asks が、聞ける全部（確かめ直し）か。この時だけ、前の ETag を使い、確かめ直した時刻を記録する
		 */
		void askQuests(List<QuestFiller.Ask> asks, boolean everything, IntConsumer done) {
			WORKER.execute(() -> {
				int changed = 0;
				try {
					Fetcher f = fetcher;
					QuestCache cache = quests;
					if (f != null && cache != null) {
						long t0 = System.nanoTime();
						Fetcher.Lookup result = f.lookup(QuestFiller.NAMESPACE, asks, everything ? cache.etags() : Map.of());
						changed = cache.record(result.answered, result.found);
						if (everything) {
							cache.checked(System.currentTimeMillis() / 1000, result.etags);
						}
						cache.save(store.questCacheFile(locale));
						LOGGER.info("LangFill: クエスト: サーバーに {} 個聞いて、前と同じ答え {} 個、訳が変わった {} 個（手元の訳 {} 個、{} ms）",
								asks.size(), result.unchanged, changed, cache.size(), (System.nanoTime() - t0) / 1_000_000);
					}
				} catch (InterruptedException e) {
					Thread.currentThread().interrupt();
				} catch (Throwable t) {
					LOGGER.warn("LangFill: クエストの訳を聞けなかった（{}）", t.toString());
				} finally {
					done.accept(changed);
				}
			});
		}

		private void run() {
			try {
				long t0 = System.nanoTime();
				Store store = new Store(FMLPaths.GAMEDIR.get().resolve(MOD_ID));
				this.store = store;
				List<Path> jars = Jars.installed();
				Map<Path, String> hashes = store.jarHashes(jars);
				Set<String> sha1s = new LinkedHashSet<>(hashes.values());
				index = store.loadIndex(locale, sha1s);
				ready.countDown();
				LOGGER.info("LangFill: jar {} 個、手元の訳 {} 個（{}、{} ms）", sha1s.size(), index.size(), locale,
						(System.nanoTime() - t0) / 1_000_000);
				if (missedLoad && !index.isEmpty()) {
					requestReload();
				}
				String url = Config.serverUrl();
				if (!url.isEmpty()) {
					fetcher = new Fetcher(store, url, locale, "LangFill/" + version,
							() -> System.currentTimeMillis() / 1000, message -> LOGGER.warn("LangFill: {}", message));
				}
				if (Config.quests()) {
					QuestCache loaded = QuestCache.load(store.questCacheFile(locale));
					List<Runnable> waiters;
					synchronized (questWaiters) {
						quests = loaded;
						waiters = new ArrayList<>(questWaiters);
						questWaiters.clear();
					}
					LOGGER.info("LangFill: クエストの手元の訳 {} 個", loaded.size());
					waiters.forEach(Runnable::run);
				}
				long delay = Long.getLong("langfill.debugDelayMs", 0L);  // 確認用: サーバーに聞くのを遅らせる
				if (delay > 0) {
					Thread.sleep(delay);
				}
				Fetcher fetcher = this.fetcher;
				if (fetcher == null) {
					LOGGER.info("LangFill: サーバーの URL が空なので、つながない");
					return;
				}
				Fetcher.Result result = fetcher.run(sha1s);
				LOGGER.info("LangFill: サーバー（{}）: {}", url, result);
				if (result.fresh > 0) {
					// 言語の読み込みがもう済んでいる時だけ、読み込み直す（まだなら、これから来る読み込みが新しい束を使う）
					if (replace(store.loadIndex(locale, sha1s))) {
						requestReload();
					}
				}
			} catch (Throwable t) {  // ここで失敗しても、ゲームは止めない
				LOGGER.error("LangFill: 用意に失敗した", t);
			} finally {
				ready.countDown();
			}
		}
	}
}

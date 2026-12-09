package midorimoti.langfill;

import com.mojang.blaze3d.platform.InputConstants;
import net.minecraft.client.KeyMapping;
import net.minecraft.client.Minecraft;
import net.minecraftforge.api.distmarker.Dist;
import net.minecraftforge.client.ConfigScreenHandler;
import net.minecraftforge.client.event.RegisterKeyMappingsEvent;
import net.minecraftforge.client.settings.KeyConflictContext;
import net.minecraftforge.common.MinecraftForge;
import net.minecraftforge.event.TickEvent;
import net.minecraftforge.eventbus.api.IEventBus;
import net.minecraftforge.fml.ModLoadingContext;
import net.minecraftforge.fml.common.Mod;
import net.minecraftforge.fml.config.ModConfig;
import net.minecraftforge.fml.event.config.ModConfigEvent;
import net.minecraftforge.fml.javafmlmod.FMLJavaModLoadingContext;
import net.minecraftforge.fml.loading.FMLEnvironment;

/**
 * MOD ローダー（Forge 1.20.1）への登録。中身は {@link LangFill}。
 * クライアントだけの MOD。サーバーに置かれても何もしない（クライアントのクラスは {@link Client} の中でだけ触る）。
 */
@Mod(LangFill.MOD_ID)
public final class LangFillMod {
	public LangFillMod() {
		if (FMLEnvironment.dist == Dist.CLIENT) {
			Client.register();
		}
	}

	private static final class Client {
		/** 画面を開くキー（既定では割り当てない） */
		private static final KeyMapping OPEN_KEY = new KeyMapping("key.langfill.open", KeyConflictContext.IN_GAME,
				InputConstants.UNKNOWN, "key.categories.langfill");
		private static String version = "dev";
		private static boolean started;

		static void register() {
			ModLoadingContext context = ModLoadingContext.get();
			version = context.getActiveContainer().getModInfo().getVersion().toString();
			// ファイルの名前は NeoForge の版と同じにする（config/langfill-startup.toml）
			context.registerConfig(ModConfig.Type.CLIENT, Config.SPEC, Config.FILE);
			// 画面とキーは、設定で切ってある時も登録する（切った後に、画面から戻せるように）
			context.registerExtensionPoint(ConfigScreenHandler.ConfigScreenFactory.class,
					() -> new ConfigScreenHandler.ConfigScreenFactory((mc, parent) -> new StatusScreen(parent)));
			IEventBus modBus = FMLJavaModLoadingContext.get().getModEventBus();
			modBus.addListener(Client::onRegisterKeys);
			modBus.addListener(Client::onConfigLoaded);
			MinecraftForge.EVENT_BUS.addListener(Client::onClientTick);
		}

		private static void onRegisterKeys(RegisterKeyMappingsEvent event) {
			event.register(OPEN_KEY);
		}

		/**
		 * この版の設定は、MOD のコンストラクターの後（最初の言語の読み込みより前）に読み込まれる。
		 * 読み込まれたら、言語の読み込みより先に束の用意を始めておく。
		 */
		private static void onConfigLoaded(ModConfigEvent.Loading event) {
			if (event.getConfig().getSpec() == Config.SPEC && !started) {
				started = true;
				LangFill.init(version);
			}
		}

		private static void onClientTick(TickEvent.ClientTickEvent event) {
			if (event.phase != TickEvent.Phase.END) {
				return;
			}
			Minecraft mc = Minecraft.getInstance();
			while (OPEN_KEY.consumeClick()) {
				LangFill.openScreen(mc);
			}
			LangFill.tick(mc);
		}
	}
}

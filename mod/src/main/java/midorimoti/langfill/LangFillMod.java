package midorimoti.langfill;

import com.mojang.blaze3d.platform.InputConstants;
import net.minecraft.client.KeyMapping;
import net.minecraft.client.Minecraft;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.ModContainer;
import net.neoforged.fml.common.Mod;
import net.neoforged.fml.config.ModConfig;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import net.neoforged.neoforge.client.event.RegisterKeyMappingsEvent;
import net.neoforged.neoforge.client.gui.IConfigScreenFactory;
import net.neoforged.neoforge.client.settings.KeyConflictContext;
import net.neoforged.neoforge.common.NeoForge;

/** MOD ローダー（NeoForge 1.21.1）への登録。中身は {@link LangFill}。クライアントだけで読み込まれる。 */
@Mod(value = LangFill.MOD_ID, dist = Dist.CLIENT)
public final class LangFillMod {
	/** 画面を開くキー（既定では割り当てない） */
	private static final KeyMapping OPEN_KEY = new KeyMapping("key.langfill.open", KeyConflictContext.IN_GAME,
			InputConstants.UNKNOWN, "key.categories.langfill");

	public LangFillMod(IEventBus modBus, ModContainer container) {
		// 言語の読み込みは起動の早い段階で起きるので、登録した時にすぐ読み込まれる種類（STARTUP）にしている
		container.registerConfig(ModConfig.Type.STARTUP, Config.SPEC);
		// 画面とキーは、設定で切ってある時も登録する（切った後に、画面から戻せるように）
		container.registerExtensionPoint(IConfigScreenFactory.class, (mod, parent) -> new StatusScreen(parent));
		modBus.addListener((RegisterKeyMappingsEvent event) -> event.register(OPEN_KEY));
		NeoForge.EVENT_BUS.addListener((ClientTickEvent.Post event) -> {
			Minecraft mc = Minecraft.getInstance();
			while (OPEN_KEY.consumeClick()) {
				LangFill.openScreen(mc);
			}
			LangFill.tick(mc);
		});
		LangFill.init(container.getModInfo().getVersion().toString());
	}
}

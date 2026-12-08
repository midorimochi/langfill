package midorimoti.langfill.mixin.ftbquests;

import java.util.Map;

import midorimoti.langfill.QuestHook;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Pseudo;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/**
 * FTB Quests のクライアントが、サーバーから翻訳の表を受け取って入れ替えた直後に、訳を足す。
 *
 * FTB Quests が入っていなければ、この mixin は使われない（{@code @Pseudo}）。ビルドの時に FTB Quests が要らないように、
 * 相手のクラスは名前で指し、表は {@code Object} のまま {@link QuestHook} に渡す。
 * {@code syncTableFromServer} はクライアントの側でしか呼ばれない（表を同期するメッセージの処理から）。
 */
@Pseudo
@Mixin(targets = "dev.ftb.mods.ftbquests.quest.translation.TranslationManager", remap = false)
public abstract class TranslationManagerMixin {
	/** 言語 → 翻訳の表（FTB Quests の TranslationTable） */
	@Shadow
	@Final
	private Map<String, Object> map;

	@Inject(method = "syncTableFromServer", at = @At("TAIL"), require = 0, remap = false)
	private void langfill$afterSync(CallbackInfo ci) {
		QuestHook.onTableSynced(this, this.map);
	}
}

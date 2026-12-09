package midorimoti.langfill.mixin.ftbquests;

import midorimoti.langfill.QuestHook;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Pseudo;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/**
 * FTB Quests のクライアントが、サーバーからクエストを受け取って入れ替えた直後に、元の文を集めて訳を用意する。
 *
 * FTB Quests が入っていなければ、この mixin は使われない（{@code @Pseudo}）。ビルドの時に FTB Quests が要らないように、
 * 相手のクラスは名前で指す。
 */
@Pseudo
@Mixin(targets = "dev.ftb.mods.ftbquests.client.ClientQuestFile", remap = false)
public abstract class ClientQuestFileMixin {
	@Inject(method = "syncFromServer", at = @At("TAIL"), require = 0, remap = false)
	private static void langfill$afterSync(CallbackInfo ci) {
		QuestHook.onSynced();
	}
}

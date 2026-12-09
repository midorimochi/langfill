package midorimoti.langfill.mixin.ftbquests;

import midorimoti.langfill.QuestHook;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Pseudo;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.ModifyArg;

/**
 * どの種類のオブジェクト（チャプター・クエスト・タスク・報酬など）でも、タイトルを画面に出す形に変える直前で、元の文を訳に差し替える。
 * オブジェクトが持っている元の文は変えない。
 */
@Pseudo
@Mixin(targets = "dev.ftb.mods.ftbquests.quest.QuestObjectBase", remap = false)
public abstract class QuestObjectBaseMixin {
	@ModifyArg(method = "getTitle", at = @At(value = "INVOKE",
			target = "Ldev/ftb/mods/ftbquests/util/TextUtils;parseRawText(Ljava/lang/String;)Lnet/minecraft/network/chat/Component;"),
			require = 0, remap = false)
	private String langfill$title(String raw) {
		return QuestHook.title(this, raw);
	}
}

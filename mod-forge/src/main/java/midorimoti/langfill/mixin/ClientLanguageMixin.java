package midorimoti.langfill.mixin;

import java.util.List;
import java.util.Map;

import midorimoti.langfill.LanguageHook;
import net.minecraft.client.resources.language.ClientLanguage;
import net.minecraft.server.packs.resources.ResourceManager;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.ModifyVariable;

/**
 * 言語の表（キー → 表示する文）ができあがって、変えられない形に写される直前に、束の訳を当てる。
 *
 * {@code loadFrom} は en_us と今の言語の lang を、全部のリソースパックの分まで 1 つの表に読み込む。
 * その後で当てるので、リソースパックの順番を気にしなくてよい（訳がもうあるキーは上書きしない）。
 *
 * この版（Forge 1.20.1）には MixinExtras が入っていないので、表のローカル変数を {@code @ModifyVariable} で受け取る
 * （表はその場で書き足すので、同じ物を返す）。
 */
@Mixin(ClientLanguage.class)
public abstract class ClientLanguageMixin {
	@ModifyVariable(method = "loadFrom", at = @At(value = "INVOKE",
			target = "Lcom/google/common/collect/ImmutableMap;copyOf(Ljava/util/Map;)Lcom/google/common/collect/ImmutableMap;",
			remap = false), ordinal = 0)
	private static Map<String, String> langfill$fill(Map<String, String> table, ResourceManager resources,
			List<String> languages, boolean defaultRightToLeft) {
		LanguageHook.fill(table, resources, languages);
		return table;
	}
}

#!/bin/bash
# Windows の Git Bash で、Linux 向け（x86_64-unknown-linux-musl）の実行ファイルを作る。
#   bash build.sh            本番用
#   bash build.sh --tests    単体テストの実行ファイルを作る（Linux に送って動かす）
# SQLite（C のコード）を一緒にビルドするので、zig を C コンパイラーに使う（cargo-zigbuild）:
#   python -m venv ~/.venvs/zigbuild
#   ~/.venvs/zigbuild/Scripts/python -m pip install ziglang cargo-zigbuild
# Linux の上なら、ふつうに `cargo build --release` でよい。
set -eu
cd "$(dirname "$0")"
VENV="${ZIGBUILD_VENV:-$HOME/.venvs/zigbuild}"
export PATH="$VENV/Scripts:$PATH"
export CARGO_ZIGBUILD_ZIG_PATH="$(cygpath -m "$VENV")/Lib/site-packages/ziglang/zig.exe"
# 作業用のフォルダーは、同期されるフォルダーの外に置く
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$(cygpath -m "$HOME")/.cargo-target/langfill-server}"
TARGET=x86_64-unknown-linux-musl
# ほかの作業が重くならないように、同時に動かすのは 2 つまで
if [ "${1:-}" = "--tests" ]; then
  cargo zigbuild --target "$TARGET" -j 2 --tests
  echo "test binary (send it to the Linux machine and run it):"
  # できる場所は cargo のバージョンで違う（debug/deps か debug/build/…/out）
  find "$CARGO_TARGET_DIR/$TARGET/debug" -type f -name 'langfill_server-*' ! -name '*.d' ! -path '*/incremental/*' -printf '%T@ %p\n' | sort -rn | head -1 | cut -d' ' -f2-
else
  cargo zigbuild --target "$TARGET" -j 2 --release
  ls -l "$CARGO_TARGET_DIR/$TARGET/release/langfill-server"
fi

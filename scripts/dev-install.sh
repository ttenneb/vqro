#!/bin/sh
# Build vqro and install it to ~/.local/bin for day-to-day testing. Not a release process.
# Installs everything first, then restarts a running core, so an open `vqro tui` (which
# reconnects and restarts the core by itself) always comes back on the new binary.
set -e
cd "$(dirname "$0")/.."
if [ "${VQRO_INSTALL_LOCKED:-}" != 1 ]; then
  exec python3 scripts/extension_release.py --lock-run scripts/dev-install.sh "$@"
fi
if [ "${1:-}" = --extensions-only ] && [ "$#" -eq 1 ]; then
  exec python3 scripts/extension_release.py
fi
[ "$#" -eq 0 ] || { echo 'usage: dev-install.sh [--extensions-only]' >&2; exit 2; }
# Capture provenance BEFORE building. Dirty developer installs remain possible,
# but cannot qualify a later extension-only release.
SOURCE_COMMIT=$(git rev-parse HEAD)
SOURCE_STATUS=$(git status --porcelain --untracked-files=all)
python3 scripts/extension_release.py --full-check
cargo build --release
# Copy from the directory cargo just built into (a per-agent CARGO_TARGET_DIR included), and check
# every binary is there before anything is installed, so a failure never leaves a half install.
TARGET="${CARGO_TARGET_DIR:-target}"
for bin in vqro-herdr vqro-tmux vqro-rex vqro-bridge-pi vqro-bridge-codex vqro-bridge-claude vqro-claude-hook vqro-session-report vqro; do
  [ -x "$TARGET/release/$bin" ] || { echo "dev-install: $TARGET/release/$bin missing; nothing installed" >&2; exit 1; }
done
# Read-only diagnostics only: never stop or move a legacy installation implicitly.
python3 scripts/install_preflight.py "$TARGET/release/vqro" || echo 'dev-install: warning: stale-install preflight unavailable; inspect old cores manually' >&2
# Fail before touching installed files if bundled tests or their destination are unsafe.
python3 scripts/install_extension_tests.py --check "$HOME/.local/share/vqro/extensions"
python3 scripts/install_observer_assets.py --binary "$TARGET/release/vqro-session-report" --check "$HOME/.local/share/vqro/extensions"
# Validate the explicit, platform-specific code/data map before the first write.
python3 scripts/install_extensions.py --platform unix --check "$HOME/.local/share/vqro/extensions"
# Invalidate old qualification before replacing any bytes. The new receipt is
# published only after all binaries, packages and release-pinned paths agree.
rm -f "$HOME/.local/share/vqro/extensions/.install-receipt.json"
# Bundled extensions: the core installs the ones in defaults.json on first run.
python3 scripts/install_extensions.py --platform unix "$HOME/.local/share/vqro/extensions"
mkdir -p "$HOME/.local/bin"
# Unit suites run offline against the installed code; replace each mapped suite to drop stale files.
python3 scripts/install_extension_tests.py "$HOME/.local/share/vqro/extensions"
# Exact built reporter/observer bytes; catalogue publishes last, never edits native profiles.
python3 scripts/install_observer_assets.py --binary "$TARGET/release/vqro-session-report" "$HOME/.local/share/vqro/extensions"
# Optional rex, tier1 assets, clients and package code/data are in the map above.
# The OpenTUI trial client remains source-only; no native profiles are changed.
# Atomic replace: a running binary keeps its old inode. The provider programs (backends run as
# extensions: vqro-herdr, vqro-tmux, the optional vqro-rex) go next to vqro, where the default extensions find them; so does
# vqro-claude-hook, which the tier1 extension finds there.
for bin in vqro-herdr vqro-tmux vqro-rex vqro-bridge-pi vqro-bridge-codex vqro-bridge-claude vqro-claude-hook vqro-session-report vqro; do
  install -m 755 "$TARGET/release/$bin" "$HOME/.local/bin/.$bin.new"
  mv -f "$HOME/.local/bin/.$bin.new" "$HOME/.local/bin/$bin"
  cmp -s "$TARGET/release/$bin" "$HOME/.local/bin/$bin" || { echo "dev-install: $bin differs from $TARGET/release/$bin after install" >&2; exit 1; }
done
# Pin the new full closure, including any release-pinned declarations, before
# ordinary shutdown. Old physical closures remain valid for history and bridges.
# A dirty developer build is pinned too, but cannot qualify extension-only releases.
if [ -z "$SOURCE_STATUS" ]; then
  python3 scripts/extension_release.py --record-baseline --source-commit "$SOURCE_COMMIT"
else
  python3 scripts/extension_release.py --record-baseline --source-commit "$SOURCE_COMMIT" --unqualified
  echo 'dev-install: dirty source; extension-only baseline not qualified' >&2
fi
echo "installed $("$HOME/.local/bin/vqro" --version) to ~/.local/bin/vqro"
echo 'vqro: automatic parent notices are now on by default; Settings enables an existing declaration once on normal startup. Later Off is respected. Settled is not work done.'
if "$HOME/.local/bin/vqro" status 2>/dev/null | grep -q '^running'; then
  # UIs too old to restart themselves need a manual restart; say so.
  "$HOME/.local/bin/vqro" status 2>/dev/null | grep 'quit and reopen' || true
  "$HOME/.local/bin/vqro" stop || true
  echo "restarted the core: an open 'vqro tui' brings it back on the new binary (terminals keep running)"
fi

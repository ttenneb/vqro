# keys

Authoritative source: `main.py` and `manifest.json`. Shared `vqro_ext` and `vqro_display` modules stay in the extensions root.

`../keys.py` is a generated **checkout-only** compatibility launcher; `../manifests/keys.json` is a generated metadata copy. Do not edit either copy. Regenerate from the repository root:

```sh
python3 -B -c 'import sys; from pathlib import Path; sys.path.insert(0, "scripts"); from install_extensions import launcher; Path("extensions/keys.py").write_text(launcher("keys/main.py"), encoding="utf-8", newline="\n")'
cp extensions/keys/manifest.json extensions/manifests/keys.json
```

Quick's `test_extension_install_map.py` regenerates both artifacts privately and rejects drift, including hand-edited-copy negative controls.

Every shipped profile contributes **prefix B → Problems** on panel panes. It opens the pane's one status action,
or its Problems list when several conditions exist. It is listed in the prefix menu even on panels with no status
items (a harmless no-op): the current `when` context has no generic status-presence field. Plain Enter still
activates the selected row, and the built-in recovery `!` binding is not replaced by this shortcut. The binding
is owned by this extension and disappears when it is disabled.

All bundled profile data is inline in `main.py`; there are no separate profile files. The install map copies those unchanged implementation bytes to installed `keys.py`, and `manifest.json` to installed `manifests/keys.json`, preserving copy semantics. Neither checkout launcher nor this README is installed. Shared display code keeps its existing mapped destination. Saved declarations, prefix/profile settings and manifest paths need no migration. The flat checkout launcher remains the source activation path, not `main.py` directly. Built-in recovery does not depend on this extension.

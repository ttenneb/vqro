# themes

Authoritative source: `main.py` and `manifest.json`. Shared SDK modules stay in the extensions root.

`../themes.py` is a generated **checkout-only** compatibility launcher; `../manifests/themes.json` is a generated metadata copy. Do not edit either copy. Regenerate from the repository root:

```sh
python3 -B -c 'import sys; from pathlib import Path; sys.path.insert(0, "scripts"); from install_extensions import launcher; Path("extensions/themes.py").write_text(launcher("themes/main.py"), encoding="utf-8", newline="\n")'
cp extensions/themes/manifest.json extensions/manifests/themes.json
```

Quick's `test_extension_install_map.py` regenerates both artifacts privately and rejects drift, including hand-edited-copy negative controls.

All bundled palettes, accent tables and preview data are inline in `main.py`; there are no separate palette assets. The install map copies those unchanged implementation bytes to installed `themes.py`, and `manifest.json` to installed `manifests/themes.json`, preserving copy semantics. Neither checkout launcher nor this README is installed. Saved declarations and manifest paths need no migration. The flat checkout launcher remains the source activation path, not `main.py` directly.

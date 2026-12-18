# gestures

Authoritative source: `main.py` and `manifest.json`. Shared SDK modules stay in the extensions root.

`../gestures.py` is a generated **checkout-only** compatibility launcher; `../manifests/gestures.json` is a generated metadata copy. Do not edit either copy. Regenerate from the repository root:

```sh
python3 -B -c 'import sys; from pathlib import Path; sys.path.insert(0, "scripts"); from install_extensions import launcher; Path("extensions/gestures.py").write_text(launcher("gestures/main.py"), encoding="utf-8", newline="\n")'
cp extensions/gestures/manifest.json extensions/manifests/gestures.json
```

Quick's `test_extension_install_map.py` regenerates both artifacts privately and rejects drift, including hand-edited-copy negative controls.

The install map copies `main.py` to installed `gestures.py` and `manifest.json` to installed `manifests/gestures.json`, preserving bytes and copy semantics. Neither checkout launcher nor this README is installed. No separate assets exist: all five bindings are in `main.py`. Saved declarations and manifest paths need no migration. The flat checkout launcher remains the source activation path, not `main.py` directly.

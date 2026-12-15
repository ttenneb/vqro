# icons

Authoritative source: `main.py` and `manifest.json`. Shared SDK modules stay in the extensions root.

`../icons.py` is a generated **checkout-only** compatibility launcher; `../manifests/icons.json` is a generated metadata copy. Do not edit either copy. Regenerate from the repository root:

```sh
python3 -B -c 'import sys; from pathlib import Path; sys.path.insert(0, "scripts"); from install_extensions import launcher; Path("extensions/icons.py").write_text(launcher("icons/main.py"), encoding="utf-8", newline="\n")'
cp extensions/icons/manifest.json extensions/manifests/icons.json
```

Quick's `test_extension_install_map.py` regenerates both artifacts in a private directory and rejects any drift, including hand-edited-copy negative controls.

The explicit install map copies `main.py` to installed `icons.py` and `manifest.json` to installed `manifests/icons.json`, with unchanged bytes and copy semantics. Neither the checkout launcher nor this README is installed. Saved declarations and implicit/explicit manifest paths need no migration. Running the source checkout still uses the flat launcher; `main.py` is not a new standalone activation path.

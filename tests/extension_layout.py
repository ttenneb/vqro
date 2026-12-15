"""Private installed layouts use the product map; package-only controls stay explicit."""
import importlib.util
from pathlib import Path


def install_extensions(source, destination, *, defaults=True):
    """Install checkout code/data without building or starting anything.

    Fixtures with their own declaration policy can preserve existing defaults (or
    their deliberate absence). Everything else follows the real installed map.
    """
    source, destination = Path(source), Path(destination)
    preset = destination / 'defaults.json'
    previous = preset.read_bytes() if not defaults and preset.is_file() else None
    spec = importlib.util.spec_from_file_location('_vqro_fixture_install', source.parent / 'scripts/install_extensions.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.install(source.parent, destination)
    if not defaults:
        if previous is None:
            preset.unlink()
        else:
            preset.write_bytes(previous)
    return [Path(row['destination']) for row in module.inventory(source.parent)]


def copy_packages(source,destination):
    source=Path(source)
    spec=importlib.util.spec_from_file_location('_vqro_fixture_packages',source/'vqro_packages.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module.copy_packages(source,Path(destination))

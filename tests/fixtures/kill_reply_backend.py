"""Rust control entrypoint for the shared private installed-suite backend fixture."""
from pathlib import Path
import runpy

runpy.run_path(str(Path(__file__).resolve().parents[1] / 'herdr_backend_fixture.py'), run_name='__main__')

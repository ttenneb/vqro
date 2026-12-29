"""Private popup fixture only: no provider, agent, terminal resource or native tool execution."""
import json
import os
from pathlib import Path
import sys


def main():
    source, fixture, root = map(lambda p: Path(p).resolve(), sys.argv[1:4])
    if any(key.startswith('HERDR_') for key in os.environ):
        raise RuntimeError('private environment required')
    if not (root / '.private-transcript-fixture').is_file():
        raise RuntimeError('private marker required')
    if os.environ.get('VQRO_SOCKET') != str(root / 'p.sock') or os.environ.get('VQRO_STATE_DIR') != str(root / 'state'):
        raise RuntimeError('private socket/state pair required')
    sys.path.insert(0, str(source))
    from vqro_ext import Extension
    ext = Extension('transcriptprobe')

    @ext.command('transcriptprobe.open', 'Open the private passive transcript popup')
    def popup(_args):
        return {'client': {'popup': {'view': 'transcriptprobe-capture', 'width': 78}}}

    def ready():
        panel = json.loads(fixture.read_text(encoding='utf-8'))['panel']
        ext.contribute({
            'view/transcriptprobe-capture': dict(panel, kind='panel'),
            'view/transcriptprobe-launcher': {'kind': 'panel', 'title': 'Private transcript fixture', 'items': [
                {'id': 'open', 'text': 'Open terminal transcript', 'command': 'transcriptprobe.open'}]},
        }, exclusive=True)

    ext.run(on_ready=ready)


if __name__ == '__main__':
    main()

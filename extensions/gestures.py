# Generated compatibility entry; do not edit.
import sys as _sys
_zip = 'python%d%d.zip' % _sys.version_info[:2]
if _sys.platform == 'win32':
    _sys.path[:] = [_sys.base_prefix + '/Lib', _sys.base_prefix + '/DLLs',
                    _sys.base_prefix + '/' + _zip]
else:
    _lib = (getattr(_sys, '_stdlib_dir', None) or _sys.base_prefix + '/' +
            _sys.platlibdir + '/python%d.%d' % _sys.version_info[:2])
    _sys.path[:] = [_lib, _lib + '/lib-dynload',
                    _sys.base_prefix + '/' + _sys.platlibdir + '/' + _zip]
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parent
_entry = _root / 'gestures/main.py'
_sys.path[:0] = [str(p) for p in (_entry.parent, _root / 'sdk', _root / 'shared', _root)]
__file__ = str(_entry)
if __name__ == '__main__':
    _sys.argv[0] = __file__
exec(compile(_entry.read_bytes(), __file__, 'exec'), globals())

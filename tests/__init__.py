"""Native test package.

Some native parity/migration tests import the Python reference implementation
(``core``/``app``) to compare behaviour. The legacy build now lives in
``old-python-build/``; put it on the path for those imports only.
"""

import pathlib
import sys

_legacy = pathlib.Path(__file__).resolve().parents[1] / "old-python-build"
if _legacy.is_dir() and str(_legacy) not in sys.path:
    sys.path.append(str(_legacy))

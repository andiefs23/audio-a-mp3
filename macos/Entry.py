"""Startup boundary: persist a fresh diagnostic even if Cocoa imports fail."""
import os
from pathlib import Path
import sys
import traceback
sys.path.insert(0,str(Path(__file__).resolve().parent))
from bootstrap import configure_stdio
configure_stdio()
try:
    import platform
    print('AudioMp3 4.8.0 ENV',platform.mac_ver()[0],platform.machine(),flush=True)
    from App import main
    main()
except Exception:
    traceback.print_exc()
    raise SystemExit(1)

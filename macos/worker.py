"""A separate interpreter per platform keeps the Cocoa UI responsive."""
import os
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bootstrap import configure_stdio
configure_stdio()
os.umask(0o077)
from updater import activate_engine_override
activate_engine_override()
sys.path.insert(0, str(Path(__file__).resolve().parent / 'network'))
from Download import main
raise SystemExit(main())

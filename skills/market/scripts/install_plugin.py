from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import show_only

CATEGORY = 'plugin'
preview = show_only.preview_install_line
execute = show_only.execute_install_line

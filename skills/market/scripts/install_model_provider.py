from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import show_only

CATEGORY = 'model-provider'
preview = show_only.preview_link_only
execute = show_only.execute_link_only

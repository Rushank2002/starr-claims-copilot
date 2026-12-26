import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# Tests run on SQLite with no network and no LLM unless explicitly configured.
os.environ.setdefault("DATABASE_URL", "sqlite:///./test.db")
os.environ.setdefault("GROQ_API_KEY", "")
os.environ.setdefault("RUN_WORKER", "false")

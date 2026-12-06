import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.evaluation.reliability import evaluate

if __name__ == "__main__":
    asyncio.run(evaluate())

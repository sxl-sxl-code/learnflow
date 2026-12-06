"""python -m scripts.run_agent_eval --mode offline|live"""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from app.evaluation.agent import main

if __name__=='__main__':
    raise SystemExit(main())

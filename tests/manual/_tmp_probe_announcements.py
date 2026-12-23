"""临时排查:巨潮上 000933 / 600285 的 2026 季报到底有哪些。"""
import sys
from pathlib import Path

project_root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(project_root))

from dotenv import load_dotenv

load_dotenv(project_root / ".env")

from src.tools.download_cninfo_reports import CNInfoReportDownloader

dl = CNInfoReportDownloader()

for code, name in (("000933", "神火股份"), ("600285", "羚锐制药")):
    print("=" * 24, code, name)
    try:
        reports = dl.query_reports(code, [2026], periods=("Q1", "H1", "Q3"))
        for r in reports:
            print("   ", r.get("period"), r.get("title"))
        if not reports:
            # 看原始返回
            raw = dl.query_annual_reports(code, [2026]) if hasattr(
                dl, "query_annual_reports") else None
            print("   (annual 口径返回:", raw, ")")
    except Exception as exc:
        print("   ❌", type(exc).__name__, exc)

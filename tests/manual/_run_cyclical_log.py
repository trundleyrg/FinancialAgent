"""一次性脚本:跑 main.py cyclical 并把完整日志落到 /tmp/cyc.log。"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
proc = subprocess.run(
    [sys.executable, str(ROOT / "main.py"), "cyclical", "600863"],
    cwd=str(ROOT), capture_output=True, text=True, timeout=1800,
)
Path("/tmp/cyc.log").write_text(
    proc.stdout + "\n===== STDERR =====\n" + proc.stderr, encoding="utf-8"
)
print("exit:", proc.returncode)
lines = [
    l for l in (proc.stdout + proc.stderr).splitlines()
    if ("Retry" in l or "timed out" in l or "失败" in l or "完成" in l
        or "error" in l.lower() or "Error" in l)
]
print("\n".join(lines[-25:]))

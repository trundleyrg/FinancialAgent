"""集中管理环境变量、默认窗口、超时重试与项目路径配置。"""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent

_ENV_PATH = PROJECT_ROOT / ".env"
if _ENV_PATH.exists():
    load_dotenv(_ENV_PATH)


def _safe_int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        return default


# --- 路径常量 ---
RUN_DATA_DIR: Path = Path("data")  # CLI 产物相对运行目录
DATA_DIR: Path = PROJECT_ROOT / RUN_DATA_DIR
DEFAULT_DUCKDB_PATH: Path = DATA_DIR / "db" / "financial_data.duckdb"
DEFAULT_CODE_NAME_CSV: Path = DATA_DIR / "db" / "a_share_code_name.csv"
DEFAULT_EXCEL_OUTPUT_DIR: Path = DATA_DIR / "output" / "excel"
DEFAULT_LOG_DIR: Path = PROJECT_ROOT / "logs"

# --- 数据库 ---
DATABASE_TYPE: str = os.environ.get("DATABASE", "duckdb").lower()
POSTGRES_DB_URL: str = os.environ.get("POSTGRES_DB_URL", "")

# --- 分析窗口与周期口径 ---
DEFAULT_TREND_YEARS: int = _safe_int_env("DIVIDEND_TREND_YEARS", 7)
DEFAULT_AVAILABILITY_YEARS: int = 10
DEFAULT_AVAILABILITY_COVERAGE_THRESHOLD: float = 0.5
DEFAULT_DIVIDEND_STATS_YEARS: int = 5
DEFAULT_QUARTERLY_REVENUE_YEARS: int = 2
DEFAULT_LOOKBACK_DAYS: int = 365

PERIOD_MONTHS: dict[str, int] = {"FY": 12, "H1": 6, "Q3": 9, "Q1": 3}
PERIOD_FALLBACK_ORDER: tuple[str, ...] = ("FY", "Q3", "H1", "Q1")
FULL_YEAR_PERIODS: tuple[str, ...] = ("FY", "")

DIVIDEND_STABILITY_MAX_YEARS: int = 10
DIVIDEND_DPS_CUT_TOLERANCE: float = 0.01
CAPITAL_EVENT_MATCH_MAX_DAYS: int = 120
MIN_CYCLE_EARNINGS_YEARS: int = 3
MIN_VALUATION_PERCENTILE_SAMPLES: int = 3
PDF_COMPARISON_TOLERANCE_PCT: float = 0.01
FINANCIAL_CHART_DPI: int = 120

# --- 金额与换算常量 ---
YI: float = 1e8
WAN: float = 1e4
DAYS_PER_YEAR: int = 365

# --- LLM 默认配置 ---
DEFAULT_LLM_MODEL: str = "gpt-3.5-turbo"
DEFAULT_LLM_TEMPERATURE: float = 0.7
DEFAULT_LLM_MAX_TOKENS: int = 16384
DEFAULT_LLM_TIMEOUT: int = 120
DEFAULT_LLM_MAX_RETRIES: int = 3
DIVIDEND_REPORT_MAX_ATTEMPTS: int = 3
DEFAULT_LLM_RETRY_DELAY: float = 1.0

# --- 联网默认超时 ---
DEFAULT_NET_TIMEOUT: float = 20.0
CNINFO_LOOKUP_TIMEOUT: float = 10.0
CNINFO_QUERY_TIMEOUT: float = 15.0
CNINFO_DOWNLOAD_TIMEOUT: float = 60.0
CNINFO_PAGE_DELAY: float = 0.5
CNINFO_DOWNLOAD_DELAY: float = 1.0

# --- 日志轮转 ---
DEFAULT_LOG_MAX_BYTES: int = 10 * 1024 * 1024
DEFAULT_CHAPTER_LOG_MAX_BYTES: int = 20 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT: int = 5

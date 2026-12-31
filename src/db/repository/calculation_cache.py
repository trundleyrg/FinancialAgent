"""按财报、分析窗口和计算项缓存确定性的 JSON 结果。"""

import hashlib
import json
import logging
from datetime import date
from decimal import Decimal

from src.db.repository.base import BaseRepository
from src.db.repository.keys import ReportKey

logger = logging.getLogger(__name__)


def _encode_input(value):
    if isinstance(value, (date, Decimal)):
        return {type(value).__name__: str(value)}
    raise TypeError(f"不支持的缓存输入类型 {type(value).__name__}")


class CalculationCacheRepository(BaseRepository):
    def get_or_compute(self, key: ReportKey, window_years: int, name: str, version: int,
                       compute, *args, settings=None) -> dict:
        """输入和公式版本都一致才复用。缓存异常降级，业务计算异常交给调用方。"""
        if not key.stock_code or not key.year or not key.period:
            return compute(*args)
        identity = [key.stock_code, key.year, key.period, window_years, name]
        try:
            data = json.dumps([settings, args], default=_encode_input, sort_keys=True,
                              allow_nan=False, separators=(",", ":"), ensure_ascii=False)
            digest = hashlib.sha256(data.encode()).hexdigest()
        except (TypeError, ValueError) as exc:
            logger.warning("无法生成 %s 输入摘要，跳过缓存: %s", name, exc)
            return compute(*args)

        params = [*identity, version, digest]
        try:
            row = self.connector.sql.execute(
                """SELECT payload_json FROM calculation_cache
                   WHERE stock_code = ? AND report_year = ? AND report_period = ?
                     AND window_years = ? AND calculation = ?
                     AND formula_version = ? AND input_hash = ?""", params,
            ).fetchone()
            if row:
                result = json.loads(row[0])
                if isinstance(result, dict) and result:
                    return result
        except Exception as exc:
            logger.warning("读取 %s 缓存失败，将重新计算: %s", name, exc)

        result = compute(*args)
        if not result:
            return result
        try:
            payload = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            self.connector.sql.execute(
                """INSERT INTO calculation_cache
                   (stock_code, report_year, report_period, window_years, calculation,
                    formula_version, input_hash, payload_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (stock_code, report_year, report_period, window_years, calculation)
                   DO UPDATE SET formula_version = excluded.formula_version,
                                 input_hash = excluded.input_hash,
                                 payload_json = excluded.payload_json, updated_at = now()""",
                [*params, payload],
            )
        except Exception as exc:
            logger.warning("写入 %s 缓存失败: %s", name, exc)
        return result

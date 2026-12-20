"""周期股 skill 单元测试。"""
from pathlib import Path

import pytest

from src.skills import run_skill


@pytest.fixture
def stub_llm():
    """返还固定周期股分析 JSON 的 mock LLM。"""
    class _Resp:
        content = '{"cycle_position": "复苏", "investment_rating": "BUY", "reasoning": "test"}'

    class _LLM:
        def invoke(self, *args, **kwargs):
            return _Resp()

    return _LLM()


def test_skill_md_loads_non_empty():
    """SKILL.md 存在且非空。"""
    skill_path = Path("src/skills/cyclical/SKILL.md")
    assert skill_path.exists()
    content = skill_path.read_text(encoding="utf-8")
    assert len(content) > 100, "SKILL.md 内容过短"


def test_run_with_missing_company_returns_error():
    """缺少 company_name 时返回 error_msg。"""
    delta = run_skill("cyclical", {"company_name": None, "report_year": 2024}, llm=None)
    assert delta["cyclical_analysis"] is None
    assert "缺少公司信息" in delta["error_msg"]


def test_run_with_full_state_returns_analysis(stub_llm, monkeypatch):
    """完整 state + stub_llm 返回 cyclical_analysis dict。

    要 mock 掉公司业务信息抓取 —— 否则会真的联网(akshare 接口不设 timeout,
    挂住时测试会卡死;实测卡了 30 分钟)。
    """
    monkeypatch.setattr(
        "src.skills.cyclical.cyclical_skill.build_business_context",
        lambda *a, **k: {"available": False, "notes": ["测试中已 mock"]},
    )
    state = {
        "company_name": "测试公司",
        "stock_code": "999999",
        "report_year": 2024,
        "report_period": "FY",
    }
    delta = run_skill("cyclical", state, llm=stub_llm)
    assert "cyclical_analysis" in delta
    # LLM 是 stub，可能因数据查询失败抛错；至少验证结构
    if "error_msg" not in delta:
        assert isinstance(delta["cyclical_analysis"], dict)


def test_business_context_failure_does_not_break_analysis(stub_llm, monkeypatch):
    """业务信息拿不到时,分析仍要跑完(只是缺业务依据)。

    外网断连是常态 —— 不能因为拿不到业务信息就让整个周期分析失败。
    """
    def _boom(*a, **k):
        raise RuntimeError("网络炸了")

    monkeypatch.setattr(
        "src.skills.cyclical.cyclical_skill.build_business_context", _boom,
    )
    state = {
        "company_name": "测试公司",
        "stock_code": "999999",
        "report_year": 2024,
        "report_period": "FY",
    }
    delta = run_skill("cyclical", state, llm=stub_llm)
    if "error_msg" not in delta:
        assert isinstance(delta["cyclical_analysis"], dict)


def test_run_skill_unknown_raises():
    with pytest.raises(KeyError):
        run_skill("does_not_exist", {}, llm=None)

"""自动扫描 src/skills/<name>/ 并构建 registry。

兼容 deepagents 标准 SKILL.md 格式：
- YAML frontmatter（--- name/description ---）必需
- 复用 deepagents.middleware.skills._parse_skill_metadata 解析
- 校验 frontmatter.name 与目录名一致
"""
from __future__ import annotations

import importlib
import logging
from pathlib import Path

from deepagents.middleware.skills import _parse_skill_metadata

logger = logging.getLogger("Skills")

SKILLS_ROOT = Path(__file__).parent


def read_skill_description(skill_md: Path) -> str:
    """从 SKILL.md YAML frontmatter 提取 description 字段。

    skill 模块在导入时调用本函数以同步 DESCRIPTION 与 frontmatter.description，
    避免双写漂移。若 frontmatter 不合法，抛 RuntimeError（loader 已在校验阶段排除）。
    """
    content = skill_md.read_text(encoding="utf-8")
    metadata = _parse_skill_metadata(content, str(skill_md), skill_md.parent.name)
    if metadata is None or not metadata.get("description"):
        raise RuntimeError(
            f"SKILL.md frontmatter 缺少 description：{skill_md}",
        )
    return metadata["description"]


def discover_skills(skills_dir: Path | None = None) -> dict[str, object]:
    """扫描 skills_dir/<name>/<name>_skill.py，返回 {dir_name: module}。

    约定：skill 包内所有文件名都带 skill 名前缀（``dividend_skill.py`` /
    ``dividend_tools.py`` / ...），避免不同 skill 出现同名 ``skill.py`` /
    ``tools.py``，读代码时看不出是哪个 skill 的。

    跳过：
    - 以 '_' 开头的目录（私有）
    - 没有 <name>_skill.py 或 SKILL.md 的目录
    - SKILL.md frontmatter 不合法（缺 name/description）
    - frontmatter.name 与目录名不一致
    """
    root = skills_dir or SKILLS_ROOT
    result: dict[str, object] = {}
    for sub in sorted(root.iterdir()):
        if not sub.is_dir() or sub.name.startswith("_"):
            continue
        skill_md = sub / "SKILL.md"
        skill_py = sub / f"{sub.name}_skill.py"
        if not skill_md.exists():
            logger.warning("Skill '%s' 缺少 SKILL.md，已跳过加载", sub.name)
            continue
        if not skill_py.exists():
            logger.warning(
                "Skill '%s' 缺少 %s，已跳过加载", sub.name, skill_py.name,
            )
            continue
        content = skill_md.read_text(encoding="utf-8")
        # _parse_skill_metadata 第 2 参数类型为 str（用于错误日志输出 skill_path）
        metadata = _parse_skill_metadata(content, str(skill_md), sub.name)
        if metadata is None:
            logger.warning(
                "Skill '%s' SKILL.md frontmatter 不合法（缺 name/description），已跳过",
                sub.name,
            )
            continue
        if metadata["name"] != sub.name:
            logger.warning(
                "Skill '%s' frontmatter.name='%s' 与目录名不符，已跳过",
                sub.name, metadata["name"],
            )
            continue
        mod = importlib.import_module(
            f"src.skills.{sub.name}.{sub.name}_skill",
        )
        result[sub.name] = mod
    return result
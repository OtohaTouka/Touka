"""ADR-0058: vitest 4.x poolOptions → maxWorkers 遷移 — 結構性測試

Red → Green 確認：
- vitest.config.ts 不得含已移除的 poolOptions 屬性
- vitest.config.ts 必須使用頂層 maxWorkers（Vitest 4.x API）

型別由 `guard:typecheck` 檢查（Guard #27、CI 的 frontend 工作；ADR-0054）：這裡的 CI 工作沒裝前端套件。
"""
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
VITEST_CONFIG = ROOT / "ToukaChat" / "vitest.config.ts"


def test_vitest_config_no_poolOptions():
    """vitest.config.ts 不得使用 Vitest 4.x 已移除的 poolOptions 屬性"""
    content = VITEST_CONFIG.read_text(encoding="utf-8")
    assert "poolOptions" not in content, (
        "vitest.config.ts 仍含有已在 Vitest 4.x 中移除的 `poolOptions` 屬性，"
        "請改用頂層 `maxWorkers`"
    )


def test_vitest_config_uses_maxWorkers():
    """vitest.config.ts 必須使用 Vitest 4.x 的 maxWorkers 屬性"""
    content = VITEST_CONFIG.read_text(encoding="utf-8")
    assert "maxWorkers" in content, (
        "vitest.config.ts 缺少 `maxWorkers` 屬性（Vitest 4.x 替代方案）"
    )

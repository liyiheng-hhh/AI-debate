"""场景测试集入口。新增 SceneCase 后会自动跑通用契约；专项断言按 case_id 追加。"""

from .catalog import CASES, CASES_BY_ID, SceneCase
from .harness import SceneWorld, instantiate_scene

__all__ = ["CASES", "CASES_BY_ID", "SceneCase", "SceneWorld", "instantiate_scene"]

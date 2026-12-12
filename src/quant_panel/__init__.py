"""quant-panel：数据接入与因子研究之间的中立契约包（可独立发包）。

设计目标（`docs/data_research_decoupling_design.md`）：
- 本包是**生产侧与研究侧之间唯一的接口**：契约、面板值对象、产物元数据、
  只读 Reader 抽象、计数守卫。
- **零 quant_swarm 依赖**：生产侧与研究侧都只依赖本包，互不依赖对方。
- 研究侧拿到的对象不含路径、源身份、布局，也不具备 join / 读写盘能力。

独立性不变量（由 tests 断言防漂移）：
    本包任一模块不得 import quant_swarm.*；一旦出现反向依赖，
    「解耦」即失效，架构断言必须失败。
"""

__version__ = "0.1.0"

from quant_panel.errors import (
    PanelError, ArtifactNotFound, VersionNotPinned, ArtifactImmutable,
    CaliberMismatch, ExploratoryArtifactError, AnonymousPanelError,
    ResearchModeViolation, ArtifactPinned, DataChangedError,
)
from quant_panel.contract import (
    FieldSpec, CaliberField, DataContract,
    DEFAULT_DATA_CONTRACT, DATA_CONTRACT, get_field_types,
    MISSING_POLICY_DROP, MISSING_POLICY_FFILL, MISSING_POLICY_ZERO,
    MISSING_POLICY_NAN, MISSING_POLICY_INTERPOLATE, ALL_MISSING_POLICIES,
    CALIBER_ADJUST_MODE, CALIBER_SOURCE_ID, CALIBER_COVERAGE,
    CALIBER_PIT_DATE,
)
from quant_panel.artifact import (
    DataArtifact, QualityManifest, Provenance, derive_version,
)
from quant_panel.caliber_view import CaliberView, activate_caliber
from quant_panel.panel import Panel
from quant_panel.tristate import (
    Some, Missing, Unavailable, TriState, TriStateError,
    some, missing, unavailable, is_some, is_missing, is_unavailable,
    unwrap, value_or, map_value,
)
from quant_panel.reader import PanelReader
from quant_panel.guard import assert_countable
from quant_panel.research_mode import (
    ResearchMode, ResearchRun, assert_mode_consistent,
)

__all__ = [
    # errors
    "PanelError", "ArtifactNotFound", "VersionNotPinned",
    "ArtifactImmutable", "CaliberMismatch", "ExploratoryArtifactError",
    "AnonymousPanelError", "ResearchModeViolation", "ArtifactPinned",
    "DataChangedError",
    # contract
    "FieldSpec", "CaliberField", "DataContract",
    "DEFAULT_DATA_CONTRACT", "DATA_CONTRACT", "get_field_types",
    "MISSING_POLICY_DROP", "MISSING_POLICY_FFILL", "MISSING_POLICY_ZERO",
    "MISSING_POLICY_NAN", "MISSING_POLICY_INTERPOLATE",
    "ALL_MISSING_POLICIES",
    "CALIBER_ADJUST_MODE", "CALIBER_SOURCE_ID", "CALIBER_COVERAGE",
    "CALIBER_PIT_DATE",
    # artifact
    "DataArtifact", "QualityManifest", "Provenance", "derive_version",
    # caliber view（口径切换一等事件 + 锚点联动）
    "CaliberView", "activate_caliber",
    # tristate（三态值语义，数据/评测路径通用）
    "Some", "Missing", "Unavailable", "TriState", "TriStateError",
    "some", "missing", "unavailable", "is_some", "is_missing",
    "is_unavailable", "unwrap", "value_or", "map_value",
    # panel / reader / guard
    "Panel", "PanelReader", "assert_countable",
    # 研究模式双态门控
    "ResearchMode", "ResearchRun", "assert_mode_consistent",
]

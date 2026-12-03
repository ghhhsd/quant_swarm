"""L3 进化发育树与精英池。"""
from quant_swarm.main_tier.l3_evolution.factor import Factor
from quant_swarm.main_tier.l3_evolution.tree import EvolutionTree, TreeNode
from quant_swarm.main_tier.l3_evolution.elite_pool import ElitePool, DEFAULT_FAMILY_QUOTA
from quant_swarm.main_tier.l3_evolution.diversity import DiversityChecker, DiversityVerdict
from quant_swarm.main_tier.l3_evolution.crowding import CrowdingChecker, CrowdingReport
from quant_swarm.main_tier.l3_evolution.evolution import EvolutionOperator
from quant_swarm.main_tier.l3_evolution.engine import EvolutionEngine
from quant_swarm.main_tier.l3_evolution.ml_synthesizer import (
    MLSynthesizer, MLSynthesisResult,
)
from quant_swarm.main_tier.l3_evolution.trajectory import (
    TrajectoryRecorder, Trajectory, TrajectoryEvent,
    TrajectorySegment, TrajectoryStep,
)
from quant_swarm.main_tier.l3_evolution.research_policy import (
    ResearchPolicy, PolicyWeights, FamilyScore, ResearchPolicyResult,
)

__all__ = [
    "Factor", "EvolutionTree", "TreeNode",
    "ElitePool", "DEFAULT_FAMILY_QUOTA",
    "DiversityChecker", "DiversityVerdict",
    "CrowdingChecker", "CrowdingReport",
    "EvolutionOperator", "EvolutionEngine",
    # v3.6 新增：ML 非线性合成
    "MLSynthesizer", "MLSynthesisResult",
    # v3.7 新增：轨迹记录器
    "TrajectoryRecorder", "Trajectory", "TrajectoryEvent",
    "TrajectorySegment", "TrajectoryStep",
    "ResearchPolicy", "PolicyWeights", "FamilyScore", "ResearchPolicyResult",
]
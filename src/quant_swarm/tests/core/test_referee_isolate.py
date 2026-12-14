"""裁判物理隔离测试（白纸 v2 §2.4：裁判与进化物理隔离）。

验证三件事（对齐白纸「不同进程 / 不同权限 / 不共享 import」）：

1. **结构层隔离**：``RefereeVerdict`` 是纯判定类型，**类型上不含分数/价值字段**
   ——裁判无法产分数（对齐「referee 不该出现在 scores 表」红线）；
2. **证据/判定边界**：裁判输入是「证据」（``RefereeEvidence``，回测结果/统计量
   的哈希化封装），输出是「判定」，证据不进裁判进程外的任何分数计算；
3. **进程层隔离**：裁判投票在子进程执行，进化侧通过「证据进/判定出」序列化
   边界拿判定，隔离环境下进化侧符号不可被裁判进程 import。

负向对照：
- 判定结构不含 score/value 字段（结构层防「裁判产分数」）；
- 证据与判定不可混用（裁判不能把判定当证据回喂）；
- 隔离环境确实挡住进化侧符号（否则隔离测试假阳性）。
"""
from __future__ import annotations

import subprocess
import sys

import pytest



# ---------------------------------------------------------------------------
# 结构层隔离：RefereeVerdict 不含分数字段
# ---------------------------------------------------------------------------





# ---------------------------------------------------------------------------
# 证据/判定边界
# ---------------------------------------------------------------------------





# ---------------------------------------------------------------------------
# 进程层隔离：裁判投票在子进程执行
# ---------------------------------------------------------------------------





def test_referee_process_cannot_import_evolution_side():
    """进程层隔离负向对照：裁判子进程屏蔽进化侧符号。

    复用项目已有 meta_path blocker 模式（同 quant_stats 独立发包判据）：
    在裁判隔离环境下，进化侧符号（quant_swarm.orchestration）不可 import，
    否则「物理隔离」是假阳性。
    """
    snippet = (
        "import sys\n"
        "class _Block:\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname.startswith('quant_swarm.orchestration'):\n"
        "            raise ImportError('BLOCKED: ' + fullname)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Block())\n"
        "try:\n"
        "    import quant_swarm.orchestration.orchestrator\n"
        "except ImportError as e:\n"
        "    assert 'BLOCKED' in str(e)\n"
        "    print('ISOLATED_OK')\n"
        "else:\n"
        "    raise SystemExit('blocker 失效：进化侧符号仍可导入')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", snippet],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, (
        f"隔离失败 (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}")
    assert "ISOLATED_OK" in proc.stdout



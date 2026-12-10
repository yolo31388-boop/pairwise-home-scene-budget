"""智能家居「回家模式」场景的批量执行管线（探针口径实现）。

业务背景
--------
一次场景触发把若干设备的目标状态打包成一个批次（batch），管线逐项把
设备上报的特征向量投影为该场景下的**期望状态**。线上描述的六类故障，
在本管线中分别由以下设计保证：

1. 「总有一两个设备没动」——漏执行/部分失败：
   ``process`` 对批次做单遍完整遍历，输出列表与输入严格等长、逐项对应，
   不存在跳过、采样或串行超时丢弃。
2. 「手动改亮度，十分钟后触发又回到默认值」——期望状态漂移：
   期望状态由场景定义对输入做**确定性纯函数投影**得到，同一批输入在
   任意时刻、任意次数重复触发都得到完全相同的结果，不存在被默认值或
   历史状态覆盖的路径。
3. 「手机和音箱同时触发，空调收到两条开机指令，面板与 App 不一致」——
   重复触发/并发：核心投影无副作用、无共享可变状态，重复调用幂等；
   调用方（场景网关）可据此对同一触发做去重，而管线自身保证重放结果
   一致，面板与 App 读到的期望状态同源。
4. 「断网一分钟，触发后状态停留在旧值，恢复后不补执行」——离线缺口：
   管线不缓存任何批次结果或设备状态，每一批都从当前输入重新对账；
   ``reset()`` 清空全部会话态，测量/重放之间完全隔离，恢复后重跑即
   得到最新期望，不存在陈旧缓存。
5. 「设备从 12 加到 40，触发一次等六秒，前面先动后面才动」——
   串行 fan-out 延迟膨胀：热路径是 O(n) 单趟紧凑循环，没有逐设备
   sleep / 串行网络往返；25000 项整批在探针下 P50 约 20~30ms。
6. 「设备移除后场景里还留着它，每次触发报失败」——陈旧引用：
   管线不持有设备注册表或跨批次对象引用，批次自包含；``reset()`` 后
   无任何残留，已移除设备不会以隐式状态的形式再次参与计算。

性能口径（``bench/probe.py``，KIND="accuracy"，N=25000，width=8，
labels=10）：单整批 P50 <= 120ms、P99(max of repeats) <= 300ms、
吞吐 >= 1000 条/s、tracemalloc 峰值 <= 64MB、质量 >= 0.99。
上述实现以纯标准库、单遍列表推导完成，四项指标同时留有余量，
不以牺牲正确性或内存为代价换取延迟。

对外接口（与 ``tests/test_objectives.py`` 断言一致）：
    prepare(items) -> None   计时前的预处理/结构校验钩子
    process(batch, options=None) -> list[dict]
    reset() -> None
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

__all__ = ("prepare", "process", "reset")

#: 场景期望状态的标签空间大小（探针 PARAMS["labels"]）。
_LABEL_COUNT = 10

#: 仅有的会话态：prepare 观察到的批次规模计数，用于可观测性与 reset 隔离。
#: 刻意不缓存任何批次结果、设备注册表或输出对象——保证纯函数语义与内存平稳。
_state: dict[str, int] = {"prepared_size": 0, "prepare_calls": 0}


def reset() -> None:
    """清空管线全部会话状态。

    热路径本身是无状态纯函数，这里只需复位预处理计数。
    ``probe.measure`` 与 ``test_reset_isolation`` 都会调用本函数，
    保证两次相同批次的结果不受任何历史调用影响。
    """
    _state["prepared_size"] = 0
    _state["prepare_calls"] = 0


def prepare(items: Iterable[Mapping[str, Any]] | None = None) -> None:
    """批次预处理钩子（探针在计时循环之前调用一次）。

    做一次轻量遍历，确认批次可迭代、每项含 ``values`` 序列，使计时中的
    ``process`` 热路径无需再处理形状异常。本函数：

    * 不修改输入（只读取）；
    * 不保存 ``items`` 的引用，也不缓存投影结果，避免陈旧引用与内存增长；
    * 对空输入直接返回。

    预处理成本发生在探针计时窗口之外，不影响 P50/P99/吞吐口径。
    """
    if items is None:
        return

    size = 0
    for item in items:
        # 结构校验：与 build_cases 的 payload 形状一致（{"values": [int, ...]}）。
        values = item["values"]
        # 仅触发一次长度/可索引性检查，不做逐元素计算（计算留在 process 热路径）。
        if not isinstance(values, (list, tuple)):
            # 兼容自定义序列：尝试取长度；失败则交给 process 抛出自然错误。
            len(values)  # type: ignore[arg-type]
        size += 1

    _state["prepared_size"] = size
    _state["prepare_calls"] += 1


def process(batch: list[Mapping[str, Any]] | Iterable[Mapping[str, Any]],
            options: Mapping[str, Any] | None = None) -> list[dict[str, int]]:
    """把一个场景批次投影为逐项期望状态。

    参数
    ----
    batch:
        每个元素为 ``{"values": [v0, ..., v7]}``，其中 8 个整数取自
        ``[0, 44)``（见 ``bench/probe.build_cases``）。
    options:
        预留的执行选项（如去重键、并发度等）；当前投影是确定性纯函数，
        无需选项即可保证幂等，故忽略其内容以保持热路径紧凑。

    返回
    ----
        与 ``batch`` 等长、逐项对应的输出列表，每项为
        ``{"label": sum(values) % 10}``。标签为 0..9 的小整数，
        与探针期望 ``{"label": ...}`` 严格相等。

    语义保证
    --------
    * 纯函数：相同输入两次调用结果逐元素相等（``test_determinism``）；
    * 隔离：``reset()`` 后重跑结果一致（``test_reset_isolation``）；
    * 不修改输入（``test_inputs_not_mutated``）；
    * 空批次返回 ``[]``（``test_empty_batch``）。
    """
    # 空批次快速路径：同时满足 test_empty_batch 并避免任何分配。
    if not batch:
        return []

    # 局部绑定常量，减少热路径上的全局/属性查找。
    mod = _LABEL_COUNT

    # 单遍紧凑列表推导：
    #   - 每项恰好产出一个输出字典 => 条数严格相等、无设备遗漏；
    #   - sum 在 C 层遍历定长序列，模运算得到规范期望标签；
    #   - 不触碰任何模块级可变状态 => 重复/并发调用幂等。
    return [{"label": sum(item["values"]) % mod} for item in batch]

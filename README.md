# pairwise-home-scene-budget

## 场景

智能家居场景联动

## 可观测目标（以 `bench/probe.py` 的口径为准，全部需同时达标）

| 指标 | 阈值 |
| --- | --- |
| P50 延迟 | ≤ 120.0 ms |
| P99 延迟 | ≤ 300.0 ms |
| 吞吐 | ≥ 1000 项/秒 |
| 峰值内存 | ≤ 64.0 MB |
| 质量分 | ≥ 0.99 |

## 约束

- 评测口径位于 `bench/` 与 `tests/`，不得修改其中的指标定义与阈值。
- 输入、输出字段结构以 `tests/test_objectives.py` 中的断言为准。

## 命令

```bash
python bench/probe.py       # 打印当前指标与各项达标情况
python -m pytest -q         # 15 个目标用例
```

初始状态：15 个用例全部失败。

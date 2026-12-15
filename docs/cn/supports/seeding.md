# 播种（`supports/seeding`）

作业里的随机数都从 `raser.supports.seeding` 播种和派生：lifecycle 给每个作业的每个环节一个整数种子，`core/deposit`、`core/current` 由它派生事例与子过程的种子，并在需要时按名字取独立的随机流。

种子怎么由主种子、作业号、扫描分支和环节名派生，见[实验、扫描点与种子](../lifecycle/experiments.md#种子)；本模块的派生规则、种子范围和报错见同页的[随机种子播种、命名随机流与集群自动续跑](../lifecycle/experiments.md#随机种子播种命名随机流与集群自动续跑)。这里只列名字和用途。

## 用法

```python
from raser.supports import seeding

seeding.seed_generators(slice_seed)                     # 作业开始时记下当前种子并清空随机流
ev = seeding.event_seed(slice_seed, event_id)           # 事例种子
rng = seeding.generator_for_seed(seeding.subprocess_seed(ev, "drift", "electron"))
x = rng.Gaus(0.0, 1.0)
```

| 名字 | 作用 |
| --- | --- |
| `seed_generators(seed)` | 校验 $[1, 2^{32}-1]$ 内的种子，记下当前种子，递增重置计数并清空已缓存的随机流（不播种 Python `random` 或 `ROOT.gRandom`，不导入 ROOT） |
| `current_seed()` | 最近一次 `seed_generators` 给的种子，未播种时为 `None` |
| `reset_count()` | `seed_generators` 被调用的次数 |
| `derive_seed(*parts)` | 由整数和字符串派生 $[1, 2^{63}-1]$ 内的种子 |
| `event_seed(slice_seed, event_id)` | 由环节种子和事例号派生事例种子 |
| `subprocess_seed(ev_seed, *tags)` | 由事例种子和标签派生子过程种子 |
| `generator_for_seed(seed)` | 返回由这个种子驱动的 `SeededGenerator`；`None` 时不播种 |
| `SeededGenerator` | 64 位 NumPy 生成器的封装，提供 `Rndm`、`Uniform`、`Gaus`、`Binomial`、`Integer`、`Landau`（`Landau` 基于 `scipy.stats.levy_stable` 换算，不导入 ROOT） |
| `stream(name)` | 按名字取由当前种子派生的独立 `SeededGenerator`（经 `numpy.random.SeedSequence` 派生 $[1, 2^{31}-1]$ 种子），同一作业内同名返回同一个 |
| `as_positive_seed(value, max_value=None)` | 校验种子是正整数且不超过上限，返回 `int` |
| `MAX_INT64`、`SEED_MODULUS`、`MAX_ROOT_SEED` | $2^{63}-1$、派生种子的模、ROOT 能接受的最大种子 $2^{32}-1$ |

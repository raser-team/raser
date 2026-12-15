# 数字化器组件（`components/digitizer`）

`components/digitizer/` 放示波器或数字化板的设置，一个文件描述一台真实设备怎样把 [`readout`](../stages/readout.md) 输出的模拟电压波形变成数字波形：模拟带宽、采样和量化。[`digitizer`](../stages/digitizer.md) 环节按 `digitizer` 段的 `device` 读这里的组件，得到数字波形，交给 [`trigger`](../stages/trigger.md)。示波器面板上的触发条件不在组件里，写在实验 `config.json` 的 `trigger` 段（见[触发环节的设置](../stages/trigger.md#设置)）。

查找组件时，project 文件夹里自己的组件优先，找不到再到组件库按名字找。

## 组件文件

一个组件文件 `components/digitizer/<设备>.json` 描述一台设备，文件名就是组件名，在实验 `config.json` 的 `digitizer` 段里用 `device` 按名字选用。库里的 `MXR608A.json` 如下：

```json
{
    "channels": 8,
    "bits": 10,
    "max_sampling_rate_GSps": 16,
    "response": "brickwall",
    "bandwidth_GHz": 6,
    "aperture_jitter_ps": 0.15
}
```

`toy.json` 是 toy 设备：不限带宽、没有孔径抖动，其余各键取好算的值：

```json
{
    "channels": 64,
    "bits": 14,
    "max_sampling_rate_GSps": 20,
    "response": "none",
    "aperture_jitter_ps": 0
}
```

`ideal.json` 是理想示波器，研究不该带上仪器痕迹时推荐的默认基线：

```json
{
    "ideal": true
}
```

理想示波器不裁剪、没有有限位宽和量化失真、不限带宽、没有抖动。`ideal` 必须是布尔值，旁边不能再写任何别的键：真实设备的硬件键一律拒绝，不静默忽略。每个槽位最终生效的满量程和量程中心都必须为 `null`（槽位键逐键覆盖共用的 `digitizer.full_scale_V`、`digitizer.offset_V`，见[按槽位设置满量程和量程中心](../stages/digitizer.md#按槽位设置满量程和量程中心)）；`digitizer.sampling_rate_GSps` 可以留 `null`，这时 `readout` 的箱原样透传，也可以是正数，这时按它重采样，但不限带宽、无抖动、无随机时钟相位。按波形自动量程和 5σ 自动触发只适用于带真实已验证噪声的真实示波器；理想示波器上用 `trigger.mode = "all"` 或写出 `trigger.level_V`（见[触发环节的设置](../stages/trigger.md#设置)）。

`MXR608A` 的各键是设备本身定死的，取数据手册 [1] 的值。`aperture_jitter_ps = 0.15` 用通道内固有抖动近似孔径抖动。数据手册 [1] 第 23 页为八通道机型在 `100 ns/div` 给出的典型值是 $150\ \text{fs}$ rms，在 `1 ms/div` 是 $181\ \text{fs}$ rms。触发的电平与斜率是可调整的面板参数，见 [1] 第 24–25 页。采样率和量程这类面板上的设置写在实验 `config.json` 的 `digitizer` 段，触发条件写在 `trigger` 段；`HPK-Si-PiN` 示例写的是 $16\ \text{GSa/s}$、自动量程（`full_scale_V` 与 `offset_V` 均为 `null`，见[数字化环节的设置](../stages/digitizer.md#设置)）。

## 键的含义

| 类别 | 键 | 单位 | 含义 | `MXR608A` 的值 |
| --- | --- | --- | --- | --- |
| 设备定死 | `channels` | 个 | 一台的通道数 | `8` |
| 设备定死 | `bits` | 位 | ADC 位数 $N$，`1` 至 `15`（码存成 `int16`） | `10` |
| 设备定死 | `max_sampling_rate_GSps` | $\text{GS/s}$ | 最高采样率 | `16` |
| 设备定死 | `response` | 无 | 带宽的响应，`"brickwall"`（理想砖墙）或 `"none"`（不限带宽） | `"brickwall"` |
| 设备定死 | `bandwidth_GHz` | $\text{GHz}$ | 模拟带宽；只在 `response` 为 `"brickwall"` 时写 | `6` |
| 设备定死 | `aperture_jitter_ps` | $\text{ps}$ | 孔径抖动的均方根 | `0.15` |
| 设备定死 | `ideal` | 无 | 理想示波器写 `true`；旁边不能写别的键 | 不写 |

满量程覆盖 [`offset_V` $-$ `full_scale_V`$/2$, `offset_V` $+$ `full_scale_V`$/2$]，分成 $2^N$ 档，每档 $\text{LSB} = $`full_scale_V`$/2^N$。

`digitizer.device` 是槽位，组件里的量在 `config.json` 中按“段.槽位.键”寻址：把 `digitizer.device` 写成带 `name` 的对象并在其中覆盖键，例如 `{"name": "MXR608A", "bits": 12}`，等于换了一台假想的设备，库里的组件保持数据手册的值。采样率、满量程和量程中心直接写在 `config.json` 的 `digitizer` 段。组件文件里仍有 `sampling_rate_GSps`、`full_scale_V` 或 `offset_V` 时，数字化环节报错并指出该键在 `config.json` 里的地址 `digitizer.<键>`。组件文件里仍有 `trigger` 时也会报错，提示将触发条件写在 `config.json` 的 `trigger` 段。`digitizer` 段是分析参数，其中的列表是参数自身值，不是扫描。换设备时把 `digitizer.device` 写成新的组件名字符串（或带新 `name` 的对象），原来对象里的覆盖键需一并去掉。环节本身的设置见[数字化环节](../stages/digitizer.md#设置)。


## 读进程序以后怎么用

`digitizer` 环节按 `digitizer.device` 找到组件，各键的用处如下（式子见[数字化器（`core/digitizer`）](../core/digitizer.md#物理)）：

- `response`、`bandwidth_GHz`：带宽的响应和带宽 $B$。
- `bits`：量化的位数 $N$。
- `aperture_jitter_ps`：每个采样时刻高斯孔径抖动的均方根 $\sigma_a$。
- `channels`：`readout` 文件里的读出通道数多于它时，按 `electrodes` 的顺序每 `channels` 个一组，每组一台同型号设备，各台时钟相位各自抽取。
- 采样率、量程和量程中心：取 `digitizer` 段的 `sampling_rate_GSps`、`full_scale_V`、`offset_V`，不在组件里（见[数字化环节的设置](../stages/digitizer.md#设置)）。

组件的键都进 `digitizer` 节点的指纹，改了其中任何一个得到新的 `digitizer` 节点。数字波形写进 `nodes/digitizer/<节点号>/`。触发条件不进这个指纹，改了它只得到新的 `trigger` 节点。

节点、指纹与复用见[片与重跑](../lifecycle/slices.md)。

## 库里有哪些组件

| 组件名称 | 设备 | 出处 | 适用 |
| --- | --- | --- | --- |
| `MXR608A` | Keysight MXR608A 示波器（$6\ \text{GHz}$、8 通道、$16\ \text{GSa/s}$、10 位 ADC） | 设备定死的键：数据手册 [1]；采样率与量程写在各实验的 `config.json`（`HPK-Si-PiN` 示例为 $16\ \text{GSa/s}$、自动量程 `null`/`null`） | `HPK-Si-PiN` 一类示例里选用的设备 |
| `toy` | toy 设备，不限带宽、没有孔径抖动 | 无 | 不关心示波器细节时用 |
| `ideal` | 理想示波器：不裁剪、无量化失真、不限带宽、无抖动 | 无 | 不该让仪器痕迹进入结果时的基线 |

局限：RASER 用理想砖墙近似 `MXR608A` 的模拟前端，模型的 10–90% 上升时间为 $0.446/B = 74\ \text{ps}$。数据手册 [1] 第 21 页列出 $71.7\ \text{ps}$ 的典型上升时间。实际频率响应的形状仍待测定。

## 参考文献

- [1] Keysight Technologies, “Infiniium MXR-Series Oscilloscopes (A-Series)”, Data Sheet 7120-1115.EN, https://www.keysight.com/us/en/assets/7120-1115/data-sheets/Infiniium-MXR-Series.pdf

# HD2 贴图通道组合

`srkit texture pack-channels` 按材质模板把多张本地图或指定通道组合成一张新的 8 位 RGBA PNG。该操作不改动原图、工作区或游戏文件。Python 版需要在运行 srkit 的同一环境中安装 Pillow，可用 `python -m pip install Pillow`。不使用本命令时不会加载 Pillow。

## 选择材质预设

先核对目标材质模板。下面的节点号来自 [HD2SDK Advanced](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/materials/advanced.html)、[Basic / Basic+](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/materials/basic.html) 和 [Alpha Clip](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/materials/alphaclip.html)。srkit 修改材质引用时的 `--slot` 要从 `material inspect` 读取。SDK 节点号不能代替纹理槽键。

| 预设 | 模板用途 | R | G | B | A |
|---|---|---|---|---|---|
| `advanced-normal` | Advanced 节点 3、Alpha Clip 系列节点 1 | 法线 R | 法线 G | AO，默认 255 | 粗糙度 |
| `advanced-color` | Advanced 节点 6 | 底色 R | 底色 G | 底色 B | 发光遮罩，默认 0 |
| `basic` | Basic 节点 1 | 金属度 | 粗糙度 | AO，默认 255 | 255 |
| `basic-plus` | Basic+ 节点 1 | 金属度 | 粗糙度 | 255 | 255 |
| `custom` | 自定义，省略 `--preset` 时使用 | `--r` | `--g` | `--b` | `--a` |

```powershell
python -m srkit texture pack-channels --preset advanced-normal --normal normal.png --ao ao.png --roughness rough.png -o nora.png --json
python -m srkit texture pack-channels --preset advanced-color --base-color paint.png --emissive glow.png -o paint-mask.png --json
python -m srkit texture pack-channels --preset basic --metallic metal.png --gloss gloss.png --ao ao.png -o basic.png --json
python -m srkit texture pack-channels --preset basic-plus --metallic 180 --roughness rough.png -o basic-plus.png --json
```

[贴图规范](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/textures/overview.html)采用 OpenGL 法线。仅在输入为 DirectX 法线时给 `advanced-normal` 加 `--directx` 翻转 G。使用光泽度时，传 `--gloss` 替代 `--roughness`，工具按 `255 - gloss` 计算粗糙度。Advanced 的金属度要单独保留。仅修改发光遮罩可能看不出效果，还要检查材质的发光颜色和强度。Basic+ 采用白色 B 通道，需要其他值可用 `custom`。

## 自定义来源与复核

`--normal` 和 `--base-color` 读取整张图。其他单通道参数可用十进制字节值 0–255、文件路径或 `路径:R`、`路径:G`、`路径:B`、`路径:A`。省略后缀时读取 R。灰度图可直接作为单通道来源。读取 Alpha 需要图像包含对应数据。自定义模式下用 `--invert` 指定要取反的输出通道。

```powershell
python -m srkit texture pack-channels --r normal.png:R --g normal.png:G --b orm.png:R --a orm.png:G --invert g -o reassembled.png --json
python -m srkit texture pack-channels --r 128 --g 128 --b 255 --a 160 --size 64 64 -o flat.png --json
```

- 输入支持单帧 PNG、TGA、BMP、JPEG。优先使用无损 PNG。仅按解码后的 8 位通道值处理，不应用色彩管理、方向修正或 Alpha 预乘。保留透明像素的 RGB。16 位 PNG 需先自行量化。
- 所有输入必须同尺寸。全常量时用 `--size 宽 高` 指定尺寸，有图时该参数用于核对尺寸。单张图上限为 67,108,864 像素。工具不自动缩放，也不会覆盖已有文件。
- 成功后检查 `ok`、`width`、`height`、`channels`。`rgba_sha256` 是重新打开 PNG 核对过的行优先 RGBA 像素摘要。DDS 替换时用 `texture inspect` 返回的原 DDS 文件摘要。
- 组合图的 A 通道可能是粗糙度或遮罩。后续转换要保留 RGB 和 A 的独立数据，避免按普通透明度合成。确认目标 DDS 的格式、尺寸和 mip 数后，参阅[贴图替换指南](surfaces.md)。

# 把通道图转成 DX10 DDS

`srkit texture convert` 调用本地 DirectXTex 的 `texconv`，读取一张 PNG、TGA 或 DX10 DDS，生成新 DDS 或单层 PNG 预览。转换只写入指定的新文件，不覆盖已有路径。做替换时先从[通道组合](channel-packing.md)得到源图，再按目标资源的布局转换。

## 按现有资源转换

在 PowerShell 中把 `$texture` 改为解包出的纹理目录，目录中应包含 `resource.json` 和 `texture.dds`。示例假设 `nora.png` 已与目标同尺寸，材质中也已确认该槽位使用法线、AO 和粗糙度。

```powershell
$texture = '.\ws\包名\resources\texture_目标文件ID'
python -m srkit texture inspect $texture --json
$result = python -m srkit texture convert .\nora.png -o .\out\nora.dds --reference $texture --json | ConvertFrom-Json
if (-not $result.ok) { throw ($result.errors -join ', ') }
$result.warnings
python -m srkit texture convert .\out\nora.dds -o .\out\preview.png --json
python -m srkit texture replace-dds $texture --dds .\out\nora.dds --sha256 $result.reference_sha256 --json
```

最后一条执行预检。确认材质用途、`warnings` 和像素内容后，才按[贴图替换指南](surfaces.md)加 `--apply` 写入工作区。A 通道可能保存粗糙度或遮罩，查看预览时应分通道检查。普通看图软件可能隐藏 A 为 0 的 RGB。

- `--reference` 可传资源目录、其 `resource.json` 或单独的 DX10 DDS。资源目录会额外检查数据位置和 GPU 尾部 mip 副本。输出保留参考 DDS 的完整头部，并核对宽高、格式、mip 数、层数、Alpha 模式和像素字节数。参数与参考冲突时直接报错。
- `reference_sha256` 是原 DDS 摘要，供 `replace-dds --sha256` 检查工作区是否变化。`sha256` 是新文件的回读摘要。转换成功仍可能因像素没变而被替换预检拒绝。
- 缺省使用输入尺寸。只有同时指定 `--width` 和 `--height` 才会缩放，两者均须在 1 到 16384 之间。带参考时缩放后的尺寸必须与参考完全一致。

## 独立转换和格式选择

```powershell
python -m srkit texture convert .\nora.png -o .\out\nora-bc7.dds --format BC7_UNORM --mips full --json
python -m srkit texture convert .\paint.tga -o .\out\paint.dds --format BC7_UNORM_SRGB --width 1024 --height 1024 --mips 6 --json
python -m srkit texture convert .\out\paint.dds -o .\out\paint.png --json
```

- 无参考时，PNG 和 TGA 默认转为 `R8G8B8A8_UNORM` 并生成完整 mip 链。DDS 默认保留格式和原 mip 数，改尺寸后默认生成完整链。`--mips N` 的层数包括原尺寸那层。PNG 预览只取第一层，不能指定 `--format`、`--mips` 或 `--reference`。
- `--format` 使用 srkit 支持的 DXGI 名称。法线和独立数值通道通常用线性格式，颜色图可按材质选择 `_SRGB`。PNG 输入取原始通道值，忽略临时副本中的 sRGB、gAMA、iCCP 和 cHRM 元数据，避免 Windows 图像解码器自动改变遮罩数值。选择 `_SRGB` 时假设 PNG 或 TGA 的 RGB 已经是 sRGB 编码。高位深或浮点 DDS 的 PNG 预览会量化为 8 位。
- 使用 CPU 转换和 `-sepalpha` 独立过滤 RGB 与 Alpha。`-tgazeroalpha` 保留 TGA 的全零 Alpha。BC 系列采用有损压缩，BC1 只有二值透明度，透明区可能丢失 RGB。BC4、BC5 和 BC6H 不保存 Alpha。若源图的四个通道都承载数据，应先确认目标格式能容纳它们。
- 仅处理单层二维纹理。拒绝动画 PNG、旧版 DDS、数组、立方体贴图、体纹理、类型未指定的格式和预乘 Alpha。参考标为不透明时，带 Alpha 的编码结果也必须标为不透明。`texconv` 使用独立通道时可能给出 CUSTOM 模式，保留参考的原始模式会在 `warnings` 中说明。

## 配置与验证

Python 转换命令只依赖标准库和外部 `texconv`。路径依次查找 `--texconv PATH`、环境变量 `SRKIT_TEXCONV`、源码根目录或打包程序同级及上一级的 `deps/texconv.exe`，最后使用 `PATH`。显式路径或环境变量指向的程序不存在时会报错。这里使用 DirectXTex 2024.6.5.1 做过验证。

```powershell
$env:SRKIT_TEXCONV = 'C:\Tools\DirectXTex\texconv.exe'
python -m unittest discover -s tests -p test_texture_convert.py -v
```

未设置环境变量时，测试会跳过真实转换，仍可离线验证参数、文件保护和输出布局。

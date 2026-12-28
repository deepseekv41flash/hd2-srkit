# 材质引用与 DDS 替换

所有命令都接受已解包的资源目录或该目录内的 `resource.json`。编辑默认仅预览。看到 `ok` 为真并核对目标后，在同一条命令末尾加 `--apply` 才会备份并改写工作区。无需 Blender。

## 修改材质使用的贴图

先运行 `python tests/make_sample.py sample` 创建合成样例。以下 PowerShell 命令只演示材质槽编辑。

```powershell
python -m srkit unpack sample/bundled -o ws
$mat = 'ws/9ba626afa44a3aa3/resources/material_0000000000001003'
python -m srkit material inspect $mat --json
$edit = @('material','set-texture',$mat,'--slot','1','--expect','0x1111222233334444','--texture','0x1001','--json')
python -m srkit @edit
python -m srkit @edit --apply
```

`material inspect` 返回父材质、各贴图引用和着色器变量数量。使用 `textures[].slot` 选择槽，这个数值来自原始 IR 的 `textures[].unknown` 字段。同一槽出现多次时命令会拒绝写入。不要用数组下标代替槽值。FileID 在 JSON 中使用十进制字符串，传给 CLI 时可用十进制或 `0x` 前缀的十六进制。

`material set-texture` 只改指定槽的 64 位贴图引用，并清空旧的显示名称。命令会核对修改前的 ID、改动的字节范围和编码复读结果。使用真实资源时，需自行核对目标贴图 ID 能否解析、材质需要的通道含义以及色彩空间。

## 用已有 DDS 更新像素

解包后可直接复制 `texture.dds` 到工作区外编辑。保留 DX10 格式、尺寸、mip 数量、数组层数和 alpha 模式。将 `$tex` 设为目标贴图资源目录，将 `$newDDS` 设为编辑后的 DDS 文件路径。

也可沿用[装备箱示例](meshes.md)的 `$ws` 和 `$root`，用下面的命令修改合成的单块 BC1 测试图。不要将示例字节套用于其他贴图。

```powershell
$tex = Join-Path $ws '9ba626afa44a3aa3/resources/texture_0000000000001001'
$newDDS = Join-Path $root 'case-test.dds'
$dds = [IO.File]::ReadAllBytes((Join-Path $tex 'texture.dds'))
if ($dds.Length -ne 156) { throw 'Expected the synthetic case DDS' }
$dds[149] = 0x07
[IO.File]::WriteAllBytes($newDDS,$dds)
```

```powershell
$info = python -m srkit texture inspect $tex --json | ConvertFrom-Json
if (-not $info.replaceable) { throw ($info.warnings -join ' ') }
$edit = @('texture','replace-dds',$tex,'--dds',$newDDS,'--sha256',$info.sha256,'--json')
python -m srkit @edit
python -m srkit @edit --apply
if ($LASTEXITCODE) { throw 'DDS replacement failed' }
python -m srkit texture inspect $tex --json
```

- `inspect.ok` 说明能读取资源。是否允许替换由 `replaceable` 标识。命令按 DXGI 格式计算每层占用，要求大小精确匹配。旧的 `make_sample.py` 样例像素长度与 DDS 头不匹配，替换会按预期被拒绝。请使用 `make_mesh_sample.py` 测试正常替换。
- 支持已知的紧密排列二维 BC 和部分未压缩格式，含普通二维数组。仅复制像素，保留原有 DDS 头、TOC、mip 表及 GPU 或 stream 存储位置。不会生成 mip、压缩图片或转换通道。
- 部分 stream 贴图在 `gpu.bin` 中还保存了一份较小 mip 的副本。仅在单层数组且副本与原 DDS 尾部逐字节相同、覆盖完整 mip 时才同步更新。布局不明、TOC 内嵌、体积纹理、立方体等情形拒绝替换。
- `--sha256` 核对工作区当前整份 DDS 的哈希。修改后请保留 `backups` 所列的所有原文件。多文件更新失败时会尝试回滚。备份还原时也要同步恢复相应的文件。

最后执行 `python -m srkit pack ws -o out --json`，按需重新解包核对。以上是离线结构检查，游戏中的贴图显示、着色器理解和远近切换仍要额外验证。

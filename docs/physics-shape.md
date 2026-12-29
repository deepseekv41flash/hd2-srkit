# 在同一 Physics 内移植已烘焙形状

`physics transplant` 针对同一 TOC 中两个不同 B，各自只有一个直接的 R。命令把供体的尺寸字段和完整 SH 原样复制到目标记录。目标节点哈希、材质、分组、变换、表偏移及总长度保持不变。不会重新计算 Havok 键、惯量、重定位或任意新形状。

## 用真实样本检查预览

构建 27243501 的 `2cee40dfbd0b174d` 包内，火焰车 Physics `2D85BFE3D8717FE5` 的 B9 与 B10 是一对可比较的盒体。先把 `$physics` 设为新解包的该资源目录。

```powershell
$view = python -m srkit physics inspect $physics --json | ConvertFrom-Json
if (-not $view.ok) { throw ($view.errors -join ' ') }
$view.layout.bodies[9].children[0].shape
$view.layout.bodies[10].children[0].shape
$edit = @('physics','transplant',$physics,'--body',9,'--child',0,
          '--donor-body',10,'--donor-child',0,'--sha256',$view.toc_sha256,'--json')
$plan = python -m srkit @edit | ConvertFrom-Json
if (-not $plan.ok) { throw ($plan.errors -join ' ') }
$plan.change
$plan.change.copy_ranges
```

本次样本中 X 半长约从 0.05743019 变到 0.06198708，两个复制区间合计有 66 个字节变化。检查供体、目标节点和范围后才运行 `python -m srkit @edit --apply`。再次 inspect 时，目标的 `shape` 应与供体一致。`resource.json` 记录操作和输入摘要，原 `toc.bin` 保持不变。恢复可使用报告中的备份。

另一例是 `0AB7B92B131C228C` 的 B45 接受 B48 的胶囊，变化 13 字节。该例尺寸差异很小，只用于二进制验证。真实成功用例覆盖盒体和胶囊，球体正向移植只在合成夹具中验证。以上均未做游戏内碰撞验证。

## 为什么会拒绝

- 只接受识别出的单 R 布局、零质量候选、已知标志、预留区、单位变换和对齐填充。B、R 上下文必须兼容，节点标识允许不同。禁止跨文件复制。
- 直接球体、盒体、胶囊分别要求匹配特定的 SH 模板指纹和固定大小 `0x9D0 / 0xD7C / 0x9D8`。核对 SDK、根类型、内嵌所有者、SH 键及引用检查。无法确认键使用范围时停止。
- 要求同类型、相同轴向、局部中心和变换在容差内一致。检查半径、半长、盒体平面、胶囊端点与轴向。几何尺寸必须有变化。
- 校验烘焙数据中观察到的尺度、质量、体积、质心和惯性约束。盒体使用体积边界，不假设圆角盒的精确惯量公式。不能单独改 R 半径或覆盖一段 TAG0。
- 质量候选写入还要求完整车辆模板指纹。若同一工作区既要改质量又要移植，先预览质量修改，应用后重新 inspect，再预览移植。移植后模板指纹变化，质量写入会关闭。

[联合打包与复读](physics.md)只证明磁盘上的结构与计划一致。SH 键复用后的运行时缓存、物理行为和局部形状挂接都需要单独验证。

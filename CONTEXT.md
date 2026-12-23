# 桌面运行环境

## 发布决策

macOS arm64 的 DMG、ZIP 和 Windows x64 的安装版、便携版均发布完整包。升级时替换应用。首次启动不执行依赖安装，也没有增量更新步骤。macOS 仅在缺少系统权限时显示授权页，纯训练可以跳过。

## 模块和目录

| 位置 | 职责 |
| --- | --- |
| `desktop/afterPack.cjs` | 在目标平台调用构建脚本，处理签名或 Windows 清单，验证整包后再生成分发文件 |
| `scripts/build_runtime.py` | 准备独立的 CPython 3.12、原生依赖、.NET 10 Runtime 和模型。用 SDK 发布 Experiment 与 HpcSimHost 两个程序 |
| `resources/runtime` | 只读运行时。macOS 对应 `Contents/Resources/runtime`。Windows 的 PaddleOCR 直接加载此处的模型 |
| `resources/backend` | 后端代码和官方权重的初始副本。打包时只加入通过 SHA-256 校验的默认权重 |
| `desktop/bundled-runtime.cjs` | 设置 `HPC_RUNTIME`、`DOTNET_ROOT` 和 Python 导入路径。打包验证和正式启动共用此处的配置 |
| `userData/runtime-workspace` | 可写的运行目录。保留用户配置、训练数据、已有模型和可选 CUDA 组件。忽略旧版创建的 `.venv` |
| `scripts/env_bootstrap.py` | 为源码开发提供安装命令。完整包禁用基础依赖安装，保留诊断和手动触发 CUDA 下载的能力 |

## 维护与验证

- 构建机需要 uv、Node.js 22、pnpm 8、.NET 10 SDK。Windows 从 Visual Studio 的 [VC++ 可再发行目录](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files/) 复制 x64 CRT，可用 `VCToolsRedistDir` 指向包含 `x64` 的版本目录。
- 运行库由 `uv.lock` 导出并按哈希校验。macOS 为兼容 Ventura 单独固定 PyTorch 和 OpenCV 的版本与哈希。Windows 仅保留一个提供 cv2 的 contrib 包。
- Windows 默认使用 CPU。仅在用户点击安装后，`scripts/cuda_runtime.py` 将固定哈希的 CUDA 版 PyTorch 下载到用户目录，在独立进程中验证 GPU 张量运算。重启时重新验证，通过后才切换。升级 Windows PyTorch 时须同步核对 CUDA 版本与哈希。
- `pnpm --dir desktop run pack:mac` 或 `pack:win` 生成当前平台的解包目录。`scripts/smoke_runtime.py` 通过包内解释器加载官方模型、启动模拟器并检查 RPC 接口，Windows 还执行 PaddleOCR 推理。发布使用 `make release-mac` 或 `make release-win`。

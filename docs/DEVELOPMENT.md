# 从源码运行

只想使用应用时，请直接[下载 ZIP 并一键安装](INSTALL.md)。以下步骤适合修改源码、开发功能或自行选择推理环境。

以 Windows 10 / 11 x64、64 位 CPython 3.11 和 PowerShell 为例。在仓库根目录按顺序执行。脚本使用 `.venv` 下的解释器，避免混用全局 Python。首次配置涉及模型、PyTorch 与完整的 MuseScore，请准备数 GB 空间和可访问上游的网络。

## 1. 创建环境

若已按首页步骤创建环境，进入仓库根目录，重新定义 `$py` 即可。

```powershell
git clone https://github.com/nerocream/musictheif.git
Set-Location musictheif
py -3.11 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install --upgrade pip
```

仅预览界面时，安装 `config/ui.txt` 和 `mido==1.3.3` 即可。要执行完整制谱，请继续下列步骤。源码默认使用项目目录存放本地数据。如需分离数据，可以在启动前执行以下命令。

```powershell
$env:PIANOSCORE_DATA = Join-Path $env:LOCALAPPDATA 'MusicTheif-Dev'
```

## 2. 安装推理依赖

开发依赖见 [requirements.txt](../requirements.txt)。其中 `./tools/DuET` 使用固定提交，先签出再安装。以下命令选择 CPU 版 PyTorch。

```powershell
New-Item -ItemType Directory -Force -Path tools | Out-Null
git clone https://github.com/wei-zeng98/DuET.git tools/DuET
git -C tools/DuET checkout --detach ba5a21466fba4c70c60e851cff65ae47c96de963
& $py -m pip install --index-url https://download.pytorch.org/whl/cpu "torch==2.8.0+cpu" "torchaudio==2.8.0+cpu"
& $py -m pip install -r requirements.txt
& $py -m pip check
```

有兼容 NVIDIA 显卡和驱动的开发者可以在新环境中将 PyTorch 安装行换为下列命令，再安装相同的 `requirements.txt`。预览、PDF 识谱和部分复核仍然会使用 CPU。

```powershell
& $py -m pip install --index-url https://download.pytorch.org/whl/cu128 "torch==2.8.0+cu128" "torchaudio==2.8.0+cu128"
```

[config/installed.txt](../config/installed.txt) 保留了原开发环境的版本快照，其中有本地安装的 DuET 和 CUDA 版依赖。新环境请使用上面的命令。

## 3. 准备模型与程序

请先阅读[第三方许可和使用范围](../THIRD_PARTY.md)。完整模型组合限非商业研究。仓库中没有权重、音色、动态库、外部可执行文件或安装包。

[components.py](../scripts/components.py) 默认离线检查。显式指定 `--prepare` 才会向上游下载缺少的文件。外部程序、模型和库按 [components.json](../config/components.json) 的路径与 SHA-256 校验，部分下载地址和压缩包指纹见 [downloads.json](../config/downloads.json)。脚本会复用已通过校验的文件，不覆盖指纹冲突的现有文件。临时下载缓存放在 `.setup/`。

```powershell
# 先列出缺项。新克隆存在缺项时退出码为 1。
& $py -B -X utf8 scripts/components.py

# 任选一种准备方式。第一行适合本地钢琴音轨、MIDI、MusicXML 和回放。
& $py -B -X utf8 scripts/components.py --prepare --groups score audio playback
# 需要所有识别路径时，使用这一行。
& $py -B -X utf8 scripts/components.py --prepare
```

| 组 | 内容与来源 |
| --- | --- |
| `score` | 从 [MuseScore Studio 4.7.8](https://github.com/musescore/MuseScore/releases/tag/v4.7.8) 取 MSI，经验证后用 Windows Installer 的 `/a` 模式展开到 `tools/mscore-dist/MuseScore 4/`。请保留整个目录和 MS Basic 音色。 |
| `audio` | 从已安装的 Transkun、imageio-ffmpeg 提取模型和 FFmpeg，从 [DuET](https://huggingface.co/Wayne42/DuET) 获取权重配置，从 Basic Pitch 发行包取 ONNX 文件及声明。 |
| `playback` | 从 [FluidSynth 2.6.4 的 Windows x64 cpp11 包](https://github.com/FluidSynth/fluidsynth/releases/tag/v2.6.4) 提取三个动态库，并检查 MuseScore 的 MS Basic 音色。缺少音色时也会展开 MuseScore。 |
| `sheet` | 从 [homr 1.0.0](https://pypi.org/project/homr/1.0.0/) 提取指定的库文件，从[模型发布页](https://github.com/liebharc/homr/releases/tag/onnx_checkpoints) 获取三个 ONNX 模型。PDF 或画面识谱建议配合 `score` 使用。 |
| `hands` | 从 PianoVid-R 取指定源码和 PianoLite 权重，另外准备 KeyNet、MediaPipe 动态库、许可证和 Hand Landmarker。视频读取还需要 `audio` 中的 FFmpeg。 |
| `links` | 获取用于导入 B 站视频的 yt-dlp。音视频处理还需 FFmpeg。 |

**手动补齐**　若上游访问受限，可以从[组件清单](../config/components.json)的 `source`、`reference` 或 `model` 链接取得对应版本。单文件放到 `path`，多文件按 `directory` 加 `files` 中的相对路径放置。匹配版本号仍可能得到不同构建，请检查文件指纹。不要用未知来源的文件替换校验值。开发版与独立版的 FFmpeg 指纹不同。

如需手动展开已校验的 MuseScore MSI，先确保目标目录为空，并在 PowerShell 运行以下命令。

```powershell
$msi = (Resolve-Path '.setup/MuseScore.msi').Path
$spec = (Get-Content config/downloads.json -Raw | ConvertFrom-Json) | Where-Object { $_.file -eq '.setup/MuseScore.msi' }
if ((Get-FileHash -LiteralPath $msi -Algorithm SHA256).Hash -ne $spec.hash) { throw 'MSI SHA-256 mismatch' }
$target = Join-Path $PWD 'tools\mscore-dist'
$arguments = '/a "' + $msi + '" /qn /norestart TARGETDIR="' + $target + '"'
$job = Start-Process -FilePath 'msiexec.exe' -ArgumentList $arguments -WindowStyle Hidden -Wait -PassThru
if ($job.ExitCode -ne 0) { throw "MSI exit code $($job.ExitCode)" }
& $py -B -X utf8 scripts/components.py --groups score
```

## 4. 运行与验证

轻量回归测试中的二进制隐私扫描需要 [ripgrep](https://github.com/BurntSushi/ripgrep/releases/tag/15.1.0)。下载 Windows x64 MSVC 压缩包，解压后将含有 `rg.exe` 的目录加入 PATH，在 PowerShell 中执行 `rg --version` 确认。只做制谱或运行 `scripts/check_source.py` 时不需要安装它。仅跑轻量测试所需的 Python 依赖和上游校验值可在 [Windows 检查配置](../.github/workflows/check.yml) 中查看。

```powershell
# 源码检查使用 Git 的暂存区和工作树，不需要模型或第三方 Python 包。
& $py -I -B scripts/check_source.py

# 轻量回归测试使用本机模拟接口，无需真实凭据。
& $py -E -s -B -X utf8 scripts/smoke.py

# 安装推理依赖后，可离线检查连击、和弦时序、曲尾、三连音和瀑布流识别。
& $py -I -B -X utf8 tests/test_recognition.py

# 已准备全部组件时，运行完整的本地组件与界面自检。
& $py -B -X utf8 scripts/components.py
& $py -E -s -B -X utf8 app/gui.py --self-check

# 打开桌面应用。
& $py -E -s -B -X utf8 app/gui.py
```

只有部分组件时，可用 `--groups` 缩小检查范围并跳过整套界面自检。直接打开应用，按[使用指南](USAGE.md)选择对应功能。测试生成器 [make_fixture.py](../tests/make_fixture.py) 还需要完整的 FluidSynth 命令行工具及带 libx264 的开发版 FFmpeg。将同一上游压缩包的完整 `bin` 目录放到 `tools/fluidsynth/fluidsynth-v2.6.4-win10-x64-cpp11/bin/` 后运行它，即可在本地生成测试用的 MIDI、WAV 和 MP4。部分集成测试还依赖特定的本地工程或硬件。

## 命令行入口

把下列占位文件换成自己有权使用的本地文件。默认在数据目录的 `output/` 下按素材和任务分别保存，可用 `-o` 指定其他位置。

```powershell
& $py -X utf8 app/pipeline.py --help
& $py -X utf8 app/pipeline.py ".\input\performance.mid" --device cpu --no-cloud
& $py -X utf8 app/pipeline.py ".\input\piano.mp4" --no-vision --no-cloud
& $py -X utf8 app/pipeline.py ".\input\performance.mid" --video ".\input\hands.mp4" --no-cloud
& $py -X utf8 app/pipeline.py ".\input\score.pdf" --reference-midi ".\input\performance.mid" --no-cloud
```

`--no-vision` 对视频只取音轨。希望保留画面谱与瀑布流分析时，可改用 `--no-fingering`。PDF 参考 MIDI 应与原谱使用同一编配。制作独立安装包的额外要求见 [Windows 打包](PACKAGING.md)。

## 目录

| 路径 | 内容 |
| --- | --- |
| `app/gui.py`、`app/ui/` | PySide6 桌面界面、队列、读谱与播放 |
| `app/pipeline.py`、`app/worker.py` | 制谱流程与任务子进程 |
| `app/engine.py`、`app/music/`、`app/fusion/` | 转录、量化、多路核对与回放对照 |
| `app/vision/`、`app/fingering/`、`app/waterfall/` | 键盘、指法和瀑布流分析 |
| `app/scorepdf/`、`app/scorevideo/` | PDF、视频画面五线谱识别 |
| `config/`、`scripts/`、`tests/`、`packaging/` | 组件清单、开发工具、回归测试与 Windows 构建 |

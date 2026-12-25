# 构建 Windows 独立安装包

本页面向维护者。请先按[源码部署](DEVELOPMENT.md)配置 Windows x64 开发环境，准备模型和外部工具。仅克隆仓库无法直接生成完整安装包。以下命令以 1.9.1 为例，在仓库根目录的同一个 PowerShell 会话中分步执行。任何一步报错都应先查明原因。

## 1. 核对构建输入

在干净的开发副本中操作。独立版包含可离线运行的 CPU 推理库，构建时会同时保留开发环境、暂存目录、候选安装包和试装副本。请预留足够磁盘空间，系统临时目录另留至少 1 GB。

| 输入 | 要求 |
| --- | --- |
| 开发环境 | `.venv\Scripts\python.exe`，64 位 CPython 3.11。完整安装应用依赖及 [UI 依赖](../config/ui.txt)，包括 Verovio 6.5.0 的字体、动态库与许可证 |
| 随包解释器 | 将完整的 CPython 3.11.18 Windows x64 发行目录放到 `tools/python/cpython-3.11.18-windows-x86_64-none/`，该层应包含 `python.exe`、`pythonw.exe`、`python311.dll`、`DLLs/` 和 `Lib/` |
| 桌面启动器 | 系统自带的 .NET Framework x64 编译器 `%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe`，以及仓库中的图标、清单和 C# 源文件 |
| 安装器 | [Inno Setup](https://jrsoftware.org/isinfo.php) 7 系列，构建环境使用 7.1.1。完整目录放在 `.build/inno/`，包括 `ISCC.exe` 和 `Languages/ChineseSimplified.isl` |
| 隐私扫描 | [ripgrep](https://github.com/BurntSushi/ripgrep)，确保 PowerShell 能通过 `Get-Command rg` 找到它 |
| 模型与工具 | 按[组件清单](../config/components.json)准备原始文件及对应目录结构。MuseScore 需要完整资源目录，播放还需要 FluidSynth、SDL、libsndfile 和 MS Basic 音色 |
| 发布版 FFmpeg | 按 [FFmpeg 构建记录](../packaging/ffmpeg/SOURCE.txt)在 MSYS2 UCRT64 中运行 [build.sh](../packaging/ffmpeg/build.sh)，将生成的 `src-release/ffmpeg.exe` 放到 `packaging/ffmpeg/ffmpeg.exe`。核对[发布版指纹](../packaging/ffmpeg/component.json)，工作区的 `tools/ffmpeg.exe` 有独立的指纹 |

打包脚本还会直接复制下列材料。部分来自上游仓库或模型包，单独安装 Python 库不会生成这些文件。请逐项核对 [stage.py](../packaging/stage.py) 中的 `build_runtime`、`build_models` 和 `build_ui`。

- `tools/DuET/` 下的 `LICENSE`、`LICENSE-MODEL`、`THIRD_PARTY_NOTICES.md`，以及 `tools/PianoVid-R/` 下的 `LICENSE` 和 `README.md`。
- `models/DuET/` 下的 `README.md`、`LICENSE-MODEL`，`models/PianoLite/README.md` 和 `models/Transkun_NoExt/` 下的 `LICENSE`、`README.upstream.md`。
- `models/Homr/` 下的 `Changelog.md`、`LICENSE`、`LICENSE_EXCEPTION.md`、`LICENSE_FAQ.md`、`LICENSE_WEIGHTS.md` 和 `README.md`。
- `tools/mscore-dist/MuseScore 4/sound/MS Basic_License.md`、`packaging/licenses/` 下的第三方声明及 [NOTICE.txt](../packaging/NOTICE.txt)。

## 2. 准备 CPU 运行库并暂存

首次构建使用新的 `.build/torch-cpu/` 和 `dist/音乐小偷/` 目录，防止混入上一版的依赖。构建脚本会从开发环境复制通用依赖，从专用目录复制 CPU 版 PyTorch 和 torchaudio。请保留 Python 断言，构建时不要使用 `-O`。

```powershell
$py = '.\.venv\Scripts\python.exe'
New-Item -ItemType Directory -Force -Path .build | Out-Null
& $py -E -s -B -X utf8 -m pip install --target .build/torch-cpu --no-deps --index-url https://download.pytorch.org/whl/cpu "torch==2.8.0+cpu" "torchaudio==2.8.0+cpu"
& $py -E -s -B -X utf8 -u app/gui.py --self-check
& $py -E -s -B -X utf8 -u packaging/build.py --runtime
& $py -E -s -B -X utf8 -u packaging/release.py inventory
```

仓库根目录生成的启动器依赖本机开发环境。独立版的暂存目录是 `dist/音乐小偷/`。两者均属于中间产物。

## 3. 复核指纹并构建候选包

`inventory` 检查暂存目录，在 `.build/public-1.9.1/review.json` 写入本次构建指纹。将其与 [public.lock.json](../packaging/public.lock.json) 对比。首次在其他机器上重建时，解释器、依赖文件和换行格式都可能造成差异。

逐组核查变化的来源、许可证、模型哈希和隐私扫描结果。若确有计划内的变更，经审查后再用这份清单更新锁文件。遇到不明变化时，先修正构建输入并重新生成清单。不要自动覆盖锁文件。

```powershell
& $py -E -s -B -X utf8 -u packaging/release.py build
```

这一步会重新暂存全部文件并核对锁，生成 `.build/public-1.9.1/candidate/`、`payload/` 和 `proof.json`。若需重新构建，请从 `inventory` 开始，为各个 `release.py` 命令统一追加新的工作目录参数，例如 `--work .build/public-rebuild`，并同步调整下文的候选包路径。旧的构建目录会保留。

## 4. 隔离试装与验收

试装目录必须是仓库 `.build/` 下未经使用的独立目录。以下命令使用便携试装模式，跳过快捷方式和卸载注册。单独设置 `PIANOSCORE_DATA` 可避免验收过程中读写日常曲库。

```powershell
$setup = Join-Path $PWD '.build\public-1.9.1\candidate\音乐小偷-1.9.1-Windows-x64.exe'
$trial = Join-Path $PWD '.build\trial-1.9.1'
$data = Join-Path $PWD '.build\trial-data-1.9.1'
if ((Test-Path -LiteralPath $trial) -or (Test-Path -LiteralPath $data)) {
    throw '请改用未使用的试装和数据目录。'
}
$options = '/PORTABLE=1 /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /NOICONS /SP- /DIR="' + $trial + '"'
$install = Start-Process -FilePath $setup -ArgumentList $options -WindowStyle Hidden -PassThru -Wait
if ($install.ExitCode -ne 0) { throw "试装失败，退出码 $($install.ExitCode)" }
$previous = $env:PIANOSCORE_DATA
try {
    $env:PIANOSCORE_DATA = $data
    $exe = Join-Path $trial '音乐小偷.exe'
    $check = Start-Process -FilePath $exe -ArgumentList '--self-check' -WindowStyle Hidden -PassThru -Wait
    if ($check.ExitCode -ne 0 -or !(Test-Path -LiteralPath (Join-Path $data 'logs\self-check.txt'))) {
        throw '独立版自检未通过。'
    }
} finally {
    $env:PIANOSCORE_DATA = $previous
}
```

自检会检查界面、模型与工具指纹和即时排版。另用隔离数据目录与有权使用的本地样本，手动验证导入、制谱、播放和导出。检查安装后没有中间权重文件或个人配置。

## 5. 生成本地发行文件

确认试装成功并关闭应用后，在同一个 PowerShell 会话中运行以下命令。

```powershell
& $py -E -s -B -X utf8 -u packaging/release.py finalize --trial $trial
& $py -E -s -B -X utf8 -u packaging/release.py check
```

`finalize` 会将试装文件与候选包对应的暂存文件逐一对比 SHA-256。通过后，`发布版/音乐小偷-1.9.1-Windows-x64/` 中会生成安装程序、发布说明和 `SHA256.txt`。同名目录已存在时脚本会停止，保留原有发行文件。

这些命令只生成本地文件。公开分发前，请核对第三方代码、权重、音色和编解码组件的分发条件，保留相应声明及要求提供的源代码。尤其注意 DuET 和 PianoLite 权重的非商业用途限制。

# 音乐小偷

**把钢琴演奏整理成能看、能听、能改的乐谱。** 在 Windows 本地导入录音、演奏视频、MIDI 或数字五线谱，逐小节对照回放，再导出到 MuseScore 等制谱软件继续编辑。

[源码部署](docs/DEVELOPMENT.md) · [使用方法](docs/USAGE.md) · [第三方项目](THIRD_PARTY.md) · [Windows 打包](docs/PACKAGING.md) · [参与贡献](CONTRIBUTING.md)

![音乐小偷 1.9.1 的 Windows 主界面，包含文件导入、配对录像、画面五线谱、瀑布流和指法选项](docs/home.png)

> 本仓库提供 **1.9.1 源码、测试和构建工具**。首次部署需要另行取得所需模型和程序。安装包单独发布，GitHub 的 Download ZIP 只包含源码。全新配置默认关闭云端辅助，准备好组件后可离线处理本地文件。

## 从哪种材料开始

| 你手里的材料 | 建议操作 | 可以得到什么 |
| --- | --- | --- |
| 钢琴录音或演奏视频 | 导入文件。只关心音轨时取消三项画面识别 | 演奏 MIDI、排版后的双行谱与回放 |
| 演奏 MIDI | 直接导入，或用「配对录像」关联同一次演奏 | 省去音频转录，从演奏时值整理成谱 |
| 带数字五线谱的视频或 PDF | 视频勾选「画面五线谱」，PDF 直接导入 | 识别谱面并核对错音、节奏和印刷指法 |
| 带下落音条的视频 | 勾选「瀑布流」，必要时使用「校准音条」 | 核对音轨，画面条件合适时支持无声制谱 |
| MusicXML | 直接导入 | 预览、播放、修订和格式转换 |

也可以粘贴有权使用的 B 站或 YouTube 单视频链接。链接导入需要联网。实际结果取决于音质、画面清晰度、遮挡和谱面复杂度，建议导出前人工复核。

## 快速开始

在 Windows 10 / 11 x64 上准备 Git 和 64 位 Python 3.11。以下 PowerShell 命令可启动空曲库，先体验界面。

```powershell
git clone https://github.com/nerocream/musictheif.git
Set-Location musictheif
py -3.11 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r config/ui.txt mido==1.3.3
& $py -E -s -B -X utf8 app/gui.py
```

**开始制谱前**，按[开发环境与组件准备](docs/DEVELOPMENT.md)安装推理依赖，选择所需组件并校验。录音与 MIDI 路线需要 DuET 权重，使用前请阅读[权重许可](THIRD_PARTY.md)。

1. 在「导入选项」设置保存位置。回到主页，根据素材勾选「画面五线谱」「瀑布流」「指法」。
2. 拖入文件或点击「选择文件」。任务会立即开始，可在「任务队列」查看进度。
3. 在「我的乐谱」打开结果，先看「制谱提示」。试听时可独立翻页，再到「编辑与复核」检查疑点。
4. 点击「导出乐谱」，按可用版本选择 **PDF、MuseScore 工程（MSCZ）、MusicXML 或 MIDI**。

详见[配对录像、指法、导出、云端设置与常见问题](docs/USAGE.md)。

## 识别流程与上游项目

| 环节 | 采用的项目 |
| --- | --- |
| 音频转录与起音核对 | [Transkun v2 No Ext](https://github.com/Yujia-Yan/Transkun)、[Basic Pitch](https://github.com/spotify/basic-pitch) |
| 演奏 MIDI 转谱 | [DuET](https://github.com/wei-zeng98/DuET) 及其[模型](https://huggingface.co/Wayne42/DuET) |
| 键盘定位、手部轨迹与指法候选 | [pianoCV](https://huggingface.co/mattf/pianoCV)、[PianoVid-R / PianoLite](https://github.com/Timbermorph/PianoVid-R)、[MediaPipe](https://github.com/google-ai-edge/mediapipe) |
| PDF 和视频中的数字五线谱 | [homr](https://github.com/liebharc/homr)、[pypdfium2](https://github.com/pypdfium2-team/pypdfium2) |
| 乐谱排版、交互预览和回放 | [MuseScore Studio](https://github.com/musescore/MuseScore)、[Verovio](https://github.com/rism-digital/verovio)、[FluidSynth](https://github.com/FluidSynth/fluidsynth) |
| 媒体处理和链接导入 | [FFmpeg](https://github.com/FFmpeg/FFmpeg)、[yt-dlp](https://github.com/yt-dlp/yt-dlp)、[Deno](https://github.com/denoland/deno) |

项目还包含多路识别结果的时间对齐、瀑布流分析、回放对照、乐谱编辑和 Windows 封装。感谢所有上游作者。运行依赖、设计参考和署名要求分别列在[第三方项目与致谢](THIRD_PARTY.md)中。

## 隐私与许可

- 本地制谱无需 API 密钥。可选云端服务由使用者配置，启用后可发送局部灰度图或另行授权的乐谱片段，可能产生费用。详见[数据与联网说明](docs/USAGE.md#数据与联网)。
- 仓库原创代码采用 [MIT License](LICENSE)。第三方软件、模型、音色和字体保留各自许可。[DuET 权重](https://huggingface.co/Wayne42/DuET)和 [PianoLite 权重](https://github.com/Timbermorph/PianoVid-R#license-and-acknowledgments)带有非商业限制，完整模型组合请限于非商业研究。请只处理有权使用的素材。
- Uses homr (https://github.com/liebharc/homr), licensed under AGPL-3.0. homr model weights by the homr contributors, licensed under CC BY-SA 4.0.

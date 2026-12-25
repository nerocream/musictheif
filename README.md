# 音乐小偷

**将钢琴演奏利用自动化程序与模型识别自动整理为可修改的参考谱面，因技术原因，无法保证听感以及演奏难度的完全还原，请将产出的乐谱仅视作练习参考。**

在 Windows 本地导入录音、演奏视频、MIDI 或数字五线谱，逐小节对照回放，再导出到 MuseScore 等制谱软件继续编辑。

[下载 ZIP](https://github.com/nerocream/musictheif/archive/refs/heads/main.zip) · [一键安装](docs/INSTALL.md) · [使用方法](docs/USAGE.md) · [开发环境](docs/DEVELOPMENT.md) · [第三方项目](THIRD_PARTY.md) · [Windows 打包](docs/PACKAGING.md) · [参与贡献](CONTRIBUTING.md)

## 下载与安装

1. 在本页点击 **Code → Download ZIP**，获取包含最新 YouTube 链接适配的主分支。需要原版时可[下载 v1.9.1](https://github.com/nerocream/musictheif/archive/refs/tags/v1.9.1.zip)。
2. 在 Windows 10 / 11 x64 上右键 ZIP，选择「全部解压」。打开解压后的文件夹，双击 **一键安装.cmd**。
3. 首次安装保持联网。安装程序会自动准备 Python、CPU 推理环境、模型、MuseScore 和音色，并检查组件。完成后，从桌面或开始菜单打开「音乐小偷」。

无需预装 Python、Git 或 MuseScore。ZIP 含源码和联网安装入口，首次安装需要从上游下载数 GB 文件。之后本地制谱和回放可离线使用。在线链接与可选云端辅助仍需联网。详见[安装与故障排查](docs/INSTALL.md)。

![音乐小偷 1.9.1 的 Windows 主界面，包含文件导入、配对录像、画面五线谱、瀑布流和指法选项](docs/home.png)

## 从哪种材料开始

| 你手里的材料 | 建议操作 | 可以得到什么 |
| --- | --- | --- |
| 钢琴录音或演奏视频 | 导入文件。只关心音轨时取消三项画面识别 | 演奏 MIDI、排版后的双行谱与回放 |
| 演奏 MIDI | 直接导入，或用「配对录像」关联同一次演奏 | 省去音频转录，从演奏时值整理成谱 |
| 带数字五线谱的视频或 PDF | 视频勾选「画面五线谱」，PDF 直接导入 | 识别谱面并核对错音、节奏和印刷指法 |
| 带下落音条的视频 | 勾选「瀑布流」，必要时使用「校准音条」 | 核对音轨，画面条件合适时支持无声制谱 |
| MusicXML | 直接导入 | 预览、播放、修订和格式转换 |

也可以粘贴有权使用的 B 站或 YouTube 单视频链接。链接导入需要联网。实际结果取决于音质、画面清晰度、遮挡和谱面复杂度，建议导出前人工复核。

## 第一次制谱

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

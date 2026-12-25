# 第三方项目与致谢

感谢下列项目的作者和贡献者。音乐小偷使用它们完成钢琴转录、视频分析、记谱、排版与回放。本文列出主程序直接使用的项目、关键的间接依赖和设计参考。可在 [组件清单](config/components.json) 中核对模型、上游版本、文件名与 SHA-256。

> **模型使用范围**　DuET 和 PianoLite 的代码采用 MIT 许可证，两套模型权重都采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/deed.zh-hans)。PianoLite 作者明确注明只供非商业研究。使用这套完整模型组合时请遵守该范围。商用前请另行取得相应许可或更换模型。各项代码、模型、音色与字体的许可证分别适用。

## 识别与制谱

| 上游与作者 | 用途 | 版本与许可要点 |
| --- | --- | --- |
| [Transkun](https://github.com/Yujia-Yan/Transkun) · Yujia Yan | 将钢琴音频转成演奏 MIDI | [2.0.1](https://pypi.org/project/transkun/2.0.1/) · 代码 MIT。选用 [v2 No Ext](https://github.com/Yujia-Yan/Transkun#model-cards)，踏板延音不并入按键时长 |
| [DuET](https://github.com/wei-zeng98/DuET) · DuET contributors | 从演奏 MIDI 预测节拍、节奏与谱表，生成可编辑乐谱 | [代码 MIT](https://github.com/wei-zeng98/DuET#license) · [epoch83 权重](https://huggingface.co/Wayne42/DuET) CC BY-NC 4.0 |
| [Basic Pitch](https://github.com/spotify/basic-pitch) · Spotify AB | 使用 ONNX 模型独立核对起音 | 0.4.0 · Apache-2.0。保留 Spotify AB 的版权声明和 NOTICE |
| [PianoVid-R / PianoLite](https://github.com/Timbermorph/PianoVid-R) · Jianzhe Liu、Danqing Chen、Inken Grüner、A. Sophia Koepke | 从校正后的键盘画面预测按键、左右手和指法候选 | [代码 MIT](https://github.com/Timbermorph/PianoVid-R#license-and-acknowledgments) · [v1.0 联合权重](https://github.com/Timbermorph/PianoVid-R/releases/tag/v1.0) CC BY-NC 4.0，仅限非商业研究 |
| [pianoCV / KeyNet](https://huggingface.co/mattf/pianoCV) · mattf | 定位键盘四角，辅助透视校正 | `keynet.onnx` · Apache-2.0 |
| [MediaPipe](https://github.com/google-ai-edge/mediapipe) · The MediaPipe Authors | 使用 Tasks 动态库与手部关键点复核指尖位置 | [0.10.32](https://pypi.org/project/mediapipe/0.10.32/) · [Hand Landmarker](https://huggingface.co/litert-community/MediaPipe-HandLandmarker-Full) float16 v1 · Apache-2.0 |
| [homr](https://github.com/liebharc/homr) · homr contributors | 识别数字 PDF 与视频画面中的五线谱，生成 MusicXML | [1.0.0](https://pypi.org/project/homr/1.0.0/) · 库为 AGPL-3.0 并附[应用组合许可](https://github.com/liebharc/homr/blob/v1.0.0/LICENSE_EXCEPTION.md)，[模型权重](https://github.com/liebharc/homr/blob/v1.0.0/LICENSE_WEIGHTS.md)为 CC BY-SA 4.0 |
| [MuseScore Studio](https://github.com/musescore/MuseScore) · MuseScore contributors | 以独立进程排版，导出 MSCZ、PDF 等文件 | 4.7.8 · GPL-3.0。随附的 MS Basic 音色另有许可与采样来源说明 |
| [Verovio](https://github.com/rism-digital/verovio) · RISM Digital Center | 本地即时排版与交互预览 | 6.5.0 · LGPL-3.0。字体按各自许可提供 |

### homr 署名

> Uses homr (https://github.com/liebharc/homr), licensed under AGPL-3.0
>
> homr model weights by the homr contributors, https://github.com/liebharc/homr, licensed under CC BY-SA 4.0

homr 的附加许可仅覆盖上游指定的 `homr/` 库代码。分发时应保留界面署名，并按上游要求提供该库及其修改的对应源码。若分享修改后的权重，请遵守 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/deed.zh-hans) 的署名与相同方式共享条款。

## 桌面、媒体与运行环境

| 功能 | 主要项目 |
| --- | --- |
| Windows 桌面 | [CPython](https://github.com/python/cpython)、[Qt](https://code.qt.io/cgit/qt/qtbase.git/)、[Qt for Python / PySide6 与 Shiboken](https://code.qt.io/cgit/pyside/pyside-setup.git/) |
| 模型推理与权重加载 | [PyTorch](https://github.com/pytorch/pytorch)、[TorchAudio](https://github.com/pytorch/audio)、[ONNX Runtime](https://github.com/microsoft/onnxruntime)、[Safetensors](https://github.com/huggingface/safetensors) |
| 数值、图像与配置 | [NumPy](https://github.com/numpy/numpy)、[SciPy](https://github.com/scipy/scipy)、[pandas](https://github.com/pandas-dev/pandas)、[OpenCV](https://github.com/opencv/opencv) 和 [Python 绑定](https://github.com/opencv/opencv-python)、[Pillow](https://github.com/python-pillow/Pillow)、[PyYAML](https://github.com/yaml/pyyaml) |
| MIDI 与 PDF 文件 | [Mido](https://github.com/mido/mido)、[pretty_midi](https://github.com/craffel/pretty-midi)、[pypdf](https://github.com/py-pdf/pypdf)、[pypdfium2](https://github.com/pypdfium2-team/pypdfium2) 和 [PDFium](https://pdfium.googlesource.com/pdfium/) |
| 音视频解码 | [FFmpeg](https://github.com/FFmpeg/FFmpeg)。开发环境使用 [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg) 提供的程序。独立版另从上游源码构建，具体选项、关联库及来源见 [FFmpeg 构建记录](packaging/ffmpeg/SOURCE.txt) |
| 钢琴回放 | [FluidSynth](https://github.com/FluidSynth/fluidsynth)、[SDL](https://github.com/libsdl-org/SDL)、[libsndfile](https://github.com/libsndfile/libsndfile)，配合 MS Basic 或用户提供的音色库 |
| 可选链接导入 | [yt-dlp](https://github.com/yt-dlp/yt-dlp) 和 [Deno](https://github.com/denoland/deno)。请仅处理获得授权的素材并遵守平台条款 |
| 开发与打包 | [uv](https://github.com/astral-sh/uv)、Windows .NET Framework C# 编译器、[Inno Setup](https://github.com/jrsoftware/issrc)、[MSYS2 / MINGW-packages](https://github.com/msys2/MINGW-packages) |

## 设计参考

下列项目用于方案调研、方法对照或验证思路。运行音乐小偷无须安装这些项目。

- **瀑布流识别**　[LumaChords](https://github.com/adalkiran/lumachords) 和 [video2midi](https://github.com/svsdval/video2midi) 提供了自动检测、键位标定和颜色采样的对照。
- **视频内谱面**　[video-to-score](https://github.com/cadamsmith/video-to-score) 与 [Score Capture](https://github.com/Carrot-shreds/score_capture) 涉及翻页抽取和滚动谱拼接。[YoutubeScoreFollowing](https://github.com/HMC-MIR/YoutubeScoreFollowing) 提供了谱面与演奏分层对齐的参考。[Audiveris](https://github.com/Audiveris/audiveris) 用于光学识谱方案比较。
- **手部与指法**　[SMaPE](https://github.com/petepiet/SMaPE) 和 [PianoVAM-Code](https://github.com/yonghyunk1m/PianoVAM-Code) 提供了结合手部轨迹与 MIDI 的方法参考。

## 分发前检查

1. 按实际打包的版本核对上游许可证。保留版权、署名、NOTICE、模型许可和音色说明。发布修改过的组件时标明变更。
2. 交付二进制文件前检查对应源码、构建脚本和可替换动态库等要求。Windows 独立版涉及的具体文件与许可路径见 [打包声明](packaging/NOTICE.txt)。
3. 单独核对素材、音色和导出作品的分享权限。提交问题时请移除个人曲库、录音、视频、配置、密钥及包含这些信息的日志。

# 本地视觉权重

| 文件 | 用途 | 说明 |
|---|---|---|
| pianolite_joint_pianovid_r.pth | 从校正后视频独立预测按键、手别和指法候选 | [PianoVid-R 公开联合权重](https://github.com/Timbermorph/PianoVid-R/releases/tag/v1.0)，[CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)，限非商业研究 |
| keynet.onnx | 自动识别琴键区的四角 | [pianoCV 模型卡](https://huggingface.co/mattf/pianoCV)，[Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) |

PianoLite 来自 Jianzhe Liu、Danqing Chen、Inken Grüner 与 A. Sophia Koepke，2026，[A Video Dataset and Key-Aligned Model for Visual Piano Transcription and Fingering Recognition](https://timbermorph.github.io/PianoVid-R/)。上游源码和 MIT 许可证在 [tools/PianoVid-R](../../tools/PianoVid-R/)。本地适配器使用上游网络和音符解码，视频读取、分块推理、音画同步、保守筛选及 MusicXML 写入位于 [app](../../app/)。

权重文件未经修改，载入前由 [组件清单](../../config/components.json) 校验。模型不需要用户提供在线密钥。本机原有 DuET 模型的授权见[模型许可](../DuET/LICENSE-MODEL)。

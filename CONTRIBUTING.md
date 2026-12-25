# 参与开发

建议先读[源码部署](docs/DEVELOPMENT.md)，再选一个可复现的小问题。提交前运行与改动相关的检查。每次提交尽量只解决一类问题，并在拉取请求中说明验证环境、步骤和剩余限制。

## 本地检查

在仓库根目录的 PowerShell 中运行以下命令。请先按[开发环境说明](docs/DEVELOPMENT.md)准备 Python 依赖和 ripgrep。脚本使用当前虚拟环境，快速测试只会访问本机模拟服务。

```powershell
.\.venv\Scripts\python.exe -B scripts/smoke.py
git diff --cached --stat
.\.venv\Scripts\python.exe -I -B scripts/check_source.py
```

- 请先把准备贡献的文件按路径加入暂存区。源码检查覆盖已跟踪文件和暂存内容，无法替代人工检查。
- 识谱或回放改动应附带最小回归用例。优先使用合成事件和自行生成的素材。需要完整模型才能运行的测试请说明前置条件。
- 调整打包输入时，保留原始换行。发布锁只由维护者在完成审查后更新，见[打包流程](docs/PACKAGING.md)。
- 如增加依赖，请更新[第三方说明](THIRD_PARTY.md)，区分代码、权重和素材的授权范围。提交原创代码时请确认可以按仓库的 MIT 许可提供。

## 反馈问题

在 [Issues](https://github.com/nerocream/musictheif/issues) 提供 Windows 版本、程序版本、输入类型、勾选项和最短复现步骤。回放与识谱问题请写明小节或秒数、预期结果与实际差异。

请勿公开密钥、登录信息、个人目录、原始任务文件、受限曲谱或带身份参数的链接。若发现会暴露用户数据的漏洞，请先通过仓库维护者的私密渠道联系，勿在公开问题中粘贴敏感细节。

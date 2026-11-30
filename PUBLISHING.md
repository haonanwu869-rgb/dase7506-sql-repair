# 推送到个人 GitHub

本目录包含准备上传的代码与说明。不要在上层开发工作区执行 `git add .`，那里还有其他项目和大量历史实验。

由于第三方来源的许可证尚未确认，建议先创建 **Private** 仓库。若要公开，先确认 `THIRD_PARTY_NOTICES.md` 所列来源的授权，并保留署名及来源记录。

1. 在 GitHub 创建空仓库，例如 `dase7506-sql-repair`。不要勾选自动创建 README、LICENSE 或 `.gitignore`。
2. 在终端进入本文件所在目录。
3. 检查内容并提交。此目录若尚未初始化 Git，先运行初始化命令；整理好的目录已初始化时可以跳过。

```powershell
git init -b codex/v25-release
git status --short
# 已按 README 安装环境时，可再次执行本地检查：
.\.venv\Scripts\python.exe scripts/check_release.py
git add .
git diff --cached --stat
git commit -m "Package Joint v25 fast SQL repair agent"
```

4. 把下面 URL 改成你刚创建的仓库地址，然后推送：

```powershell
git remote add origin https://github.com/YOUR_USERNAME/dase7506-sql-repair.git
git branch -M main
git push -u origin main
```

通过 GitHub 的正常登录流程认证，不要将 PAT、DeepSeek Key 或其他凭证写入源码、URL、README 或配置。此代理运行不需要任何 API Key。

`.gitattributes` 保持原始换行字节，避免 Windows 的自动换行转换使冻结源码哈希变化。`.gitignore` 排除了 `.venv/`、`.local/`、`outputs/`、数据库、压缩包、模型大文件及常见凭证文件。依赖和课程包按 README 重新准备，无需上传。

根目录 `SHA256SUMS.json` 对应本次固定快照；后续修改文件后应更新快照清单及验证记录，再发布新版本，避免继续沿用旧版本结果。

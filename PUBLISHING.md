# Publishing to a personal GitHub repository

This directory contains the release code and documentation. Do not run `git add .` from the parent development workspace, which contains other projects and historical experiments.

Review the source and license information in `THIRD_PARTY_NOTICES.md` before redistributing the package. Preserve the attribution and provenance records; the package does not grant a new license for third-party code.

1. Create an empty GitHub repository, for example `dase7506-sql-repair`. Do not initialize it with an additional README, LICENSE, or `.gitignore`.
2. Open a terminal in the directory containing this file.
3. Check the files and create a commit. Run the initialization command only if this directory is not already a Git repository.

```powershell
git init -b codex/v25-release
git status --short
# After installing the environment as described in README.md:
.\.venv\Scripts\python.exe scripts/check_release.py
git add .
git diff --cached --stat
git commit -m "Package Joint v25 fast SQL repair agent"
```

4. Replace the URL below with the repository you created, then push:

```powershell
git remote add origin https://github.com/YOUR_USERNAME/dase7506-sql-repair.git
git branch -M main
git push -u origin main
```

Authenticate through GitHub's normal sign-in flow. Do not put personal access tokens, DeepSeek keys, or other credentials in source files, URLs, documentation, or configuration. The runtime agent does not require an API key.

`.gitattributes` preserves the original line-ending bytes so that automatic Windows line-ending conversion does not change frozen source hashes. `.gitignore` excludes `.venv/`, `.local/`, `outputs/`, databases, archives, large model files, and common credential files. Install dependencies and obtain the course package as described in the README instead of uploading them.

The root `SHA256SUMS.json` identifies this release snapshot. After modifying files, update the manifest and relevant verification records before publishing a new version. Do not attribute earlier evaluation results to a changed runtime without appropriate verification.

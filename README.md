# Preflight：投稿前科研诚信审核

上传论文 PDF，系统标出对不上的地方；一作逐条处理并填自查清单，导师确认后签名，生成放行单。系统只陈述“哪里和什么矛盾”，不判断动机，也不证明论文没有问题。

## 开始使用

```bash
cd ~/Desktop/projects/preflight
uv venv && uv pip install -e '.[web,agent]'    # 或 python3.10+ -m venv .venv && .venv/bin/pip install -e '.[web,agent]'
.venv/bin/preflight serve --data ~/preflight_data --agent deepseek --env-file ~/.config/preflight/env --lab 课题组名称
```

- 在 Mac 上也可以直接双击 `启动网页.command`。
- 第一次启动时，终端会显示**初始化口令**。打开网页，用它创建管理员账号，再到“成员与设置”里生成邀请链接。
- `--agent deepseek`：由 Claude Code 当框架、DeepSeek 当模型来审，本机要装好 `claude` 命令。也可以写 `claude`（用自己的 Claude 账号）或 `codex`。
- `--env-file` 指向一个只有自己可读的文件，内容是 `DEEPSEEK_API_KEY=...`。没装 Claude Code 时可改用 `--llm deepseek`，检出率低一些，不能选审核方式，也没有“问 AI”。两个都不加就不做 AI 审读，正文和图文一致性要由导师确认人工核对过。
- 默认只有本机能访问。给组里用时加 `--host 0.0.0.0`，并放在 HTTPS 反向代理后面（同时加 `--https`）。
- 所有数据都在 `--data` 目录里，备份这个目录即可。

## 两种审核方式

提交论文或上传新版时选择，默认是深度审查。做过快速检查的论文，可以在审阅页用同一份 PDF 补做深度审查。

| | 深度审查（默认） | 快速检查 |
|---|--:|--:|
| 做法 | 四个角度分头预读列疑点，再通读并逐条核实 | 只通读一遍 |
| 每篇用时，中位数 | 约 13 分钟 | 约 7 分钟 |
| 真实论文错误，开发集 65 处（参与过调试，偏乐观） | 47（72%） | 41（63%） |
| 真实论文错误，测试集 99 处 | 55（56%） | 没有测；上一版 0.3.0 是 48（48%） |
| 植入的错误和造假痕迹，75 处（非盲测） | 73（97%） | 69（92%） |
| 正常论文每篇提醒数 | 8.1 条 | 5.0 条 |
| 正常论文上的误判率（抽查） | 21% | 17% |

系统擅长查造假痕迹（随机数生成的曲线、重复图片、假引用），查作者无意写错的内容只能找到一半多。**没有提醒不等于没有问题。** 完整的实验过程、漏检分析和局限见 `docs/实验过程与结果.html`，用浏览器打开即可。

审完可以在“问 AI”里追问某一条，或问整篇论文的问题；对话只有自己看得到。公共文献库对同一网络出口有每日免费额度，短时间审很多篇时参考文献可能查不全，页面会写明，过后重新审核即可。

## 不开网页，直接审一篇

```bash
preflight agent 论文.pdf --agent deepseek            # 深度审查；加 --quick 是快速检查。也可以是 claude、codex
preflight ask   论文.pdf "第 2 条应该怎么改？给我可以直接替换的句子"
```

也可以在自己的 Claude Code 或 Codex 里对话式使用。审核方法是一份 Skill（`preflight/agent/SKILL.md`），检查能力是一组 MCP 工具，只需配置一次，路径换成自己的：

```bash
mkdir -p ~/.claude/skills ~/.agents/skills
claude mcp add --scope user preflight -- ~/Desktop/projects/preflight/.venv/bin/preflight mcp
ln -s ~/Desktop/projects/preflight/.claude/skills/preflight-audit ~/.claude/skills/preflight-audit
codex mcp add preflight -- ~/Desktop/projects/preflight/.venv/bin/preflight mcp
ln -s ~/Desktop/projects/preflight/.claude/skills/preflight-audit ~/.agents/skills/preflight-audit
```

之后直接说“用 preflight-audit 审一下 /路径/论文.pdf”。Codex 要像上面这样装在用户目录：放在项目目录里的 Skill，要先信任该项目才会加载。这种用法没有分头预读，相当于快速检查。后台用 Claude Code 框架时，Agent 只有审核工具，没有命令行和文件权限；Codex 仍保留它自己沙箱里的命令行。两种都不能签名或放行。

## 隐私

- 启用 AI 后，论文全文和页面图会发给所选模型的服务商。保密稿件可在提交时勾选不发给外部 AI。
- 核对参考文献时，会把**参考文献条目**发给 Crossref、DBLP、arXiv、OpenReview、OpenAlex、Semantic Scholar，不发送正文。

## 目录

| 位置 | 内容 |
|---|---|
| `docs/开发文档.md` | **先看这份**：使用方式、工作原理、自查清单、测试表现；`.html` 是同一内容，可直接用浏览器打开 |
| `docs/实验过程与结果.html` | 准确率、漏检原因、误判率、实验过程，含全部错误清单 |
| `docs/产品设计.md` | 网页系统的需求、流程和取舍 |
| `docs/检查项说明.md` | 每项查什么、常见误报、查不到什么 |
| `docs/命令行.md` | 有代码、源数据和日志时的完整审核 |
| `preflight/` | 程序。`agent/` 是 Skill、预读和工具，`checks/` 是程序检查，`web/` 是网页 |
| `tests/` | 自动测试，`uv pip install -e '.[dev,web,agent]' && pytest` |
| `examples/` | 生成演示论文的脚本、成员名册示例 |
| `benchmark/` | 评测数据集（132 篇、279 处错误）：标注、判分结果和脚本，不含论文 PDF |

PyMuPDF 为 AGPL 许可，组内自用没有问题，对外分发或提供服务前请确认许可。

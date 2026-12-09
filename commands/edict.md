---
description: 管理 cc-enforcer 圣旨（用户自定义硬规则；项目级 + 全局；list / add / remove / reload / path）。
argument-hint: "list | add ID \"TEXT\" [--must|--should] [--short \"SHORT\"] [--deny-edit REGEX]* [--deny-bash REGEX]* [--note ...] [--global] | remove ID [--global] | reload | path"
---

# /cc-enforcer:edict

> 圣旨 = 用户在内置 12 条之上追加的自定义硬规则（叠加，不能放宽内置规则）。
> 默认文件：`${CLAUDE_PROJECT_DIR}/.claude/cc-enforcer/edicts.toml`（项目级，可入 git 团队共享）。
> `--global`：写入 `~/.claude/cc-enforcer/edicts.toml`（个人全局；仅在当前项目没有自己的 edicts.toml 时生效，不与项目级合并）。

## 子命令

| 子命令 | 行为 |
|---|---|
| `list` | 列出当前所有圣旨（来源文件 / id / severity / 硬拦截规则数 / 完整 `text`，有简写时另起一行 `short:`）。优先 project，无则 fallback 到 global |
| `add ID "TEXT" [...]` | 追加一条圣旨。默认 `--must`，支持 `--deny-edit` / `--deny-bash` 多次 + `--note` + `--short` + `--global` |
| `remove ID [--global]` | 删除圣旨。默认先找 project 再 fallback global；`--global` 限定只删 global 文件 |
| `reload` | 重读并打印当前生效圣旨（验证配置） |
| `path` | 打印 edicts.toml 实际/将创建的路径 |

## 用法（agent 应当如此执行）

请把用户的 `$ARGUMENTS` 传给 manage_edicts.py：

```bash
python "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/manage_edicts.py" $ARGUMENTS
```

执行后向用户报告：
1. 该操作是否成功；
2. 圣旨文件路径；
3. 当前生效圣旨数量与 id 列表（运行 `list` 子命令获取）。

## 示例

```
/cc-enforcer:edict list
/cc-enforcer:edict add E01 "禁止使用 mongoose，统一用 prisma" --must --deny-edit 'from\s+["'"'"']mongoose["'"'"']' --deny-bash 'npm\s+(i|install)\s+mongoose'
/cc-enforcer:edict add E02 "所有 API 必须经过 src/api/client.ts" --should --note "见 PR #142"
/cc-enforcer:edict add E03 "生成的文件一律不手改；改生成器再重新生成，并在同一次提交里带上重新生成的结果" --short "生成的文件不手改，改生成器"
/cc-enforcer:edict add G01 "永不 sudo rm -rf root paths" --must --global --deny-bash 'rm\s+-rf?\s+/'
/cc-enforcer:edict remove E01
/cc-enforcer:edict path
```

## 设计契约

- **必须（must）**：违反即被 `PreToolUse(Edit|Write|Bash)` 物理 DENY。
- **建议（should）**：仅注入软提醒，不 DENY。
- 圣旨**不能**绕过插件内置的 12 条规则；内置守卫先跑、圣旨后跑（唯一例外是滚动补丁计数，它在圣旨之后，见 EDICTS.md）。
- 文件改动**即时生效**（hooks 每次重读）。
- **简写（`short`，可选）**：有简写的圣旨每轮一律显示简写，行尾带一个短标记，表格下面一行图例注明全文在哪（每次注入只写一次）：会话开始时整行给过全文的标 *（简写）*，图例写「全文见会话开始时的契约」；没给过的标 *（简写·文件）*，图例写圣旨文件路径和 `/cc-enforcer:edict list`。会话开始时只要放得下就给完整 `text`；放不下时先把有简写的行改成简写（从表格最后一行往上），仍放不下的行才省略。没有简写的圣旨两处都照旧给完整 `text`。

完整设计 → [`docs/EDICTS.md`](docs/EDICTS.md)。

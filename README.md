# ncmp-auto — 网易云音乐「音乐合伙人」自动评分工具

参考 [ACAne0320/ncmp](https://github.com/ACAne0320/ncmp) 思路打造的模块化 Python CLI 项目，支持**本地运行**与 **GitHub Actions 定时自动执行**，内置纯 Python `weapi` 加密、一键扫码登录、Cookie 自动续期、可配置评分策略以及北京时间（UTC+8）本地日志与周报统计。

> **免责声明**：本项目仅供个人学习与技术研究使用，请合理控制请求频率，遵守平台服务条款。

## 功能特性

- **桌面图形界面（GUI）**：基于 Python 内置 `tkinter` + `ttk` 开发，无需额外重型依赖，支持一键扫码登录、可视化配置、实时彩色日志、安全停止任务、周报与历史表格浏览及接口原始 JSON 排障。
- **模块化架构**：清晰拆分为 `crypto` / `config` / `api` / `strategy` / `storage` / `runner` / `cli` / `gui`，方便维护和二次开发。
- **双模式登录与续期**：主打**Cookie 一键提取**（自动打开独立临时 Edge/Chrome 登录并提取凭证，或从剪贴板智能识别 Cookie / cURL / fetch / JSON），彻底绕过模拟扫码 `8821` 风控；也保留手动配置与终端扫码选项，并在执行任务前自动续期。
- **灵活的评分策略**：默认完成每日基础任务 + 额外评定至上限，可自由配置评分范围（1~5）、评分权重、随机延时、额外任务开关、标签/评论、云圈同步以及 `dry-run` 演练模式。
- **风控保护与防死循环**：
  - 遇到 `301`（登录失效）或 `8821 / 460 / 405`（行为验证码/风控拦截）立即中止并给出明确处理建议；
  - 额外评定循环内置已处理作品去重与最大迭代次数保护，避免重复提交或死循环。
- **本地日志与周报统计**：按北京时间（UTC+8）记录滚动日志文件（`logs/ncmp_auto.log`）、每笔受理回执（`data/history.jsonl`）与账号状态（`data/state.json`），支持输出纯文本或 Markdown 格式周报。
- **GitHub Actions 集成**：内置每日自动评分工作流与每周登录态检查工作流。

## 目录结构

```text
.
├── config/
│   └── setting.example.yaml   # 配置文件模板（带中文注释）
├── .github/
│   └── workflows/
│       ├── auto_score.yml     # 每日自动评分工作流
│       └── refresh_cookie.yml # 每周 Cookie 检查/续期工作流
├── src/ncmp_auto/
│   ├── __init__.py
│   ├── api.py                 # 网易云 weapi 与音乐合伙人接口客户端
│   ├── cli.py                 # CLI 子命令入口
│   ├── config.py              # 分层配置加载与 Cookie 持久化
│   ├── crypto.py              # 纯 Python weapi (AES-CBC + RSA) 加密
│   ├── logger.py              # UTC+8 滚动日志与 Windows UTF-8 适配
│   ├── runner.py              # 任务编排（续期/基础/额外/核对/风控中止）
│   ├── storage.py             # JSONL 历史记录、状态文件与周报统计
│   └── strategy.py            # 可配置评分权重与随机延时策略
├── tests/                     # 离线单元测试与模拟集成测试
├── main.py                    # 免安装直接运行入口
├── pyproject.toml
└── requirements.txt
```

## 图形化窗口（桌面端 GUI）

本项目内置原生桌面图形界面，无需安装 PyQt / Electron 等额外依赖：

- **方式一（推荐，一键双击即开）**：在 Windows 文件管理器中直接双击项目根目录的 `启动图形界面.bat`（自动识别已安装依赖的 Python/Conda 环境，不受 `.py` / `.pyw` 文件关联影响，也不会残留黑框窗口）
- **方式二（命令行启动）**：
  ```bash
  python main.py gui
  ```
- **方式三（在 PyCharm 中直接运行 / 单独运行模块）**：
  ```bash
  python src/ncmp_auto/gui.py
  ```
- **开箱即用扫码二维码**：内置纯 Python 二维码生成引擎（ISO/IEC 18004），无需额外安装 `qrcode` 即可在弹窗和终端中直接显示可扫描二维码。

GUI 包含四个标签页：
1. **任务控制台**：状态总览卡片、快捷开关（演练模式 / 额外评定 / 自动续期）、开始/安全停止任务与实时彩色日志。
2. **账号与策略配置**：可视化编辑 Cookie（支持脱敏显示/隐藏与完整 Cookie 一键解析）、评分范围与权重、随机延时、评论及云圈同步，并保存到 `config/setting.yaml`。
3. **周报与历史记录**：按周切换查看统计摘要、历史评定表格，支持一键复制 Markdown 周报。
4. **接口排障**：一键拉取并复制每日任务接口原始 JSON。

## 快速开始

### 1. 安装依赖

要求 Python >= 3.10：

```bash
pip install -r requirements.txt
```

### 2. 登录获取凭证（推荐一键提取 Cookie）

**方式一（推荐）：浏览器一键登录并自动提取 Cookie**

- **图形界面**：打开 GUI 后点击右上角 **「一键提取 Cookie」** → **「打开官网登录并自动提取」**，在弹出的独立浏览器里正常登录网易云音乐后，程序会自动抓取 `MUSIC_U` 与 `__csrf`、保存配置并自动关闭浏览器（不会影响你原本的浏览器数据）。
- **命令行**：
  ```bash
  python main.py login
  ```
  （如需改用旧版终端扫码，可执行 `python main.py login --mode qr`。）

**方式二：剪贴板智能一键识别**

在 GUI 的 **「一键提取 Cookie」** 弹窗或 **「账号与策略配置」** 页面点击 **「从剪贴板一键识别并保存 / 填入」**，支持以下任意格式：
- 完整 `Cookie` 请求头（`MUSIC_U=...; __csrf=...;`）
- 浏览器 F12 的 `Copy as cURL`（含 Windows cmd 转义）或 `Copy as fetch`
- Cookie-Editor 导出的 JSON 数组
- 纯 `MUSIC_U` 字符串

**方式三：手动配置**

复制 `config/setting.example.yaml` 为 `config/setting.yaml`，手动填入 `MUSIC_U` 与 `__csrf`。

### 3. 检查状态与演练运行

```bash
# 查看当前账号、今日任务状态与本周积分（只读）
python main.py status

# 演练模式：模拟评分与记录，不实际调用提交接口
python main.py run --dry-run

# 正式执行每日基础 + 额外评定任务
python main.py run
```

## 常用 CLI 命令

| 命令 | 说明 |
| --- | --- |
| `python main.py login [--mode browser|qr] [--save-qr path] [--timeout 180]` | 登录获取并保存 Cookie（默认浏览器一键提取） |
| `python main.py refresh` | 校验并尝试刷新登录态 Cookie |
| `python main.py status` | 查看账号昵称、今日任务完成状态与本地提交计数 |
| `python main.py run [--dry-run] [--no-extra] [--no-refresh] [--max-extra N] [--debug]` | 执行每日基础与额外评定任务 |
| `python main.py stats [--week 2026-W52] [--markdown]` | 查看本地周积分与评定统计报告 |
| `python main.py inspect` | 打印每日任务接口原始 JSON 结构（用于排障） |
| `python main.py autostart status|enable|disable [--mode gui|silent] [--delay 25] [--no-auto-close]` | 管理 Windows 开机自启动（无需管理员权限） |
| `python main.py schedule status|enable|disable [--time 09:30] [--jitter 300] [--no-catch-up]` | 管理 Windows 本地每日定时任务（无需管理员权限） |
| `python main.py gui [--config PATH] [--debug] [--auto-run] [--auto-close] [--startup-delay N]` | 启动桌面图形化窗口界面 |

## 风控分析与防剥夺资格保护机制

为尽可能降低被判定为「敷衍评定 / 无效评定 / 机器脚本」导致扣分或取消合伙人资格的风险，项目默认启用以下多层保护策略：

1. **拟真听歌节奏（防秒评 & 机械等间隔）**：
   - 默认开启**首首歌前试听等待**（`first_delay_enabled: true`），避免刚拉取任务立刻秒评第 1 首；
   - 评定间隔默认提升至 **`20~38 秒`**，并采用**居中三角分布**（比纯均匀随机更贴近真人听副歌的集中分布）；
   - 非首首歌有 **20% 概率触发长停顿**（额外 `+12~35 秒`），模拟完整试听或中途切出；
   - 多批次拉取额外作品之间增加 `1.5~3.5 秒` 自然过渡停顿。
2. **防敷衍与高贴合评分策略（保周期考核分）**：
   - 默认评分区间 `3~5 分`、权重 `[0.25, 0.50, 0.25]`，围绕大众常见分值波动以降低误差；
   - 内置**防连号同分机制**（`max_consecutive_same_score: 3`），避免连续出现一串完全相同的评分；
   - 默认**随机打乱待评歌曲顺序**（`shuffle_works: true`）。
3. **启动随机抖动（防定时机器指纹）**：
   - 支持 `startup_jitter_max_sec` / `NCM_STARTUP_JITTER_MAX` / `--jitter`；
   - GitHub Actions 工作流默认开启 `0~480 秒`（8 分钟）随机延迟启动。
4. **风控冷却与连续失败熔断（防顶风重试）**：
   - 触发 `8821 / -462 / 460 / 405` 时立即中止，并在 `data/state.json` 写入 **`12 小时`冷却保护期**（冷却期内自动拒绝发起请求；重新导入新 Cookie 自动解除，也可显式传 `--ignore-cooldown` 跳过）；
   - 连续 `2` 次评定未受理立即触发熔断停止后续提交。
5. **续期降噪与节流**：
   - 网页端提取的 `MUSIC_U` 本身长期有效，默认关闭 `auto_refresh: false` 以避免触发 `token/refresh` 的 `code=400` 警告；即使手动开启也会按 `refresh_interval_hours: 72` 小时节流。
6. **每日配额合理收敛**：
   - 默认 `基础 5 + 额外 15 = 20 首/天`；GUI 保存配置时若超过 30 首会给出温和提示。

## 配置文件说明

配置文件默认位于 `config/setting.yaml`（已被 `.gitignore` 忽略，避免误提交凭证）。常用环境变量优先级**高于**配置文件：

- `NCM_MUSIC_U` / `NCM_CSRF` / `NCM_COOKIE`：认证凭证（适合 GitHub Actions Secrets）
- `NCM_ENABLE_EXTRA`：是否开启额外评定（`true`/`false`）
- `NCM_BASE_LIMIT` / `NCM_EXTRA_LIMIT`：基础 / 额外任务每日上限
- `NCM_SCORE_MIN` / `NCM_SCORE_MAX`：评分范围（1~5）
- `NCM_DELAY_MIN` / `NCM_DELAY_MAX`：每次提交前随机延时（秒）
- `NCM_DRY_RUN`：是否启用演练模式（`true`/`false`）
- `NCM_AUTO_REFRESH`：是否执行前尝试续期（`true`/`false`）
- `NCM_LOG_LEVEL`：日志级别（`DEBUG` / `INFO` / `WARNING` / `ERROR`）

## 开机自启动与每日定时（Windows · 推荐，国内家庭 IP 更稳）

**方式一（推荐）：GUI 一键开关**
打开图形界面 → 切换到 **「开机与定时运行」** 标签页：
- **开机自启动**（写入当前用户启动项，可在任务管理器 → 启动应用中看到，无需管理员权限）：支持 **「打开窗口自动评分，完成后自动关闭」** 和 **「纯后台静默运行，完成后自动退出」** 两种模式，默认等待 `25 秒` 待联网后自动开始；若发生登录失效、风控或报错，窗口会自动保留提醒，不会盲目关闭。
- **每日定时运行**（Windows 任务计划程序）：选择每日时间（默认 `09:30` + `0~300 秒`随机抖动，勾选「错过计划时间时开机自动补跑」）→ 点击 **「一键开启 / 更新每日定时」**。
- **手动运行也支持完成后自动关闭**：在 **「任务控制台」** 勾选 **「完成后自动关闭」** 即可（任务正常完成后会有 5 秒可取消倒计时）。

**方式二：命令行快捷管理**
```bash
# 开机自启动（gui 模式完成后自动关闭，等待 25 秒联网）
python main.py autostart enable --mode gui --delay 25
python main.py autostart status
python main.py autostart disable

# 每日定时（每天 09:30 + 0~5 分钟随机抖动，错过开机自动补跑）
python main.py schedule enable --time 09:30 --jitter 300
python main.py schedule status
python main.py schedule disable
```

## GitHub Actions 自动执行

1. 将项目推送到你自己的 **私有仓库**（推荐私有仓库避免日志/产物泄露信息）。
2. 打开仓库 `Settings` -> `Secrets and variables` -> `Actions` -> `New repository secret`，添加以下任一组合：
   - **组合 A**：`NCM_MUSIC_U` 与 `NCM_CSRF`
   - **组合 B**：`NCM_COOKIE`（完整 Cookie 字符串，如 `MUSIC_U=...; __csrf=...;`）
3. 进入 `Actions` 页面，先手动触发一次 `Auto Score (Music Partner)`（可勾选 `dry_run: true` 测试）。
4. 后续默认每天北京时间 **09:15** 自动执行，并在运行摘要中输出 Markdown 周报；日志与 `data/` 记录会自动上传为 Artifact 保存 30 天，且通过 `actions/cache` 跨运行保留统计历史。

## 常见问题排查

- **`code=301` / 登录态失效**：Cookie 已过期，本地请重新运行 `python main.py login`；GitHub Actions 请更新对应 Secrets。
- **`code=8821` / `460` / `405`（风控/行为验证码）**：程序会立即中止以保护账号。请勿连续重试，先在浏览器登录 `music.163.com` 完成验证，再重新扫码或提取新 Cookie；必要时可调大 `delay_min_sec` / `delay_max_sec` 或关闭额外任务（`enable_extra: false`）。
- **返回作品列表为空或结构变化**：网易云偶尔会调整合伙人接口字段，可运行 `python main.py inspect` 查看实际返回的 JSON 结构后调整 `src/ncmp_auto/api.py` 中的 `parse_daily_task`。

## 运行测试

项目内置完整离线单元测试与模拟集成测试（不发起真实外网请求）：

```bash
python -m unittest discover -s tests -v
```

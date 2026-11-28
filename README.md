# csu-daka

中南大学学工系统（znzhxgpt）H5 端「学工打卡」自动化脚本。

脚本通过 CDP 连接本机已登录的 Edge 浏览器，复用浏览器里的登录态，在每天合法打卡时间窗内随机挑一个时刻自动提交打卡，并在失败时发邮件通知。

> **仅供个人学习与自用**。请自行确认符合学校相关规定，因使用本脚本产生的一切后果由使用者承担。

---

## 特性

- **无需逆向加密**：打卡接口的请求体由页面自身的 JS 生成（DES-ECB），脚本只负责触发，站点改加密算法也不受影响。
- **复用真实浏览器**：通过 CDP 连接 Edge，登录态由浏览器自己维护，打卡请求由页面自身 JS 发出。
- **自动登录**：配置了学号密码后，登录态失效时会自动填充 CAS 登录页并提交。已实测：填表 → 提交 → 约 2 秒跳回首页并拿到 `token`，全程无需人工干预（该账号当前不要求图形验证码）。若页面要求验证码，脚本会等你手工填完再自动提交；没配凭据或自动登录失败则回落到手工登录。
- **窗口内随机**：在接口返回的打卡时间窗两端各预留 N 分钟（默认 10 分钟），中间随机取时刻，避免每天固定时间点。
- **不会重复打卡**：服务端 `sfydk=1` 直接跳过；接口异常时用本地 `daka_state.json` 兜底。
- **禁止无限重试**：单次打卡最多 `1 + max_retry` 次；常驻模式连续失败 `max_consecutive_failures` 轮即发邮件并熔断退出。
- **凭据与代码分离**：学号、密码、邮箱授权码全部放 `.env`，代码里没有任何个人信息。

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
python -m playwright install chromium   # 仅在需要脚本自建浏览器时用；本项目连的是本机 Edge，通常可跳过
```

### 2. 配置凭据

```bash
copy .env.example .env
```

编辑 `.env`，至少填这两项（不填也能跑，但要手工登录一次）：

```ini
CSU_USERNAME=你的学号
CSU_PASSWORD=你的密码
```

### 3. 启动

双击 `run_daka.bat`。

首次运行会：
1. 检查 Edge 是否以 `--remote-debugging-port=9222` 运行，没有就自动拉起；
2. 打开学工系统 H5 页面；
3. 若登录态无效，自动填充账号密码登录；失败则暂停等你手工登录（最多 600 秒）；
4. 进入常驻模式，在打卡窗口内随机时刻打卡。

---

## 命令行用法

所有命令都在项目根目录执行：

| 命令 | 作用 |
| --- | --- |
| `python csu_daka.py --check` | 只检查登录态是否有效，不打卡 |
| `python csu_daka.py --login` | 强制走一次登录流程（含自动填充） |
| `python csu_daka.py --now` | 立即打卡一次，**跳过时间窗校验**（测试用） |
| `python csu_daka.py --dry-run` | 演练：算出会打卡的时刻但不真正提交 |
| `python csu_daka.py --loop` | 常驻模式（`run_daka.bat` 用的就是这个） |
| `python csu_daka.py --window "20:00-23:30"` | 手动指定打卡时间窗，覆盖接口返回值 |
| `python csu_daka.py --no-mail` | 本次运行不发任何邮件 |
| `python csu_daka.py --config other.json` | 使用指定配置文件 |

---

## 退出码

| 码 | 含义 |
| --- | --- |
| 0 | 成功（已打卡 / 今天已打过 / 正常结束） |
| 1 | 打卡失败 |
| 2 | CDP 连接失败（Edge 没开调试端口） |
| 3 | 登录超时 / 登录态无效 |
| 4 | 当前不在打卡范围 |
| 5 | 网络异常 |
| 6 | 工作标签页被关闭 |
| 130 | 用户 Ctrl+C 中断 |

---

## 目录结构

```
csu-daka/
├── csu_daka.py              # 兼容启动器（老用法 python csu_daka.py 仍可用）
├── csu_daka_config.json     # 非敏感配置（坐标、时间窗、重试次数等）
├── .env                     # 敏感配置（学号/密码/邮箱授权码），不进 git
├── .env.example             # 配置模板
├── run_daka.bat             # 常驻启动器（自动拉 Edge + 指数退避重启）
├── requirements.txt
├── logs/                    # 运行日志，按天切分，保留 30 天
├── daka_state.json          # 本地打卡状态（防重复打卡兜底）
└── daka/                    # 实现
    ├── cli.py               # 命令行入口
    ├── config.py            # 配置加载（默认值 → JSON → .env）
    ├── auth.py              # 登录态探测 / CAS 自动填充
    ├── browser.py           # CDP 连接与页面生命周期
    ├── api.py               # 打卡相关接口
    ├── crypto.py            # DES-ECB 加密（与前端一致）
    ├── jsscripts.py         # 注入页面的 JS
    ├── timewin.py           # 时间窗解析与随机取时刻
    ├── runner.py            # 打卡主流程与常驻循环
    ├── state.py             # 本地状态持久化
    ├── notify.py            # 邮件通知
    └── errors.py            # 退出码与异常类型
```

---

## 配置项

### `.env`（敏感，不进 git）

| 键 | 说明 |
| --- | --- |
| `CSU_USERNAME` / `CSU_PASSWORD` | 统一身份认证账号密码，用于自动登录 |
| `CSU_LATITUDE` / `CSU_LONGITUDE` | 打卡坐标 |
| `CSU_DKDZ` | 打卡地址文字 |
| `CSU_CDP_URL` | Edge 调试地址，默认 `http://127.0.0.1:9222` |
| `MAIL_ENABLED` | 是否启用邮件通知 |
| `MAIL_FROM_ADDR` / `MAIL_FROM_PWD` | 发件邮箱与 SMTP 授权码 |
| `MAIL_TO_ADDR` | 收件人，逗号分隔；留空则发给自己 |
| `MAIL_NOTIFY_ON_SUCCESS` | 成功时是否也发邮件，默认否 |
| `MAX_CONSECUTIVE_FAILURES` | 连续失败多少轮后熔断退出，默认 5 |

### `csu_daka_config.json`（非敏感，可提交）

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `reserve_minutes` | 10 | 距时间窗两端至少预留的分钟数 |
| `max_retry` | 3 | 单次打卡最多重试次数 |
| `retry_delay_seconds` | 60 | 单次打卡重试间隔 |
| `backoff_max_seconds` | 1800 | 常驻模式失败退避上限 |
| `max_consecutive_failures` | 5 | 连续失败熔断阈值 |
| `keepalive_interval_seconds` | 900 | 等待期间登录态探活间隔 |
| `login_timeout_seconds` | 600 | 等待人工登录的超时 |
| `log_keep_days` | 30 | 日志保留天数，0 表示不清理 |
| `cas_autofill` | true | 是否启用 CAS 自动填充登录 |
| `window_override` | "" | 手动指定时间窗，如 `20:00-23:30` |
| `dklb_default` | "PA" | 打卡类别默认值 |

---

## 常见问题

**Q：`--check` 报登录态无效？**
运行 `python csu_daka.py --login`，在打开的页面里手工登录一次。登录态会保存在 Edge 用户目录，之后自动复用。

**Q：提示「30 秒后 9222 端口仍未就绪」？**
Edge 已经在跑但没开调试端口。**彻底退出 Edge**（任务管理器里确认没有 `msedge.exe` 残留），再运行 `run_daka.bat`，它会用正确的参数重新拉起。

**Q：邮件发不出去？**
QQ 邮箱的 `MAIL_FROM_PWD` 必须是**授权码**，不是登录密码。在 QQ 邮箱「设置 → 账户 → POP3/SMTP 服务」里开启后生成。

**Q：时间窗解析失败？**
说明接口返回的 `dksjfw` 格式变了。用 `--window "20:00-23:30"` 手动指定，或在 `csu_daka_config.json` 里设 `window_override`。

**Q：日志里出现 `code=331 已打卡请勿重复打卡`，是失败吗？**
不是。这是服务端在说「今天已经打过了」，属于幂等答复。脚本把 `331` 归入 `ALREADY_PUNCHED_CODES`，按**成功**处理：记录状态、不发失败邮件、不再重试。之所以要单独识别，是因为早期版本把它当普通失败，会白重试 3 次再发一封「打卡失败」的误报邮件。

**Q：已经打过卡了，怎么再验证一次真实打卡？**
服务端 `sfydk=1` 时脚本会直接跳过，这是正确的保护。要验证完整请求链路，直接调接口层即可（会收到 `331`，正好顺带验证幂等分支）：

```python
# verify_punch.py（放在项目根目录，用完删掉）
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from daka.config import load_config
from daka.browser import Browser
from daka.auth import ensure_login
from daka.api import fetch_dkbc, do_punch

cfg = load_config()
with Browser(cfg) as br:
    ensure_login(br, interactive=True)
    item = fetch_dkbc(br)
    print("ITEM:", {k: item.get(k) for k in ("dkbc", "dksjfw", "lx", "sfydk", "sfmdk", "kdk")})
    print("PUNCH:", do_punch(br, item))          # 期望 ok=True already=True msg=已打卡请勿重复打卡
    print("AFTER:", fetch_dkbc(br).get("sfydk"))
```

**Q：会不会残留很多标签页？**
不会。脚本每次运行只新建一个标签页并标记 `window.name`，退出时关闭自己创建的那个；进程被强杀遗留的标签页，下次启动会按标记回收。你手动开的标签页不受影响。

---

## 推送到 GitHub（可选）

本仓库已在本地初始化并完成首次提交（分支 `main`），**尚未配置远程**。要发布出去，自己执行下面几步即可。

**第 1 步：在 GitHub 网页建一个空仓库**

打开 <https://github.com/new>，填仓库名（例如 `csu-daka`），**不要勾选** "Add a README file" / ".gitignore" / "license"——本地已经有内容，空仓库才不会冲突。创建后拿到形如 `https://github.com/<你的用户名>/csu-daka.git` 的地址。

**第 2 步：关联远程并推送**

```bash
cd D:\code\python\csu-daka
git remote add origin https://github.com/<你的用户名>/csu-daka.git
git push -u origin main
```

推送时会弹窗要求登录。GitHub 自 2021 年起**不再接受账号密码**，密码框里要填 **Personal Access Token**（<https://github.com/settings/tokens> → Generate new token (classic) → 勾选 `repo` 权限）。Token 只显示一次，建议用完就在同一页面撤销。

**第 3 步：推送前再确认一遍没有泄露**

```bash
git status --short                    # 应为空
git ls-files | findstr /i ".env"      # 只应出现 .env.example，不应出现 .env
```

`.env`、`daka_state.json`、`logs/`、`__pycache__/` 都写在 `.gitignore` 里，正常情况下不会被提交。**如果你曾经手动 `git add -f` 过 `.env`，请先执行 `git rm --cached .env` 再提交**——一旦真实凭据进入 git 历史，仅靠后续删除文件是清不掉的，必须用 `git filter-repo` 重写历史，并且**立即去 QQ 邮箱重置 SMTP 授权码**。

---

## 开机自启

按 `Win + R` 输入 `shell:startup`，把 `run_daka.bat` 的快捷方式放进去。

---

## 免责声明

本项目与中南大学官方无关，仅为个人自动化需求所写。请遵守学校网络与信息系统使用规定，不要用于代替他人打卡或任何违规用途。

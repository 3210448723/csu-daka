# csu-daka

中南大学学工系统（znzhxgpt）H5 端「学工打卡」自动化脚本。

脚本通过 CDP 连接本机 Edge 浏览器，复用浏览器里的登录态，在每天合法打卡时间窗内随机挑一个时刻自动提交打卡，并在失败时发邮件通知。

> **仅供个人学习与自用**。请自行确认符合学校相关规定，因使用本脚本产生的一切后果由使用者承担。

---

## 特性

- **无需逆向加密**：打卡接口的请求体由页面自身的 JS 生成（DES-ECB），脚本只负责触发，站点改加密算法也不受影响。
- **复用真实浏览器**：通过 CDP 连接 Edge，登录态由浏览器自己维护，打卡请求由页面自身 JS 发出。
- **自动登录**：配置了学号密码后，登录态失效时会自动填充 CAS 登录页并提交。已实测：填表 → 提交 → 约 2 秒跳回首页并拿到 `token`，全程无需人工干预（该账号当前不要求图形验证码）。若页面要求验证码，脚本会等你手工填完再自动提交；没配凭据或自动登录失败则回落到手工登录。
- **窗口内随机**：在接口返回的打卡时间窗两端各预留 N 分钟（默认 10 分钟），中间随机取时刻，避免每天固定时间点。
- **Edge 自动拉起，不用配启动参数**：连不上调试端口时自动启动一个带端口的 Edge 实例，用独立的用户目录，和你平时开着的 Edge 互不干扰；便携版需要的 `--portable` 会自动识别。
- **页面用完即关，不常驻**：只在查状态、打卡、探活这几秒钟里开一个标签页，用完立即关掉；长等待期间纯休眠，不占内存。
- **不会重复打卡**：服务端 `sfydk=1` 直接跳过；接口异常时用本地 `daka_state.json` 兜底。
- **禁止无限重试**：单次打卡最多 `1 + max_retry` 次；常驻模式连续失败 `max_consecutive_failures` 轮即发邮件并熔断退出。
- **单一配置文件**：所有配置——账号密码、邮箱授权码、Edge 安装路径、用户目录——都只放在 `.env` 里，代码和启动脚本中没有任何本机路径。

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

本项目连接的是本机 Edge，不需要 `playwright install` 下载浏览器。

### 2. 配置

```bash
copy .env.example .env
```

编辑 `.env`，至少填这两项（不填也能跑，但要手工登录一次）：

```ini
CSU_USERNAME=你的学号
CSU_PASSWORD=你的密码
```

Edge 路径一般不用填——留空会按 注册表 → 常见安装目录 → PATH 自动查找。**你也不需要给 Edge 加任何启动参数**：脚本连不上调试端口时会自己拉起一个带端口的 Edge 实例（用独立用户目录，和你平时开的 Edge 互不干扰）。只有 Edge 装在非标准位置（如便携版）导致自动找不到时，才需要指定：

```ini
CSU_EDGE_PATH=D:\software\edge\Edge\APP\msedge.exe
```

### 3. 启动

双击 `run_daka.bat`，或命令行运行 `python csu_daka.py --loop`。

首次运行会：
1. 检查 Edge 是否以调试端口运行；没有就自动拉起一个带端口的实例（你平时开着的 Edge 不用关）；
2. 打开一个短命标签页访问学工系统；
3. 若登录态无效，自动填充账号密码登录；失败则暂停等你手工登录（最多 600 秒）；
4. 算出今天窗口内的随机打卡时刻，**关掉标签页**纯休眠；到点再开新页面打卡，打完即关。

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
| `python csu_daka.py --config other.env` | 使用指定的 .env 文件 |

---

## 退出码

| 码 | 含义 |
| --- | --- |
| 0 | 成功（已打卡 / 今天已打过 / 正常结束） |
| 1 | 打卡失败 / 熔断退出 |
| 2 | CDP 连接失败（Edge 没开调试端口且自动拉起失败） |
| 3 | 登录超时 / 登录态无效 |
| 4 | 当前不在打卡范围 |
| 5 | 网络异常 |
| 6 | 工作标签页被关闭 |
| 130 | 用户 Ctrl+C 中断 |

---

## 目录结构

```
csu-daka/
├── csu_daka.py              # 兼容启动器（python csu_daka.py ...）
├── .env                     # 唯一配置文件（含凭据与本机路径），不进 git
├── .env.example             # 配置模板（含全部可配项说明）
├── run_daka.bat             # 常驻启动器（薄封装 + 指数退避重启）
├── requirements.txt
├── logs/                    # 运行日志，按天切分，保留 30 天
├── daka_state.json          # 本地打卡状态（防重复打卡兜底）
└── daka/                    # 实现
    ├── cli.py               # 命令行入口
    ├── config.py            # 默认值 + .env 加载（ENV_MAP）
    ├── edge.py              # Edge 可执行文件探测、CDP 探活、自动拉起
    ├── auth.py              # 登录态探测 / CAS 自动填充
    ├── browser.py           # CDP 连接与页面生命周期（短会话）
    ├── api.py               # 打卡相关接口
    ├── crypto.py            # DES-ECB 加密（与前端一致）
    ├── jsscripts.py         # 注入页面的 JS
    ├── timewin.py           # 时间窗解析与随机取时刻
    ├── runner.py            # 打卡主流程与常驻循环（plan → sleep → act）
    ├── state.py             # 本地状态持久化
    ├── notify.py            # 邮件通知
    ├── logger.py            # 日志器
    └── errors.py            # 退出码与异常类型
```

---

## 配置项（`.env`）

完整模板见 [`.env.example`](.env.example)，这里只列常用的。所有项都可省略，省略即用默认值。

### 凭据

| 键 | 说明 |
| --- | --- |
| `CSU_USERNAME` / `CSU_PASSWORD` | 统一身份认证账号密码，用于自动登录；留空则回落手工登录 |

### 浏览器（本机相关，必须放 `.env`）

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `CSU_CDP_URL` | `http://127.0.0.1:9222` | Edge 远程调试地址 |
| `CSU_EDGE_PATH` | 空 | `msedge.exe` 完整路径；留空按 注册表 → 常见目录 → PATH 自动探测 |
| `CSU_EDGE_USER_DATA` | 空 | 优先尝试复用的用户目录（想沿用日常 Edge 的登录态时填它）。若它正被一个没开调试端口的 Edge 占着，脚本会自动改用下面的专用目录，不会报错 |
| `CSU_EDGE_DEDICATED_USER_DATA` | `%LOCALAPPDATA%\csu-daka-edge` | 脚本自己拉起 Edge 时用的专用目录，与日常 Edge 隔离 |
| `CSU_EDGE_AUTOSTART` | `true` | CDP 不可用时是否自动拉起 Edge |
| `CSU_EDGE_START_TIMEOUT` | `30` | 拉起后等 CDP 就绪的上限（秒） |
| `CSU_PYTHON` | 空 | 仅供 `run_daka.bat` 使用的解释器路径；留空则用 `.venv` 或 PATH 里的 `python` |

### 时间窗与保活

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `CSU_RESERVE_MINUTES` | `10` | 距时间窗两端至少预留的分钟数 |
| `CSU_KEEPALIVE_SECONDS` | `900` | 长等待期间登录态探活间隔（秒）；探活时才开标签页 |
| `CSU_KEEPALIVE_PROBE` | `true` | 探活失败时是否自动重新登录 |
| `CSU_WINDOW` | 空 | 手动指定时间窗（如 `20:00-23:30`），留空用接口返回的 |

### 重试与熔断

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `CSU_MAX_RETRY` | `3` | 单次打卡最多重试次数（总尝试 = 1 + 3） |
| `CSU_RETRY_DELAY_SECONDS` | `60` | 单次打卡重试间隔 |
| `CSU_BACKOFF_MAX_SECONDS` | `1800` | 常驻模式失败退避上限 |
| `MAX_CONSECUTIVE_FAILURES` | `5` | 连续失败多少轮后熔断退出 |

### 位置与邮件

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `CSU_LATITUDE` / `CSU_LONGITUDE` | `28.1690` / `112.9300` | 打卡坐标 |
| `CSU_DKDZ` | `中南大学` | 打卡地址文字 |
| `MAIL_ENABLED` | `true` | 是否启用邮件通知 |
| `MAIL_FROM_ADDR` / `MAIL_FROM_PWD` | 空 | 发件邮箱与 SMTP 授权码 |
| `MAIL_TO_ADDR` | 发件人自己 | 收件人，逗号分隔 |
| `MAIL_NOTIFY_ON_SUCCESS` | `false` | 成功时是否也发邮件 |

---

## 常见问题

**Q：`--check` 报登录态无效？**
运行 `python csu_daka.py --login`，在打开的页面里手工登录一次。登录态会保存在 Edge 用户目录，之后自动复用。

**Q：我平时开着的 Edge 用的是默认配置，脚本要我先退掉它、或者给快捷方式加参数吗？**
都不需要。Chromium 不允许两个实例共用一个用户目录，所以脚本**不会**去抢你正在用的那个目录：连不上调试端口时，它会用一个独立的专用目录（`CSU_EDGE_DEDICATED_USER_DATA`，默认 `%LOCALAPPDATA%\csu-daka-edge`）另起一个带端口的 Edge 实例，你日常的 Edge 照常用。安装版、便携版一视同仁，便携版需要的 `--portable` 会从正在运行的实例或启动器自动识别。
代价是：那个专用实例是全新的 profile，第一次要在弹出的页面里登录一次（配了 `CSU_USERNAME`/`CSU_PASSWORD` 会自动填）。

**Q：想直接复用我现在开着的 Edge（沿用它的登录态、Cookie、扩展）？**
可以，这是最省资源的用法。只要它启动时带了 `--remote-debugging-port=9222`，脚本就直接附着、不另起进程。给快捷方式加参数即可：右键快捷方式 → 属性 → 「目标」末尾加上 ` --remote-debugging-port=9222`（与前面用一个空格隔开）。这是**可选**的优化，不是前提——不加参数脚本也能跑，只是会另起一个专用实例。确认办法：浏览器打开 `http://127.0.0.1:9222/json/version` 能看到 JSON，或者 `python csu_daka.py --check` 直接通过。

**Q：Edge 装在非标准位置，脚本说找不到？**
在 `.env` 里填 `CSU_EDGE_PATH=<msedge.exe 完整路径>`。

**Q：邮件发不出去？**
QQ 邮箱的 `MAIL_FROM_PWD` 必须是**授权码**，不是登录密码。在 QQ 邮箱「设置 → 账户 → POP3/SMTP 服务」里开启后生成。

**Q：时间窗解析失败？**
说明接口返回的 `dksjfw` 格式变了。用 `--window "20:00-23:30"` 手动指定，或在 `.env` 里设 `CSU_WINDOW`。

**Q：日志里出现 `code=331 已打卡请勿重复打卡`，是失败吗？**
不是。这是服务端在说「今天已经打过了」，属于幂等答复。脚本把 `331` 归入 `ALREADY_PUNCHED_CODES`，按**成功**处理：记录状态、不发失败邮件、不再重试。之所以要单独识别，是因为早期版本把它当普通失败，会白重试 3 次再发一封「打卡失败」的误报邮件。

**Q：会不会残留很多标签页？会不会一直占内存？**
不会残留：每次需要浏览器时只新建一个标签页并标记 `window.name`，用完立刻关闭；进程被强杀遗留的，下次启动会按标记回收。你自己开的标签页不受影响。
不会常驻：长等待期间**不持有任何标签页**，只在每 `CSU_KEEPALIVE_SECONDS` 秒的探活瞬间开几秒再关掉。登录凭据存在 Edge 用户目录里，关页不会丢。

**Q：连续失败熔断后要怎么恢复？**
脚本以退出码 1 退出，`run_daka.bat` 会按 10s → 20s → … → 30 分钟的指数退避重新拉起它；每轮重新启动后熔断计数从 0 开始。如果你不希望自动重启，直接用 `python csu_daka.py --loop` 而不是 bat。

---

## 开机自启

按 `Win + R` 输入 `shell:startup`，把 `run_daka.bat` 的快捷方式放进去。

---

## 免责声明

本项目与中南大学官方无关，仅为个人自动化需求所写。请遵守学校网络与信息系统使用规定，不要用于代替他人打卡或任何违规用途。

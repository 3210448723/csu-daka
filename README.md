# csu-daka

中南大学学工系统（znzhxgpt）H5 端「学工打卡」自动化脚本。

脚本在每天合法打卡时间窗内随机挑一个时刻自动提交打卡，失败时发邮件通知。默认**纯接口模式**：直接复刻前端逻辑（CAS 登录 → 换 token → 查事项 → 提交打卡），全程不启动任何浏览器，单次运行只有 5 个 HTTP 请求。需要人机交互（如图形验证码）时可用 `--browser` 回退到浏览器模式。

> **仅供个人学习与自用**。请自行确认符合学校相关规定，因使用本脚本产生的一切后果由使用者承担。

---

## 特性

- **默认纯接口，零浏览器**：CAS 登录、换 token、查打卡事项、提交打卡全部用 HTTP 完成，不需要 Edge、不需要 Playwright、不占内存。单次运行 5 个请求（1 次 CAS + 1 次换 token + 3 次业务接口），账号不会因为频率被风控。
- **复刻前端加密**：CAS 密码走页面同款 AES-CBC（`#pwdEncryptSalt` 作 key），业务接口走页面同款 DES-ECB（`casual` 前 8 字节作 key），与前端 JS 逐位一致。
- **两种运行模式**：默认纯接口；加 `--browser` 回退到浏览器模式（经 CDP 驱动本机 Edge），用于纯接口过不了的场景（如 CAS 弹图形验证码）。
- **自动登录**：配置了学号密码后，登录态失效时会自动登录。纯接口模式直接 POST CAS 表单；浏览器模式填充登录页并提交。没配凭据或自动登录失败则回落到手工登录。
- **窗口内随机**：在接口返回的打卡时间窗两端各预留 N 分钟（默认 10 分钟），中间随机取时刻，避免每天固定时间点。
- **不会重复打卡**：服务端 `sfydk=1` 直接跳过；接口异常时用本地 `daka_state.json` 兜底。
- **禁止无限重试**：单次打卡最多 `1 + max_retry` 次；常驻模式连续失败 `max_consecutive_failures` 轮即发邮件并熔断退出。
- **单一配置文件**：所有配置——账号密码、邮箱授权码、浏览器路径——都只放在 `.env` 里，代码和启动脚本中没有任何本机路径。

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

默认的纯接口模式只需要 `cryptography`，不需要 Playwright，也不需要 `playwright install` 下载浏览器。想用浏览器回退模式（`--browser`）时再装：

```bash
pip install playwright
```

### 2. 配置

```bash
copy .env.example .env
```

编辑 `.env`，至少填这两项（不填也能跑，但要手工登录一次）：

```ini
CSU_USERNAME=你的学号
CSU_PASSWORD=你的密码
```

纯接口模式不需要 Edge，下面这段只在用 `--browser` 时才相关。Edge 路径一般不用填——留空会按 注册表 → 常见安装目录 → PATH 自动查找。**你也不需要给 Edge 加任何启动参数**：脚本连不上调试端口时会自己拉起一个带端口的 Edge 实例（用独立用户目录，和你平时开的 Edge 互不干扰）。只有 Edge 装在非标准位置（如便携版）导致自动找不到时，才需要指定：

```ini
CSU_EDGE_PATH=D:\software\edge\Edge\APP\msedge.exe
```

### 3. 启动

双击 `run_daka.bat`，或命令行运行 `python csu_daka.py --loop`。

首次运行会：
1. 算今天窗口内的随机打卡时刻，**休眠等待**（纯接口模式全程无浏览器）；
2. 到点后直接发 HTTP 请求：CAS 登录拿 ticket → 换 token → 查打卡事项 → 提交打卡；
3. 若登录态失效，用 `.env` 里的账号密码自动登录；失败则按 `_HTTP_HINT` 提示处理（需要人机交互时改用 `--browser`）；
4. 打卡结束释放全部连接，等下一个窗口。

---

## 两种运行模式

| 模式 | 开关 | 依赖 | 适用场景 |
| --- | --- | --- | --- |
| 纯接口（默认） | `--no-browser` 或什么都不加 | 仅 `cryptography` | 日常打卡。不启动浏览器，5 个 HTTP 请求完成全部流程 |
| 浏览器回退 | `--browser` | Playwright + 本机 Edge | CAS 要求图形验证码、站点改了接口、需要人工介入时 |

纯接口模式失败时给出的 `_HTTP_HINT` 会直接告诉你下一步该做什么；最常见的是「CAS 要求图形验证码」——用浏览器模式过一次登录，token 会缓存到 `daka_auth.json`（权限 `0600`，已在 `.gitignore` 里），之后纯接口模式直接复用，不用再登录。

```bash
python csu_daka.py --login --browser   # 过一次人工登录，缓存 token
python csu_daka.py --check             # 之后纯接口模式直接可用
```

缓存按用户名隔离：换了 `CSU_USERNAME` 就不会复用旧 token。

---

## 命令行用法

所有命令都在项目根目录执行：

| 命令 | 作用 |
| --- | --- |
| `python csu_daka.py --check` | 只检查登录态是否有效，不打卡 |
| `python csu_daka.py --login` | 确保登录态有效，必要时进入登录流程 |
| `python csu_daka.py --now` | 立即复核学校时间窗与打卡资格，符合时执行 |
| `python csu_daka.py --dry-run` | 查询事项并演练选时，可与 `--now` 或 `--loop` 组合，演练结束即退出 |
| `python csu_daka.py --loop` | 常驻模式，等待时休眠 |
| `python csu_daka.py --window "20:30-22:00"` | 设置随机执行范围，受学校时间窗限制 |
| `python csu_daka.py --validate-schedule "21:10" --school-window "20:00-23:30"` | 离线校验时间点或范围。相同端点按固定时间处理 |
| `python csu_daka.py --no-mail` | 本次运行不发任何邮件 |
| `python csu_daka.py --browser` | 回退到浏览器模式（经 CDP 驱动本机 Edge，需要 Playwright） |
| `python csu_daka.py --no-browser` | 强制纯接口模式（默认行为，可显式指定） |
| `python csu_daka.py --config other.env` | 使用指定的 .env 文件 |

---

## 退出码

| 码 | 含义 |
| --- | --- |
| 0 | 成功（已打卡 / 今天已打过 / 正常结束） |
| 1 | 打卡失败 / 熔断退出 |
| 2 | CDP 连接失败（仅浏览器模式：Edge 没开调试端口且自动拉起失败） |
| 3 | 登录超时 / 登录态无效 |
| 4 | 当前时间或资格未通过打卡检查 |
| 5 | 网络异常 |
| 6 | 工作标签页被关闭 |
| 7 | 时间配置无效，按日志修改 |
| 130 | 用户 Ctrl+C 中断 |

---

## 目录结构

```
csu-daka/
├── csu_daka.py              # 兼容启动器（python csu_daka.py ...）
├── .env                     # 唯一配置文件（含凭据与本机路径），不进 git
├── .env.example             # 配置模板（含全部可配项说明）
├── run_daka.bat             # 启动常驻模式并返回退出码
├── requirements.txt
├── logs/                    # 运行日志，按天切分，保留 30 天
├── daka_state.json          # 本地打卡状态（防重复打卡兜底）
├── daka_auth.json           # 纯接口模式的 token 缓存（0600，不进 git）
└── daka/                    # 实现
    ├── cli.py               # 命令行入口
    ├── config.py            # 默认值 + .env 加载（ENV_MAP）
    ├── httpclient.py        # 纯接口客户端（默认通道，与 Browser 同形）
    ├── crypto.py            # AES-CBC（CAS 密码）+ DES-ECB（业务接口）
    ├── edge.py              # Edge 可执行文件探测、CDP 探活、自动拉起
    ├── edge_process.py      # 自拉起 Edge 的直接身份（Windows Job / POSIX 进程组）
    ├── auth.py              # 登录态探测 / 纯接口登录 / CAS 自动填充
    ├── browser.py           # CDP 连接与页面生命周期（浏览器回退模式）
    ├── api.py               # 打卡相关接口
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

### 运行模式与接口

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `CSU_USE_BROWSER` | `false` | `false` 走纯接口（不启动浏览器）；`true` 走浏览器回退模式。等价于命令行 `--no-browser` / `--browser` |
| `CSU_HTTP_TIMEOUT` | `30` | 纯接口模式的单次 HTTP 超时（秒） |
| `CSU_API_BASE_BASESYS` | `https://zhxg.csu.edu.cn/znzhxgpt/basesys` | 换 token 的接口前缀。**不要**改成 `/gw/basesys`，那条路径返回 405 |
| `CSU_CAS_SERVICE` | `https://zhxg.csu.edu.cn/fdcwonsun/caslogin_h5.jsp` | CAS 登录成功后回跳的业务地址，决定 `ticket` 发给谁 |
| `CSU_AUTH_CACHE` | `daka_auth.json` | token 缓存路径，按用户名隔离，权限 `0600` |

### 浏览器（仅 `--browser` 模式需要，本机相关）

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `CSU_CDP_URL` | `http://127.0.0.1:9222` | Edge 远程调试地址 |
| `CSU_EDGE_PATH` | 空 | `msedge.exe` 完整路径；留空按 注册表 → 常见目录 → PATH 自动探测 |
| `CSU_EDGE_USER_DATA` | 空 | 优先尝试复用的用户目录（想沿用日常 Edge 的登录态时填它）。若它正被一个没开调试端口的 Edge 占着，脚本会自动改用下面的专用目录，不会报错 |
| `CSU_EDGE_DEDICATED_USER_DATA` | `%LOCALAPPDATA%\csu-daka-edge` | 脚本自己拉起 Edge 时用的专用目录，与日常 Edge 隔离 |
| `CSU_EDGE_AUTOSTART` | `true` | CDP 不可用时是否自动拉起 Edge |
| `CSU_EDGE_HEADLESS` | `true` | 脚本拉起的 Edge 是否无头（`--headless=new`，不开窗口）。只对脚本自己拉起的实例生效；附着已有实例时无从控制。CAS 弹验证码时临时设 `false` 跑一次 `--login` |
| `CSU_EDGE_CLOSE_WHEN_DONE` | `true` | 用完就丢：脚本自己拉起的实例在本次操作结束时关闭（优雅 `Browser.close`，8 秒不退出才按进程回收）。附着到你已有的 Edge 时不会关它 |
| `CSU_EDGE_START_TIMEOUT` | `30` | 拉起后等 CDP 就绪的上限（秒） |
| `CSU_PYTHON` | 空 | 仅供 `run_daka.bat` 使用的解释器路径；留空则用 `.venv` 或 PATH 里的 `python` |

### 时间窗

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `CSU_RESERVE_MINUTES` | `10` | 距学校窗口和自选范围两端预留的分钟数 |
| `CSU_WINDOW` | `20:00-21:00` | 随机执行范围。默认预留 10 分钟后，有效时段为 `20:10` 至 `20:50`（不含 `20:50`） |

实际执行按本机时间判断。自选范围扣除两端预留后须完全落在学校可用时段内。学校窗口缺失或无法解析时会停止当前操作。

固定时刻用于离线校验，可输入 `21:10` 或 `21:10-21:10`。带 `--school-window` 时，超出的部分会提示调整，完全超出时返回 `7`。省略该参数时，只检查时间格式。

可运行 `python -m unittest discover -s tests` 离线验证导航、时间窗和等待流程。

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
都不需要。Chromium 不允许两个实例共用一个用户目录，所以脚本**不会**去抢你正在用的那个目录：连不上调试端口时，它会用一个独立的专用目录（`CSU_EDGE_DEDICATED_USER_DATA`，默认 `%LOCALAPPDATA%\csu-daka-edge`）另起一个带端口的 Edge 实例，你日常的 Edge 照常用。安装版、便携版一视同仁。便携版若需要 `--portable`，脚本会先从正在运行的实例或旁边的启动器判断；判断不出来就先普通启动一次，启动器静默退出、端口没起来，再自动带 `--portable` 重试——这条兜底路径不依赖任何目录布局假设，对安装版无害（安装版第一次就起来了，走不到重试）。
代价是：那个专用实例是全新的 profile，第一次要在弹出的页面里登录一次（配了 `CSU_USERNAME`/`CSU_PASSWORD` 会自动填）。

**Q：运行时会弹 Edge 窗口吗？会一直占着内存吗？**
都不会。脚本自己拉起的实例带 `--headless=new`（`CSU_EDGE_HEADLESS=true`，默认值），没有窗口；而且**用完就丢**——每次操作结束就把这个实例关掉（`CSU_EDGE_CLOSE_WHEN_DONE=true`），下次需要时再拉一个，冷启动约 2 秒。所以等待期间（可能几小时）后台不会有任何 msedge 进程占内存。

两个例外：一是 9222 上已经有一个**你手动开的** Edge，脚本只会附着它——它的窗口不归脚本管，也不会被关掉，日志里会明确提示「当前附着的 Edge 是有界面实例」；二是无头起不来（个别便携包或策略限制），脚本会自动退回有界面再试一次并写一条 WARNING。

**Q：无头导致 CAS 弹图形验证码时没人能填，怎么办？**
临时 `CSU_EDGE_HEADLESS=false`，跑一次 `python csu_daka.py --login`，在弹出的窗口里手工过验证码；登录态写进同一个专用目录，之后恢复无头即可复用。日常打卡不会触发验证码（只在登录态失效时才走 CAS）。

**Q：想直接复用我现在开着的 Edge（沿用它的登录态、Cookie、扩展）？**
可以，这是最省资源的用法。只要它启动时带了 `--remote-debugging-port=9222`，脚本就直接附着、不另起进程。给快捷方式加参数即可：右键快捷方式 → 属性 → 「目标」末尾加上 ` --remote-debugging-port=9222`（与前面用一个空格隔开）。这是**可选**的优化，不是前提——不加参数脚本也能跑，只是会另起一个专用实例。确认办法：浏览器打开 `http://127.0.0.1:9222/json/version` 能看到 JSON，或者 `python csu_daka.py --check` 直接通过。

**Q：Edge 装在非标准位置，脚本说找不到？**
在 `.env` 里填 `CSU_EDGE_PATH=<msedge.exe 完整路径>`。

**Q：邮件发不出去？**
QQ 邮箱的 `MAIL_FROM_PWD` 必须是**授权码**，不是登录密码。在 QQ 邮箱「设置 → 账户 → POP3/SMTP 服务」里开启后生成。

**Q：时间窗解析失败？**
到学工系统核对当天窗口。若自选范围不符，按日志提示调整 `CSU_WINDOW`，也可用 `--validate-schedule` 离线核对。

**Q：日志里出现 `code=331 已打卡请勿重复打卡`，是失败吗？**
不是。这是服务端在说「今天已经打过了」，属于幂等答复。脚本把 `331` 归入 `ALREADY_PUNCHED_CODES`，按**成功**处理：记录状态、不发失败邮件、不再重试。之所以要单独识别，是因为早期版本把它当普通失败，会白重试 3 次再发一封「打卡失败」的误报邮件。

**Q：会不会残留很多标签页？会不会一直占内存？**
不会残留：每次需要浏览器时只新建一个标签页并标记 `window.name`，用完立刻关闭；进程被强杀遗留的，下次启动会按标记回收。你自己开的标签页不受影响。
等待期间脚本休眠，Edge 进程可继续运行。下次查询或执行时会检查登录，必要时重新登录。

**Q：连续失败熔断后要怎么恢复？**
脚本以退出码 1 退出。查看日志确认原因，修复后重新启动 `run_daka.bat`。

---

## 开机自启

按 `Win + R` 输入 `shell:startup`，把 `run_daka.bat` 的快捷方式放进去。

---

## 免责声明

本项目与中南大学官方无关，仅为个人自动化需求所写。请遵守学校网络与信息系统使用规定，不要用于代替他人打卡或任何违规用途。

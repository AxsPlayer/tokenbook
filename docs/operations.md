# 常驻服务与定时采集

这一页是运维细节：怎么让它开机自启、为什么定时任务会「到点没跑」、断了之后怎么补。**只想看页面**的话，`python3 server.py` 就够了，不用读这里。

## 端口

固定 **8770**，只绑定 `127.0.0.1`。端口被占用时**直接报错退出**，不会自己换一个——换了等于别处写死的 `http://127.0.0.1:8770` 全部失效，而且得翻日志才知道漂到哪儿去了。报错里会带占用者的进程名与 pid。

换端口只在一种情况下做：本机另有产品也要 8770。改 `server.py` 的 `--port` 默认值、`tools/restart.sh`、`tools/load-serve.sh` 里的 `PORT` 三处，保持全局一份。

```bash
python3 server.py --port 8770 --data-dir "$HOME/Documents/model-ledger"
```

页面左下角写着 `127.0.0.1:8770`（点一下复制整条地址）；定时任务页「工作台服务（当前页面）」那一行的计划列也写着同样的地址。

端口被别的东西长期占着时，launchd 会每 10 秒重试一次，并把这条错写进 `~/Library/Logs/tokenbook/server.log`——它是在提醒你端口冲突要处理，不是噪音。真冲突了就改端口（上面三处一起改），别去清日志。

## 常驻服务（launchd）

先把模板里的占位符换成你的路径，再加载。**不要直接对仓库里的模板 `launchctl load`**：

```bash
mkdir -p ~/Library/LaunchAgents ~/Library/Logs/tokenbook
sed -e "s#/PATH/TO/model-management#$(pwd)#g" \
    -e "s#/Users/YOU#$HOME#g" \
    tools/launchd/com.tokenbook.serve.example.plist \
    > ~/Library/LaunchAgents/com.tokenbook.serve.plist
bash tools/load-serve.sh
```

`load-serve.sh` 会：腾出 8770（只停本仓库的 `server.py`，别的程序占着就报错退出）→ `plutil -lint` 自检 → `bootstrap` 失败时回退 `load -w` → 等到真的返回 200 才报成功 → 打印 launchd 状态与数据源。

已经写好 plist 之后，也可以自己执行：

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.tokenbook.serve.plist
```

### 两个必须知道的坑

- **必须在自己的终端里跑。** 由其他进程（IDE、自动化会话）发起会报 `Bootstrap failed: 5: Input/output error`——换成一个 `/bin/sleep 60` 的最小 plist 也一样，这是 launchd 的 GUI 域限制，不是 plist 写错。
- **plist 经 `/bin/bash` 启动而不是直接拉 `python3`**：macOS TCC 不允许 launchd 直接启动的 `/usr/bin/python3` 读 `~/Documents`。所以走 `tools/serve.sh`。

加载过一次就够了，之后登录自动带起。

```bash
launchctl kickstart -k gui/$(id -u)/com.tokenbook.serve   # 重启
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.tokenbook.serve.plist   # 卸载
bash tools/restart.sh                                            # 改完代码后重启并校验
```

### 改了代码为什么界面没变

服务进程是常驻的，`.js` / `.css` 会被浏览器重新拉，但 **`server.py` 不会自动重载**。`/api/costs` 的 `server.stale` 会在「进程启动时间早于 `server.py` 修改时间」时为 `true`，页面底部据此挂一条黄条提示。

改完 `server.py` 后跑：

```bash
bash tools/restart.sh
```

它重启服务、轮询接口，确认返回的汇率与 `stale: false` 才算完。

## 定时采集

```bash
bash tools/collector/install_launchagent.sh
```

细节见 [`tools/collector/README.md`](../tools/collector/README.md)。下面只记那些「不看就会踩」的部分。

### 时区

- `StartCalendarInterval` 的钟点是**本机时区**，不是北京时间。
- 工作台展示一律按 **Asia/Shanghai**。
- 采集状态卡同时显示「下次触发（北京）」和「本机钟点 · 时区」，两者不一致时明确写出来。
- 采集目录名 `scratch/collect/YYYYmmdd-HHMMSS` 里的时间戳是 `datetime.now()`（本机时区）；服务端解析时必须按本机时区还原，按北京时间解析会凭空多算一个时差。

### 准点的三个前提

launchd 到点会触发，但要真跑起来还要求：① 机器不睡 ② 数据目录已就绪 ③ 断电后能自启。采集状态卡读 `pmset -g custom` 如实分开说：

- `sleep 0`（常开台式机）→ 显示「本机不休眠，常开即可」。**只在 `sleep > 0` 时**才建议 `sudo pmset repeat wakeorpoweron MTWRFSU 08:55:00`。
- `autorestart 0` → 显示「断电后不自启」。常开机器真正的失败模式是停电，不是休眠；要自启：`sudo pmset autorestart 1`。
- 读不到电源策略 → 一律按「未知」展示，不默认成 0，也不默认成「不会睡」。

另外，launchd 的用户级代理需要**已登录的 GUI 会话**：锁屏没事，注销或停在登录窗口就不会跑。

### 断电/重启后的补跑

plist 里 `RunAtLoad=true`，登录或加载时会跑一次 `run_daily.sh`。它不无条件采集，先过一道守门：

- 只认 `scratch/collect/*/run-complete.json` 且 `complete: true` 的轮次。目录名只代表开始时刻；`capture-summary.json` 在抽取之前就写了，都不能当完成证据。
- `complete` 由采集器自己算：`attempted >= configured`（真正该采的启用账户数）。**「跑完」不等于「采全」**——只覆盖两三个账户的残缺轮次不会顶掉一整天的例行。
- 判据不是「过了几小时」，而是「**今天这次该做的采集做过了没有**」：拿最近一次完整采集的时刻，和「最近一次应触发时刻」比，比它早就得跑。
- 超期按「最近一次应触发时间 + 45 分钟宽限」判断，不是固定 26 小时。
- 强制跑：`tools/collector/run_daily.sh --force` 或 `COLLECT_FORCE=1`。

判定实现在 [`tools/collector/should_run.py`](../tools/collector/should_run.py)，可用 `COLLECT_NOW` / `COLLECT_SCHEDULE` 固定时钟与调度时刻来验算。回归测试是 `bash tools/test_run_daily.sh`（已并入 `tools/check.sh`，在假仓库里跑，不会真开浏览器）。

### 盯任务页：它从哪里知道「跑没跑」

`#/schedule` 不靠任何自建埋点，只读系统已有的两处事实：

- **状态**：`launchctl list` + `launchctl print <domain>/<label>`（pid、`runs`、`last exit code`、是否载入）。8 秒缓存，页面请求不会打爆 launchd。
- **执行史**：统一日志里 launchd 自己打的那行 `exited due to exit(N) / SIGxxx, ran for Nms`。`log show` 把 24 小时扫一遍要二三十秒，所以只在后台线程做一次回溯（`MM_SCHEDULE_MONITOR=0` 可关），之后按游标增量拉；结果落在 `scratch/schedule/events.jsonl`（已被 `.gitignore` 排除）。

清单先按项目分块，项目内部再分子模块。这意味着**得先告诉它「你的项目叫什么」**：

```bash
python3 tools/schedule_meta.py            # 看现状：配了几个项目、几条任务、哪里对不上
python3 tools/schedule_meta.py --init     # 按本机实际任务生成待填模板
```

模板写到 `~/.config/tokenbook/schedule-meta.json`（权限 600，不进仓库），里面列着本机每条任务的 label，`name` 留空——填上名字、把 `module` 指到你的项目即可，页面按文件 mtime 自动换，不用重启服务。完整字段见 [`data-format.md`](data-format.md#任务元数据)。

不填也能用：任务照常列出、照常监控，按 label 自动命名，分组只有「本工作台 / 第三方软件」，页面顶部会有一句提示说这件事。仓库里没有留任何人的项目名——那些属于机器，不属于代码。

项目块各带边框与页头，块之间是真隔离——A 产品的备份和 B 产品的采集没有关系，混在一片里只会让人以为是同一套东西的两步；子模块头是一条铺满宽度的浅灰分节带：名字前一道竖标、名字回到墨色、比项目名小一档（16px / 14px），它们同属一个产品，所以不做成第二张卡。三级灰阶依次是 卡片白 → 子模块带 → 项目页头（页头最深），深浅本身就是层级，不再靠虚线。定时任务和常驻服务混在同一块里：同一套东西本来就既有按点跑的、也有一直挂着的，按运行方式切开会把同一件事拆成两半。有失败的项目/子模块，标题与左侧竖条变红。

第三方软件（更新器、远程控制服务）**默认不进清单**：它们不参与本机任何工作，却占了三分之一的条目。但它必须留下痕迹——清单底部一行写明「另有 N 个第三方软件任务未列出，其中 M 次失败」，带「查看」入口（也可用 `#/schedule?vendor=1` 直接展开）。顶部的「在册任务」是全量，「全部」筛选项只数可见的，两者差的就是这一行。

几条必须保持一致的口径：

- `SIGTERM / SIGKILL / SIGINT / SIGHUP` 记「被终止」（amber），不算失败。改配置重启每次都会留一条 SIGTERM，全算失败的话失败面板永远清不空。其余信号和 `exit(N≠0)` 才算失败。
- 每 3 秒级的高频守护任务（如 SogouServices）不进聚合曲线，否则纵轴被它一个人占满；它仍在清单里单独标「高频」。
- 第一格只覆盖回溯窗口的一半时会丢掉，不画一个从 10 爬到 22 的假斜坡。
- 读不到统一日志时，状态照常显示，曲线只从监控启动后开始，页面在 `sync.error` 里写明原因。

## 每日体检

```bash
python3 tools/healthcheck.py          # 人看的报告
python3 tools/healthcheck.py --json   # 机器读
python3 tools/healthcheck.py --days 14 --skip-validate
```

只读，不改账本、不触发采集。按顺序回答三件事：

1. **在采集吗**：最近一次**完整**轮次的时刻与距今时长；今天该触发的那一轮有没有落地；`attempted/configured` 是否采全；launchd 是否注册、上次退出码。
2. **同步到页面了吗**：账本 `verified_at`、`/api/billing` 返回的 `verified_at`、磁盘 mtime 是否同一份；8770 端口上是不是本仓库的服务。
3. **数据对不对、连不连**：可见账户数、未核验账户、逐日是否有完整轮（今天还没到点不算断档）、字段校验、可疑余额（值为 0、或连续几个采集日一个数没动）。

退出码：

| 码 | 含义 |
|---|---|
| `0` | 正常 |
| `1` | 有需要注意的项（某账户未核验、余额长期不动） |
| `2` | 有必须处理的问题（断档、超期、页面与账本不同步） |

断档与超期都以「完成证据」为准——`run-complete.json` 里 `complete: true` 的轮次，残缺轮和定向采集不算。

它只报告，不修。真要补跑当前这一轮：`tools/collector/run_daily.sh --force`。

## 日志

| 路径 | 内容 |
|---|---|
| `~/Library/Logs/tokenbook/server.log` | 常驻服务 stdout |
| `~/Library/Logs/tokenbook/server.err.log` | 常驻服务 stderr |
| `scratch/collect/<时间戳>/` | 每轮采集的截图、证据文本、`run-complete.json` |

## label 为什么叫 `com.tokenbook.*`

launchd 的任务名（label）只在一处定义：`tools/labels.py`。以前它散在十几个脚本和 plist 里，改一次名要动十几处，漏一处就是「任务在跑、监控看不见」。

早期版本用的是 `com.model-management.*`（仓库目录还是那个名字）。改名之后：

- **旧名字仍然被识别**：`labels.py` 先看机器上实际装的是哪个 plist，装了旧的就用旧的。所以升级不会让已有任务从页面上消失。
- **重跑安装脚本会把旧任务收掉**：`install_*.sh` 在装新名字之前先 `bootout` 旧 label，把旧 plist 改名成 `*.plist.retired` 留存（不删，新任务跑过一轮确认正常后再手动删）。
- **别两个都留着**：新旧同时挂着会让采集一小时跑两遍、账本里多出一批重复记录。页面上看不出异常，只有浏览器被多开几次。
- 日志目录同步迁到 `~/Library/Logs/tokenbook`；旧机器上还留着 `model-management` 目录时，`labels.py --log-dir` 会继续指旧目录，历史日志不会断在半路。

自己查现在叫什么：

```bash
python3 tools/labels.py all          # 这台机器实际生效的五个 label
python3 tools/labels.py all --new    # 新名字
python3 tools/labels.py --log-dir    # 日志目录
```

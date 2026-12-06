<div align="center">

<img src="docs/images/logo.svg" width="88" height="88" alt="Tokenbook logo">

# Tokenbook

**你的 AI 订阅账本。花了多少、还剩多少、什么快到期、今天能白领多少，一屏看清。**

本地运行 · 只读 · 不编数字 · 零依赖

[![Check](https://github.com/AxsPlayer/tokenbook/actions/workflows/check.yml/badge.svg)](https://github.com/AxsPlayer/tokenbook/actions/workflows/check.yml)
![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)
![Runtime](https://img.shields.io/badge/runtime-stdlib%20only-2ea043)
![Collector](https://img.shields.io/badge/collector-macOS-111111?logo=apple&logoColor=white)
[![License](https://img.shields.io/badge/license-MIT-D41F35)](LICENSE)
[![Stars](https://img.shields.io/github/stars/AxsPlayer/tokenbook?style=social)](https://github.com/AxsPlayer/tokenbook/stargazers)

**中文** · [English](README.en.md)

[快速开始](#-快速开始) · [四个页面](#-四个页面) · [设计原则](#-设计原则) · [采集器](#-采集器) · [文档](#-文档) · [参与贡献](#-参与贡献)

</div>

<br>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.png">
    <img src="docs/images/overview-light.png" alt="Tokenbook 总账页：本月消费、历史趋势与各产品额度" width="100%">
  </picture>
</p>
<p align="center"><sub>总账页，运行在仓库自带的示例账本上。完整长图：<a href="docs/images/overview-light-full.png">浅色</a> · <a href="docs/images/overview-dark-full.png">深色</a></sub></p>

---

## 💡 为什么做它

订阅的 AI 产品越多，三个问题越难回答：

| | 问题 | 现状 |
|:-:|---|---|
| ⏳ | **还剩多少、什么时候到期？** | 额度散在十几个后台，快到期的那笔总是最后一个知道 |
| 💸 | **这个月到底花了多少、花在谁身上？** | 账单分散在各家发票页，年付月付混着，算不出真实月成本 |
| 🔌 | **手上这些工具，哪条真能调通？** | 装了 CLI、配了 key，不等于能用 |

Tokenbook 不是又一个聊天面板，它是一本**账**：只读、可核验、拒绝编数字。

## ✨ 亮点

- **一屏总账**：本月实付、原币构成、12 个月消费趋势、30 天到期雷达，年付自动按月摊。
- **免费福利清单**：十几家厂商每天 / 每月白送的额度，今天该领哪几个、折算多少钱、门槛是什么，领没领一目了然。
- **真能调才算数**：本机 CLI / API / MCP 一键直连实测，跑通了才标「已测通」，还能导出 Skills 包。
- **定时任务看得见**：采集跑没跑、上次成功是什么时候、失败卡在哪一步，失败数直接挂在侧栏。
- **零依赖**：只用 Python 标准库，`python3 server.py` 就能跑，不装任何 pip 包。
- **隐私优先**：只绑 `127.0.0.1`，不上传 Cookie、登录态、密钥或账本。

## 🧭 四个页面

| 侧栏 | 干什么 | 地址 |
|:-:|---|---|
| **总账** | 本月消费与构成、历史趋势、即将到期 / 重置的账户、各产品独立的额度曲线 | `#/overview`（首页） |
| **福利** | 各家每天 / 每月白送的额度：今天该领哪几个、折算多少钱、门槛、领没领 | `#/free` |
| **模型** | 按能力看业内标杆（有公开依据才写），本机已联通的 CLI / API / MCP 与直连测试 | `#/models` |
| **任务** | 定时采集跑没跑、上次成功时间、失败卡在哪一步（读 launchd 与执行日志） | `#/schedule` |

<table>
  <tr>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/images/free-dark.png">
        <img src="docs/images/free-light.png" alt="福利页">
      </picture>
      <p align="center"><b>福利</b> · 只折算能说清单价的条目，限产品内使用的积分不折成人民币</p>
    </td>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.png">
        <img src="docs/images/overview-light.png" alt="总账页">
      </picture>
      <p align="center"><b>总账</b> · 自带浅色 / 深色 / 跟随系统三种外观</p>
    </td>
  </tr>
</table>

<p align="center"><sub>模型页与任务页读的是本机运行时（渠道实测、launchd 任务），没有可示例化的数据，所以不放截图。</sub></p>

另有设置页（`#/settings`：账本路径、显示名、产品接入）和五步新手导引（`#/welcome`：你的名字 → 建账本 → 挑产品 → 登录试读 → 跑一轮）。旧地址 `#/billing`、`#/skills`、`#/software`、`#/apis`、`#/compare` 等会自动重定向。

<details>
<summary><b>关于「打开签到」这颗按钮</b></summary>
<br>

福利页里，WorkBuddy 这一条在本机的桌面自动化组件就绪时显示「打开签到」：它替你走完账号菜单那两步，把成长计划面板推到前台，但**最后一颗「领取礼物」不代点**。那个弹窗一打开，可读的界面元素从 395 条塌到 15 条，按钮在辅助功能里根本不存在；按截图坐标点只能靠蒙，蒙偏了就落到旁边的「购买积分」上。其余客户端条目只做「打开」，剩下的点击都交给你自己。

</details>

## 🚀 快速开始

只需要 **Python 3.9+**，不用装任何依赖：

```bash
git clone https://github.com/AxsPlayer/tokenbook.git
cd tokenbook
python3 server.py
```

打开 <http://127.0.0.1:8770/> 就能看到。端口固定 **8770**，只绑本机回环；被占用时直接报错退出（带上占用者的进程名与 pid），不会自己换一个——这样别处写死的地址永远有效。真要换，`python3 server.py --port 8771`。

> [!NOTE]
> **首次运行读的是仓库里的示例账本**，页面顶部会明确标明。这是预期行为，不是装坏了——下一步就是把它换成你自己的。

### 建你自己的账本

第一次打开时，页面会直接落到「新手导引」。**第一步先问你叫什么**——这个名字只写进本机配置（`~/.config/tokenbook/config.json`，权限 600），用在侧栏头像和账本归属那一行；没有默认值，也不会预填任何人的名字。

第二步才是建库：位置默认 `~/Documents/tokenbook-ledger`，也可以填 iCloud、移动硬盘或任何别的目录，点一下就行——工作台会在那儿建好账本骨架、记下归属（你的名字、本机账号、哪台机器），然后立刻改读它。全程不用命令行，也不用重启服务。

之后勾要采的产品，账本里会跟着出现对应的账户（余额「未核验」，等第一轮采集填）。

想在命令行做同一件事：

```bash
python3 tools/setup.py                    # 交互向导：问账本目录、勾产品、写配置（只加不删）
python3 tools/init_ledger.py              # 补齐账本骨架（空结构，余额一律「未核验」）
python3 tools/collector/collect.py --only openrouter,workbuddy --no-shot  # 先采一轮，确认读得到
```

> [!IMPORTANT]
> 工作台本身跨平台；**自动采集和开机自启目前只在 macOS 上验证过**。没有采集也能用：手工录入，或直接读已有的账本。

## 🧱 设计原则

| 原则 | 具体做法 |
|---|---|
| **不上传** | 不传 Cookie、登录态、密钥、账本；服务只绑 `127.0.0.1` |
| **不编数字** | 没核验过的余额写「未核验」；读不到账本就返回 503 并显示「读不到账本」，**故意不显示上一次的数字**，因为过期的额度比没有额度更容易让人付错钱 |
| **不碰你的订阅** | 不续费、不改默认路由、不点「重置」；「申请接入」只往本机 `requests.json` 追加一条待办 |
| **不碰模型** | 不下载模型、不扫磁盘、不加载权重 |

## 🗂 数据放在哪

账本默认不和代码放在一起。数据目录按以下顺序解析（实现见 [`tools/data_path.py`](tools/data_path.py)）：

1. 命令行 `--data-dir /路径`
2. 环境变量 `MODEL_DATA_DIR`
3. `~/.config/tokenbook/config.json` 里的 `data_dir`（用户级配置，不在仓库里）
4. 回退到仓库 `data/`（**示例账本**，用于首次运行与 CI）

建库时会在目录里多写一个 `.tokenbook.json`：记着这个库是谁建的（用户名 + 主机名）。配置丢了还能认出主人；拷来的、同事发来的库，界面会如实显示归属，不会当成你自己的余额。

同一个配置目录里还放着你自己的两件事：`monthly-costs.json`（套餐实付价）、`claims.json`（福利领没领）。任务页的项目名与任务名在 `schedule-meta.json` —— `python3 tools/schedule_meta.py --init` 会按本机实际任务生成模板。**仓库里不留任何人的项目名**：那些属于机器，不属于代码。

七个文件各管什么、未核验规则、降级行为：见 [`docs/data-format.md`](docs/data-format.md)。

## 🛰 采集

余额在本机读，只读、不联网回传，没有一条数据离开这台机器。默认用你电脑上已装的 Chrome 打开各产品的额度页，第一次需要你亲手登录一次，之后一直复用。

读不到就写「未核验」，不猜、不拿上一次的数字顶替。想手工录入，或者已经有账本，可以完全不跑采集——工作台照常打开。

怎么加账户、常驻服务与定时采集（launchd、时区、补跑守门）：[`docs/operations.md`](docs/operations.md)。

## ✅ 校验

```bash
bash tools/check.sh   # 需要 Node 20+（只用 node 命令，不装 npm 包）
```

依次执行六步，任何一步失败即非零退出：

1. `build_canonical.py --check`：`canonical.json` 必须与 `snapshot.json` 一致
2. `validate_data.py`：字段、类型、枚举、ID 唯一、跨文件引用、日期时区
3. `unittest`：抽取规则与向导的单元测试
4. `test_server.py`：Host / Origin / Content-Type 守卫、路径逃逸、写入去重、数据不可用降级
5. `validate_ui.js`：各页面渲染与关键文案断言（含旧链接重定向）
6. `test_run_daily.sh`：采集守门逻辑，在假仓库里跑，不会真开浏览器

## 🔒 隐私

- 只绑 `127.0.0.1`；`POST` 还要求同源且 `Content-Type: application/json`。
- 采集器只在本机打开你已登录的会话读取页面，不上传任何凭据。
- 没有云同步，目前的设计里也不打算做。
- 提交前请确认没有把账本、账户清单、月费实付带进 commit——它们现在都不在代码目录里。

## 📦 发布

公开仓库是**快照历史**：每次发布只压一个提交，不带开发过程中的提交。开发在另一条分支线上随便提交、随便试验，到了能拿出去的时候才发一次。代价是这边的历史对不上，接不了外部 PR，改动只能手工搬回来。发布用 `tools/publish.sh`：

```bash
bash tools/publish.sh 0.1.5                 # 改版本号 → 推开发库 → 打快照 → 推公开库 → 建 release
bash tools/publish.sh 0.1.5 --dry-run       # 只做前置检查，不写不推
bash tools/publish.sh 0.1.5 --fresh-history # 丢掉公开库旧历史，重开一个根提交再强推
```

流程里有两道闸门，任一不过就中止，且不会推送：先脱敏（`tools/sanitize_public.py`），再用 `tools/check.sh` 跑一遍「别人 clone 下来能跑的那套检查」。快照里删过东西，测试也得跟着是绿的，否则公开库的 CI 当场变红。

`--fresh-history` 只用在「上一版漏了不该公开的东西」：新提交盖不住旧提交，得重建根提交强推，旧 commit 才会从公开库消失。代价是公开历史从这里重新开始，tag 要跟着重打。

### 私有清单

本机在用、但不该出现在公开仓库的服务条目（比如只属于你自己的中转站、某个流量套餐面板），发布时会被摘掉：从采集目录、自学规则、解析函数、技能条目里一并删除，连带删掉只测这些规则的用例，注释里举例提到的名字换成中性说法。**开发库原样保留**——否则等于为了开源阉掉自己在用的工具。

清单放在仓库外，脚本自己不提名字，只负责按清单删：

`~/.config/tokenbook/private-services.json`（可用环境变量 `TOKENBOOK_PRIVATE_SERVICES` 指到别处）

```json
{
  "denied_ids": ["example-relay", "example-relay-api"],
  "denied_funcs": ["rule_example_relay"],
  "denied_tokens": ["example-relay", "example-relay-api"],
  "comment_replacements": [
    ["ExampleRelay 掉登录", "中转站掉登录"]
  ]
}
```

| 字段 | 作用 |
|---|---|
| `denied_ids` | 采集目录与技能表里按 id / url 匹配、要整条删掉的条目 |
| `denied_funcs` | `collector/rules.py` 里的专用解析函数名，连同映射行一起删 |
| `denied_tokens` | 全树扫描的字符串（大小写不敏感），删完还残留一个就中止发布 |
| `comment_replacements` | 注释里举例用的名字，替换成中性说法 |

没有要摘的东西就写 `{}`。清单缺失时脚本直接中止——宁可发不出去，也不要带着不该公开的条目发出去。

## 📁 目录结构

```text
server.py             HTTP 服务与全部只读接口（仅 Python 标准库）
web/                  前端：app.js 路由与状态、operate.js 页面渲染、offers.js 福利目录、schedule.js 任务页
tools/
  collector/          采集器：catalog.json 清单、rules.py 规则、collect.py 调度
  setup.py            接入向导
  init_ledger.py      账本骨架
  schedule_meta.py    任务页的项目名 / 任务名（本机配置，仓库里不留）
  check.sh            全量校验
  publish.sh          发布到公开库（快照 + 脱敏 + 校验闸门）
  sanitize_public.py  发布时按本机私有清单摘条目，附自检
  healthcheck.py      每日体检
  build_canonical.py  派生展示型号表
  validate_data.py    账本校验
data/                 示例账本（已脱敏）
docs/                 运维、数据格式、接口文档与截图
```

## 📚 文档

- [数据格式与目录解析](docs/data-format.md)
- [常驻服务与定时采集（launchd / 时区 / 补跑）](docs/operations.md)
- [HTTP 接口](docs/api.md)
- [采集器说明](tools/collector/README.md)
- [安全说明](SECURITY.md)

## 🤝 参与贡献

欢迎提 Issue 和 Pull Request，没有额外的治理流程。

- 改动前请先跑 `bash tools/check.sh`。
- 本仓库带一个 pre-commit 钩子，会拦住 `git commit -a` 这类把工作区一起卷进提交的动作。克隆后先执行一次：

  ```bash
  git config core.hooksPath .githooks
  ```

- 新增产品请同时修改 `catalog.json` 和 `rules.py`，两边不一致测试会直接报错。

> [!WARNING]
> 这是个人项目，按需迭代。账本字段与接口可能调整，升级前请先备份账本目录。

## 📄 许可证

[MIT](LICENSE) © 2026 Kexi

<div align="center">
<br>
<sub>如果 Tokenbook 帮你省下了一笔忘记取消的订阅，欢迎点个 ⭐</sub>
</div>

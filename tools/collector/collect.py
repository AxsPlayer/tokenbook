#!/usr/bin/env python3
"""Tokenbook · 额度采集器

三条通道：
  web     —— ego-browser（EgoLite）打开官网额度页，抓快照 + 截图
  desktop —— cua-driver 读取本机 App 窗口的辅助功能树 + 截图
  cli     —— 调用本机 CLI（如 agy）静默读取实时配额 JSON

抓完后先按站点规则读数；规则没命中的账户交给 dsh headless agent 兜底（它可以自己开浏览器/读 App）。
只写 balance / verification_checked_at，不改其它字段；核不到就标「未核验」。

用法：
  python3 tools/collector/collect.py --only openrouter,workbuddy     # 只跑部分账户
  python3 tools/collector/collect.py --skip-desktop                  # 只跑网页
  python3 tools/collector/collect.py --extract-only                  # 用最近一次采集重抽
  python3 tools/collector/collect.py --no-llm                        # 只抓证据，不做规则/兜底
  python3 tools/collector/collect.py --rules-only                    # 只跑规则，不调兜底 agent
  python3 tools/collector/collect.py --ignore-lock                   # 无视并发锁（确认没有别的采集在跑时）
  python3 tools/collector/collect.py --channels web,cli --tier hourly --rules-only --no-shot
                                                                    # 小时档：只读额度，不截图、不兜底
  python3 tools/collector/collect.py --channels bills,subscriptions --tier slow --rules-only --no-shot
                                                                    # 慢变档：只更新账单/订阅

并发：同一份账本只允许一轮采集在跑。锁文件是与 billing.json 同目录的
collector.lock；抢不到就打印 [skip] 并退出 0，绝不碰账本。
"""
from __future__ import annotations

import argparse
import fcntl
import itertools
import json
import os
import pty
import re
import select as select_mod
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rules as RULES_MOD  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from data_path import migrate as migrate_local_data  # noqa: E402
from data_path import resolve_data_dir, load_local_config  # noqa: E402
from accounts_load import load_accounts_config  # noqa: E402
import webdrive as WEBDRIVE  # noqa: E402
# 账本骨架只有一个来源：tools/init_ledger.py。两处各写一套的结果是
# 采集器建的 billing.json 过不了 validate_data（schema 名不对、vendor 是空串），
# 页面能打开、校验器一直红着。
import init_ledger as LEDGER  # noqa: E402

COLLECTOR = ROOT / "tools" / "collector"
# 账本与采集清单都在配置的数据目录里，不在仓库里；路径由 MODEL_DATA_DIR / ~/.config/tokenbook 决定。
BILLING = resolve_data_dir() / "billing.json"
SCRATCH = ROOT / "scratch" / "collect"
def _default_local_bin(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    return str(Path.home() / ".local" / "bin" / name)


def expand_bin_path(raw) -> str | None:
    if not raw:
        return None
    text = os.path.expandvars(str(raw).replace("$HOME", str(Path.home())))
    return str(Path(text).expanduser())


EGO = _default_local_bin("ego-browser")
CUA = _default_local_bin("cua-driver")
DSH = _default_local_bin("dsh")
# bin/open 是采集器专用代理：把任何「打开浏览器」的动作改写成 ego lite。
SHIM_DIR = Path(__file__).resolve().parent / "bin"
CHANNELS = ("web", "desktop", "cli")
# 采集通道全集（含两个「慢变」通道）。CHANNELS 是余额三通道，订阅页和账单页
# 挂在账本条目上，不产生余额，但同样需要能单独调度。
ALL_CHANNELS = ("web", "desktop", "cli", "subscriptions", "bills")
# 分钟级轮次只读这些通道：额度会变，账单/订阅只有购买那天才变。
FAST_CHANNELS = ("web", "cli")
# 截图只在「证据轮」（每天那一轮）留：一轮 5MB 里 94% 是 png，小时级留不起。
DEFAULT_SHOT_TIERS = ("daily",)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def child_env() -> dict:
    """子进程环境：PATH 前置 bin/，让 open 落到代理上，网页只会开在 ego lite。"""
    env = os.environ.copy()
    env["PATH"] = str(SHIM_DIR) + os.pathsep + env.get("PATH", "")
    env["EGO_BROWSER"] = EGO
    # 清掉 Electron 宿主注入的变量，避免 `open -a` 拉起 Electron 类桌面 App 时变成 node 模式直接退出
    env.pop("ELECTRON_RUN_AS_NODE", None)
    env.pop("NODE_OPTIONS", None)
    return env


LOCK_NAME = "collector.lock"


def lock_path() -> Path:
    """并发锁放在账本同目录：锁的粒度就是「这一份账本」，跟着数据走。"""
    return BILLING.with_name(LOCK_NAME)


def try_lock(path: Path | None = None):
    """非阻塞抢锁。抢到返回文件句柄（进程活着就一直持有），被占返回 None。

    为什么必须有：writeback 是「整份读 → 改 → 整份写」。两轮重叠时，
    先读的一方如果后写，会把自己那份旧快照盖回去，对方刚更新的账户
    退回旧值——而 as_of 看起来仍然正常，事后根本发现不了。
    宁可明确跳过一轮，也不要静默回滚。
    """
    path = path or lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    fh.seek(0)
    fh.truncate()
    fh.write(f"{os.getpid()} {now_iso()}\n")
    fh.flush()
    return fh


def lock_holder(path: Path | None = None) -> str:
    """占锁那位的 pid 与开始时间，只用来写人话日志。"""
    path = path or lock_path()
    try:
        first = path.read_text(encoding="utf-8").strip().splitlines()[0]
    except (OSError, IndexError):
        return "pid=未知"
    pid, _, since = first.partition(" ")
    return f"pid={pid} 始于 {since or '未知时间'}"


def write_json_atomic(path: Path, payload) -> None:
    """先写 .tmp 再 os.replace：读方（server.py）永远不会读到半个 JSON。"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def run(cmd, **kw):
    kw.setdefault("env", child_env())
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def load_accounts():
    return load_accounts_config()


def select(accounts, only: set[str] | None):
    if not only:
        return accounts
    out = {
        k: [a for a in v if a["id"] in only]
        for k, v in accounts.items()
        if isinstance(v, list)
    }
    # 订阅页挂在账本条目上（Google 一张页管 gemini + antigravity），
    # --only antigravity 时也要把这张页带上，否则订阅时间永远只在全量轮才更新。
    out["subscriptions"] = [
        s
        for s in accounts.get("subscriptions", [])
        if set(s.get("items") or [s["id"]]) & only
    ]
    out["bills"] = [
        s
        for s in accounts.get("bills", [])
        if set(s.get("items") or [s["id"]]) & only
    ]
    return out


# ---------------------------------------------------------------- web capture
WEB_DRIVERS = ("chrome", "ego")


def web_driver() -> str:
    """网页通道用哪个驱动。默认 Chrome（本机装了就能用），想换在配置里写 web_driver。

    优先级：环境变量 > ~/.config/tokenbook/config.json > 默认 chrome。
    非 chrome 的取值一律按 ego 处理，这样配置写错也不会静默变成另一种行为。
    """
    raw = os.environ.get("TOKENBOOK_WEB_DRIVER") or ""
    if not raw:
        try:
            raw = str(load_local_config().get("web_driver") or "")
        except Exception:  # 配置坏了不该让采集起不来
            raw = ""
    name = raw.strip().lower()
    if name in WEB_DRIVERS:
        return name
    if name and name != "auto":
        print(f"[web] 不认识的驱动 {raw!r}，按 Chrome 处理（可选：{'/'.join(WEB_DRIVERS)}）")
    return "chrome"


def _capture_web_ego(web, outdir: Path, shots: bool):
    template = (COLLECTOR / "capture_web.mjs").read_text()
    script = (
        template.replace("__ACCOUNTS__", json.dumps(web, ensure_ascii=False))
        .replace("__OUTDIR__", str(outdir))
        .replace("__SHOTS__", "true" if shots else "false")
    )
    t0 = time.time()
    proc = run([EGO, "nodejs"], input=script, timeout=1800)
    (outdir / "_ego.stdout.log").write_text(proc.stdout)
    (outdir / "_ego.stderr.log").write_text(proc.stderr)
    print(f"[web] ego-browser exit={proc.returncode} in {time.time()-t0:.0f}s")
    return _read_manifest(outdir)


def _capture_web_chrome(web, outdir: Path, shots: bool):
    t0 = time.time()
    try:
        results = WEBDRIVE.capture(web, outdir, shots)
        print(f"[web] chrome 采了 {len(results)} 个账户 in {time.time()-t0:.0f}s")
        return results
    except WEBDRIVE.DriverError as err:
        # 没有浏览器不算这一轮失败：桌面 / CLI 通道还能正常跑，页面会显示「未核验」。
        msg = f"网页通道没跑起来：{err}"
        print(f"[web] {msg}")
        (outdir / "_web-error.txt").write_text(msg + "\n", encoding="utf-8")
        return []


def _read_manifest(outdir: Path) -> list[dict]:
    manifest = outdir / "_manifest.jsonl"
    results = []
    if manifest.exists():
        for line in manifest.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    results.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return results


def capture_web(web, outdir: Path, shots: bool = True):
    if not web:
        return []
    outdir.mkdir(parents=True, exist_ok=True)
    if web_driver() == "ego":
        return _capture_web_ego(web, outdir, shots)
    return _capture_web_chrome(web, outdir, shots)


# ------------------------------------------------------------ desktop capture
DESKTOP_WINDOW_WAIT = 20  # 秒：App 被唤起后窗口要几秒才建好
EGO_APP_NAME = "ego lite"


def snapshot_app_states(app_names: list[str]) -> dict[str, str]:
    """采集前记录目标 App 的初始状态：not_running / background / had_window。

    用于采集结束后恢复桌面，不把本来没开的 App 或后台常驻菜单栏的窗口留在屏幕上。
    """
    names: list[str] = []
    for n in app_names:
        if n and n not in names:
            names.append(n)
    if not names:
        return {}
    apps_proc = run([CUA, "call", "list_apps"], timeout=60)
    by_name: dict[str, list[dict]] = {}
    try:
        for a in json.loads(apps_proc.stdout).get("apps", []):
            by_name.setdefault(a.get("name"), []).append(a)
    except Exception:
        return {}
    states: dict[str, str] = {}
    for app in names:
        cands = [
            a for a in (by_name.get(app) or by_name.get(app.replace("专业版", "")) or [])
            if a.get("running")
        ]
        if not cands:
            states[app] = "not_running"
            continue
        has_win = any(
            desktop_window(c["pid"], timeout=0) is not None
            for c in cands
            if c.get("pid")
        )
        states[app] = "had_window" if has_win else "background"
    return states


def _restore_app(app: str, state: str) -> bool:
    """按采集前状态收尾单个 App：
    - not_running -> 退出 App
    - background  -> 关闭窗口并隐藏（不杀常驻进程）
    - had_window  -> 不动
    """
    if state == "had_window":
        return False
    quoted = json.dumps(app, ensure_ascii=False)
    if state == "not_running":
        script = f"try\n  tell application {quoted} to quit\nend try"
    elif state == "background":
        script = (
            f"try\n  tell application {quoted} to close every window\nend try\n"
            f'try\n  tell application "System Events" to set visible of process {quoted} to false\nend try'
        )
    else:
        return False
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=20, env=child_env())
        return True
    except Exception as err:
        print(f"[cleanup] 恢复 {app} 失败：{err}")
        return False


def restore_app_states(states: dict[str, str], keep_apps: set[str] | None = None) -> list[tuple[str, str]]:
    """采集结束后恢复桌面。keep_apps 中的 App（例如需要用户手动登录的）跳过。"""
    keep = set(keep_apps or ())
    acted: list[tuple[str, str]] = []
    for app, state in states.items():
        if app in keep or state == "had_window":
            continue
        if _restore_app(app, state):
            acted.append((app, state))
    if acted:
        summary = "、".join(f"{a}({'退出' if s == 'not_running' else '隐藏'})" for a, s in acted)
        print(f"[cleanup] 已清理窗口：{summary}")
    return acted


def desktop_window(pid, timeout=DESKTOP_WINDOW_WAIT):
    """等 App 出现一个正常窗口（layer 0），最多等 timeout 秒，等不到返回 None。

    ``open -a`` 返回不等于窗口已经在。ChatGPT 这种菜单栏常驻的 App 被唤起后
    要过几秒才建窗口，原来固定睡 2 秒就查，于是一直报 ``no layer-0 window``：
    这个账户看起来像「还没接入」，其实只是等得不够，永远采不到。
    """
    deadline = time.time() + timeout
    while True:
        proc = run([CUA, "call", "list_windows", json.dumps({"pid": pid})], timeout=60)
        try:
            windows = [w for w in json.loads(proc.stdout).get("windows", []) if w.get("layer") == 0]
        except (json.JSONDecodeError, AttributeError, TypeError):
            windows = []
        if windows:
            return max(windows, key=lambda w: w["bounds"]["width"] * w["bounds"]["height"])
        if time.time() >= deadline:
            return None
        time.sleep(2)


def capture_desktop(desktop, outdir: Path, shots: bool = True):
    if not desktop:
        return []
    outdir.mkdir(parents=True, exist_ok=True)
    # 先把目标 App 唤到前台：窗口在别的 Space 时 AX 树会解析失败
    for account in desktop:
        app = account.get("app", account["name"])
        try:
            subprocess.run(["open", "-a", app], capture_output=True, timeout=30, env=child_env())
        except Exception:
            pass
        # 支持深链接直接打开额度页（如 grokbot://app/v1/settings?id=usage）
        # 自定义 scheme 交给 App；http(s) 一律由 bin/open 改写成 ego lite。
        if account.get("url"):
            subprocess.run(["open", account["url"]], capture_output=True, timeout=30, env=child_env())
    time.sleep(2)
    apps_proc = run([CUA, "call", "list_apps"], timeout=60)
    try:
        # 一个名字可能对应多个进程：ChatGPT 就同时有真身和 Codex CLI 辅助进程
        # （bundle 以 .cli 结尾），后者永远没有窗口。按名字建字典会让后一个覆盖
        # 前一个，于是每次都在没有窗口的那个上等，报「no layer-0 window」，
        # 这个账户就永远采不到。这里按名字收成列表，逐个试。
        apps = {}
        for a in json.loads(apps_proc.stdout).get("apps", []):
            apps.setdefault(a.get("name"), []).append(a)
    except Exception:
        apps = {}
    # 驱动自己没起来时，一个 App 都列不出来。这时候报「app not running」是误导——
    # App 明明开着，用户会去点开 App 白折腾。把真实原因带出来。
    driver_down = None
    if not apps:
        hint = (apps_proc.stdout or apps_proc.stderr or "").strip()
        if "daemon is not running" in hint.lower():
            driver_down = "cua-driver 守护进程没启动（不是 App 没开）：先执行 cua-driver serve"
    results = []
    for account in desktop:
        app = account.get("app", account["name"])
        cands = [a for a in (apps.get(app) or apps.get(app.replace("专业版", "")) or []) if a.get("running")]
        if not cands:
            results.append({"id": account["id"], "ok": False,
                            "error": driver_down or f"app not running: {app}"})
            continue
        # 有窗口的优先；CLI 辅助进程排最后，免得白等一整个超时。
        cands.sort(key=lambda a: str(a.get("bundle_id", "")).endswith(".cli"))
        pid, win = None, None
        for cand in cands:
            win = desktop_window(cand["pid"], timeout=0)  # 先快速探一次，不等
            if win:
                pid = cand["pid"]
                break
        if win is None:
            pid = cands[0]["pid"]
            win = desktop_window(pid)
            if win is None:
                # 再唤一次：有的 App 第一次 open 只把进程拉到前台，窗口要第二次才建
                subprocess.run(["open", "-a", app], capture_output=True, timeout=30, env=child_env())
                win = desktop_window(pid)
        if win is None:
            results.append({
                "id": account["id"],
                "ok": False,
                "error": f"{app} 在运行但没有窗口（等了 {DESKTOP_WINDOW_WAIT * 2} 秒）；手动打开一次窗口后即可采集",
            })
            continue
        wid = win["window_id"]
        txt_path = outdir / f"{account['id']}.txt"
        png_path = outdir / f"{account['id']}.png"

        def snap(png: Path | None = None):
            args = {"pid": pid, "window_id": wid, "tree_format": "markdown", "max_elements": 500}
            cmd = [CUA, "call", "get_window_state", json.dumps(args)]
            if png:
                cmd += ["--screenshot-out-file", str(png)]
            proc = run(cmd, timeout=120)
            payload = {}
            try:
                payload = json.loads(proc.stdout)
            except Exception:
                payload = {}
            return proc, payload

        # 有的额度藏在 App 的菜单里（ChatGPT 的「设置 → 使用情况」）。
        # 不进去就只能拍到默认的聊天窗口，那里没有额度。
        #
        # 但「设置」这类菜单项是开关：已经开着再点一次会关掉。所以不能盲点，
        # 要先看页面上有没有目标内容，没有才点，点完再确认一次。
        # expect 是「只在目标页才出现」的那句话，缺省取第一条 hint。
        menu = account.get("menu")
        clicks = account.get("clicks", [])
        expect = account.get("expect") or next(iter(account.get("hint") or []), None)

        def read_tree():
            _, p = snap(None)
            return p.get("tree_markdown") or ""

        tree = read_tree()
        if menu and expect and expect not in tree:
            for _ in range(2):  # 最多点两次：开关式菜单项一次可能把页面关掉
                nav = run([CUA, "call", "invoke_menu",
                           json.dumps({"pid": pid, "window_id": wid, "path": menu})], timeout=60)
                time.sleep(2.0)
                tree = read_tree()
                if nav.returncode != 0 or (expect and expect in tree) or not clicks:
                    break
        # 按配置逐级点进额度页（run_steps 按角色/名称定位，比 element_token 稳）。
        #
        # 每一步可以写成「候选列表」：界面改版后入口会换名字（YouNavi 2026-11-23 起
        # 侧栏的「订阅与积分」没了，要先点头像/套餐块弹菜单）。写死一个名字，改版那天
        # 就静默采不到余额；候选列表按顺序试，哪条路能走到目标页就走哪条。
        if clicks and not (expect and expect in tree):
            def to_step(c):
                if isinstance(c, dict):
                    return {"click": {"role": c.get("role", "statictext"),
                                      "name": c.get("name"), "nth": c.get("nth", 0)}}
                # 字符串写法默认找 statictext（老配置都这么写）
                return {"click": {"role": "statictext", "name": c, "nth": 0}}

            candidates = []
            for c in clicks:
                opts = c if isinstance(c, list) else [c]
                candidates.append([to_step(o) for o in opts])

            def run_sequence(seq):
                batch = {"app": app, "window": win.get("title"), "steps": seq,
                         "delivery_mode": "foreground", "foreground_fallback": True, "observe": {}}
                nav = run([CUA, "call", "run_steps", json.dumps(batch)], timeout=120)
                if nav.returncode != 0:
                    return False
                try:
                    if json.loads(nav.stdout).get("failed_step") is not None:
                        return False
                except (json.JSONDecodeError, AttributeError):
                    pass
                time.sleep(1.0)
                return True

            # 先整条走最靠前的候选；走完没到目标页就换下一步的次选，再不行换前一步。
            # 组合数是个位数，试完还不到就按原样取证——总比瞎点一通强。
            for combo in itertools.product(*candidates):
                if run_sequence(list(combo)) and (not expect or expect in read_tree()):
                    break

        # 深链接有时第一次只把 App 唤到前台，窗口还停在聊天页。
        # 用量字段不在聊天树里，再打开一次目标 URL（如 用量与账单）再拍。
        if expect and expect not in read_tree() and account.get("url"):
            subprocess.run(["open", account["url"]], capture_output=True, timeout=30, env=child_env())
            time.sleep(2.0)

        proc, payload = snap(png_path if shots else None)
        if proc.returncode != 0:
            results.append({"id": account["id"], "ok": False, "error": proc.stderr[:500]})
            continue
        tree = payload.get("tree_markdown") or json.dumps(payload, ensure_ascii=False)
        reached = None if not expect else (expect in tree)
        txt_path.write_text(f"APP: {app}\nWINDOW: {win.get('title')}\n\n{tree}")
        results.append(
            {"id": account["id"], "ok": True, "app": app, "window": win.get("title"), "pid": pid,
             "screenshot": str(png_path) if shots else None, "elements": payload.get("total_element_count"),
             # 没进到目标页要说出来，否则界面只能说「没读到」，说不清是没登录还是没点进去
             "reached_expect": reached, "expect": expect}
        )
    return results


# ---------------------------------------------------------------- extraction
def trim_evidence(text: str, hints: list[str], limit: int = 4200) -> str:
    """挑与余额最相关的行：优先「金额/数字+单位」，其次命中 hint 的行，并带上下文。"""
    lines = text.splitlines()
    money = re.compile(
        r"(?:[$￥¥€]\s?\d[\d,.]*)|(?:\d[\d,.]*\s*(?:积分|余额|credit|credits|balance|GB|%|元|美元|天|日|次))|(?:\b\d[\d,.]{2,}\b)",
        re.I,
    )
    quota = re.compile(r"余额|剩余|可用|额度|钱包|积分余额|balance|remaining|credits?", re.I)
    scored = {}
    for i, line in enumerate(lines):
        low = line.lower()
        if money.search(line):
            scored[i] = 3 if not re.search(r"ref=\d+|url=|svg_root", line) else 2
        elif any(q in line for q in ("余额", "剩余", "可用", "额度", "钱包")) or quota.search(line):
            scored[i] = 3
        elif any(h.lower() in low for h in hints):
            scored[i] = 1
    if not scored:
        return text[:limit]
    chosen, budget = set(), limit
    for i in sorted(scored, key=lambda x: (-scored[x], x)):
        for j in range(max(0, i - 2), min(len(lines), i + 3)):
            if j in chosen:
                continue
            cost = len(lines[j]) + 1
            if budget - cost < 0:
                continue
            chosen.add(j)
            budget -= cost
        if budget <= 0:
            break
    out = [lines[j] for j in sorted(chosen)]
    return "\n".join(out)[:limit]


# ---------------------------------------------------------------- cli capture
def _resolve_agy_binary(account: dict) -> str | None:
    cands = [
        expand_bin_path(account.get("binary")),
        shutil.which("agy"),
        str(Path.home() / ".local" / "bin" / "agy"),
    ]
    for cand in cands:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _system_proxy_env(env: dict) -> dict:
    """launchd 定时任务没有交互 shell 的代理变量；从 macOS 系统代理补齐，免得 CLI 连不上 Google。"""
    if env.get("HTTPS_PROXY") or env.get("https_proxy") or env.get("HTTP_PROXY") or env.get("http_proxy"):
        return env
    try:
        out = subprocess.run(["scutil", "--proxy"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return env
    kv = {}
    for line in out.splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            kv[k.strip()] = v.strip()
    if kv.get("HTTPEnable") == "1" and kv.get("HTTPProxy") and kv.get("HTTPPort"):
        url = f"http://{kv['HTTPProxy']}:{kv['HTTPPort']}"
        env["HTTP_PROXY"] = env["http_proxy"] = url
    if kv.get("HTTPSEnable") == "1" and kv.get("HTTPSProxy") and kv.get("HTTPSPort"):
        url = f"http://{kv['HTTPSProxy']}:{kv['HTTPSPort']}"
        env["HTTPS_PROXY"] = env["https_proxy"] = url
    if kv.get("SOCKSEnable") == "1" and kv.get("SOCKSProxy") and kv.get("SOCKSPort"):
        url = f"socks5://{kv['SOCKSProxy']}:{kv['SOCKSPort']}"
        env["ALL_PROXY"] = env["all_proxy"] = url
    return env


def _capture_agy_statusline(account: dict, outdir: Path) -> dict:
    """用 agy CLI 的 --settings statusLine 在 PTY 里静默读取实时配额 JSON。

    不发消息、不消耗 token、不修改任何配置文件、也不拉起 Antigravity 桌面 App。
    """
    aid = account["id"]
    agy_bin = _resolve_agy_binary(account)
    if not agy_bin:
        return {"id": aid, "ok": False, "error": "agy CLI binary not found"}

    timeout = float(account.get("timeout") or 20)
    fd, tmp_path = tempfile.mkstemp(prefix=f"agy_quota_{aid}_", suffix=".json")
    os.close(fd)
    try:
        os.unlink(tmp_path)
    except OSError:
        pass

    settings = json.dumps(
        {
            "statusLine": {
                "type": "command",
                "command": f"sh -c 'cat > {shlex.quote(tmp_path)}'",
            }
        }
    )

    master, slave = pty.openpty()
    proc = None
    buf = b""
    parsed = None
    t0 = time.time()
    try:
        proc = subprocess.Popen(
            [agy_bin, "--settings", settings],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            close_fds=True,
            env=_system_proxy_env(child_env()),
        )
        os.close(slave)
        slave = -1

        deadline = t0 + timeout
        while time.time() < deadline:
            r, _, _ = select_mod.select([master], [], [], 0.25)
            if r:
                try:
                    chunk = os.read(master, 4096)
                    if not chunk:
                        break
                    buf += chunk
                except OSError:
                    break
            if os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 10:
                try:
                    raw = Path(tmp_path).read_text(encoding="utf-8", errors="ignore").strip()
                    obj = json.loads(raw)
                    if isinstance(obj, dict) and isinstance(obj.get("quota"), dict) and obj["quota"]:
                        parsed = obj
                        break
                except (OSError, json.JSONDecodeError):
                    pass
    finally:
        if slave >= 0:
            try:
                os.close(slave)
            except OSError:
                pass
        try:
            os.write(master, b"\x04")
        except OSError:
            pass
        if proc is not None:
            time.sleep(0.2)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
        try:
            os.close(master)
        except OSError:
            pass
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass

    elapsed = round(time.time() - t0, 1)
    ev_path = outdir / f"{aid}.txt"
    if parsed is not None:
        ev_path.write_text(json.dumps(parsed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[cli] {aid}: ok ({len(parsed['quota'])} buckets) in {elapsed}s")
        return {
            "id": aid,
            "ok": True,
            "provider": "agy_statusline",
            "binary": agy_bin,
            "buckets": sorted(parsed["quota"].keys()),
            "elapsed": elapsed,
        }

    tail = buf[-4000:].decode("utf-8", errors="ignore")
    ev_path.write_text(tail, encoding="utf-8")
    print(f"[cli] {aid}: failed (no quota JSON) in {elapsed}s")
    return {"id": aid, "ok": False, "error": "agy statusLine 未返回 quota JSON", "elapsed": elapsed}


def _capture_dreamina(account, outdir: Path):
    """即梦官方 CLI 只读读取：余额、**积分批次及各自失效时间**、会员到期。

    网页上只有「1.2万」这种取整显示，看不到批次；批次明细只有这条 CLI 给。
    批次才是「什么时候会掉多少积分」的真正答案，所以这个账户走 CLI 而不是开网页。
    """
    aid = account["id"]
    binary = expand_bin_path(account.get("binary")) or shutil.which("dreamina-canvas")
    if not binary or not Path(binary).exists():
        return {"id": aid, "ok": False, "error": "dreamina-canvas 不存在"}
    t0 = time.time()
    try:
        proc = subprocess.run(
            [binary, "auth", "account", "--format", "json", "--non-interactive"],
            capture_output=True, timeout=account.get("timeout", 60), env=child_env(),
        )
    except subprocess.TimeoutExpired:
        return {"id": aid, "ok": False, "error": "dreamina-canvas 超时"}
    elapsed = round(time.time() - t0, 1)
    ev_path = outdir / f"{aid}.txt"
    try:
        payload = json.loads(proc.stdout.decode("utf-8", errors="ignore"))
    except json.JSONDecodeError:
        ev_path.write_text((proc.stdout + proc.stderr).decode("utf-8", errors="ignore")[-4000:], encoding="utf-8")
        return {"id": aid, "ok": False, "error": "输出不是 JSON", "elapsed": elapsed}
    data = payload.get("data") or {}
    if not payload.get("ok") or not data.get("availableCredits"):
        ev_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"id": aid, "ok": False, "error": "CLI 返回 ok=false 或没有余额", "elapsed": elapsed}

    lines = [f"可用积分: {data['availableCredits']}"]
    for d in ((data.get("credits") or {}).get("details") or []):
        if d.get("expiresAt"):
            lines.append(f"批次: {d.get('available')} @ {d['expiresAt']}")
    vip = data.get("vipLevel")
    if vip and data.get("vipLevelExpiresAt"):
        lines.append(f"会员: {vip} @ {data['vipLevelExpiresAt']}")  # 秒级 ISO，带 Z
    ev_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[cli] {aid}: ok ({len(lines) - 1} 条批次/会员) in {elapsed}s")
    return {"id": aid, "ok": True, "provider": "dreamina_account", "binary": binary, "elapsed": elapsed}


def capture_cli(cli_accounts, outdir: Path):
    if not cli_accounts:
        return []
    outdir.mkdir(parents=True, exist_ok=True)
    results = []
    for account in cli_accounts:
        provider = account.get("provider")
        if provider == "agy_statusline":
            results.append(_capture_agy_statusline(account, outdir))
        elif provider == "dreamina_account":
            results.append(_capture_dreamina(account, outdir))
        else:
            results.append({"id": account["id"], "ok": False, "error": f"unknown cli provider: {provider}"})
    return results


def rule_extract(accounts, outdir: Path, skip_ids=None):
    """纯规则读数：人工规则 → 自学习规则；返回 (已解决, 未解决账户)。"""
    skip_ids = set(skip_ids or ())
    results, unresolved = [], []
    for kind in CHANNELS:
        for a in accounts.get(kind, []):
            if a["id"] in skip_ids:
                continue
            path = outdir / f"{a['id']}.txt"
            if not path.exists():
                continue
            got = RULES_MOD.extract(a, path.read_text(errors="ignore"))
            if got:
                src = got.pop("_rule_source", "builtin")
                results.append({"id": a["id"], **got, "source": f"rule:{src}"})
                if a["id"] in RULES_MOD.load_learned():
                    RULES_MOD.mark_result(a["id"], src == "learned")
            else:
                RULES_MOD.mark_result(a["id"], False)
                unresolved.append(a)
    print(f"[rule] 命中 {len(results)} 个，未解决 {len(unresolved)} 个")
    return results, unresolved


def _derive_pattern(quote: str, value: float):
    """从 agent 的原文里反推一条可复用的正则（数字位置换成捕获组）。"""
    if not quote:
        return None
    for m in re.finditer(r"-?\d[\d,]*(?:\.\d+)?\s*万?", quote):
        raw = m.group(0)
        mult = 10000 if raw.endswith("万") else 1
        num = raw[:-1] if raw.endswith("万") else raw
        try:
            v = float(num.replace(",", "")) * mult
        except ValueError:
            continue
        if abs(v - value) > max(0.01, abs(value) * 0.001):
            continue
        left = quote[max(0, m.start() - 12):m.start()]
        left = re.split(r"\d", left)[-1]
        right = re.split(r"\d", quote[m.end():m.end() + 12])[0]
        if len(left.strip()) + len(right.strip()) < 4:
            return None
        def ctx(part: str) -> str:
            return r"\s*".join(re.escape(t) for t in part.split())

        pattern = ctx(left) + r"\s*(-?[\d,]+(?:\.\d+)?)\s*" + ctx(right)
        if not ctx(left) and not ctx(right):
            return None
        return {"pattern": pattern, "multiplier": mult, "quote": quote[:200]}
    return None


def learn_from_agent(accounts, llm_results, outdir: Path) -> list[str]:
    """兜底 agent 读到数后，把这次成功固化成规则，下次不再调模型。"""
    learned = RULES_MOD.load_learned(force=True)
    new = []
    for r in llm_results:
        value = r.get("value")
        if r.get("status") != "已核验" or not isinstance(value, (int, float)):
            continue
        aid = r["id"]
        account = next(
            (x for k in CHANNELS for x in accounts.get(k, []) if x["id"] == aid), None
        )
        ev = outdir / f"{aid}.agent.txt"
        if not ev.exists():
            ev = outdir / f"{aid}.txt"
        if not account or not ev.exists():
            continue
        text = ev.read_text(errors="ignore")
        cand = _derive_pattern(r.get("quote") or "", float(value))
        if not cand:
            continue
        m = re.search(cand["pattern"], text)
        if not m:
            continue
        got = RULES_MOD._to_float(m.group(1))
        if got is None or abs(got * cand["multiplier"] - float(value)) > max(0.01, abs(float(value)) * 0.001):
            continue
        if len(re.findall(cand["pattern"], text)) > 3:
            continue  # 太泛，容易误读
        learned[aid] = {
            **cand,
            "unit": account.get("unit"),
            "created_at": now_iso(),
            "hits": 0,
            "misses": 0,
            "disabled": False,
        }
        new.append(aid)
    if new:
        RULES_MOD.save_learned(learned)
        print(f"[learn] 固化规则：{', '.join(new)}")
    return new


def build_prompt(accounts, outdir: Path) -> str:
    blocks = []
    for kind in CHANNELS:
        for a in accounts.get(kind, []):
            ev = outdir / f"{a['id']}.txt"
            if kind == "web":
                entrance = a.get("url", "")
                tool = f"网页；入口 {entrance}"
            elif kind == "cli":
                entrance = a.get("binary") or a.get("provider") or a["name"]
                tool = f"CLI；入口 {entrance}"
            else:
                entrance = a.get("url") or f"App「{a.get('app', a['name'])}」"
                tool = f"桌面；入口 {entrance}"
            blocks.append(
                f"- id={a['id']} 名称={a.get('name')} 期望单位={a.get('unit')} {tool}；"
                f"本轮证据文件：{ev if ev.exists() else '（无，采集失败）'}"
            )
    return (
        "你是额度采集的兜底执行者。规则抽取没有读到下面这些账户的余额，请你自己动手读到为止。\n"
        "硬性要求：只读。不要登录、不要开通会员、不要充值、不要改任何设置、不要发消息；只点「明细/账单/用量/积分」这类只读入口。\n"
        "浏览器硬性要求：打开网页只能用 ego-browser（ego lite）。禁止启动或使用 Safari / Google Chrome / Edge / Firefox /\n"
        "  任何其他浏览器，禁止 `open -a \"Google Chrome\"`、禁止 playwright/puppeteer 自带的 chromium。\n"
        "  每个账户只许打开一次页面；已经有证据文件的先读证据，读不到再说，不要反复 goto 同一地址。\n"
        f"仓库根目录：{ROOT}\n本轮证据目录：{outdir}\n"
        "可用工具（都在 PATH 里，用 bash 调用）：\n"
        "  1) 网页：`ego-browser nodejs`，从 stdin 读一段 JS。先运行 `ego-browser skill` 看 API。\n"
        "     用 taskSpace(\"model-management 兜底\") 开一个自己的空间，结束时 task.finish({keep: []})。\n"
        "     可以 goto、点击、滚动、展开明细；需要时等待页面渲染。\n"
        "  2) 桌面 App：`cua-driver`（`cua-driver call list_apps` / `get_window_state` / `run_steps`）。\n"
        "     可以 open -a 把 App 唤到前台，再读辅助功能树或截图。\n"
        "优先直接读证据文件里的文本；证据不够或页面结构变了，就实际打开页面/App 去读。\n"
        "输出格式：只输出一个 JSON 数组，不要 Markdown 代码块，不要解释。每个账户一个对象：\n"
        '  {"id": 原样, "status": "已核验" 或 "未核验", "value": 数字或 null, "unit": "美元/元/积分/GB/百分比",\n'
        '   "as_of": 页面上的日期或 null, "note": "数字含义/口径；未核验时写原因", "quote": "页面原文短句"}\n'
        "读不到就如实写 未核验，并在 note 说明（例如「需要登录」「页面没有余额字段」）；绝对不要编造数字。\n"
        "百分比的唯一口径是「剩余」，不是「已用」：页面写「已用 87% / 87% used」时，value 填 13，\n"
        "  note 写「剩 13%（已用 87%）」。全库都是这个方向（OpenAI / Gemini / Antigravity / Devin 皆然）；\n"
        "  把已用比例直接填进 value，页面会显示「还剩 87%」，方向正好反了——Grok 就这么错过一次。\n"
        "「已用 25 GB / 共 80 GB」这类：value 填剩余 55，unit 填 GB，note 写清已用与总量。\n"
        "如果页面上还有到期日或积分批次，追加这两个可选字段（没有就整项省略，不要写 null 占位）：\n"
        '  "renewal": {"label": "页面原样的日期串，如 2026/12/08 00:01", "at": "同一时刻的 ISO，如 2026-12-08T00:01:00",'
        ' "kind": "membership 表示会员/订阅到期，refresh 表示积分额度回满"}\n'
        '  "credit_batches": [{"value": 剩余数字, "expires_label": "页面原样日期", "expires_at": "ISO 或省略"}]\n'
        '  "auto_renew": 布尔值。页面上明确显示「自动续费 / 自动续期」处于开启或关闭时填 true/false；'
        "没提就整项省略，不要靠套餐类型推断，更不要默认 false\n"
        "到期日只写页面上真的印着的日期；不要按「月度」「一年」推算，也不要补时区。\n"
        "另外：把你实际读到的页面文本/关键片段写入证据目录下的 <id>.agent.txt（纯文本，把余额那一行原样保留），供程序学习规则。\n\n"
        "账户：\n" + "\n".join(blocks)
    )


def agent_extract(accounts, outdir: Path):
    """模型兜底：把整个任务交给 dsh headless agent，它可以用 bash 操作浏览器/App。"""
    prompt = build_prompt(accounts, outdir)
    (outdir / "_prompt.txt").write_text(prompt)
    proc = run(
        [
            DSH, "--profile", "headless", "--json",
            "--permission-mode", "danger-full-access",
        ],
        input=prompt,
        timeout=1800,
        cwd=ROOT,
    )
    (outdir / "_llm.stdout.log").write_text(proc.stdout)
    (outdir / "_llm.stderr.log").write_text(proc.stderr)
    text = ""
    session = None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            continue
        if evt.get("type") == "final":
            text = evt.get("text") or ""
            session = evt.get("sessionId") or session
        elif evt.get("type") == "session":
            session = evt.get("sessionId") or session
    if session:
        (outdir / "_llm.session.txt").write_text(session)
    start = text.find("[")
    if start < 0:
        raise RuntimeError(f"兜底 agent 没有返回 JSON 数组；尾部输出：{text[-400:]}")
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[start:])
        return obj
    except json.JSONDecodeError as err:
        raise RuntimeError(f"JSON 解析失败：{err}；尾部输出：{text[-400:]}")


# ------------------------------------------------------------------ writeback
def is_numeric(v) -> bool:
    """能不能当余额用。负数要算——透支账户的 -2.50 也是核验过的事实。"""
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return True
    if isinstance(v, str):
        try:
            float(v.replace(",", "").strip())
        except ValueError:
            return False
        return True
    return False


def default_note(result) -> str:
    """结果没写说明时补一句，但要如实反映是谁读到的。

    规则读到的和模型兜底读到的不该用同一句话：后者没有固定规则兜着，
    下次页面一变就未必还成立，说明里必须带上「兜底」这个词。
    """
    src = str((result or {}).get("source") or "")
    if src == "agent":
        return "模型兜底读取：规则未命中，由兜底 agent 打开页面读到"
    if src.startswith("rule"):
        return "规则抽取：页面直接读到数字"
    return "采集读到数字（来源未标注）"


def capture_row_for(account_id: str, captures):
    """在采集清单里找某个账户这一行的元数据（窗口名、是否进到目标页）。

    同一个 id 可能出现在多个通道（Grok 网页 + 桌面 App），按通道顺序取第一个即可：
    这里只关心「有没有打开、是不是停在错的窗口」，不参与读数。
    """
    for rows in (captures or {}).values():
        for row in rows or []:
            if isinstance(row, dict) and row.get("id") == account_id:
                return row
    return None


def miss_note(account, captures, rules_only_or_no_llm: bool) -> str:
    """规则没命中时，说清楚「卡在哪一步」，而不是一句没有信息量的「未读到」。

    这三种情况的处理方式完全不同：
    - 页面没抓到 → 下次重试或修抓取
    - 抓到了但不是额度页（比如停在聊天窗口/登录页）→ 需要人或需要换页面
    - 抓到了额度页但规则认不出 → 该补规则
    """
    entry = None
    for rows in (captures or {}).values():
        for r in rows or []:
            if r.get("id") == account.get("id"):
                entry = r
                break
        if entry:
            break
    if entry is None:
        return "本轮没有抓到这个账户的页面" + ("（仅规则抽取）" if rules_only_or_no_llm else "")
    if not entry.get("ok"):
        return f"抓取失败：{entry.get('error') or '未知原因'}"
    title = entry.get("title") or entry.get("window") or ""
    where = f"（页面/窗口：{title}）" if title else ""
    hint = "、".join(account.get("hint") or [])
    extra = f"；预期能读到：{hint}" if hint else ""
    return f"已打开{where}，但没有可识别的额度/套餐字段{extra}"


_AS_OF_RE = re.compile(r"^\d{4}[-/]\d{2}[-/]\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?$")


def _clean_as_of(val, fallback: str) -> str:
    """只接受合规日期字符串，防止兜底 agent 写入「11月22日 – 11月29日」这类周期文本破坏校验。"""
    if isinstance(val, str) and _AS_OF_RE.match(val.strip()):
        return val.strip()
    return fallback


def _iso_date(raw) -> str | None:
    """把抽取结果里的日期收敛成 ISO 钟点；解析不了就返回 None（不猜）。"""
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).isoformat(timespec="seconds")
    except ValueError:
        pass
    try:
        return datetime.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S").isoformat(timespec="seconds")
    except ValueError:
        return None


def _parse_dt(raw) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _batch_key(b: dict) -> str:
    """批次的合并键：同一个桶、同一时刻只留一条，不管它写成 Z 还是 +00:00。

    只按时刻做键是不够的——同周期发放的两个桶到期时间常常一模一样
    （WorkBuddy 的基础积分和赠送积分都是 12-21 23:46:42），那样后写的
    会把前一条吃掉，额度凭空少一截。桶名必须进键里。
    """
    dt = _parse_dt(b.get("expires_at"))
    when = dt.isoformat() if dt else str(b.get("expires_label") or "")
    return f"{str(b.get('bucket') or '')}|{when}"


def apply_expiry(item, r, ts):
    """把「到期日 / 积分批次」写进账本。

    这两项早先是手工写死在 billing.json 里的，采集器从不更新——余额天天变，
    到期日却停在录入那天，页面就会拿过期批次算「还剩多少」。现在规则能读到就写：

    - `renewal`：{label, at, kind}。kind=membership 写 membership.expires_at；
      kind=refresh（Free 套餐积分回满）只写 renewal_label，不冒充会员到期。
    - `credit_batches`：按到期日做并集，新读到覆盖旧的，过期 90 天以上的清掉。
      只并集不整体替换——页面偶发只渲染出一部分批次时，不能把其余批次删掉。
    """
    renewal = r.get("renewal")
    if isinstance(renewal, dict):
        label = str(renewal.get("label") or "").strip()
        kind = renewal.get("kind") if renewal.get("kind") in ("membership", "refresh") else "membership"
        iso = _iso_date(renewal.get("at"))
        assumed = None
        # 账本里不允许无时区的时间（validate_data 会拒），但页面上多半只印「2026.12.08」。
        # 这些都是中文站点的到期日，按北京时间解释；把假设写进字段，别让它变成默认常识。
        if iso and _parse_dt(iso).tzinfo is None:
            iso = iso + "+08:00"
            assumed = "Asia/Shanghai"
        if label and len(label) <= 80:
            item["renewal_label"] = label
            item["renewal_certainty"] = (
                "官方页面原样读取；页面未标时区，按北京时间解释"
                if assumed
                else "官方页面原样读取（自动采集）"
            )
            item["renewal_checked_at"] = ts
            if assumed:
                item["renewal_tz_assumed"] = assumed
            if kind == "membership" and iso:
                mem = item.get("membership") if isinstance(item.get("membership"), dict) else {}
                if renewal.get("semantics") == "renews" or renewal.get("kind") == "renews":
                    # 下次扣费 ≠ 权益结束：Devin 页面写的是「Renews on December 24」，
                    # 那天是继续扣 200 美元，服务不会停。
                    mem["renews_at"] = iso
                    mem["renews_label"] = label
                    mem["date_semantics"] = "renews"
                    # 旧账本把这个日期当 expires_at 存过，不清掉的话展示仍按「到期」走。
                    # 没有 expires_at、但 expires_label 是额度口径（「每周限额重置」）的，
                    # 那句旧标签同样要退场，否则同一张卡上会同时挂着续订日和重置日。
                    if not mem.get("expires_at"):
                        mem.pop("expires_label", None)
                    elif str(mem.get("expires_at") or "")[:10] == iso[:10]:
                        mem.pop("expires_at", None)
                        mem.pop("expires_label", None)
                else:
                    mem["expires_at"] = iso
                    mem["expires_label"] = label
                    mem["date_semantics"] = "expires"
                item["membership"] = mem

    # 「到期」不等于「要你动手」。自动续费开着的话，到期日只是扣款日。
    # 单独落一个字段，页面和体检才能把这两件事分开说，而不是都塞进「14 天内到期」。
    auto = r.get("auto_renew")
    if isinstance(auto, bool):
        mem = item.get("membership") if isinstance(item.get("membership"), dict) else {}
        mem["auto_renew"] = auto
        mem["auto_renew_checked_at"] = ts
        item["membership"] = mem

    batches = r.get("credit_batches")
    if isinstance(batches, list) and batches:
        clean = []
        for b in batches[:12]:
            if not isinstance(b, dict):
                continue
            try:
                val = float(b.get("value"))
            except (TypeError, ValueError):
                continue
            label = str(b.get("expires_label") or "")[:40]
            if val < 0 or val > 1e8 or not label:
                continue
            iso = _iso_date(b.get("expires_at"))
            # 页面和 LLM 兜底都可能给出不带时区的时间。账本拒收无时区（validate_data
            # 的硬约束），而这些「有效期」都来自中文站点，按北京时间解释——和
            # renewal 那条路同一套规则，别让同一份数据走两条标准。
            parsed = _parse_dt(iso) if iso else None
            if parsed is not None and parsed.tzinfo is None:
                iso = iso + "+08:00"
            clean.append({
                "value": val,
                "expires_at": iso,
                "expires_label": label,
                # 周期重置时刻（LibTV「会员订阅积分 355 · 2026/12/02 08:00 重置」）
                # 和到期日不是一回事：一个会回满、一个会作废，必须分开存。
                "reset_label": str(b.get("reset_label") or "")[:40] or None,
                "bucket": str(b.get("bucket") or "")[:24] or None,
            })
        # 合计对不上余额，说明页面只渲染了一部分分桶（这类页面有「查看全部」折叠，
        # 默认只展开前几个）。以前这种情况整轮不写，代价是账本永远停在录入那天——
        # 升级套餐两个月后，积分桶还写着旧周期的到期日。半截也比陈旧强：
        # 按桶名合并，不同名的桶一条都不删，只把同名的旧值替换掉。
        try:
            balance = float(r.get("value"))
        except (TypeError, ValueError):
            balance = 0.0
        total = sum(b["value"] for b in clean)
        if clean:
            # 官方完整清单（即梦 CLI 一次列出全部未过期批次）合计对得上余额时，
            # 必须整表替换。再按到期日并集，会把已经不在官方结果里的过期批次留下，
            # 总览就会拿一笔已经失效的批次当「还要作废的积分」。
            if abs(total - balance) / max(abs(balance), 1.0) <= 0.02:
                cutoff = datetime.now().astimezone() - timedelta(days=90)
                keep = []
                for b in clean:
                    exp = _parse_dt(b.get("expires_at"))
                    if exp and exp.tzinfo is None:
                        exp = exp.replace(tzinfo=datetime.now().astimezone().tzinfo)
                    if exp and exp < cutoff:
                        continue
                    keep.append(b)
                keep.sort(key=lambda b: b.get("expires_at") or "9999")
                item["credit_batches"] = keep[:12]
                item["credit_batches_checked_at"] = ts
                item.pop("credit_batches_unreconciled", None)
                return
            old = [b for b in (item.get("credit_batches") or []) if isinstance(b, dict)]
            # 同名旧桶被新一代取代：升级套餐后「基础积分」还是那一个桶，
            # 只是额度从 500 变成 4,000，不该新旧两条并列。
            new_names = {b["bucket"] for b in clean if b.get("bucket")}
            if new_names:
                old = [b for b in old
                       if not any(n in str(b.get("expires_label") or "") for n in new_names)]
            # 读到「基础积分」说明这一轮拿到了当前周期的套餐卡。到期日比它更早的旧桶
            # 都是上一代（换套餐 / 周期滚动之前的），留着会让到期日历凭空多出一批
            # 「3 天后失效」的积分——而那些积分这轮页面上已经看不到了。
            main = next((b for b in clean if b.get("bucket") == "基础积分"), None)
            main_at = _parse_dt(main.get("expires_at")) if main else None
            if main_at is not None:
                if main_at.tzinfo is None:
                    main_at = main_at.replace(tzinfo=datetime.now().astimezone().tzinfo)

                def _exp_of(b):
                    """到期时刻：优先字段，缺失就从标签里抠（旧账本只存了 label）。"""
                    exp = _parse_dt(b.get("expires_at"))
                    if exp is not None:
                        return exp
                    m = re.search(
                        r"(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?",
                        str(b.get("expires_label") or ""),
                    )
                    if not m:
                        return None
                    return datetime(
                        int(m.group(1)), int(m.group(2)), int(m.group(3)),
                        int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0),
                        tzinfo=main_at.tzinfo,
                    )

                def _stale(b):
                    # 加购积分有效期独立（「不随月度周期清零」），到期日早于主桶是正常的。
                    if "购买" in str(b.get("expires_label") or "") or b.get("bucket") == "购买积分":
                        return False
                    exp = _exp_of(b)
                    if exp is None:
                        return False
                    if exp.tzinfo is None:
                        exp = exp.replace(tzinfo=main_at.tzinfo)
                    return exp < main_at

                old = [b for b in old if not _stale(b)]
            merged = {}
            for b in old:
                # 键必须收敛成同一个时刻：账本里旧的写 `...Z`，新读的写 `...+00:00`，
                # 直接拿字符串做键会并出两条一模一样的批次。
                merged[_batch_key(b)] = b
            for b in clean:
                merged[_batch_key(b)] = b
            cutoff = datetime.now().astimezone() - timedelta(days=90)
            keep = []
            for b in merged.values():
                exp = _parse_dt(b.get("expires_at"))
                if exp and exp.tzinfo is None:
                    exp = exp.replace(tzinfo=datetime.now().astimezone().tzinfo)
                if exp and exp < cutoff:
                    continue  # 过期 90 天以上的批次没有参考价值，清掉
                keep.append(b)
            keep.sort(key=lambda b: b.get("expires_at") or "9999")
            item["credit_batches"] = keep[:12]
            item["credit_batches_checked_at"] = ts
            if abs(total - balance) / max(balance, 1.0) > 0.02:
                # 记下「这轮读到的批次对不上」，界面/体检能解释差额来源，
                # 而不是把缺口当成数据错误，也不是干脆不写。
                item["credit_batches_unreconciled"] = {
                    "read_total": round(total, 2),
                    "balance": round(balance, 2),
                    "checked_at": ts,
                }
            else:
                item.pop("credit_batches_unreconciled", None)


# --------------------------------------------------------- subscription pages
# 订阅时间与余额是两件事：额度页天天变，订阅日期只在续费/升级时变。
# 以前只在「碰巧额度页上印着」的时候才更新，于是用户改了套餐、续了年，
# 账本还停在上次录入的那一天。这里单独给每个产品配一张订阅页，每轮都读。
def parse_subscription_text(text: str):
    """从订阅/账单页读「订阅时间」——实现放在 rules 里，额度页规则同样要用。"""
    return RULES_MOD.parse_subscription(text)


def apply_subscription(item, sub, ts):
    """把订阅页读到的日期写进 membership，并标明它是「续费日」还是「到期日」。

    `expires_at` 仍是「权益结束」的同义词；月付产品的下一次扣费日单独放
    `renews_at`，否则界面会把「12-24 扣下个月的钱」说成「12-24 到期」——
    一个是继续用，一个是停掉，方向正好相反。
    """
    iso = sub.get("at")
    label = str(sub.get("label") or "").strip()
    if not iso or not label:
        return False
    if _parse_dt(iso).tzinfo is None:
        iso = iso + "+08:00"
    mem = item.get("membership") if isinstance(item.get("membership"), dict) else {}
    if sub.get("semantics") == "renews":
        mem["renews_at"] = iso
        mem["renews_label"] = label
        mem["date_semantics"] = "renews"
        # 旧账本把「额度重置」写进过 expires_label（Gemini 的「每周限额重置」），
        # 既然这次读到的明确是续费日，那句额度口径的旧标签就该退场，
        # 否则卡片上「续订日」和「到期日」会同时出现两个不同日期。
        if not mem.get("expires_at"):
            mem.pop("expires_label", None)
        elif str(mem.get("expires_at"))[:10] == iso[:10]:
            mem.pop("expires_at", None)
            mem.pop("expires_label", None)
    else:
        mem["expires_at"] = iso
        mem["expires_label"] = label
        mem["date_semantics"] = "expires"
    if isinstance(sub.get("auto_renew"), bool):
        mem["auto_renew"] = sub["auto_renew"]
        mem["auto_renew_checked_at"] = ts
    item["membership"] = mem
    item["renewal_label"] = label
    item["renewal_certainty"] = "官方订阅页原样读取（自动采集）；页面未标时区，按北京时间解释"
    item["renewal_checked_at"] = ts
    item["renewal_tz_assumed"] = "Asia/Shanghai"
    return True


def read_subscription_pages(subs, subdir: Path, ts: str):
    """抓完订阅页后逐个解析，产出可直接并入 results 的结果行。

    `items` 里可以放多个账本条目（Gemini 和 Antigravity 共用同一个 Google AI Pro），
    一张订阅页同时更新它们，避免两边一个有一个没有。
    """
    out = []
    for s in subs or []:
        path = subdir / f"{s['id']}.txt"
        if not path.exists():
            continue
        parsed = parse_subscription_text(path.read_text(errors="ignore"))
        if not parsed:
            continue
        for item_id in s.get("items") or [s["id"]]:
            out.append(
                {
                    "id": item_id,
                    "subscription_only": True,
                    "renewal": {
                        "label": parsed["label"],
                        "at": parsed["at"],
                        "semantics": parsed["semantics"],
                    },
                    "auto_renew": parsed.get("auto_renew"),
                    "note": f"订阅页读取：{parsed['label']}",
                    "source": "rule:subscription-page",
                    "_source_page": s.get("url"),
                }
            )
    return out



def _bill_amount(row):
    """从一行表格里找「金额 + 币种」。三种写法都要认：
    两格（700.00 / CNY）、一格后缀（700.00 CNY）、一格前缀（¥2806.96）。"""
    for i, cell in enumerate(row):
        s = str(cell).strip()
        cur = ""
        if s[:1] in ("¥", "￥"):
            cur, s = "CNY", s[1:].strip()
        elif s[:1] == "$":
            cur, s = "USD", s[1:].strip()
        # 也有把币种写在前面、还是三字母代码的：Grok 的发票是 "SGD 40.98"。
        m = re.match(r"^(CNY|USD|HKD|RMB|SGD|EUR|JPY)\s+([-+]?\d[\d,]*(?:\.\d+)?)$", s, re.I)
        if m:
            cur, s = m.group(1).upper(), m.group(2)
        m = re.match(r"^([-+]?\d[\d,]*(?:\.\d+)?)\s*(CNY|USD|HKD|RMB|SGD|EUR)?$", s, re.I)
        if not m:
            continue
        if not cur:
            unit = (m.group(2) or "").upper()
            if not unit:
                nxt = str(row[i + 1]).strip().upper() if i + 1 < len(row) else ""
                if nxt in ("CNY", "USD", "HKD", "RMB"):
                    unit = nxt
            cur = {"RMB": "CNY"}.get(unit, unit)
        if not cur:
            continue
        try:
            return abs(float(m.group(1).replace(",", ""))), cur
        except ValueError:
            continue
    return None, None


def _bill_cycle(cells, desc=""):
    """付款周期。账单表常有「时长」列（1 个月 / 12 个月），没有就得看商品名：
    LibTV 写的是「豪华版VIP 12个月」「…连续包年」，不含这两个字才按年卡误判成月付。"""
    joined = " ".join(str(c) for c in cells)
    m = re.search(r"(\d+)\s*(个月|月|年)", joined)
    if m:
        n = int(m.group(1))
        return "yearly" if ("年" in m.group(2) or n >= 12) else "monthly"
    text = f"{desc} {joined}"
    if re.search(r"12\s*个月|包年|年卡|年度|/年|一年", text):
        return "yearly"
    if re.search(r"包月|月卡|/月", text):
        return "monthly"
    return None


def _bill_kind(desc):
    """订阅 vs 一次性充值。先认订阅关键词：LibTV 的升级单叫
    「至尊版VIP-50500积分 连续包年」——名字里带「积分」，但它就是会员年费，
    按积分包处理会把它从月费里踢出去，月成本凭空少 234 元。"""
    text = desc or ""
    if re.search(r"VIP|vip|会员|订阅|包年|包月|年卡|月卡", text):
        return "subscription"
    if re.search(r"积分|模型卡|加油|充值|套餐包|次卡|额度包", text):
        return "topup"
    return "subscription"


def parse_bill_rows(rows, account, ts):
    """账单表格 → 真实付款记录。

    只收「真付出去的钱」：金额 > 0 且类型是购买/续费。0 元赠送、退费单
    不进 payments——写进去会把月费曲线摊成一片 0，和实际支出对不上。
    """
    out = []
    for row in rows or []:
        if not isinstance(row, list) or len(row) < 3:
            continue
        cells = [str(c).replace("\xa0", " ").strip() for c in row]
        day = None
        for c in cells:
            # 英文站写 "Nov 24, 2026"，还常带后缀（"Dec 1, 2026\nLatest"）；
            # 中文站写 "2026-11-24 23:02:49"。先把日期片段摘出来再解析。
            m_en = re.search(r"([A-Za-z]{3,9}\s+\d{1,2},\s+\d{4})", c)
            got = RULES_MOD._sub_date(m_en.group(1) if m_en else c)
            if not got:
                continue
            raw = got[0]
            day = (raw if len(raw) > 10 else f"{raw[:10]}T00:00:00") + "+08:00"
            break
        if not day:
            continue
        amount, currency = _bill_amount(cells)
        if not amount:
            continue
        # 有账户的发票页会把「集成费 / 充值 / 税费」和订阅混在一张表里
        # （Devin 的 $20 ChatGPT 集成和 $10 credits 就在 Max $176.36 旁边）。
        # 低于门槛的不记，宁缺毋滥——多记一笔就会把月费摊高。
        if amount < float(account.get("minAmount") or 0):
            continue
        kind = next((c for c in cells if c in ("购买", "续费", "退费", "退款", "Purchase", "Renewal", "Refund")), "")
        if kind in ("退费", "退款", "Refund"):
            continue
        # 有的发票页单独给一列「类型」：Subscription / Credits top-up。
        # 这比从商品名里猜可靠——Grok 的充值单商品名就叫 "Credits top-up"。
        row_type = next((c for c in cells if re.fullmatch(r"(?i)subscription|credits?[ -]?top-?up|top-?up|invoice|credit", c)), "")
        # 描述 = 第一个既不是日期、不是金额、不是类型、不是币种的格子
        desc = ""
        noise = {
            "CNY", "USD", "HKD", "RMB", "购买", "续费", "退费", "退款",
            "已完成", "已支付", "已取消", "成功", "待支付",
            "Paid", "Pending", "Failed", "Refunded", "View invoice", "Download",
            "开 票", "开票", "下载",
        }
        for c in cells:
            if not c or RULES_MOD._sub_date(c):
                continue
            if re.search(r"[A-Za-z]{3,9}\s+\d{1,2},\s+\d{4}", c):
                continue
            if re.fullmatch(r"[-+]?[¥￥$]?\s*\d[\d,]*(?:\.\d+)?", c):
                continue
            if c in noise:
                continue
            desc = c
            break
        order = next((c for c in cells if re.fullmatch(r"\d{15,}", c) or re.fullmatch(r"ORD[_A-Za-z0-9]+", c)), None)
        # 没付款的发票不能算支出：Grok 有一笔 2025-07 的 $20 Unpaid 还挂在列表里。
        if any(c in ("待支付", "已取消", "Unpaid", "Failed", "Refunded", "Void") for c in cells):
            continue
        status = next((c for c in cells if c in ("已完成", "已支付", "成功", "Paid")), "")
        if status and status not in ("已完成", "已支付", "成功", "Paid"):
            continue
        out.append(
            {
                "paid_at": day,
                "amount": amount,
                "currency": currency or "CNY",
                "plan": desc[:60] or None,
                "cycle": _bill_cycle(cells, desc),
                "kind": "topup" if re.search(r"(?i)top-?up|credit", row_type) else _bill_kind(desc),
                "type": "purchase",
                "order": order,
                "source": account.get("url"),
                "checked_at": ts,
            }
        )
    # 同一单号只留一条：翻页边界偶尔会把最后一页第一行重复抓一次。
    seen, uniq = set(), []
    for p in sorted(out, key=lambda x: x["paid_at"]):
        key = p.get("order") or f"{p['paid_at']}|{p['amount']}|{p.get('plan')}"
        if key in seen:
            continue
        seen.add(key)
        uniq.append(p)
    return uniq


def read_bill_pages(bills, billdir: Path, ts: str):
    """账单页 → 每个账本条目的 payments。"""
    out = []
    for b in bills or []:
        path = billdir / f"{b['id']}.rows.json"
        if not path.exists():
            continue
        try:
            rows = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        pays = parse_bill_rows(rows, b, ts)
        if not pays:
            continue
        for item_id in b.get("items") or [b["id"]]:
            out.append(
                {
                    "id": item_id,
                    "payments_only": True,
                    "payments": pays,
                    "note": f"账单页读取 {len(pays)} 笔实付",
                    "source": "rule:bill-page",
                }
            )
    return out


def merge_payments(item, pays, ts):
    """真实付款只增不改：账单是既成事实，采集失败也不能把历史抹掉。"""
    old = item.get("payments") if isinstance(item.get("payments"), list) else []
    by_key = {}
    for p in old + (pays or []):
        if not isinstance(p, dict) or not p.get("paid_at"):
            continue
        key = p.get("order") or f"{p['paid_at']}|{p.get('amount')}|{p.get('plan')}"
        by_key[key] = p
    merged = sorted(by_key.values(), key=lambda p: p["paid_at"])
    if merged == old:
        return False
    item["payments"] = merged
    item["payments_checked_at"] = ts
    paid = [p for p in merged if p.get("type") != "refund" and float(p.get("amount") or 0) > 0]
    if paid:
        item["first_paid_at"] = paid[0]["paid_at"]
        item["last_paid_at"] = paid[-1]["paid_at"]
        if all(float(p.get("amount") or 0) > 0 for p in paid):
            item["paying"] = True
        # 只留一条「最近一笔」的摘要，别去改 payment_status——那个字段讲的是
        # 「当前套餐是否在付费」，被一笔 499 的积分包覆盖成「最近实付 499」会误导。
        last = paid[-1]
        item["last_payment"] = {
            "paid_at": last["paid_at"],
            "amount": last["amount"],
            "currency": last["currency"],
            "plan": last.get("plan"),
            "kind": last.get("kind"),
        }
    return True
    for rows in (captures or {}).values():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, dict) and row.get("id") == account_id:
                return row
    return None


def absolute_reset_label(label, ts):
    """相对重置文案（Resets in 2 hours / 已用流量将在 25 日后重置）按采集时刻换成绝对时刻。"""
    s = str(label or "").strip()
    if not s:
        return s
    if re.search(r"\d{1,2}月\d{1,2}日", s) and re.search(r"\d{1,2}:\d{2}", s):
        return s
    if re.search(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}", s) and "到期" not in s:
        return s
    try:
        if isinstance(ts, str):
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        else:
            dt = ts
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
    except (TypeError, ValueError):
        dt = datetime.now().astimezone()

    def _bj(moment):
        return moment.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M") + "（北京时间）"

    m = re.search(r"已用流量将在\s*(\d+)\s*日后重置", s)
    if m:
        days = int(m.group(1))
        bj = dt.astimezone(timezone(timedelta(hours=8))) + timedelta(days=days)
        return f"{bj.strftime('%Y-%m-%d')} 流量重置（北京时间）"
    m = re.search(r"Resets?\s+in\s+(\d+)\s*(hours?|days?|minutes?)", s, re.I)
    if m:
        n = int(m.group(1))
        unit = m.group(2).lower()
        delta = timedelta(days=n) if unit.startswith("day") else (
            timedelta(hours=n) if unit.startswith("hour") else timedelta(minutes=n)
        )
        return _bj(dt + delta)
    m = re.search(r"(\d+)\s*天(?:\s*(\d+)\s*小时)?\s*后重置", s)
    if m:
        days = int(m.group(1))
        hours = int(m.group(2) or 0)
        return _bj(dt + timedelta(days=days, hours=hours))
    m = re.search(r"(\d+)\s*小时(?:\s*(\d+)\s*分钟)?\s*后重置", s)
    if m:
        return _bj(dt + timedelta(hours=int(m.group(1)), minutes=int(m.group(2) or 0)))
    m = re.search(r"(\d+)\s*分钟\s*后重置", s)
    if m:
        return _bj(dt + timedelta(minutes=int(m.group(1))))
    return s


def reconcile_windows_with_balance(item):
    """保留已核验余额时，丢掉和该余额对不上的陈旧 usage_windows，避免总览画出错误剩余。"""
    bal = item.get("balance") or {}
    if bal.get("status") != "已核验":
        return
    try:
        remaining = float(bal.get("value"))
    except (TypeError, ValueError):
        return
    unit = str(bal.get("unit") or "")
    windows = item.get("usage_windows")
    if not isinstance(windows, list) or not windows:
        return
    if "百分" not in unit and "%" not in unit:
        return
    kept = []
    for w in windows:
        if not isinstance(w, dict):
            continue
        if re.search(r"按需超额", str(w.get("name") or "")):
            kept.append(w)
            continue
        try:
            used = float(w.get("used_percent"))
        except (TypeError, ValueError):
            continue
        if abs(used - (100.0 - remaining)) <= 30:
            kept.append(w)
    if kept:
        item["usage_windows"] = kept
    else:
        item.pop("usage_windows", None)


def load_ledger() -> tuple[dict, bool]:
    """读账本；不存在就开一份空的，返回 (账本, 是否新建)。

    原来这里直接 ``BILLING.read_text()``，账本还没生成时第一轮采集就抛
    FileNotFoundError——新人配好清单、点「跑一轮」，看到的第一样东西是堆栈。
    顶层字段照抄仓库示例账本，服务端才不会把缺字段当成损坏的账本。
    """
    if BILLING.is_file():
        return json.loads(BILLING.read_text(encoding="utf-8")), False
    skeleton = LEDGER.build_billing([], LEDGER.now_iso())
    skeleton["honesty"] = "本账本由采集器首轮采集生成；未读到的账户记为「未核验」，不推算数字。"
    return skeleton, True


def seed_items(billing: dict, results, config: dict, ts: str) -> int:
    """空账本里，为这一轮读到的账户各建一条条目。

    不建的话 writeback 只更新「已存在的条目」，空账本永远是空的——清单配好了、
    采集也跑了，页面还是什么都没有。
    """
    items = billing.setdefault("items", [])
    have = {i.get("id") for i in items if isinstance(i, dict)}
    catalog = LEDGER.load_catalog()
    added = 0
    for r in results:
        pid = r.get("id") if isinstance(r, dict) else None
        if not pid or pid in have:
            continue
        cfg = config.get(pid) or {}
        meta = catalog.get(pid) or {}
        items.append(
            LEDGER.ledger_item(
                pid,
                cfg.get("name") or r.get("name") or pid,
                meta.get("kind") or "quota",
                r.get("unit") or cfg.get("unit") or "",
                ts,
                source="采集器首轮生成",
            )
        )
        have.add(pid)
        added += 1
    return added


def writeback(results, accounts):
    billing, fresh = load_ledger()
    by_id = {r["id"]: r for r in results if isinstance(r, dict)}
    # 同一个账户可能有两个来源（Grok 网页读到 0%、桌面 App 读到周额度）。
    # by_id 取最后一条，于是网页那条带的 payments 会被覆盖成空——单独收集。
    pay_by_id: dict[str, list] = {}
    for r in results:
        if isinstance(r, dict) and r.get("payments"):
            pay_by_id.setdefault(r["id"], []).extend(r["payments"])
    config = {a["id"]: a for k in CHANNELS for a in (accounts.get(k) or []) if a.get("id")}
    ts = now_iso()
    if fresh or not billing.get("items"):
        added = seed_items(billing, results, config, ts)
        if added:
            print(f"[writeback] 账本为空，按本轮读到的账户新建 {added} 条条目")
    changed = 0
    for item in billing.get("items", []):
        r = by_id.get(item["id"])
        if not r:
            continue
        # 订阅页只负责「订阅时间」，不碰余额：Google AI Pro 的额度在别的通道读，
        # 这里只把续订日写进 membership，不能顺手把余额覆盖成空。
        if r.get("subscription_only"):
            sub = dict(r.get("renewal") or {})
            sub["auto_renew"] = r.get("auto_renew")
            if apply_subscription(item, sub, ts):
                changed += 1
            continue
        # 账单页只写 payments：它是「已经付过的钱」，和余额、订阅日互不覆盖。
        # 余额结果里也可能夹带 payments（同一 id 的账单页结果并进去了），同样先落。
        if pay_by_id.get(item["id"]) and merge_payments(item, pay_by_id[item["id"]], ts):
            changed += 1
        if r.get("payments_only"):
            continue
        # 订阅制账户（大会员、套餐）本来就没有「余额」这个字段，页面上只有到期日。
        # 硬按数字判会天天落成「未核验」，永远黄着——那不是诚实，是口径错。
        # 配置里声明 balance_kind=none 的，统一记「不适用」，到期日/套餐另存。
        if (config.get(item["id"]) or {}).get("balance_kind") == "none":
            prev = item.get("balance") or {}
            item["balance"] = {
                "status": "不适用",
                "value": None,
                "unit": prev.get("unit"),
                "as_of": ts,
                "note": (r.get("note") or "订阅制，无余额可读；到期日/套餐另存")[:400],
            }
            item["verification_checked_at"] = ts
            changed += 1
            continue
        v = r.get("value")
        numeric = is_numeric(v)
        # 规则抽取只填 value，不填 status；那说明「读到了数字」，不是「未核验」。
        # 把缺字段当未核验，会把已经读到的余额丢掉——这是最坏的错法。
        status = r.get("status")
        if status not in ("已核验", "未核验", "未登录"):
            status = "已核验" if numeric else "未核验"
        if status == "已核验" and not numeric:
            status = "未核验"
        old = item.get("balance") or {}
        if status == "已核验":
            item["balance"] = {
                "status": "已核验",
                "value": float(str(v).replace(",", "").strip()) if isinstance(v, str) else float(v),
                "unit": r.get("unit") or old.get("unit"),
                "as_of": _clean_as_of(r.get("as_of"), ts),
                "note": (r.get("note") or default_note(r))[:400],
                "quote": (r.get("quote") or "")[:200],
            }
            if isinstance(r.get("usage_windows"), list) and r["usage_windows"]:
                stamped = []
                as_of = _clean_as_of(r.get("as_of"), ts)
                for w in r["usage_windows"]:
                    if not isinstance(w, dict):
                        continue
                    row = dict(w)
                    if row.get("reset_label"):
                        row["reset_label"] = absolute_reset_label(row["reset_label"], as_of)
                    stamped.append(row)
                item["usage_windows"] = stamped
            apply_expiry(item, r, ts)
            if r.get("plan"):
                item["plan"] = str(r["plan"])
                if isinstance(item.get("membership"), dict):
                    item["membership"]["level"] = str(r["plan"])
            if isinstance(r.get("paid"), bool):
                # paying 以前只能手写，于是「升级到高级版」这件事永远反映不到月费表上。
                # 规则只在套餐卡上同时读到版本和续费方式时才给这个字段，够硬。
                item["paying"] = r["paid"]
                item["payment_status"] = (
                    f"{r['plan']}，按官方定价计月费" if r["paid"] else f"{r.get('plan')}，未开通付费套餐"
                )
            if r.get("name"):
                item["name"] = str(r["name"])
            item["verification_checked_at"] = ts
        else:
            # 抓到了错误窗口（Grok 停在聊天页而不是「用量与账单」）时，
            # 不能把已核验余额打成「未核验」，更不能留下和余额对不上的旧 usage_windows
            # （否则滚动池还会按上一窗口的 17.3% 已用画出 82.7% 剩余）。
            # 网页通道未登录同样不能把上次核验值抹掉——否则 ChatGPT / Grok 一旦
            # EgoLite 会话过期，已核验的周用量会被写成空。
            wrong = r.get("capture_window") == "wrong" or r.get("reached_expect") is False
            note = r.get("note") or ""
            # 分钟级轮次不调兜底：规则没认出页面时，保留上次核验值（页面上数字还在，
            # 只是这一档的规则没命中）。真变了，每日那一轮的兜底会重读并纠正。
            if (
                r.get("keep_previous") is True
                and old.get("status") == "已核验"
                and is_numeric(old.get("value"))
            ):
                item["live_source_reason"] = (
                    f"本轮规则未命中且该档不调兜底，保留 {old.get('as_of')} 的核验余额。"
                    f"{(' ' + note) if note else ''}"
                )[:400]
                changed += 1
                continue
            login_miss = (
                status == "未登录"
                or r.get("login_required") is True
                or "需要登录" in note
                or "未登录" in note
            )
            if (wrong or login_miss) and old.get("status") == "已核验" and is_numeric(old.get("value")):
                if wrong:
                    item["capture_window"] = "wrong"
                    item["live_source_reason"] = (
                        f"本轮采集未打开用量页（capture-wrong-window），保留 {old.get('as_of')} 的核验余额。"
                        f"{(' ' + note) if note else ''}"
                    )[:400]
                else:
                    item["live_source_reason"] = (
                        f"本轮网页需要登录，保留 {old.get('as_of')} 的核验余额。"
                        f"{(' ' + note) if note else ''}"
                    )[:400]
                reconcile_windows_with_balance(item)
                changed += 1
                continue
            # 降级前把上次核验到的数字留底。登录态过期就把余额抹成 null，
            # 等于把「上次核实到多少」这条事实一起删了——页面只剩一个「—」，
            # 既不能用来判断还剩多少，也说不清是什么时候核实的。
            # 诚实不等于失忆：当前状态照实写「未核验」，历史值单独放。
            if old.get("status") == "已核验" and is_numeric(old.get("value")):
                item["last_known_balance"] = {
                    "status": "历史记录",
                    "value": old.get("value"),
                    "unit": old.get("unit"),
                    "as_of": old.get("as_of"),
                    "note": f"上次核验值；本次采集未读到（{r.get('note') or '无说明'}）"[:400],
                }
            item["balance"] = {
                "status": status,
                "value": None,
                "unit": old.get("unit"),
                "as_of": ts,
                "note": (r.get("note") or "本次采集未读到可核验余额")[:400],
            }
            item["verification_checked_at"] = ts
            if wrong:
                item["capture_window"] = "wrong"
        changed += 1
    if changed:
        if BILLING.exists():
            backup = BILLING.with_name(f"billing.json.bak-{datetime.now():%Y%m%d-%H%M%S}")
            shutil.copy2(BILLING, backup)
            backup_name = backup.name
        else:
            backup_name = "（新建，无需备份）"
        billing["verified_at"] = ts
        BILLING.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(BILLING, billing)
        print(f"[writeback] updated {changed} items, backup {backup_name}")
    return changed


LOGIN_RE = re.compile(
    r"(登录\s*/\s*注册|请先登录|登录后|立即登录|点击登录|扫码登录|未登录|Sign in to continue|Log in to continue|Continue with Google|Having trouble signing in|Welcome to Antigravity)",
    re.I,
)


# ---------------------------------------------------------------- cleanup
# 一轮采集的产物里，真正长期有用的是 .txt（证据文本）和 run-complete.json；
# 截图（占 94% 体积）、ego/llm 日志都是排查用的临时物。
# 原来没有任何清理，93 轮已经堆了 206MB。按时效分三档删：
#   - 本轮自己的截图：非证据轮直接删（它本来也没截，双保险）
#   - 48 小时前的截图：删（要看就趁热看）
#   - 整轮目录：小时/慢变档留 7 天（一天 24 轮，每轮 0.25MB），
#     每日档留 90 天——它是唯一带桌面 App 证据、能被 reparse_weekly_usage
#     重读的轮次，留短了等于把历史用量的原始证据丢了。
KEEP_PNG_HOURS = 48
KEEP_RUN_DAYS = {"daily": 90, "slow": 7, "hourly": 7}
DEFAULT_KEEP_RUN_DAYS = 90  # 老标记没有 tier，按每日档保守保留


def prune_scratch(outdir: Path | None = None, tier: str = "daily") -> dict:
    """清理 scratch/collect 下的临时产物。返回删了多少，方便写日志。"""
    now = time.time()
    stats = {"png": 0, "png_mb": 0.0, "runs": 0, "run_mb": 0.0}
    if not SCRATCH.is_dir():
        return stats

    def rm_png(path: Path) -> None:
        try:
            size = path.stat().st_size
            path.unlink()
            stats["png"] += 1
            stats["png_mb"] += size / 1e6
        except OSError:
            pass

    # 1) 本轮（非证据轮）的截图：采集完就没用了，不留
    if outdir and tier not in DEFAULT_SHOT_TIERS and outdir.is_dir():
        for png in outdir.rglob("*.png"):
            rm_png(png)

    for d in sorted(SCRATCH.iterdir()):
        # _reparse 这类下划线目录是工具产物，不是某一轮，别按轮次规则删
        if not d.is_dir() or d.name.startswith("_"):
            continue
        try:
            age_s = now - d.stat().st_mtime
        except OSError:
            continue
        marker = {}
        try:
            marker = json.loads((d / "run-complete.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
        tier = str(marker.get("tier") or "daily")
        keep_days = KEEP_RUN_DAYS.get(tier, DEFAULT_KEEP_RUN_DAYS)
        if age_s > keep_days * 86400:
            size = sum(p.stat().st_size for p in d.rglob("*") if p.is_file())
            try:
                shutil.rmtree(d)
                stats["runs"] += 1
                stats["run_mb"] += size / 1e6
            except OSError:
                pass
            continue
        for png in d.rglob("*.png"):
            try:
                if now - png.stat().st_mtime > KEEP_PNG_HOURS * 3600:
                    rm_png(png)
            except OSError:
                pass

    if stats["png"] or stats["runs"]:
        print(
            f"[prune] 删截图 {stats['png']} 张（{stats['png_mb']:.1f}MB）、"
            f"过期轮次 {stats['runs']} 个（{stats['run_mb']:.1f}MB）"
        )
    return stats


def run_is_complete(tier: str, captures, configured_total: int, attempted: int) -> bool:
    """这一轮算不算「当天那份完整采集」。

    只有每日档才算。小时/慢变档本来就是部分通道，哪怕它恰好试遍了所选账户，
    也不能让 server 的 last_complete 和每天的补跑守门以为「今天已经做完了」。
    """
    return (
        tier == "daily"
        and bool(captures)
        and configured_total > 0
        and attempted >= configured_total
    )


def notify(title: str, body: str) -> None:
    """macOS 通知中心。launchd 里跑也能弹（走 osascript）。"""
    script = (
        "display notification "
        + json.dumps(body, ensure_ascii=False)
        + " with title "
        + json.dumps(title, ensure_ascii=False)
        + ' sound name "Glass"'
    )
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=20)
    except Exception as err:  # 通知失败不影响采集
        print(f"[notify] 发送失败：{err}")


def detect_logins(accounts, outdir: Path, captures) -> list[tuple[dict, str | None]]:
    """找出本轮需要登录的账户：网页看 manifest，桌面看 AX 树。"""
    by_id = {a["id"]: a for k in CHANNELS for a in accounts.get(k, [])}
    found, seen = [], set()
    manifest = outdir / "_manifest.jsonl"
    if manifest.exists():
        for line in manifest.read_text().splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            aid = e.get("id")
            if aid in by_id and e.get("login_required") and aid not in seen:
                found.append((by_id[aid], e.get("url") or by_id[aid].get("url")))
                seen.add(aid)
    for a in accounts.get("desktop", []):
        f = outdir / f"{a['id']}.txt"
        if a["id"] in seen or not f.exists():
            continue
        if LOGIN_RE.search(f.read_text(errors="replace")):
            found.append((a, None))
            seen.add(a["id"])
    return found


def request_login(logins, outdir: Path) -> None:
    """把需要登录的页面打开并交给用户，同时发系统通知。"""
    web = [(a, u) for a, u in logins if u]
    desktop = [a for a, u in logins if not u]
    if web:
        if web_driver() == "chrome":
            # 和采集用同一个配置目录，所以这里登录完，下一轮直接就带着登录态。
            opened = WEBDRIVE.open_login([u for _, u in web])
            print(f"[login] 已打开 {len(web) if opened else 0} 个登录页（chrome）")
        else:
            payload = [{"id": a["id"], "name": a.get("name", a["id"]), "url": u} for a, u in web]
            try:
                template = (COLLECTOR / "login_flow.mjs").read_text()
                script = template.replace("__LOGINS__", json.dumps(payload, ensure_ascii=False))
                proc = run([EGO, "nodejs"], input=script, timeout=300)
                (outdir / "_login.stdout.log").write_text(proc.stdout)
                (outdir / "_login.stderr.log").write_text(proc.stderr)
                print(f"[login] 已打开 {len(payload)} 个登录页（ego exit={proc.returncode}）")
            except Exception as err:
                print(f"[login] ego 交接失败：{err}")
    for a in desktop:
        app = a.get("app", a["name"])
        subprocess.run(["open", "-a", app], capture_output=True, timeout=30, env=child_env())
    if web and web_driver() == "ego":
        subprocess.run(["open", "-a", "ego lite"], capture_output=True, timeout=30, env=child_env())
    (outdir / "login-required.json").write_text(
        json.dumps([a["id"] for a, _ in logins], ensure_ascii=False)
    )
    names = "、".join(a.get("name", a["id"]) for a, _ in logins)
    notify("额度采集：需要登录", f"{names} 需要登录，窗口已打开，登录后下次采集会自动读到。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--skip-web", action="store_true")
    ap.add_argument("--skip-desktop", action="store_true")
    ap.add_argument("--skip-cli", action="store_true")
    ap.add_argument("--extract-only", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--rules-only", action="store_true", help="只用规则，不调用模型兜底")
    ap.add_argument("--no-learn", action="store_true", help="兜底成功后不固化自学习规则")
    ap.add_argument(
        "--channels",
        help="只跑这些通道，逗号分隔：web,desktop,cli,subscriptions,bills。"
             "缺省全跑（小时级用 web,cli，慢变用 bills,subscriptions）",
    )
    ap.add_argument(
        "--tier",
        default="daily",
        choices=("daily", "slow", "hourly"),
        help="这一轮的档位，写进 run-complete.json，供补跑守门按档判定",
    )
    ap.add_argument("--no-shot", action="store_true", help="不截图（小时级轮次用，省 94% 磁盘）")
    ap.add_argument("--web-driver", choices=WEB_DRIVERS,
                    help="网页通道用哪个驱动；不给就读配置，配置里没写默认 chrome")
    ap.add_argument(
        "--no-login-prompt",
        action="store_true",
        help="需要登录时只记日志，不弹通知、不把页面推到前台（小时级用，免得一小时一次打扰）",
    )
    ap.add_argument("--no-prune", action="store_true", help="跑完不清理 scratch/collect 的临时产物")
    ap.add_argument("--run-dir")
    ap.add_argument(
        "--login-only",
        action="store_true",
        help="只打开需要登录的页面并交给用户，不采集、不写账本（新手导引用）",
    )
    ap.add_argument(
        "--ignore-lock",
        action="store_true",
        help="无视并发锁强行跑（只在确认没有别的采集在跑时用）",
    )
    args = ap.parse_args()
    if getattr(args, "web_driver", None):
        os.environ["TOKENBOOK_WEB_DRIVER"] = args.web_driver

    # 旧版本把 accounts.json 放在仓库 tools/collector/ 下：先搬到数据目录，
    # 否则这一轮读到的还是代码目录里那份，永远搬不完。
    for line in migrate_local_data():
        print(f"[moved] {line}")

    # 抢锁放在所有采集动作之前：两轮重叠的伤害是「账本被旧快照回滚」，
    # 必须在读写账本前就拦住，不能等到 writeback 才发现。
    lock_fh = None
    if not args.ignore_lock:
        lock_fh = try_lock()
        if lock_fh is None:
            print(f"[skip] 已有采集在跑（{lock_holder()}），本次退出，不动账本")
            return 0

    only = {x.strip() for x in args.only.split(",") if x.strip()} if args.only else None
    all_accounts = load_accounts()
    accounts = select(all_accounts, only)
    if not only:
        # enabled=false 的账户默认跳过（用户明确暂不需要），--only 可强制跑
        for key in CHANNELS:
            accounts[key] = [a for a in accounts.get(key, []) if a.get("enabled", True)]

    # 通道选择：--channels 是新的细粒度开关，--skip-* 保留兼容。
    # 小时级只跑 web,cli；账单/订阅这种「只有买东西才变」的放到慢档。
    raw_channels = [c.strip() for c in (args.channels or "").split(",") if c.strip()]
    unknown = [c for c in raw_channels if c not in ALL_CHANNELS]
    if unknown:
        print(f"[skip] 未知通道：{', '.join(unknown)}（可选：{','.join(ALL_CHANNELS)}）", file=sys.stderr)
        return 2
    selected_channels = set(raw_channels) if raw_channels else set(ALL_CHANNELS)
    if args.skip_web:
        selected_channels -= {"web", "subscriptions", "bills"}
    if args.skip_desktop:
        selected_channels.discard("desktop")
    if args.skip_cli:
        selected_channels.discard("cli")
    want_web = "web" in selected_channels
    want_desktop = "desktop" in selected_channels
    want_cli = "cli" in selected_channels
    want_subs = "subscriptions" in selected_channels
    want_bills = "bills" in selected_channels
    # 没选的通道要在这里清空，而不只是不采集：不然后面的登录检测、
    # 订阅页/账单页读取还会去找本轮根本没生成的证据文件。
    for key, on in (("web", want_web), ("desktop", want_desktop), ("cli", want_cli),
                    ("subscriptions", want_subs), ("bills", want_bills)):
        if not on:
            accounts[key] = []

    if args.login_only:
        # 只把登录页推给用户：不采集、不碰账本、不抢锁以外的资源。
        # 新手导引里「打开登录页」按的就是这条，和定时任务用的是同一段交接代码。
        outdir = Path(args.run_dir) if args.run_dir else SCRATCH / datetime.now().strftime("%Y%m%d-%H%M%S")
        outdir.mkdir(parents=True, exist_ok=True)
        entries, seen, cli_only = [], set(), []
        for key in ("web", "bills", "subscriptions"):
            for a in accounts.get(key, []):
                url = a.get("url") or ""
                if a["id"] in seen or not url:
                    continue
                entries.append((a, url))
                seen.add(a["id"])
        for a in accounts.get("desktop", []):
            if a["id"] not in seen:
                entries.append((a, None))
                seen.add(a["id"])
        for a in accounts.get("cli", []):
            if a["id"] not in seen:
                cli_only.append(a)
        print(json.dumps(
            {"opened": sorted(seen), "cli": [a.get("binary") or a["id"] for a in cli_only]},
            ensure_ascii=False,
        ))
        if entries:
            request_login(entries, outdir)
        if lock_fh is not None:
            try:
                lock_fh.close()
            except OSError:
                pass
        return 0
    shots = not args.no_shot and args.tier in DEFAULT_SHOT_TIERS

    # 「完整一轮」的分母：不看 --only、不看 --skip-*，只数真正该采的启用账户。
    # 用它判 complete，免得一次 `--only workbuddy` 冒烟就被当成做完了当天例行。
    configured_total = sum(
        1 for key in CHANNELS for a in all_accounts.get(key, []) if a.get("enabled", True)
    )
    if args.run_dir:
        outdir = Path(args.run_dir)
    else:
        outdir = SCRATCH / datetime.now().strftime("%Y%m%d-%H%M%S")
    outdir.mkdir(parents=True, exist_ok=True)

    initial_app_states: dict[str, str] = {}
    if not args.extract_only:
        tracked_apps: list[str] = []
        if want_web and accounts.get("web"):
            tracked_apps.append(EGO_APP_NAME)
        if want_desktop:
            for a in accounts.get("desktop", []):
                tracked_apps.append(a.get("app", a["name"]))
        if tracked_apps:
            initial_app_states = snapshot_app_states(tracked_apps)

    logins: list[tuple[dict, str | None]] = []
    try:
        captures = {}
        if not args.extract_only:
            if want_web:
                captures["web"] = capture_web(accounts.get("web", []), outdir, shots)
            if want_desktop:
                captures["desktop"] = capture_desktop(accounts.get("desktop", []), outdir, shots)
            if want_cli:
                captures["cli"] = capture_cli(accounts.get("cli", []), outdir)
            # 订阅页单独一轮：它回答「什么时候扣钱/什么时候到期」，
            # 和额度页不是同一件事，也不能因为额度页规则命中就跳过。
            if want_subs:
                captures["subscriptions"] = capture_web(
                    accounts["subscriptions"], outdir / "subscriptions", shots
                )
            # 账单页回答的是「到底哪个月付了多少钱」——月费趋势只能靠它，
            # 靠套餐卡标价反推会把「昨天才升级的 700」摊到升级之前的历史里。
            if want_bills:
                captures["bills"] = capture_web(accounts["bills"], outdir / "bills", shots)
            (outdir / "capture-summary.json").write_text(json.dumps(captures, ensure_ascii=False, indent=2))

        logins = detect_logins(accounts, outdir, captures) if captures else []
        login_ids = {a["id"] for a, _ in logins}
        if login_ids:
            print(f"[login] 需要登录：{', '.join(sorted(login_ids))}")

        # 规则很便宜，extract-only 时也跑一遍，方便用旧证据重放
        rule_results, unresolved = rule_extract(accounts, outdir, login_ids)

        llm_results = []
        run_llm = (not args.no_llm) and (not args.rules_only) and (args.extract_only or bool(unresolved))
        if run_llm:
            subset = {k: [a for a in unresolved if a in accounts.get(k, [])] for k in CHANNELS}
            if any(subset.values()):
                try:
                    llm_results = agent_extract(subset, outdir)
                    print(f"[llm] 兜底 agent 返回 {len(llm_results)} 条")
                    if not args.no_learn:
                        learn_from_agent(accounts, llm_results, outdir)
                except Exception as err:
                    print(f"[llm] 兜底失败：{err}")
                    llm_results = []
        for a in unresolved:
            if not any(r.get("id") == a["id"] for r in llm_results):
                crow = capture_row_for(a["id"], captures)
                reached = None if not crow else crow.get("reached_expect")
                miss = {
                    "id": a["id"],
                    "status": "未核验",
                    "value": None,
                    "unit": None,
                    "as_of": None,
                    "note": miss_note(a, captures, bool(args.rules_only or args.no_llm)),
                    "source": "rule-miss",
                }
                if reached is False:
                    miss["capture_window"] = "wrong"
                    miss["reached_expect"] = False
                    miss["note"] = ((miss["note"] or "") + " capture-wrong-window").strip()[:400]
                # 这一档不做模型兜底（小时/慢变档）：规则没命中就保留上次核验值，
                # 不能因为一小时一条规则没认出页面，就把早上 13:00 读到的数打回「未核验」。
                # 每晚那一轮会用兜底重读，真变了也会在那时纠正。
                if args.rules_only or args.no_llm:
                    miss["keep_previous"] = True
                llm_results.append(miss)

        # 登录态过期的账户会被 rule_extract 跳过，也不进 unresolved——两条路径都不产出
        # 这一行。结果是账本永远停在上一轮的「未核验」，面板只能说「余额没读到」，
        # 没人知道其实只是会话过期要重新登录。这里补一条「未登录」，让状态和原因对得上。
        for aid in sorted(login_ids):
            if any(r.get("id") == aid for r in llm_results):
                continue
            acct = next((a for k in CHANNELS for a in accounts.get(k, []) if a["id"] == aid), None)
            llm_results.append({
                "id": aid,
                "status": "未登录",
                "value": None,
                "unit": None,
                "as_of": None,
                "note": "采集时页面弹出登录框（会话已过期）；登录后下一轮自动恢复",
                "name": (acct or {}).get("name"),
            })

        # 兜底 agent 如果报告「需要登录」，也走登录交接
        for r in llm_results:
            note = r.get("note") or ""
            if r.get("status") == "未核验" and "登录" in note and r.get("id") not in login_ids:
                a = next(
                    (x for k in CHANNELS for x in accounts.get(k, []) if x["id"] == r.get("id")),
                    None,
                )
                if a:
                    logins.append((a, a.get("url")))
                    login_ids.add(a["id"])
                    print(f"[login] 兜底报告需要登录：{a['id']}")

        # 标注来源再合并：规则抽取和模型兜底读到的数字，可信度不一样，
        # 落库时的说明必须能区分。否则兜底结果会被写成「规则抽取」，
        # 看起来比实际更硬——09:00 那轮的 openrouter 就是这样被标高了一档。
        for r in rule_results:
            r.setdefault("source", "rule")
        for r in llm_results:
            r.setdefault("source", "agent")

        results = rule_results + llm_results
        # 订阅页的结果并进来：同一个 id 已经有余额结果时只补订阅字段，
        # 不能整条替换——那会把刚读到的余额一起丢掉。
        if accounts.get("subscriptions"):
            for sr in read_subscription_pages(
                accounts["subscriptions"], outdir / "subscriptions", now_iso()
            ):
                hit = next(
                    (r for r in results if r.get("id") == sr["id"] and not r.get("subscription_only")),
                    None,
                )
                if hit is None:
                    results.append(sr)
                    continue
                # 订阅页的日期优先于额度页上的「每周限额重置」——后者是额度口径，
                # 混在 renewal 里会让人以为会员那天到期。
                hit["renewal"] = sr["renewal"]
                if isinstance(sr.get("auto_renew"), bool):
                    hit["auto_renew"] = sr["auto_renew"]
                hit["subscription_checked_at"] = now_iso()
        if accounts.get("bills"):
            for br in read_bill_pages(accounts["bills"], outdir / "bills", now_iso()):
                hit = next((r for r in results if r.get("id") == br["id"] and not r.get("payments_only")), None)
                if hit is None:
                    results.append(br)
                    continue
                hit["payments"] = br["payments"]
        (outdir / "extracted.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
        if not args.extract_only:
            writeback(results, accounts)
            if logins and not args.no_login_prompt:
                request_login(logins, outdir)
            # 明确的「这一轮真的落库了」标记。目录名只说明开始时间，
            # capture-summary.json 在抽取之前就写好了——两者都不能当完成证据。
            # run_daily.sh 的补跑守门只认这个文件，而且只认 complete=true：
            # 只采到两三个账户的残缺轮次不该顶掉一整天的例行采集。
            attempted = sum(len(v or []) for v in captures.values()) if captures else 0
            # 规则结果不带 status：读到了数字本身就是「已核验」。
            # 只数 status == 已核验 会把 14 个规则命中的账户算成未核验，
            # 标记文件里就成了「verified 2 / unverified 14」——数字反着说。
            def _verified(r):
                st = r.get("status")
                return st == "已核验" if st else is_numeric(r.get("value"))

            verified = sum(1 for r in results if _verified(r))
            (outdir / "run-complete.json").write_text(
                json.dumps(
                    {
                        "finished_at": now_iso(),
                        "accounts": len(results),
                        "verified": verified,
                        "unverified": len(results) - verified,
                        "attempted": attempted,
                        "configured": configured_total,
                        # 这一轮跑了哪些通道、属于哪一档。补跑守门按档算间隔：
                        # 小时轮不要求 complete（它本来只跑一部分账户），
                        # 每日轮仍然要求 complete，免得残缺轮顶掉当天例行。
                        "channels": sorted(captures.keys()) if captures else [],
                        "tier": args.tier,
                        "shots": shots,
                        # 「完整一轮」只属于每日档：小时/慢变档本来只跑一部分通道，
                        # 就算它恰好试遍了所选账户，也不能当成「当天例行已做完」——
                        # server 的 last_complete 和每天的补跑守门都只认这个字段。
                        "complete": run_is_complete(args.tier, captures, configured_total, attempted),
                        # 只跑了一部分账户时留个证据：界面上「1/15」和「16/16」摆在一起
                        # 会很矛盾，得能说出这轮是 `--only workbuddy` 的冒烟，还是真断在半路。
                        "only": sorted(only) if only else None,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            # 落库和标记都写完了，这一轮的临时产物就地清掉：
            # 非证据轮删本轮截图，48 小时前的截图、7 天前的整轮目录一起收。
            if not args.no_prune:
                prune_scratch(outdir, args.tier)
    finally:
        if initial_app_states:
            keep_apps: set[str] = set()
            for a, url in logins:
                if url and str(url).startswith(("http://", "https://")):
                    keep_apps.add(EGO_APP_NAME)
                else:
                    keep_apps.add(a.get("app", a["name"]))
            restore_app_states(initial_app_states, keep_apps=keep_apps)
        if lock_fh is not None:
            lock_fh.close()  # 显式放锁，不等进程退出

    print(f"[done] evidence: {outdir}")


if __name__ == "__main__":
    sys.exit(main())

// 网页额度采集器（模板）
// 由 collect.py 填入 ACCOUNTS / OUTDIR 后通过 `ego-browser nodejs` 执行。
// 输出：<OUTDIR>/<id>.txt（页面快照）、<OUTDIR>/<id>.png（截图）、<OUTDIR>/_manifest.jsonl
const ACCOUNTS = __ACCOUNTS__;
const OUTDIR = "__OUTDIR__";
// 截图只在证据轮开。小时级轮次不截图：一轮 5MB 里 4.7MB 是 png，
// 而排查「为什么读到 0」时看的是 .txt 里的数字，不是图。
const SHOTS = __SHOTS__;

const fs = await import("node:fs/promises");
const task = await taskSpace("model-management 额度采集");
const manifest = [];

const hostOf = (u) => {
  try { return new URL(u).hostname.replace(/^www\./, ""); } catch (err) { return ""; }
};
const expectedHosts = (target) => {
  const h = hostOf(target);
  const aliases = {
    "chatgpt.com": ["chatgpt.com", "openai.com"],
    "grok.com": ["grok.com", "x.ai"],
  };
  return aliases[h] || (h ? [h] : []);
};
const hostOk = (actual, target) => {
  const a = hostOf(actual);
  if (!a) return false;
  const expected = expectedHosts(target);
  return expected.some((e) => a === e || a.endsWith("." + e));
};

for (const account of ACCOUNTS) {
  const startedAt = new Date().toISOString();
  // 每个账户开新页。task.page(label) 只引用已有页；共用 p1 时，若上次
  // 「model-management 额度采集」空间还停在 grok.com，ChatGPT 的 goto 可能
  // 没换走，就会把 Grok 仪表盘写进 openai-pending。
  const page = await task.newPage();
  try {
    await page.goto(account.url, { waitUntil: "domcontentloaded" }).catch(async (err) => {
      // 有些站点会一直加载不完成，退回简单导航
      await page.goto(account.url);
    });
    await page.waitForTimeout(account.waitMs ?? 2500);

    // 有些站点的余额要等接口回来才渲染：Fish Audio 先显示「剩余—积分」，
    // 数字到了才变成「剩余1,000积分」。给了 waitFor 就轮询页面文字，
    // 最多等到 waitTimeout；等不到也照常往下走，只是日志里记一笔。
    if (account.waitFor) {
      const readyRe = new RegExp(account.waitFor, "i");
      const deadline = Date.now() + (account.waitTimeout ?? 12000);
      let matched = false;
      while (Date.now() < deadline) {
        const txt = String(await page.evaluate(() => (document.body ? document.body.innerText : "")).catch(() => ""));
        if (readyRe.test(txt)) { matched = true; break; }
        await page.waitForTimeout(600);
      }
      console.log(JSON.stringify({ id: account.id, waitFor: account.waitFor, matched }));
    }

    for (const label of account.clicks || []) {
      const ok = await page.evaluate((t) => {
        const all = [...document.querySelectorAll("a,button,[role=button],li,span,div")];
        const hit = all.find((e) => (e.textContent || "").trim() === t && e.offsetParent !== null);
        if (hit) { hit.click(); return true; }
        return false;
      }, label);
      console.log(JSON.stringify({ id: account.id, click: label, ok }));
      await page.waitForTimeout(1800);
    }

    // Cloudflare 的 __cf_bm 只有 30 分钟寿命：闲置一阵后第一跳常被挑战、
    // 被打到 sign-in 上，而登录态其实没丢。这种情况重进原地址就能回来，
    // 不要直接判「需要登录」。
    //
    // 一天的第一次采集（09:00）恰好就是「闲置一整夜后的第一跳」，所以给三次机会、
    // 间隔递增。只重试一次不够：那天早上有 4 个账户因首跳被挑战而误判成未登录。
    const LOGIN_HOST_RE = /^(auth\.openai\.com|accounts\.x\.ai|login\.x\.com|login\.openai\.com)$/i;
    const LOGIN_URL_RE = /\/(login|signin|sign-in|log-in|auth|unified-login)(\b|\/|\?)/i;
    const isLoginUrl = (u) => {
      if (LOGIN_URL_RE.test(u)) return true;
      try { return LOGIN_HOST_RE.test(new URL(u).hostname); } catch (err) { return false; }
    };
    let currentUrl = await page.url();
    for (const waitMs of [3000, 8000, 15000]) {
      if (!isLoginUrl(currentUrl)) break;
      await page.waitForTimeout(waitMs);
      currentUrl = await page.url();
      if (!isLoginUrl(currentUrl)) break;
      try {
        await page.goto(account.url, { waitUntil: "domcontentloaded" });
      } catch (err) {
        await page.goto(account.url).catch(() => {});
      }
      await page.waitForTimeout(account.waitMs ?? 2500);
      currentUrl = await page.url();
      console.log(JSON.stringify({ id: account.id, retried: true, url: currentUrl }));
    }

    // 账单页：快照文本里表格边界靠缩进，翻页还会互相覆盖；直接在 DOM 里取
    // 「一行一个数组」，金额、币种、日期、订单号各归各位，写账本时才不会串行。
    // WorkBuddy 这种一页 10 条、共 21 条的，要连翻到底才能拿到完整付款历史。
    let billRows = null;
    if (account.bills) {
      // 「购买记录」是 tab，点了才会渲染表格；留一点时间等它出来。
      if (account.billsWait) await page.waitForTimeout(account.billsWait);
      billRows = [];
      const pageCount = Math.max(1, Number(account.pages) || 1);
      for (let p = 1; p <= pageCount; p++) {
        const rows = await page.evaluate((sel) => {
          const out = [];
          const tables = [...document.querySelectorAll(sel || "table")];
          for (const t of tables) {
            for (const tr of t.querySelectorAll("tr")) {
              const cells = [...tr.querySelectorAll("th,td")].map((c) => (c.innerText || "").trim());
              if (cells.length) out.push(cells);
            }
          }
          return out;
        }, account.table || "table").catch(() => []);
        billRows.push(...rows);
        console.log(JSON.stringify({ id: account.id, bill_page: p, rows: rows.length }));
        if (p >= pageCount) break;
        const ok = await page.evaluate((n) => {
          const lis = [...document.querySelectorAll("li,a,button")]
            .filter((e) => e.offsetParent !== null && (e.textContent || "").trim() === String(n));
          if (lis.length) { lis[0].click(); return true; }
          return false;
        }, p + 1).catch(() => false);
        if (!ok) break;
        await page.waitForTimeout(2200);
      }
      await fs.writeFile(`${OUTDIR}/${account.id}.rows.json`, JSON.stringify(billRows, null, 1));
    }

    const snap = await page.snapshot({ scope: "full_page" });
    const url = await page.url();
    const title = await page.title().catch(() => "");
    const body = String(snap);
    const wrongHost = !isLoginUrl(url) && !hostOk(url, account.url);
    if (wrongHost) {
      console.log(JSON.stringify({ id: account.id, wrong_host: true, expected: account.url, url }));
    }
    // 登录页识别：URL 直接是登录路由，就是登录页——这条不受 hint 影响。
    // hint 只用来判断「页面里那段文字是不是账余额」，不能拿来否决登录判定。
    const lower = body.toLowerCase();
    const hints = (account.hint || []).map((h) => String(h).toLowerCase());
    const hasHint = hints.length === 0 ? true : hints.some((h) => lower.includes(h));
    // 强信号：页面明确要求登录（弹登录框、写着「登录以继续」、URL 带 auth_required）。
    // 这类不能被 hint 否决——中转站掉登录时会退回官网首页，首页价目表里全是 "$"，
    // 一问 hint 就命中，于是「要登录」被判成「登录了但读不到余额」，面板上只能说
    // 「余额没读到」，没人知道其实是要重新登录。
    const strongLoginRe = /(登录以继续|登录后继续|请先登录|立即登录|扫码登录|sign in to continue|log in to continue|dashboard_auth_required|auth_required|dialog\s+"[^"]*登录)/i;
    // 弱信号：导航/页脚里常年挂着「登录 / 注册」，登录态下也在，必须配合 hint 一起看。
    const weakLoginRe = /(登录\s*\/\s*注册|登录后|点击登录)/i;
    const loginUrl = isLoginUrl(url);
    const strongLogin = strongLoginRe.test(body);
    const loginRequired = loginUrl || strongLogin || (!hasHint && weakLoginRe.test(body));
    if (loginRequired) {
      console.log(JSON.stringify({ id: account.id, login_required: true, url, via: loginUrl ? "url" : strongLogin ? "strong" : "weak" }));
    }
    // 有些产品的订阅起止和积分分桶只在登录态接口里给，页面只渲染一个总额
    // （LibTV：页面 10,311，接口才给出「套餐剩 355 + 模型卡剩 9,956」和 2026-11-01→2027-11-08）。
    // 在已登录页面上直接 fetch，凭据用页面自己的 cookie，不落盘、不进日志。
    let apiBody = null;
    if (account.api && account.api.url) {
      try {
        apiBody = await page.evaluate(async (cfg) => {
          const headers = {};
          const auth = cfg.auth || {};
          if (auth.header && auth.fromCookie) {
            const m = document.cookie.match(new RegExp("(?:^|; )" + auth.fromCookie + "=([^;]*)"));
            if (m) headers[auth.header] = decodeURIComponent(m[1]);
          }
          const r = await fetch(cfg.url, { headers, credentials: "include" });
          return await r.text();
        }, account.api);
      } catch (err) {
        apiBody = `ERROR ${String(err && err.message ? err.message : err)}`;
      }
    }
    const apiNote = apiBody && !String(apiBody).startsWith("ERROR") && String(apiBody).length < 400000
      ? `\nAPI-RESPONSE: ${apiBody}\n`
      : apiBody ? `\nAPI-RESPONSE: ${String(apiBody).slice(0, 300)}\n` : "";
    await fs.writeFile(`${OUTDIR}/${account.id}.txt`, `URL: ${url}\nTITLE: ${title}\n\n${body}${apiNote}`);
    let screenshot = null;
    if (SHOTS) {
      try {
        screenshot = await page.screenshot({ path: `${OUTDIR}/${account.id}.png` });
      } catch (err) {
        screenshot = `ERROR: ${String(err)}`;
      }
    }
    if (wrongHost) {
      manifest.push({
        id: account.id, ok: false, url, title, chars: body.length, screenshot,
        login_required: loginRequired, startedAt,
        error: `打开 ${account.url} 后停在了另一个站点：${url}`,
      });
    } else {
      manifest.push({ id: account.id, ok: true, url, title, chars: body.length, screenshot, login_required: loginRequired, startedAt });
    }
  } catch (err) {
    manifest.push({ id: account.id, ok: false, url: account.url, error: String(err && err.message ? err.message : err), startedAt });
  }
  console.log(JSON.stringify(manifest[manifest.length - 1]));
  await page.close().catch(() => {});
}

await fs.writeFile(`${OUTDIR}/_manifest.jsonl`, manifest.map((m) => JSON.stringify(m)).join("\n") + "\n");
await task.finish({ keep: false }).catch(() => {});

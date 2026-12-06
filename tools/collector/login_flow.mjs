// 登录交接：把需要登录的页面在一个专用空间里打开，然后交给用户操作。
// 由 collect.py 填入 LOGINS 后通过 `ego-browser nodejs` 执行。
const LOGINS = __LOGINS__; // [{id, name, url}]

const SPACE_NAME = "model-management 登录";

const spaces = await listTaskSpaces();
const entry = spaces.find((s) => s.name === SPACE_NAME);
let task;
if (!entry) {
  task = await taskSpace(SPACE_NAME);
} else if (entry.ownership === "user" || entry.ownership === "agentDelegatedToUser") {
  task = await takeOverTaskSpace(entry.id);
} else {
  task = await taskSpace(entry.id);
}

for (let i = 0; i < LOGINS.length; i++) {
  const page = await task.page(`p${i + 1}`);
  try {
    await page.goto(LOGINS[i].url, { waitUntil: "domcontentloaded" });
  } catch (err) {
    await page.goto(LOGINS[i].url).catch(() => {});
  }
}

await task.handOff();
console.log(JSON.stringify({ taskSpaceId: task.spaceId, opened: LOGINS.map((l) => l.id) }));

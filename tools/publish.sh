#!/bin/bash
# publish.sh — 把开发版当前状态发布到公开仓库（AxsPlayer/tokenbook）
#
# 为什么需要它：
#   开发库（origin → tokenbook-dev，私有）可以随时自动提交、随便试验；
#   公开库（public → tokenbook）只该在「这一版能拿出去」时更新一次。
#   两边历史不同步：公开库每次发布是一个快照提交，不带开发过程的提交。
#   代价是这个仓库接不了外部 PR（历史对不上），改动只能手工搬回来。
#
# 用法：
#   bash tools/publish.sh 0.1.1                     # 改版本号、提交、发布
#   bash tools/publish.sh 0.1.1 --dry-run           # 只检查，不写不推
#   bash tools/publish.sh 0.1.1 --fresh-history     # 丢掉公开库旧历史，重开一个根提交
#
# --fresh-history 用在哪：旧快照里如果漏了不该公开的东西，光靠新提交「盖住」没用，
# 历史里那条还在。这时重建一个根提交再强推，旧提交才会从公开库消失；
# 代价是公开库的提交历史从这里重新开始（tag 也要跟着重打）。
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

VER=""
DRY=0
FRESH=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --fresh-history) FRESH=1 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) VER="$arg" ;;
  esac
done

if [ -z "$VER" ]; then
  echo "用法：bash tools/publish.sh <版本号> [--dry-run]"
  exit 1
fi
case "$VER" in
  [0-9]*.[0-9]*) ;;
  *) echo "版本号要像 0.1.1 这样"; exit 1 ;;
esac

# ---- 前置检查：一条不满足就不发 ----
if [ -n "$(git status --porcelain)" ]; then
  echo "工作区不干净。发布要是干净的快照，先把改动提交掉："
  git status --short
  exit 1
fi
BR="$(git rev-parse --abbrev-ref HEAD)"
if [ "$BR" != "main" ]; then
  echo "当前在 $BR 上。发布只从 main 走，避免把试验分支当正式版。"
  exit 1
fi
if ! git remote get-url public >/dev/null 2>&1; then
  echo "没有 public 远程。先加："
  echo "  git remote add public https://github.com/AxsPlayer/tokenbook.git"
  exit 1
fi

# ---- 敏感串自检：本机路径、外接盘、疑似真实交易号 ----
# 允许的：example.* 示例账本、/Users/YOU 这类安装模板占位符、
#         以及占位单号（长串 0，一眼是假的）。只拦看起来真的东西。
HITS="$(git grep -nE '/Users/[A-Za-z0-9._-]+|/Volumes/[A-Za-z0-9._-]+|20[0-9]{19,}' -- . 2>/dev/null \
  | grep -viE 'example|示例|placeholder|/Users/YOU|/Users/xxx|/PATH/TO|0000000000' || true)"
if [ -n "$HITS" ]; then
  echo "发现疑似本机路径或真实单号，中止发布："
  printf '%s\n' "$HITS" | head -8
  echo "确认是示例就把它改写成 example 前缀；确属误报再手动处理。"
  exit 1
fi

echo "== 发布 v$VER =="
echo "  开发分支：main @ $(git rev-parse --short HEAD)"
echo "  公开仓库：$(git remote get-url public)"

if [ "$DRY" = "1" ]; then
  echo "  [dry-run] 只检查，不写文件、不推送"
  echo "  [dry-run] 公开库当前：$(git ls-remote --heads public main | awk '{print substr($1,1,7)}' || echo '空')"
  exit 0
fi

# ---- 1. 版本号只在一个地方定义，别处引用 ----
CUR="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)"
if [ "$CUR" != "$VER" ]; then
  sed -i '' "s/^version = .*/version = \"$VER\"/" pyproject.toml
  git add pyproject.toml
  git commit -q -m "chore(release): 版本号 $VER"
  echo "  版本号 $CUR → $VER"
fi
git push -q origin main
echo "  已推开发库（私有）"

# ---- 2. 公库拿快照：一个提交装下整棵树，父提交是上一次发布 ----
if [ "$FRESH" = "1" ]; then
  git branch -D public >/dev/null 2>&1 || true
  git checkout -q --orphan public # 重建：无父提交的根，旧历史不再进公开库
  echo "  重建公开历史（旧提交不进这一条线）"
elif git show-ref --verify --quiet refs/heads/public; then
  git checkout -q public
  git read-tree -u --reset main   # 工作树换成 main 的内容，HEAD 仍停在上一个发布
else
  git checkout -q --orphan public # 第一次：无父提交的根
fi

# ---- 2.5 脱敏 + 公开版自检 ----
# 私人订阅与中转站是开发库才该有的东西：开发版要采集它们，公开版不该出现。
# 这里就地摘掉，再拿「别人 clone 下来能跑的那套检查」验一遍——过不了就不发。
if ! python3 tools/sanitize_public.py; then
  echo "脱敏失败，中止发布"
  git reset -q --hard HEAD && git checkout -q main
  exit 1
fi
if ! bash tools/check.sh > /tmp/tokenbook-publish-check.log 2>&1; then
  echo "公开快照自检未通过，中止发布（没有推送）。日志：/tmp/tokenbook-publish-check.log"
  tail -20 /tmp/tokenbook-publish-check.log
  git reset -q --hard HEAD && git checkout -q main
  exit 1
fi
echo "  公开快照自检通过（check.sh）"

git add -A
if git diff --cached --quiet; then
  echo "  与上一次发布内容完全相同，跳过提交"
  git checkout -q main
  exit 0
fi
git commit -q -m "release: v$VER"
if [ "$FRESH" = "1" ]; then
  git push -q --force-with-lease public public:main
else
  git push -q public public:main
fi
echo "  已推公开库"

# ---- 3. 标签与 release ----
git tag -a "v$VER" -m "Tokenbook v$VER" 2>/dev/null || echo "  标签 v$VER 已存在，跳过"
git push -q public "v$VER"
if command -v gh >/dev/null 2>&1; then
  gh release view "v$VER" --repo AxsPlayer/tokenbook >/dev/null 2>&1 \
    || gh release create "v$VER" --repo AxsPlayer/tokenbook \
         --title "v$VER" --notes "Tokenbook $VER" >/dev/null
  echo "  已建/确认 release"
fi

git checkout -q main
echo "完成：https://github.com/AxsPlayer/tokenbook/releases/tag/v$VER"

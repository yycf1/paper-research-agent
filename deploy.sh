#!/usr/bin/env bash
# 一键部署：同步 Paper Research Agent 至远端 Linux 服务器
#
# 在项目根目录创建 .deploy-target（已加入 .gitignore）或通过环境变量指定目标：
#   DEPLOY_HOST=your-ssh-host
#   DEPLOY_PUBLIC=https://your-domain-or-ip
#   DEPLOY_REMOTE=/home/ubuntu/paper-agent
#
# 用法：
#   ./deploy.sh              只同步代码并重启（最常用，约 10 秒）
#   ./deploy.sh --web        强制重新构建前端再部署
#   ./deploy.sh --no-web     跳过前端构建
#   ./deploy.sh --data       连 data/ 一起同步（会覆盖服务器上的文献库，慎用）
#   ./deploy.sh --no-restart 只传文件，不重启服务
#   ./deploy.sh --logs       部署完跟上看日志
#
# Windows 下双击 deploy.cmd 等价于 ./deploy.sh

set -euo pipefail

# 目标服务器：优先读项目根目录的 .deploy-target（换机器时只改这一个文件），
# 其次读环境变量，最后回落到内置默认值。
# 这样换云厂商/换 IP 不用改脚本本身。
if [ -f "$(dirname "${BASH_SOURCE[0]}")/.deploy-target" ]; then
  # shellcheck disable=SC1091
  . "$(dirname "${BASH_SOURCE[0]}")/.deploy-target"
fi
HOST="${DEPLOY_HOST:-}"                        # ~/.ssh/config 别名或 user@host
PUBLIC="${DEPLOY_PUBLIC:-}"                    # 对外访问地址，如 https://papers.example.com
REMOTE="${DEPLOY_REMOTE:-/home/ubuntu/paper-agent}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

WEB_MODE="auto"      # auto | force | skip
SYNC_DATA=0
RESTART=1
TAIL_LOGS=0

for arg in "$@"; do
  case "$arg" in
    --web)        WEB_MODE="force" ;;
    --no-web)     WEB_MODE="skip" ;;
    --data)       SYNC_DATA=1 ;;
    --no-restart) RESTART=0 ;;
    --logs)       TAIL_LOGS=1 ;;
    -h|--help)
      sed -n '3,13p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *) echo "未知参数：$arg（用 --help 看用法）"; exit 1 ;;
  esac
done

say() { printf '\033[36m>> \033[0m%s\n' "$*"; }
ok()  { printf '\033[32mOK  \033[0m%s\n' "$*"; }
warn(){ printf '\033[33m!!  \033[0m%s\n' "$*"; }
die() { printf '\033[31mERR \033[0m%s\n' "$*"; exit 1; }

# ---------- 0. 连通性 ----------
[ -n "$HOST" ] || die "请先在 .deploy-target 或环境变量中设置 DEPLOY_HOST"
say "检查服务器连通性"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" true 2>/dev/null \
  || die "连不上服务器，请检查网络或 DEPLOY_HOST 配置"
ok "服务器可达"

# ---------- 1. 前端构建 ----------
need_web=0
if [ "$WEB_MODE" = "force" ]; then
  need_web=1
elif [ "$WEB_MODE" = "auto" ] && [ -d web/src ]; then
  if [ ! -f web/dist/index.html ] || \
     [ -n "$(find web/src web/index.html web/vite.config.ts -type f -newer web/dist/index.html 2>/dev/null | head -1)" ]; then
    need_web=1
  fi
fi

if [ "$need_web" = "1" ]; then
  if [ ! -d web/node_modules ]; then
    say "首次构建前端，安装 npm 依赖"
    ( cd web && npm ci --silent ) || die "npm ci 失败"
  fi
  say "构建前端（vite build）"
  ( cd web && npm run build >/tmp/paper-web-build.log 2>&1 ) \
    || { tail -20 /tmp/paper-web-build.log; die "前端构建失败，日志见 /tmp/paper-web-build.log"; }
  ok "前端构建完成"
else
  ok "前端无改动，跳过构建"
fi

# ---------- 2. 同步代码 ----------
EXCLUDES=(
  --exclude='./.venv'
  --exclude='./web/node_modules'
  --exclude='./.git'
  --exclude='./tmp'
  --exclude='./resume'
  --exclude='./.pytest_cache'
  --exclude='./.ruff_cache'
  --exclude='*/__pycache__'
  --exclude='*.pyc'
  --exclude='*.log'
  --exclude='./uv.lock.orig'
  --exclude='./data/settings.json'
  --exclude='./data/settings.json.bak-*'
  --exclude='./data/backups'
  --exclude='./.backup-ui-*'
)
if [ "$SYNC_DATA" = "0" ]; then
  EXCLUDES+=(--exclude='./data')
  say "同步代码（不含 data/，服务器的文献库保持不动）"
else
  warn "本次会覆盖服务器上的 data/：文献库、向量库、settings.json"
  say "同步代码 + data/"
fi

tar czf - "${EXCLUDES[@]}" -C "$ROOT" . \
  | ssh "$HOST" "mkdir -p $REMOTE && tar xzf - -C $REMOTE" \
  || die "文件同步失败"
ok "代码已同步"

# --data 同步过来的 library.db 里 pdf_path 还是 Windows 绝对路径，就地改写
if [ "$SYNC_DATA" = "1" ]; then
  say "修正文献库里的 Windows 绝对路径"
  ssh "$HOST" "REMOTE_DIR='$REMOTE' bash -s" <<'REMOTE_SCRIPT'
cd "$REMOTE_DIR"
.venv/bin/python - <<'PY'
import os, re, sqlite3
c = sqlite3.connect("data/library.db")
remote_dir = os.environ.get("REMOTE_DIR", "/home/ubuntu/paper-agent")
rows = c.execute("select source_id, pdf_path from papers where pdf_path is not null").fetchall()
fixed = 0
for sid, p in rows:
    q = re.sub(r"^[A-Za-z]:[\\/][^\\/]+", remote_dir, p).replace("\\", "/")
    if q != p:
        c.execute("update papers set pdf_path=? where source_id=?", (q, sid))
        fixed += 1
c.commit()
print(f"  修正 {fixed} 条路径")
PY
REMOTE_SCRIPT
  ok "路径修正完成"
fi

# ---------- 3. 依赖变更时重装 ----------
# 用标记文件比对：本地 pyproject.toml + uv.lock 的哈希，命中就跳过安装。
# 不能直接比服务器上的 uv.lock——那边已被改写成阿里云地址，哈希必然不同。
LOCAL_DEPS_HASH=$(cat pyproject.toml uv.lock | md5sum | awk '{print $1}')
REMOTE_DEPS_HASH=$(ssh "$HOST" "cat $REMOTE/.deploy-deps-hash 2>/dev/null || echo none")
VENV_OK=$(ssh "$HOST" "[ -x $REMOTE/.venv/bin/python ] && echo yes || echo no")

if [ "$LOCAL_DEPS_HASH" != "$REMOTE_DEPS_HASH" ] || [ "$VENV_OK" != "yes" ]; then
  say "依赖有变动，后台安装中（服务器走阿里云镜像）"
  ssh "$HOST" "REMOTE_DIR='$REMOTE' bash -s" <<'REMOTE_SCRIPT'
set -e
cd "$REMOTE_DIR"
# 本地 uv.lock 里的下载地址指向 pypi 原站（22KB/s），换成阿里云镜像；文件字节一致，哈希仍校验通过
cp -f uv.lock uv.lock.orig
sed -i 's|https://files.pythonhosted.org/packages/|https://mirrors.aliyun.com/pypi/packages/|g' uv.lock
sudo systemctl reset-failed paper-uvsync-deploy 2>/dev/null || true
sudo systemd-run --unit=paper-uvsync-deploy --property=Type=oneshot \
  --property=User=ubuntu --property=WorkingDirectory="$REMOTE_DIR" \
  --setenv=HOME=/home/ubuntu --setenv=UV_HTTP_TIMEOUT=300 --setenv=UV_LOCK_TIMEOUT=1800 \
  /home/ubuntu/.local/bin/uv sync --frozen --no-dev >/dev/null
for i in $(seq 1 450); do
  st=$(systemctl is-active paper-uvsync-deploy 2>/dev/null || true)
  [ "$st" = "activating" ] || [ "$st" = "active" ] || break
  sleep 2
done
if [ "$(systemctl show -p Result --value paper-uvsync-deploy)" != "success" ]; then
  echo "依赖安装失败，日志："
  sudo journalctl -u paper-uvsync-deploy --no-pager -n 25 | tail -25
  exit 1
fi
REMOTE_SCRIPT
  ssh "$HOST" "echo '$LOCAL_DEPS_HASH' > $REMOTE/.deploy-deps-hash"
  ok "依赖安装完成"
else
  ok "依赖无变动，跳过安装"
fi

# ---------- 4. 重启 + 健康检查 ----------
if [ "$RESTART" = "1" ]; then
  say "重启服务"
  ssh "$HOST" "sudo systemctl restart paper-agent" || die "重启失败"

  HEALTHY=0
  for i in $(seq 1 15); do
    if ssh "$HOST" "curl -sf -m 3 http://127.0.0.1:8000/api/health >/dev/null 2>&1"; then
      HEALTHY=1; break
    fi
    sleep 2
  done

  if [ "$HEALTHY" = "1" ]; then
    ok "健康检查通过"
  else
    warn "健康检查未通过，最近日志："
    ssh "$HOST" "sudo journalctl -u paper-agent --no-pager -n 25 | tail -25" || true
    die "部署未完成，服务没起来"
  fi
else
  warn "已跳过重启（后端改动需重启才生效，前端静态文件会立即生效）"
fi

# ---------- 5. 汇总 ----------
echo
if [ -n "$PUBLIC" ]; then
  ok "部署完成  ->  $PUBLIC/   首次部署需初始化账号，之后用账号登录"
else
  ok "部署完成（未配置 DEPLOY_PUBLIC，跳过公网鉴权探测）"
fi
ssh "$HOST" "printf '   内存 %s ｜ 服务 ' \"\$(systemctl show -p MemoryCurrent --value paper-agent | awk '{printf \"%.0f MB\", \$1/1048576}')\"; systemctl is-active paper-agent"

# ---------- 6. 鉴权自检 ----------
if [ -n "$PUBLIC" ]; then
  health_code=$(curl -sk -o /dev/null -m 10 -w '%{http_code}' "$PUBLIC/api/health" || echo 000)
  guard_code=$(curl -sk -o /dev/null -m 10 -w '%{http_code}' "$PUBLIC/api/papers" || echo 000)
  if [ "$health_code" = "200" ] && [ "$guard_code" = "401" ]; then
    ok "鉴权自检通过（health 200 / 未登录业务接口 401）"
  else
    warn "鉴权自检异常（health $health_code / 未登录 papers $guard_code）——检查反向代理与应用登录守卫"
  fi
fi

if [ "$TAIL_LOGS" = "1" ]; then
  echo
  say "实时日志（Ctrl+C 退出）"
  ssh "$HOST" "sudo journalctl -u paper-agent -f -n 20"
fi

#!/usr/bin/env bash
# deploy.sh — 一次性部署/更新 telegramTran 到本机（CentOS/Stream 侧执行）。
#
# 用法（在有 root 的服务器上运行；本脚本应放在仓库根目录或与 bot.py 同级）：
#   bash deploy.sh                  # 从脚本所在目录部署到 /opt/telegramTran
#   bash deploy.sh /path/to/src     # 显式指定源码目录
#   bash deploy.sh --fresh          # 重新部署时也覆盖 .env / groups.json（默认保留线上配置）
#
# 幂等：可重复运行。默认保留 /opt/telegramTran/.env 与 groups.json（避免覆盖
# 已配好的 token/授权码和已登记群组）；用 --fresh 才重置它们。
set -euo pipefail

# ---- 配置 ----
APP_DIR="${APP_DIR:-/opt/telegramTran}"
SERVICE="${SERVICE:-telegramTran}"
PY="${PY:-python3}"

# 源码目录：默认脚本所在目录，可用第一个位置参数覆盖
if [[ "${1:-}" == "--fresh" ]]; then FRESH=1; shift; else FRESH=0; fi
SRC_DIR="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"

echo "== 部署 telegramTran =="
echo "   源码目录: $SRC_DIR"
echo "   目标目录: $APP_DIR"
echo "   服务名:   $SERVICE"

# ---- 1. 校验源码文件 ----
for f in bot.py requirements.txt; do
  if [[ ! -f "$SRC_DIR/$f" ]]; then
    echo "!! 缺少源码文件: $SRC_DIR/$f"; exit 1
  fi
done

# ---- 2. 准备目标目录 ----
mkdir -p "$APP_DIR"

# ---- 3. 拷贝代码（总是更新） ----
cp "$SRC_DIR/bot.py" "$APP_DIR/bot.py"
cp "$SRC_DIR/requirements.txt" "$APP_DIR/requirements.txt"
echo "  已更新 bot.py / requirements.txt"

# ---- 4. 配置与状态文件（默认保留线上，避免覆盖密钥/已登记群组）----
if [[ $FRESH -eq 1 ]]; then
  for f in .env groups.json; do
    if [[ -f "$SRC_DIR/$f" ]]; then cp "$SRC_DIR/$f" "$APP_DIR/$f"; echo "  (fresh) 已覆盖 $f"; fi
  done
else
  for f in .env groups.json; do
    if [[ ! -f "$APP_DIR/$f" ]] && [[ -f "$SRC_DIR/$f" ]]; then
      cp "$SRC_DIR/$f" "$APP_DIR/$f"; echo "  首次部署：写入 $f"
    else
      echo "  保留现有 $f"
    fi
  done
fi

# ---- 5. 安装 pip 依赖 ----
# CentOS 常通过 RPM 自带 requests（无法被 pip 卸载），直接 pip install 会报
# "uninstall-no-record-file"。这里只确保运行时真正需要的包可用：
#   - python-dotenv 必须装（bot 依赖，RPM 不带）
#   - requests 若已有（无论 RPM 还是 pip 版本）即可，不必强制升级
echo "== 安装依赖 =="
"$PY" -m ensurepip >/dev/null 2>&1 || true
"$PY" -m pip install --upgrade pip >/dev/null 2>&1 || true
# python-dotenv：真正需要的第三方包，装不上就失败
if ! "$PY" -c "import dotenv" 2>/dev/null; then
  "$PY" -m pip install python-dotenv
fi
# requests：只要可导入即可，不因 RPM 冲突而中止
if ! "$PY" -c "import requests" 2>/dev/null; then
  "$PY" -m pip install requests || echo "  !! 无法安装 requests（若已存在请忽略）"
fi

# ---- 6. 校验依赖与 .env 关键项（不打印秘密）----
echo "== 校验 =="
"$PY" - <<'PYEOF'
import requests, dotenv
print("Python 依赖 OK (requests, python-dotenv)")
PYEOF
# 校验 .env 关键项：只打印“存在/缺失”，不泄露内容
"$PY" - "$APP_DIR/.env" <<'PYEOF'
import sys
from dotenv import dotenv_values
d = dotenv_values(sys.argv[1])
for k, label in [("TELEGRAM_BOT_TOKEN","Telegram token"), ("EMAIL_ADDRESS","Gmail 邮箱"), ("EMAIL_PASSWORD","Gmail 授权码")]:
    print("  %-16s: %s" % (label, "已设置" if d.get(k) else "!! 缺失"))
PYEOF

# ---- 7. systemd 服务 ----
echo "== 安装并启动 systemd 服务 =="
cat > /etc/systemd/system/"$SERVICE".service <<UNIT
[Unit]
Description=telegramTran Gmail->Telegram relay bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$APP_DIR/.env
ExecStart=$PY $APP_DIR/bot.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null 2>&1 || true
systemctl restart "$SERVICE"
sleep 3

echo "== 状态 =="
systemctl --no-pager status "$SERVICE" | head -n 8
echo
echo "  日志: journalctl -u $SERVICE -n 50   (或 /opt/telegramTran/bot.log)"
echo "  停止: systemctl stop $SERVICE"

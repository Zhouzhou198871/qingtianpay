#!/bin/bash
# 用法: set-token.sh <BOT_TOKEN>
[ -z "$1" ] && { echo "用法: set-token.sh 123456:ABC..."; exit 1; }
sed -i "s|^BOT_TOKEN=.*|BOT_TOKEN=$1|" /etc/safew-bot/env
systemctl restart safew-bot
sleep 5
echo "--- 校验 ---"
T=$(grep '^BOT_TOKEN=' /etc/safew-bot/env | cut -d= -f2-)
curl -s -m 12 "https://api.telegram.org/bot$T/getMe" | head -c 300
echo
echo "--- 服务 ---"
systemctl is-active safew-bot

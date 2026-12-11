# 晴天支付 · 机器人

SafeW/Telegram 机器人全套源码。单文件 `bot.py`，Python 3.11+，SQLite 存储。

## 目录
- `bot.py`  机器人主程序（菜单、代收、提现、管理面板、接口、导出归档）
- `set-token.sh`  写入 BOT_TOKEN 后重启服务的脚本

## 运行环境
```
BOT_TOKEN=...
BOT_DB_PATH=/var/lib/safew-bot/bot.db
QT_DB_PATH=/var/lib/qingtianpay/qingtianpay.sqlite3
SAFEW_API_BASE=https://api.safew.im
PAY_API_BASE=https://pay-api.lynli.me
```
systemd: `safew-bot.service`，启动命令 `/opt/qingtianpay/.venv/bin/python /opt/safew-bot/bot.py`

## 功能
- 菜单 6 键：订单与收款 / 实时汇率 / 接口申请 / 监听用户 / 提现 / 帮助中心
- 代收：支付宝 10%、USDT 3%，到账扣点位后入余额
- 提现：低于 ¥500 收 ¥20，满 ¥500 免，USDT 按提交时汇率锁定
- 管理面板：用户 / 订单 / 提现 / 入金 概览，8 条一页；接口申请放行；广告推送（图文 + 按钮）
- 存储：每天 12:00 / 00:00 推增量到频道，周日 00:10 推周整合

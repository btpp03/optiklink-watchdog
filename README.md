# optiklink-watchdog

OptikLink 免费 MC 服（btpp-hk / Paper 1.21.1 / `193.226.78.187:3001`）保活看门狗。

- 每 12 分钟（GitHub schedule）+ cron-job.org 外部触发 `workflow_dispatch`
- 掉线就调 Pterodactyl client API `POST /power {"signal":"start"}`，起来后在这个 Telegram topic 发一条提醒
- 在线时静默，不打扰

Secrets: `OPL_API_KEY` / `OPL_SERVER` / `TG_BOT_TOKEN` / `TG_CHAT_ID` / `TG_THREAD_ID`

# HMT Watches restock alert (Telegram)

The bot checks **hmtwatches.in about every 10 minutes, 24×7** and sends you a
Telegram message as soon as any watch can be bought. The message includes the
name, price and a link. It runs free on GitHub's servers, so your laptop can stay off.

```
⌚🟢 HMT restock!
HMT Pilot Automatic LS Black
Price: ₹18,499
👉 Open product page
26 Nov, 03:49 PM IST
```

- One alert per restock, plus up to 2 reminders (every 30 min) while it's still available.
- If the bot can't read the site for about an hour (say HMT changes its website), it sends you a ⚠️ message, and then a ✅ once it can read the site again.
- It never logs in or buys anything. It only alerts you.

Setup takes about 15 minutes, done once.

---

## Part A: Create your Telegram bot (5 min)

1. In Telegram, search **@BotFather** (the one with the blue tick) and open it.
2. Send `/newbot`.
   - Name: `HMT Stock Alert`
   - Username: anything ending in `bot`, e.g. `hmt_alert_ahmedabad_bot`
3. BotFather replies with a **token** like `7123456789:AAH...xyz`. Copy it and keep it private.
4. Tap the link BotFather gives you to open **your new bot**, press **Start**, and send it any message (e.g. `hi`).
5. On your phone or laptop browser, open this address, putting your token in place of `<TOKEN>`:
   `https://api.telegram.org/bot<TOKEN>/getUpdates`
   Find `"chat":{"id":123456789`. That number is your **chat ID**.
   (If you see `"result":[]`, send the bot another message and refresh.)

> Want family or friends alerted too? Create a Telegram group, add the bot, and send a
> message in the group. Then use the group's chat ID from the same page (it starts with `-`).
> You can also give several IDs separated by commas: `123456789,-100987654321`.

## Part B: Put the bot on GitHub (10 min)

1. Sign up at **github.com** (free).
2. Top-right **+** → **New repository**
   - Name: `hmt-stock-alert`
   - Choose **Public**. Public repositories get unlimited free run time. Your Telegram token is
     stored separately as a secret (step 5) and is never visible to anyone.
   - Click **Create repository**.
3. On the next page, click **uploading an existing file**. Drag in these 3 files:
   `hmt_stock_alert.py`, `requirements.txt`, `README.md` → **Commit changes**.
4. Add the schedule file. Click **Add file → Create new file**.
   - In the file-name box, type exactly: `.github/workflows/hmt-stock-alert.yml`
     (each `/` creates a folder, which is expected)
   - Open `hmt-stock-alert.yml` from the download on your computer (Notepad is fine), copy everything, and paste it in.
   - **Commit changes**.
5. Add your Telegram details as secrets. Go to **Settings → Secrets and variables → Actions →
   New repository secret** and add two secrets:
   | Name | Value |
   |---|---|
   | `TELEGRAM_BOT_TOKEN` | the token from Part A step 3 |
   | `TELEGRAM_CHAT_ID` | the number from Part A step 5 |

## Part C: Switch it on and test (2 min)

1. Open the **Actions** tab. If GitHub asks, click **"I understand my workflows, go ahead and enable them"**.
2. Click **HMT stock alert** on the left → **Run workflow** → mode **test-telegram** → **Run workflow**.
   Within about a minute you should get *"✅ HMT alert bot connected"* on Telegram.
3. Run it once more with mode **diagnose**. You'll get a 🩺 self-test report on Telegram.
   **Forward or screenshot that report back to Claude** to confirm everything reads the live site correctly.

That's it. From now on it runs by itself every ~10 minutes. You don't need to keep anything open.

---

## Good to know

- **Timing:** GitHub can start scheduled runs a few minutes late when it's busy, so expect
  checks roughly every 10–15 minutes. Each check takes under a minute.
- **Backup:** also tap **Notify Me** on the HMT product pages you care about most. If HMT's
  own email arrives first, even better.
- **Pause it:** Actions tab → HMT stock alert → **⋯** → *Disable workflow* (and *Enable* to resume).
- **Change frequency:** edit `*/10` in the `.yml` file (e.g. `*/15` = every 15 minutes).
  GitHub doesn't allow less than 5.
- **See what it did:** Actions tab → click any run → *Check hmtwatches.in* shows every product checked.
- The bot leaves a tiny "keep-alive" commit once a month. GitHub pauses schedules in
  repositories with no activity for 60 days, and this stops that.
- The bot reads public pages only, a few at a time with pauses in between, so it doesn't
  load HMT's site.

### Optional settings
To change one, go to **Settings → Secrets and variables → Actions → Variables tab → New repository variable**,
using the name exactly as shown:

| Setting | Default | What it does |
|---|---|---|
| `REMIND_EVERY_MIN` | 30 | minutes between "still available" reminders |
| `MAX_REMINDERS` | 2 | reminders per restock |
| `HOMEPAGE_SCAN_EVERY_MIN` | 60 | how often homepage products are re-checked |
| `MAX_CHECKS_PER_RUN` | 40 | maximum product pages opened per run |

### Run it on your own computer instead (optional, checks every 2 min)
```
pip install -r requirements.txt
set TELEGRAM_BOT_TOKEN=...        (Mac/Linux: export TELEGRAM_BOT_TOKEN=...)
set TELEGRAM_CHAT_ID=...
python hmt_stock_alert.py --loop 120
```
This needs Google Chrome installed, and it only checks while the computer is on and awake.

# Kosh server

The server for the four Kosh apps in `../kosh-frontend`: Counter, Kitchen, Back office and Guest. Python, FastAPI, PostgreSQL and Redis.

**Now working (phases 1 to 8):** signing in, setting up a restaurant, devices, PINs, roles, menu and tables. The Counter, the kitchen and the captain's phone work for a whole evening: bills, tickets, tables, payments, split bills, customers with points and dues, PDF prints and closing the day. Guests order from their own phones: at the table with the QR code, or for pickup with payment in Razorpay's test window. They can call a waiter, and money for a refused order goes back by itself. In the Back office: dashboard, sales with refunds and voids, reports with files for Excel, Tally and GST, menu with photos, customers, settings, and a sign-in for managers. Also stock with recipes, suppliers and purchase orders, staff with attendance, roster, pay and "Who did what", and posts with offers for guests.

With a Gemini key also: a menu read from photos or a PDF, Ask Kosh, and words for posts. Kosh finds ideas and offers by itself after four weeks of bills, with normal code. Without a key they keep plain words.

**Without internet** the Counter goes on billing, also after it is closed and opened again. Captains and the kitchen keep what they have, and their work goes out later. Everything arrives once, and the owner sees what needs a look. The rules are in [offline](docs/offline.md).

**Not connected yet:** WhatsApp messages. Kosh writes them down but sends none, and no screen says that it did. There is only sample data: Kosh is not ready for real customers.

## Start it

You need Docker Desktop, Node and pnpm.

1. Start Docker Desktop and wait until it is ready.
2. Open `start-kosh.cmd` with a double-click. The first time takes a few minutes.

It opens the Back office and a window called **Kosh codes**. The apps are at:

| App | Address |
|---|---|
| Back office | http://localhost:5170/office/ |
| Counter | http://localhost:5170/counter/ |
| Kitchen | http://localhost:5170/kitchen/ |

**The Windows apps** with this server: open `start-windows-apps.cmd` in `kosh-frontend`. Opened directly, they use the server online.

**To try it without internet:** pair the Counter and sign in. Then open `stop-kosh.cmd`. After 10 seconds the Counter says "No internet. Keep billing." Make a few bills, and open `start-kosh.cmd` again. The bills arrive by themselves.

To stop, close the two windows and open `stop-kosh.cmd`. Your data stays.

The sample version of the apps still works as before, without this server, from the start files in `kosh-frontend`.

## Sign in

**Back office:** use the mobile number 98220 00101. The code appears in the window "Kosh codes", because no WhatsApp message is sent yet. Or choose "Register your restaurant" with any other number, to go through an empty setup.

**Counter and Kitchen:** each browser is a device that has to be paired once.

1. In the Back office, open Settings, Devices and printers, then "Pair a device". Choose Counter, Kitchen or Captain.
2. Type the code in the Counter or Kitchen app.
3. Choose a name and type the PIN: Sunita 1234 (Counter), Kavita 9876 (Manager, both apps), Ramesh 5678 (Kitchen), Pooja 3456 (Captain).

## Prints

Bills, kitchen tickets and the Z report are saved as PDF files in the Downloads folder of the browser. Chrome may ask once if Kosh may save several files: choose "Allow". E-bills and the Z report are not sent on WhatsApp yet.

## Commands

Open a terminal in this folder.

| Command | What it does |
|---|---|
| `.\kosh check-settings` | Says which settings are set or missing, never their values |
| `.\kosh backup` | Saves a copy of all data in `backups` |
| `.\kosh try-backup FILE` | Restores a copy into a throwaway database, to be sure that it works |
| `.\kosh restore FILE` | Restores a copy, only into an empty database |
| `.\kosh check-ai menus` | Reads 16 sample menus with your Gemini key and says how many dishes and prices are right. About 4 minutes, longer when Google is busy |
| `.\kosh check-ai questions` | Asks Ask Kosh 100 questions and checks the answers. About 45 minutes, because a free key is slow |
| `.\kosh check-ai look-ups` | Checks the numbers behind the 100 questions. Needs no key |
| `.\kosh prepare-online` | Gets the online database ready, and writes the values for Render and Vercel |
| `.\kosh backup-online` | Saves a copy of the online data on this laptop. Supabase's free plan makes none |
| `.\kosh restore-online FILE` | Restores a copy online, only into an empty database |

**To go back to an older copy on this laptop:** first save what you have with `.\kosh backup`. Then empty the database with `docker compose down --volumes`, and run `.\kosh restore FILE`. The second command deletes everything that is not in a copy.

A copy holds everything, also names and mobile numbers. Keep it as safe as the database.

## Settings

Kosh works on the laptop without any. For your own, copy `.env.example`, name the copy `.env`, and fill in what you need. The file says where to find each value. Never put `.env` into Git or into a chat.

**Codes on WhatsApp:** Meta gives every new app a free test number, which can write to about five phones that you add.

1. On developers.facebook.com, make an app with WhatsApp. Under "API setup", add your own phone as a recipient.
2. In WhatsApp Manager, make a message template of the kind "Authentication" with a "Copy code" button. Meta has to approve it.
3. Fill in the Meta lines in `.env`, set `KOSH_MESSAGES=meta`, and start Kosh again.

Not tried yet: Meta does not say whether a test number may send its own template.

**Test payments with Razorpay:** no real money moves, and Kosh refuses live keys. The keys below are for the sample restaurant. Every other restaurant connects its own account in the Back office, under Settings, Payments. Without keys, staff mark UPI and card payments by hand, with the reference number.

1. On dashboard.razorpay.com, switch to "Test Mode". Under Account & Settings, API keys, generate a test key.
2. On the laptop, put `KOSH_RAZORPAY_KEY_ID` and `KOSH_RAZORPAY_KEY_SECRET` into `.env`, and start Kosh again.
3. Online, add both on Render, service `kosh-api`, under Environment. Also add `KOSH_RAZORPAY_WEBHOOK_SECRET`, a long random text of your own. In Razorpay, under Webhooks, use the same text and the address of the live apps with `/api/webhooks/razorpay`.

**To pay as the guest:** online, scan the QR code with a phone. On the laptop, press Windows + Shift + S, select the QR code, and open `open-payment.cmd`. It opens the payment page. Press "Pay with Razorpay (test)", type any 10-digit number, choose Netbanking and a bank, then "Success" or "Failure". Do not use a real card or your UPI app.

This works with real test keys, on the laptop and online, with the webhook.

**To order as a guest at a table:** in the Back office, open `/office/#/setup/tables` and press "Download QR codes". Online, scan a code with a phone. On the laptop, copy one code with Windows + Shift + S and open `open-payment.cmd`. For pickup, open `/guest/`: this is the sample restaurant, and it takes orders during its opening hours. Every other outlet has a page of its own, with the link under Settings, Outlet.

A restaurant that you register yourself takes only cash at first. In the Back office, open Settings, Payments, to turn on UPI, cards, pay later or paying online.

**Real payments, for trying out:** each restaurant connects its own live keys in the Back office, under Settings, Payments. Kosh refuses them until `KOSH_LIVE_PAYMENTS=true` is set. Real money then moves from the guest to that restaurant's Razorpay account. `examples/live-test-menu.csv` is a menu with dishes from ₹1 to ₹10 for this.

**Photos of dishes:** on the laptop they work without any setting. Online they are refused with a clear message until you add two settings on Render, service `kosh-api`, under Environment: `KOSH_SUPABASE_URL` and `KOSH_SUPABASE_SECRET_KEY`. The address is `https://<project ID>.supabase.co`. The secret key is in Supabase under Project Settings, API Keys.

**Photos that Kosh makes:** they need a free Cloudflare account, without a card. On dash.cloudflare.com, open Workers AI, "Use REST API", and create a token. Set `KOSH_CLOUDFLARE_ACCOUNT_ID` and `KOSH_CLOUDFLARE_TOKEN`. Not tried yet with a real account.

**Instagram:** only online, because Instagram sends the owner back to a public address. In your app on developers.facebook.com, add Instagram with "API setup with Instagram login". Under "Business login settings", enter `https://kosh-live.vercel.app/office/` as the redirect address, with the last slash. Set `KOSH_INSTAGRAM_APP_ID` and `KOSH_INSTAGRAM_APP_SECRET`. Until Meta has reviewed the app, only accounts that you add under App roles can connect. Not tried yet with a real account.

**A manager in the Back office:** as the owner, open Staff, choose the manager, and turn on "Can open the Back office". In the sample restaurant, Kavita signs in with 98220 00112, and the code appears in the same window as yours. This works only after you turned it on.

**Gemini** reads menus, answers in Ask Kosh, thinks about each restaurant, and writes recipes, posts and messages to guests. Without a key, everything else works.

1. On aistudio.google.com, choose "Get API key", then "Create API key".
2. On the laptop, put it into `.env` as `KOSH_GEMINI_KEY`, and start Kosh again. Online, add the same name on Render, service `kosh-api`, under Environment.
3. Run `.\kosh check-ai menus`, then `.\kosh check-ai questions`. Switch the AI on for a restaurant only if both reach 95%. If the free key stops in the middle, the command says how to go on later.

On Google's free tier, Google may read and keep what it gets, so only sample data may go there. Kosh never sends customer names, mobile numbers, staff pay or PINs, and refuses a Gemini key as soon as `KOSH_SAMPLE_DATA_ONLY` is `false`. The paid tier for real restaurants comes before the first real customer. When Google's limit for the day is used up, Kosh says so, and when the AI works again (at 1:30 pm). One restaurant may use at most $5 a month at the paid price, or what you set in `KOSH_AI_DOLLARS_A_MONTH`.

## Put it online

Everything here is free. The server sleeps after 15 quiet minutes and then needs up to a minute to wake up.

| Part | Where |
|---|---|
| Database | Supabase, project `kosh`, Singapore |
| Server with its worker, and Redis | Render, from `render.yaml` |
| Apps in live mode | A second Vercel project from `kosh-frontend`, with `KOSH_MODE=live` |

1. **Supabase:** open the project `kosh`. Under Database, Settings, set a new database password.
2. **On the laptop:** run `.\kosh prepare-online`. It makes the file `.env.online` and says what to fill in. Fill it in, then run the command again. It writes `.env.render` and `.env.vercel`.
3. **Render:** choose New, Blueprint, and this repository. Render asks for four values. Three are in `.env.render`. `KOSH_ALLOWED_ORIGINS` is the address of the live apps, such as `https://kosh-live.vercel.app`.
4. **Vercel:** in the live project, set `KOSH_MODE` to `live`, `BACKEND_URL` to the address that Render shows, and `KOSH_PROXY_SECRET` from `.env.vercel`. Then deploy.

While `KOSH_MESSAGES` is `console`, sign-in codes are in the log on Render. Anyone who can read that log can sign in, so Kosh refuses this setting once `KOSH_SAMPLE_DATA_ONLY` is `false`.

**Is it online?** GitHub looks every three hours (`.github/workflows/check-online.yml`) and sends you an email when Kosh does not answer. The result is also on GitHub under "Actions". After 60 days without a change in this repository, GitHub switches this off. Switch it on again there.

**How much the free server holds:** about one busy outlet. With three at the same time, half of the answers take more than 2 seconds. The numbers are in the [plan](docs/plan.md#7-quality-targets).

## If something does not work

| What you see | What to do |
|---|---|
| "Docker Desktop is not running" | Start it, and wait until its window says that the engine is running |
| "Kosh cannot be reached" | Look at `docker compose ps`. If something is not running, open `start-kosh.cmd` again |
| "Kosh is starting" for more than two minutes | Look at the log: `docker compose logs api`, or online on Render |
| No code | Look in the window "Kosh codes". Each number gets at most 3 codes in 15 minutes |
| A PIN is locked | Wait 5 minutes, or use "Unlock with manager PIN" |
| "This code is not right" while pairing | A pairing code works once and for 10 minutes. Make a new one |

## If customer data leaks

Follow [these steps](docs/data-leak.md). The first deadline ends after 6 hours, so read them once before you need them.

## For developers

    uv sync
    docker compose up --detach --wait
    uv run pytest -n 4                # needs the database and Redis from the line above, and makes databases of its own
    uv run ruff check . && uv run ruff format --check . && uv run mypy kosh migrations evaluations
    pnpm --filter @kosh/shared test:live     # in kosh-frontend: the real apps against a server of their own
    pnpm --filter @kosh/shared test:razorpay # in kosh-frontend: payments and a refund through Razorpay's own test window, needs the test keys in .env
    pnpm --filter @kosh/shared test:windows  # in kosh-frontend: the same with the three real Windows apps
    pnpm --filter @kosh/shared api           # in kosh-frontend: new types after the API changed, needs the running server

- `/api/connection` says how the server sees you: through Vercel (`proxy`), with a wrong secret, or directly, and whether the database and Redis answer.
- The API lists itself at http://127.0.0.1:5180/api/docs, only on the laptop.
- Change the database only with a new migration in `migrations`.
- Before a new version goes online: run `test:live` with `KOSH_RECORD=till-YEAR-MONTH.json`. It saves what the tills of this version send, so a test can check that the server still understands it for 90 days.
- How many busy outlets one server holds: `evaluations/load.py`. The first lines say how to run it.
- **This repository is public.** Menus of real restaurants for `check-ai` belong in `evaluations/menus/private`, which Git ignores.
- Once a year: add the dates of the moving festivals, such as Diwali and Eid, to `kosh/assistant/ideas/offers.py`. The list ends with 2027. Holi 2027 is missing, because sources do not agree on the day.
- Plans and rules: [plan](docs/plan.md), [the AI](docs/ai-pos.md), [data](docs/data-model.md), [security](docs/security.md), [which function calls what](docs/function-map.md), [offline](docs/offline.md), [data leak](docs/data-leak.md).

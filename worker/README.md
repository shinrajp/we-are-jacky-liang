# Refresh button and timer setup (about 10 minutes, free)

One Cloudflare Worker does both jobs:
- **Button:** a click runs the full update (news, GoFundMe, bill checks, minors' name check) in 1-3 minutes. All visitors share a limit of one every 10 minutes.
- **Timer:** every 30 minutes it updates GoFundMe, and about every 6 hours it runs the full update instead.

Timeline, fact-checks and court details are still edited by hand.

1. **GitHub key.** GitHub > Settings > Developer settings > Personal access tokens > Fine-grained tokens > Generate new token.
   - Repository access: *Only select repositories* > `we-are-jacky-liang`
   - Permissions > Repository permissions > **Actions: Read and write**. Leave everything else as it is.
   - Copy the key. Never put it in this repository, the web page or a chat.
   - Note its expiry date. When it expires, the button and timer stop until you save a new key in the Worker.
2. **Cloudflare Worker.** On dash.cloudflare.com (free plan):
   - Create a Worker, replace all of its code with `refresh-worker.js` and deploy.
   - In its settings, add a variable of type **Secret** named `GITHUB_TOKEN` that holds the key.
   - In its settings, add a **Cron Trigger** with the expression `*/30 * * * *`. This is the timer.
   - Open the Worker's address. It should show `"worker":"running","key":"saved"`.
3. **Connect the page.** In `template.html`, set `REFRESH_API` to the Worker's address, for example
   `https://jl-refresh.YOURNAME.workers.dev` (already set to https://jl-refresh.shinra-cae.workers.dev) (no slash at the end), then run `python3 scripts/build_index.py` and push.

The timer works after step 2. The button works after step 3; until then it only reloads the last saved data.
The schedules in `.github/workflows` stay on as a backup.

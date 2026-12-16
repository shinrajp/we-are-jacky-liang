# Refresh button setup (about 10 minutes, free)

Until step 3 is done, the button works as before: it reloads the last saved data.

1. **GitHub key.** GitHub > Settings > Developer settings > Personal access tokens > Fine-grained tokens > Generate new token.
   - Repository access: *Only select repositories* > `we-are-jacky-liang`
   - Permissions > Repository permissions > **Actions: Read and write**. Nothing else.
   - Copy the key. Never put it in this repository, the web page or a chat. Note its expiry date: the button stops starting updates when it expires.
2. **Cloudflare Worker.** On dash.cloudflare.com (free plan), create a Worker, replace its code with `refresh-worker.js` and deploy.
   Then, in the Worker's settings, add a variable of type **Secret** named `GITHUB_TOKEN` holding the key.
3. **Connect the page.** In `template.html`, set `REFRESH_API` to the Worker's address, for example
   `https://jl-refresh.YOURNAME.workers.dev` (no slash at the end), then run `python3 scripts/build_index.py` and push.

One click runs the whole `auto-refresh.yml` job (news, GoFundMe, bill checks, minors' name check), which takes 1-3 minutes.
All visitors share a limit of one update every 10 minutes. Timeline, fact-checks and court details are still edited by hand.

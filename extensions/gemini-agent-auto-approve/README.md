# Gemini Agent Auto-Approve (MV3 Extension)

Auto-clicks **Allow** on Gemini Agent `Run Command` approval cards on `https://gemini.google.com/*`, with a safety denylist and a clickable on/off status badge (`Gemini auto-approve: ON · N`).

## Safety denylist

Commands matching any denylist pattern are left unclicked (`held: <reason>`) for human review:
- Destructive `rm -rf` / `rm -fr` outside `/tmp/...` or `/working_dir/...` (or containing `..`)
- `sudo`, `mkfs`, `diskutil erase|partition`, `dd if=`
- `git push --force` / `-f` (allows `--force-with-lease`), `git reset --hard`, `git clean -f`, `git branch -D`
- `gh repo delete|rename|archive`, `gh api -X DELETE`, `gh auth token|logout`
- `DROP`/`TRUNCATE` SQL, `gcloud delete|destroy`, `kubectl delete`
- `shutdown`, `reboot`, `curl|wget ... | sh`, `chmod -R 777 /`, `security find|dump-`, `logout`/`sign out`

## Install / Reload (Chromium / Aside)

1. Open `chrome://extensions` and enable **Developer mode**.
2. Click **Load unpacked** and select `extensions/gemini-agent-auto-approve` from this repo (or your synced local copy).
3. After pulling updates, click the **Reload** icon on the extension card and refresh `https://gemini.google.com/agent`.

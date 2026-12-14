# 報寶貝 IV100 寶可夢追蹤通知系統 — 逐步部署設定教學

本系統完全使用免費雲端資源運作（Telegram Bot + Private GitHub Gist + Public GitHub Actions + Cloudflare Worker），依照以下 6 個步驟即可完成部署，不需要自己維護 24 小時開機的主機。

---

## 步驟 1：建立 Telegram Bot 與取得你的 Chat ID

1. 在 Telegram 搜尋 **`@BotFather`**，點選 **Start**。
2. 輸入 `/newbot`，依序設定 Bot 顯示名稱與帳號（結尾必須為 `bot`，例如 `my_iv100_notify_bot`）。
3. 取得 **`TELEGRAM_BOT_TOKEN`**（格式像 `123456789:AAH...`），先妥善記下。
4. 取得你自己的 **`TELEGRAM_CHAT_ID`**（確保只有你能控制此 Bot）：
   - **方法 A（最簡單）**：直接在 Telegram 搜尋 **`@userinfobot`**，點 **Start**，它回覆的 `Id` 數字就是你的 **`TELEGRAM_CHAT_ID`**。（取得後記得還是要回頭搜尋你剛建立的 **新 Bot** 並按一次 **Start**，Bot 才能主動傳訊息給你。）
   - **方法 B（透過 `getUpdates` API）**：
     1. 在 Telegram 搜尋你剛剛建立的**新 Bot**（注意不是 `@BotFather`），點 **Start** 並**傳送一則任意文字**（例如 `hi`）。
     2. 用瀏覽器打開以下網址（務必保留 `bot` 前綴、並移除 `< >` 角括號）：
        `https://api.telegram.org/bot123456789:AAH你的Token/getUpdates`
     3. 在回傳的 JSON 中找到 `"chat":{"id": 123456789, ...}`，那串數字就是你的 **`TELEGRAM_CHAT_ID`**。

---

## 步驟 2：建立 Private GitHub Gist 儲存定位與狀態

1. 登入 GitHub，前往 [https://gist.github.com/](https://gist.github.com/)。
2. 填入以下資訊：
   - **Filename including extension**：務必輸入 **`state.json`**
   - **內容**：貼入以下初始 JSON（可先將 `lat` / `lng` 改成你常用的預設座標）：

```json
{
  "location": {
    "lat": 25.033964,
    "lng": 121.564468,
    "updated_at": "2026-11-30T10:00:00+08:00"
  },
  "settings": {
    "zoom_out_clicks": 3,
    "radius_km": null,
    "min_remaining_minutes": 8,
    "exclude_pokemon": [],
    "schedule_paused": false
  },
  "tracking": {
    "burst_until": null,
    "notify_empty_once": false,
    "active_run_id": null
  },
  "notified_spawns": {},
  "health": {
    "consecutive_failures": 0,
    "last_alert_at": null
  }
}
```

3. 點擊右下角按鈕旁的下拉選單，選擇 **Create secret gist**（**一定要選 Secret / 私密 Gist**，這樣你的個人座標才不會公開）。
4. 建立完成後，看瀏覽器網址列最後一串英數字（例如 `https://gist.github.com/你的帳號/a1b2c3d4e5f6...`），那串就是 **`GIST_ID`**。

---

## 步驟 3：建立 GitHub Personal Access Token（PAT）

Cloudflare Worker 與 GitHub Actions 都需要透過這個 Token 讀寫 Private Gist 及觸發工作流：

1. 前往 GitHub：**Settings → Developer settings → Personal access tokens → Tokens (classic)**（最簡單不容易漏權限）。
2. 點擊 **Generate new token (classic)**，勾選以下兩項權限即可：
   - **`repo`**（若要觸發 `workflow_dispatch`）或直接用 **`workflow`** + **`gist`**
   - **`gist`**（讀寫你的 Secret Gist）
   > 若改用 Fine-grained PAT：需同時具備 `Account permissions -> Gists (Read and write)` 與目標 Repo 的 `Actions (Read and write)`（注意：Fine-grained PAT 目前僅支援部分 account-level Gist 操作，若遇 403/404 建議改用 Classic Token 勾選 `gist` + `workflow`）。
3. 產生後記下這串 **`GIST_TOKEN`**。

---

## 步驟 4：下載 Git、建立 Public GitHub Repository 並設定 Secrets

> **為什麼建議用 Public Repo？**
> GitHub Actions 針對 Public Repo 提供**無限免費執行分鐘數**（Private Repo 每月只有 2,000 分鐘額度，每日 10–12 點執行 2 小時會超過 2,000 分鐘）。
> 只要所有 Token 都放在 **GitHub Secrets**、座標放在 **Private Gist**，Public Repo 內完全不會暴露任何隱私與密鑰。

### 4-1. 下載並安裝 Git（若電腦尚未安裝）
- 前往 Git 官方 Windows 下載頁：[https://git-scm.com/downloads/win](https://git-scm.com/downloads/win)
- 點選「**Click here to download**」（`64-bit Git for Windows Setup`），下載後一路按 **Next** 預設安裝即可。
- （若偏好全圖形介面不想打指令，也可改裝 [GitHub Desktop](https://desktop.github.com/download/)。）

### 4-2. 在 GitHub 網頁建立全空的 Public Repository
1. 登入 GitHub 後，直接打開 **[https://github.com/new](https://github.com/new)**（或點右上角 **`+`** → **New repository**）。
2. 填寫設定：
   - **Repository name**：填入 `pokemon-iv100-notifier`
   - **Visibility**：選擇 **`Public`**
   - **Add a README file / .gitignore / license**：**全部不要勾選**（建立空白 Repo）
3. 點擊綠色 **`Create repository`** 按鈕。

### 4-3. 將本專案推送至 GitHub
安裝完 Git 後，新開一個 PowerShell 視窗並執行以下指令（將 `<你的GitHub帳號>` 換成實際帳號；首次推送時若跳出 GitHub 登入視窗，按提示透過瀏覽器授權即可）：

```powershell
cd C:\Users\takas\.gemini\antigravity\scratch\pokemon-iv100-notifier
git init -b main
git add .
git commit -m "Initial commit: IV100 Pokemon notifier"
git remote add origin https://github.com/<你的GitHub帳號>/pokemon-iv100-notifier.git
git push -u origin main
```

### 4-4. 設定 GitHub Secrets 並測試執行
1. 進入你的 Repo 頁面，點選上方分頁 **`Settings`**（齒輪圖示）。
2. 左側選單點選 **`Secrets and variables` → `Actions`**。
3. 點擊 **`New repository secret`**，依序新增以下 4 個 Secrets：
   - `GIST_ID`：步驟 2 取得的 Gist ID
   - `GIST_TOKEN`：步驟 3 取得的 GitHub PAT
   - `TELEGRAM_BOT_TOKEN`：步驟 1 取得的 Bot Token
   - `TELEGRAM_CHAT_ID`：步驟 1 取得的 Chat ID
4. 進入 Repo 的 **`Actions`** 分頁，點選 **IV100 Pokemon Scanner** → 右側 **`Run workflow`**（選擇 `scan`）測試執行一次。若幾十秒後 Telegram 收到「掃描完成」或 100% 通知，代表爬蟲與 Gist 皆已接通！

---

## 步驟 5：部署 Cloudflare Worker（Telegram Webhook）

因為這台電腦目前未必有安裝 Node.js，建議優先使用 **方法 A（Cloudflare 連動 GitHub 自動建置部署，完全免裝任何工具）**，或選用 **方法 B（本機 Wrangler CLI）**：

### 方法 A：Cloudflare 網頁連動 GitHub 自動部署（推薦，免裝 Node.js）
1. 註冊並登入 [https://dash.cloudflare.com/](https://dash.cloudflare.com/)（免費方案即可）。
2. 左側選單進入 **Workers & Pages → Create → Create Worker**（或選擇 **Import a repository** 連接你的 GitHub 帳號）。
3. 選擇步驟 4 建立的 `pokemon-iv100-notifier` Repository，設定建置參數：
   - **Root directory / Path（路徑）**：填入 `worker`（若介面沒有此欄位，則維持預設 `/` 並將下方 Deploy command 改為 `npx wrangler deploy --config worker/wrangler.toml`）
   - **Build command**：留空
   - **Deploy command**：`npx wrangler deploy`（或若未設 Path 則填 `npx wrangler deploy --config worker/wrangler.toml`）
   點擊 **Save and Deploy** 完成首次部署。
4. 部署後進入該 Worker 的 **Settings → Variables and Secrets**：
   - 先修改專案內的 [worker/wrangler.toml](../worker/wrangler.toml) `[vars]` 區塊（填入你的 `GITHUB_OWNER` 與 `GITHUB_REPO`）並推送，**或**將下方所有變數都以 **Secret（加密）** 型態新增（注意：透過網頁手動新增的純文字 `Variable` 在下次 Git 自動重新部署時會被 `wrangler.toml` 覆蓋清空，只有 `Secret` 或寫在 `wrangler.toml` 內的設定會永久保留）：
     - `ALLOWED_CHAT_ID`：步驟 1 的 Chat ID（建議設為 **Secret**）
     - `GITHUB_OWNER`：你的 GitHub 帳號名稱（寫在 `wrangler.toml` 或設為 **Secret**）
     - `GITHUB_REPO`：你的 Repo 名稱（寫在 `wrangler.toml` 或設為 **Secret**）
     - `TELEGRAM_BOT_TOKEN`：Bot Token（**Secret**）
     - `GIST_ID`：Secret Gist ID（**Secret**）
     - `GIST_TOKEN`：GitHub PAT（**Secret**）
     - `TELEGRAM_WEBHOOK_SECRET`：自訂一串隨機英數字（**Secret**，防止外人亂打你的 Webhook URL）
5. 記下 Worker 的公開網址（格式類似 `https://pokemon-iv100-webhook.<你的子網域>.workers.dev`）。

### 方法 B：使用 Wrangler CLI（若電腦已安裝 Node.js）
```bash
cd worker
npm install
npx wrangler login
npx wrangler secret put TELEGRAM_BOT_TOKEN
npx wrangler secret put ALLOWED_CHAT_ID
npx wrangler secret put TELEGRAM_WEBHOOK_SECRET
npx wrangler secret put GIST_ID
npx wrangler secret put GIST_TOKEN
npx wrangler secret put GITHUB_OWNER
npx wrangler secret put GITHUB_REPO
npm run deploy
```

---

## 步驟 6：綁定 Telegram Webhook 與驗收

最後一步，告訴 Telegram 把訊息轉送到你的 Cloudflare Worker：

用瀏覽器打開（或用 `curl` 執行）以下網址（替換三個 `<...>` 欄位）：

```text
https://api.telegram.org/bot<TELEGRAM_BOT_TOKEN>/setWebhook?url=https://<你的Worker網址>&secret_token=<TELEGRAM_WEBHOOK_SECRET>
```

看到回傳 `{"ok":true,"result":true,"description":"Webhook was set"}` 即完成全部部署！

### 驗收測試清單
1. 在 Telegram 對你的 Bot 傳送 `/status` → 應立即收到目前座標、半徑、縮放次數與排程狀態。
2. 在 Telegram 點選迴紋針圖示 → **位置（Location）** → 傳送目前位置 → Bot 應秒回「已更新定位並啟動 30 分鐘即時追蹤！」，且約 20～40 秒後執行首輪掃描。
3. 傳送 `/exclude add 波波 小拉達` 再傳 `/status` 確認排除清單已生效。
4. 傳送 `/stop` 可隨時提早結束 30 分鐘追蹤；`/pause` 可暫停每日 10:00～12:00 自動排程。

### 開通親友一起使用（白名單模式）
不需修改 Cloudflare 或 GitHub Secrets，直接照以下三步即可讓親友各自獨立使用：
1. 請親友在 Telegram 搜尋你的 Bot，點選 **Start** 並傳送任意訊息（例如 `hi`）。
2. Bot 會自動回覆親友他的專屬數字 **`Chat ID`**（例如 `987654321`）。
3. 由你（管理員）對 Bot 傳送 **`/allow 987654321`**，Bot 就會開通該親友權限並私訊通知對方；之後親友只要自己傳送「位置」，就會獨立收到該位置附近的 100% 寶可夢通知！
   （你隨時可用 `/users` 查看所有成員狀態，或用 `/disallow 987654321` 移除權限。）

---

## 常見問題排錯

- **GitHub Actions cron 沒有準時在 10:00 整啟動？**
  GitHub 官方排程在整點尖峰時段通常有 3～15 分鐘排隊延遲，因此我們在 `scanner.yml` 設定每天 UTC 02:00（台灣 10:00）啟動一次 2 小時工作流迴圈，啟動後迴圈內每 10 分鐘由程式計時精準觸發，不受重複排隊延遲影響。另外注意：若 Public Repo 超過 **60 天**沒有任何 commit，GitHub 會自動停用 `schedule` 排程，需到 Actions 分頁點一下 Enable 或做一次 commit 即可恢復。
- **傳送位置後 Bot 沒有回覆？**
  檢查 Cloudflare Worker 的 `ALLOWED_CHAT_ID` 是否與你的 Telegram Chat ID 完全一致，以及 `setWebhook` 的 `secret_token` 是否與 Worker 的 `TELEGRAM_WEBHOOK_SECRET` 相符。
- **收到「遇網站阻擋或驗證」警告？**
  代表目標網頁可能暫時限流或新增了反機器人驗證。請親自用手機或電腦打開 `https://twpkinfo.com/ipoke.aspx` 確認網站狀態，程式不會嘗試繞過驗證碼。

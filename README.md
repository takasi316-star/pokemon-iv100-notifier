# 報寶貝 IV100 寶可夢追蹤通知系統

自動化掃描 `https://twpkinfo.com/ipoke.aspx` 目標區域內的 **IV 100%** 野生寶可夢，並在符合剩餘時間與過濾條件時，透過 Telegram Bot 即時推播座標、剩餘時間與 Google Maps 導航連結。

## 核心功能

- **每日固定時段掃描**：台灣時間（`UTC+8`）每日 `10:00 ～ 12:00`，每 **10 分鐘**自動掃描一次。
- **Telegram 即時定位追蹤**：在 Telegram 分享「位置」即可更新目標座標，並於接下來 **30 分鐘內每 10 分鐘**掃描一次。
- **與網頁一致的可視範圍**：模擬定位至目標座標後開啟高 IV 顯示並按 `−` 縮小視野 **3 次**（預設 `zoom = 15`，視窗 `1280×900` 下約涵蓋南北半距 1.5 km、東西半距 2.7 km；支援 `/zoom` 與選用 `/radius` 調整）。
- **智慧過濾與去重**：
  - 僅通知 **IV 100%** 且剩餘時間 **≥ 8 分鐘** 的寶可夢
  - 自動讀取頁面圖鑑對照表還原完整中文名稱，支援 `/exclude` 排除清單
  - 同一隻寶可夢僅通知一次，不重複洗版
- **親友白名單多用戶支援**：支援管理員透過 Telegram `/allow`、`/disallow`、`/users` 管理親友白名單，每位成員獨立記錄定位座標、半徑、排除清單與去重通知，結果只私訊給本人。
- **廣告略過與異常保護**：啟動無頭 Chromium 時以 `--host-resolver-rules` 與 Playwright 路由攔截廣告聯播網，避免 `#google_vignette` 遮罩干擾；遇驗證或 HTTP 封鎖時立即中止並發送節流警告通知。

## 專案結構

```text
pokemon-iv100-notifier/
├── .github/workflows/
│   └── scanner.yml               # 每日 10:00 (UTC+8) 排程與即時 workflow_dispatch 任務
├── worker/
│   ├── package.json
│   ├── tsconfig.json
│   ├── wrangler.toml             # Cloudflare Worker 設定
│   └── src/index.ts              # Telegram Webhook 接收、Gist 更新與 Actions 觸發
├── scraper/
│   ├── main.py                   # 排程迴圈、去重與健康回報主程式
│   ├── twpkinfo_client.py        # Playwright 爬蟲（ad-block、定位、縮放與解析）
│   ├── filter_utils.py           # Haversine 距離、時間門檻、排除清單與去重工具
│   ├── gist_store.py             # Private GitHub Gist 狀態讀寫
│   ├── telegram_notify.py        # Telegram 通知訊息格式化與發送
│   ├── requirements.txt
│   └── tests/
│       └── test_filter_utils.py  # 過濾與去重單元測試
└── docs/
    └── SETUP_GUIDE.md            # 完整免費雲端部署教學
```

## Telegram Bot 指令一覽

| 指令 | 說明 |
| :--- | :--- |
| 傳送「位置 (Location)」 | 更新目標座標並啟動 30 分鐘即時追蹤（每 10 分鐘掃一次） |
| `/scan` | 立即執行一次單次掃描 |
| `/stop` | 提前停止進行中的 30 分鐘追蹤 |
| `/status` | 查看目前座標、縮放次數、半徑、排除清單與排程狀態 |
| `/zoom <0-6>` | 設定定位後按 `−` 縮小視野的次數（預設 `3`） |
| `/radius <公里 \| off>` | 設定或關閉可視範圍內的額外公里數過濾 |
| `/exclude [add/remove/clear]` | 檢視或管理自己的排除清單 |
| `/pause` / `/resume` | 暫停或恢復自己的每日 10:00～12:00 自動排程 |
| `/allow <ChatID>` | （管理員）開通親友白名單 |
| `/disallow <ChatID>` | （管理員）移除親友白名單 |
| `/users` | （管理員）查看所有白名單成員與定位狀態 |

## 快速開始

完整部署流程（Telegram Bot、Private Gist、GitHub Secrets 與 Cloudflare Worker 設定）請參閱：
👉 [docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md)

### 本機測試（需先安裝 Python 3.11+ 與 Playwright）

```bash
pip install -r scraper/requirements.txt
playwright install chromium
python -m unittest discover -s scraper/tests -v
python scraper/main.py --dry-run --lat 25.033964 --lng 121.564468 --headed
```

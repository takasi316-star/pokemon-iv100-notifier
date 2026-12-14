export interface Env {
  TELEGRAM_BOT_TOKEN: string;
  ALLOWED_CHAT_ID: string;
  TELEGRAM_WEBHOOK_SECRET?: string;
  GIST_ID: string;
  GIST_TOKEN: string;
  GITHUB_OWNER: string;
  GITHUB_REPO: string;
  GITHUB_WORKFLOW_FILE: string;
  GITHUB_REF: string;
}

interface UserLocation {
  lat: number;
  lng: number;
  updated_at: string;
}

interface UserEntry {
  location: UserLocation | null;
  settings: {
    zoom_out_clicks: number;
    radius_km: number | null;
    min_remaining_minutes: number;
    exclude_pokemon: string[];
    schedule_paused: boolean;
  };
  tracking: {
    burst_until: string | null;
    notify_empty_once: boolean;
    last_scanned_at: string | null;
  };
  notified_spawns: Record<string, string>;
}

interface StateJson {
  whitelist: string[];
  users: Record<string, UserEntry>;
  health: {
    consecutive_failures: number;
    last_alert_at: string | null;
  };
}

interface LegacyStateJson {
  location?: UserLocation;
  settings?: Partial<UserEntry["settings"]>;
  tracking?: Partial<UserEntry["tracking"]>;
  notified_spawns?: Record<string, string>;
  health?: Partial<StateJson["health"]>;
}

interface TelegramUpdate {
  message?: {
    chat: { id: number };
    text?: string;
    location?: { latitude: number; longitude: number };
  };
}

const GIST_FILENAME = "state.json";

function nowTaipeiIso(offsetMinutes = 0): string {
  const dt = new Date(Date.now() + offsetMinutes * 60_000 + 8 * 3600_000);
  return dt.toISOString().replace("Z", "+08:00");
}

function parseBaseAllowedIds(env: Env): string[] {
  return String(env.ALLOWED_CHAT_ID || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function defaultUserEntry(location: UserLocation | null = null): UserEntry {
  return {
    location,
    settings: {
      zoom_out_clicks: 3,
      radius_km: null,
      min_remaining_minutes: 8,
      exclude_pokemon: [],
      schedule_paused: false,
    },
    tracking: {
      burst_until: null,
      notify_empty_once: false,
      last_scanned_at: null,
    },
    notified_spawns: {},
  };
}

function defaultState(adminChatId: string): StateJson {
  const users: Record<string, UserEntry> = {};
  const whitelist: string[] = [];
  if (adminChatId) {
    whitelist.push(adminChatId);
    users[adminChatId] = defaultUserEntry({
      lat: 25.033964,
      lng: 121.564468,
      updated_at: nowTaipeiIso(),
    });
  }
  return {
    whitelist,
    users,
    health: {
      consecutive_failures: 0,
      last_alert_at: null,
    },
  };
}

function githubHeaders(token: string): Record<string, string> {
  return {
    Authorization: `Bearer ${token}`,
    Accept: "application/vnd.github+json",
    "User-Agent": "pokemon-iv100-worker",
    "X-GitHub-Api-Version": "2022-11-28",
  };
}

async function loadState(env: Env, adminChatId: string, baseIds: string[]): Promise<StateJson> {
  const resp = await fetch(`https://api.github.com/gists/${env.GIST_ID}`, {
    headers: githubHeaders(env.GIST_TOKEN),
  });
  if (!resp.ok) {
    throw new Error(`Failed to load Gist (${resp.status})`);
  }
  const data = (await resp.json()) as { files?: Record<string, { content?: string }> };
  const raw = data.files?.[GIST_FILENAME]?.content;
  if (!raw) {
    return defaultState(adminChatId);
  }

  const parsed = JSON.parse(raw) as Partial<StateJson> & LegacyStateJson;
  if (parsed.users && typeof parsed.users === "object") {
    const wlSet = new Set<string>([
      ...baseIds,
      ...(Array.isArray(parsed.whitelist) ? parsed.whitelist.map((x) => String(x).trim()).filter(Boolean) : []),
    ]);
    const users: Record<string, UserEntry> = {};
    for (const [uid, rawEntry] of Object.entries(parsed.users)) {
      if (!rawEntry || typeof rawEntry !== "object") continue;
      const base = defaultUserEntry(rawEntry.location || null);
      users[uid] = {
        location: rawEntry.location || null,
        settings: { ...base.settings, ...(rawEntry.settings || {}) },
        tracking: { ...base.tracking, ...(rawEntry.tracking || {}) },
        notified_spawns: rawEntry.notified_spawns || {},
      };
    }
    return {
      whitelist: Array.from(wlSet),
      users,
      health: {
        consecutive_failures: parsed.health?.consecutive_failures ?? 0,
        last_alert_at: parsed.health?.last_alert_at ?? null,
      },
    };
  }

  // Auto-migrate legacy single-user state.json
  const migrated = defaultState(adminChatId);
  const adminEntry = migrated.users[adminChatId];
  if (parsed.location) adminEntry.location = parsed.location;
  if (parsed.settings) adminEntry.settings = { ...adminEntry.settings, ...parsed.settings };
  if (parsed.tracking) adminEntry.tracking = { ...adminEntry.tracking, ...parsed.tracking };
  if (parsed.notified_spawns) adminEntry.notified_spawns = parsed.notified_spawns;
  if (parsed.health) migrated.health = { ...migrated.health, ...parsed.health };
  migrated.whitelist = Array.from(new Set([...baseIds, ...migrated.whitelist]));
  return migrated;
}

async function saveState(env: Env, state: StateJson): Promise<void> {
  const resp = await fetch(`https://api.github.com/gists/${env.GIST_ID}`, {
    method: "PATCH",
    headers: {
      ...githubHeaders(env.GIST_TOKEN),
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      files: {
        [GIST_FILENAME]: {
          content: JSON.stringify(state, null, 2),
        },
      },
    }),
  });
  if (!resp.ok) {
    throw new Error(`Failed to save Gist (${resp.status})`);
  }
}

async function triggerWorkflow(env: Env, mode: "daily" | "burst" | "scan"): Promise<void> {
  if (!env.GITHUB_OWNER || !env.GITHUB_REPO) {
    throw new Error("Missing GITHUB_OWNER or GITHUB_REPO in Cloudflare Worker vars/secrets");
  }
  const url = `https://api.github.com/repos/${env.GITHUB_OWNER}/${env.GITHUB_REPO}/actions/workflows/${env.GITHUB_WORKFLOW_FILE}/dispatches`;
  const resp = await fetch(url, {
    method: "POST",
    headers: {
      ...githubHeaders(env.GIST_TOKEN),
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      ref: env.GITHUB_REF || "main",
      inputs: { mode },
    }),
  });
  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(`workflow_dispatch failed (${resp.status}): ${errText.slice(0, 150)}`);
  }
}

async function sendTelegramReply(env: Env, chatId: string, text: string): Promise<boolean> {
  const resp = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      chat_id: chatId,
      text,
      parse_mode: "HTML",
      disable_web_page_preview: true,
    }),
  });
  if (!resp.ok) {
    console.error("Telegram sendMessage failed:", resp.status, await resp.text());
    return false;
  }
  return true;
}

function formatStatus(user: UserEntry): string {
  const { zoom_out_clicks, radius_km, min_remaining_minutes, exclude_pokemon, schedule_paused } = user.settings;
  const burstUntil = user.tracking.burst_until ? Date.parse(user.tracking.burst_until) : NaN;
  const burstRemMin = !Number.isNaN(burstUntil) ? Math.min(30, Math.ceil((burstUntil - Date.now()) / 60_000)) : 0;
  const burstText = burstRemMin > 0 ? `進行中（剩約 ${burstRemMin} 分鐘）` : "未啟動";
  const radiusText = radius_km !== null ? `${radius_km} km` : "不額外限制（完整可視範圍）";
  const excludeText = exclude_pokemon.length > 0 ? exclude_pokemon.join("、") : "（無）";

  const locLines = user.location
    ? [
        `📍 <b>你的定位</b>：<code>${user.location.lat.toFixed(6)}, ${user.location.lng.toFixed(6)}</code>（更新於 ${user.location.updated_at}）`,
        `🗺️ <a href="https://www.google.com/maps/search/?api=1&query=${user.location.lat.toFixed(6)},${user.location.lng.toFixed(6)}">查看目前定位點</a>`,
      ]
    : ["📍 <b>你的定位</b>：尚未設定（請先在 Telegram 分享「位置」即可開始）"];

  return [
    "📊 <b>IV100 個人追蹤狀態</b>",
    ...locLines,
    `🔎 <b>縮放範圍</b>：定位後按 <code>−</code> ${zoom_out_clicks} 次`,
    `📏 <b>額外半徑上限</b>：${radiusText}`,
    `⏳ <b>最小剩餘時間</b>：${min_remaining_minutes} 分鐘`,
    `🚫 <b>排除清單</b>：${excludeText}`,
    `🕙 <b>每日 10–12 點排程</b>：${schedule_paused ? "⏸️ 已暫停" : "▶️ 正常啟用"}`,
    `⚡ <b>30 分鐘即時追蹤</b>：${burstText}`,
  ].join("\n");
}

function helpMessage(isAdmin: boolean): string {
  const lines = [
    "🤖 <b>報寶貝 IV100 追蹤 Bot 指令說明</b>",
    "• <b>直接分享「位置」</b>：更新你的座標並立即啟動 30 分鐘追蹤（每 10 分鐘掃一次）",
    "• <code>/scan</code>：立即執行單次掃描",
    "• <code>/stop</code>：提前中止你的 30 分鐘追蹤",
    "• <code>/status</code>：查看你的座標、範圍與排程狀態",
    "• <code>/zoom 3</code>：設定定位後縮小地圖的次數（0～6）",
    "• <code>/radius 1.5</code> 或 <code>/radius off</code>：設定或關閉額外公里數過濾",
    "• <code>/exclude</code>：查看排除清單",
    "• <code>/exclude add 波波 小拉達</code>：新增排除寶可夢",
    "• <code>/exclude remove 波波</code>：移除排除寶可夢",
    "• <code>/exclude clear</code>：清空排除清單",
    "• <code>/pause</code> / <code>/resume</code>：暫停或恢復你的每日 10:00–12:00 排程",
  ];
  if (isAdmin) {
    lines.push(
      "",
      "👑 <b>管理員專用指令</b>",
      "• <code>/allow 好友ChatID</code>：開通親友白名單",
      "• <code>/disallow 好友ChatID</code>：移除親友白名單",
      "• <code>/users</code>：查看所有白名單成員與狀態",
    );
  }
  return lines.join("\n");
}

async function handleTextCommand(
  env: Env,
  state: StateJson,
  chatId: string,
  adminChatId: string,
  rawText: string,
): Promise<string> {
  const parts = rawText.trim().split(/\s+/);
  const cmd = parts[0].split("@")[0].toLowerCase();
  const args = parts.slice(1);
  const isAdmin = chatId === adminChatId;

  if (!state.users[chatId]) {
    state.users[chatId] = defaultUserEntry(null);
  }
  const user = state.users[chatId];

  // Admin-only whitelist management commands
  if (cmd === "/allow" || cmd === "/disallow" || cmd === "/users") {
    if (!isAdmin) {
      return "⛔ 此指令僅限管理員使用。";
    }
    if (cmd === "/users") {
      const rows = state.whitelist.map((uid) => {
        const u = state.users[uid];
        const roleTag = uid === adminChatId ? "👑" : "👤";
        if (!u || !u.location) return `${roleTag} <code>${uid}</code>：尚未傳送位置`;
        const pausedTag = u.settings.schedule_paused ? "⏸️暫停" : "▶️啟用";
        const burstUntil = u.tracking.burst_until ? Date.parse(u.tracking.burst_until) : NaN;
        const burstTag = !Number.isNaN(burstUntil) && burstUntil > Date.now() ? " ⚡追蹤中" : "";
        return `${roleTag} <code>${uid}</code>：(${u.location.lat.toFixed(3)}, ${u.location.lng.toFixed(3)}) [${pausedTag}${burstTag}]`;
      });
      return ["👥 <b>目前白名單成員</b>", ...rows].join("\n");
    }

    const targetId = (args[0] ?? "").trim();
    if (!/^-?\d+$/.test(targetId)) {
      return `用法：<code>${cmd} 好友的數字ChatID</code>`;
    }
    if (cmd === "/allow") {
      if (!state.whitelist.includes(targetId)) {
        state.whitelist.push(targetId);
      }
      if (!state.users[targetId]) {
        state.users[targetId] = defaultUserEntry(null);
      }
      await saveState(env, state);
      const dmSent = await sendTelegramReply(
        env,
        targetId,
        "🎉 管理員已為你開通 <b>IV100 寶可夢通知 Bot</b>！\n請先在對話框分享你的「位置」，系統就會開始追蹤並回報結果。",
      );
      return dmSent
        ? `✅ 已開通白名單 <code>${targetId}</code>，並已私訊通知對方。`
        : `✅ 已開通白名單 <code>${targetId}</code>（對方尚未對 Bot 按過 Start，請提醒對方先點 Start 並傳送位置）。`;
    }
    if (targetId === adminChatId) {
      return "⚠️ 無法移除管理員自己的帳號。";
    }
    state.whitelist = state.whitelist.filter((id) => id !== targetId);
    if (state.users[targetId]) {
      state.users[targetId].tracking.burst_until = null;
      state.users[targetId].tracking.notify_empty_once = false;
    }
    await saveState(env, state);
    return `🗑️ 已將 <code>${targetId}</code> 移出白名單並停止其追蹤。`;
  }

  switch (cmd) {
    case "/start":
    case "/help":
      return helpMessage(isAdmin);

    case "/status":
      return formatStatus(user);

    case "/scan":
      if (!user.location) {
        return "📍 你尚未設定定位！請先在 Telegram 分享你的「位置」，就會自動立即掃描一次。";
      }
      user.tracking.notify_empty_once = true;
      await saveState(env, state);
      await triggerWorkflow(env, "scan");
      return "🔍 已為你觸發單次掃描，約 20～40 秒後會回報結果，請稍候。";

    case "/stop":
      user.tracking.burst_until = null;
      user.tracking.notify_empty_once = false;
      await saveState(env, state);
      return "🛑 已停止你的 30 分鐘即時追蹤。";

    case "/pause":
      user.settings.schedule_paused = true;
      await saveState(env, state);
      return "⏸️ 已暫停你的每日 10:00～12:00 自動排程（手動 /scan 與分享位置仍可使用）。";

    case "/resume":
      user.settings.schedule_paused = false;
      await saveState(env, state);
      return "▶️ 已恢復你的每日 10:00～12:00 自動排程。";

    case "/zoom": {
      const val = Number.parseInt(args[0] ?? "", 10);
      if (Number.isNaN(val) || val < 0 || val > 6) {
        return "用法：<code>/zoom 3</code>（請輸入 0 到 6 之間的整數）";
      }
      user.settings.zoom_out_clicks = val;
      await saveState(env, state);
      return `🔎 已將你的縮放次數更新為定位後按 <code>−</code> <b>${val} 次</b>。`;
    }

    case "/radius": {
      const arg = (args[0] ?? "").toLowerCase();
      if (!arg) {
        const cur = user.settings.radius_km !== null ? `${user.settings.radius_km} km` : "關閉（掃描完整可視範圍）";
        return `目前你的額外半徑過濾：<b>${cur}</b>\n用法：<code>/radius 1.5</code> 或 <code>/radius off</code>`;
      }
      if (arg === "off" || arg === "none" || arg === "0") {
        user.settings.radius_km = null;
        await saveState(env, state);
        return "📏 已關閉你的額外半徑限制，改以縮放後完整可視範圍為準。";
      }
      const km = Number.parseFloat(arg);
      if (Number.isNaN(km) || km <= 0 || km > 20) {
        return "用法：<code>/radius 1.5</code>（0.1～20 公里）或 <code>/radius off</code>";
      }
      user.settings.radius_km = km;
      await saveState(env, state);
      return `📏 已設定你的額外最大半徑過濾為 <b>${km} km</b>。`;
    }

    case "/exclude": {
      const sub = (args[0] ?? "").toLowerCase();
      const targets = args.slice(1).filter(Boolean);
      const list = user.settings.exclude_pokemon;

      if (!sub || sub === "list") {
        const cur = list.length > 0 ? list.join("、") : "（目前無排除項目）";
        return `🚫 <b>你目前的排除清單</b>：${cur}\n用法：<code>/exclude add 名稱</code>、<code>/exclude remove 名稱</code>、<code>/exclude clear</code>`;
      }
      if (sub === "clear") {
        user.settings.exclude_pokemon = [];
        await saveState(env, state);
        return "🧹 已清空你的排除清單。";
      }
      if (sub === "add" && targets.length > 0) {
        const merged = Array.from(new Set([...list, ...targets]));
        user.settings.exclude_pokemon = merged;
        await saveState(env, state);
        return `🚫 已加入你的排除清單：${targets.join("、")}\n目前清單：${merged.join("、")}`;
      }
      if (sub === "remove" && targets.length > 0) {
        const removeSet = new Set(targets);
        const next = list.filter((item) => !removeSet.has(item));
        user.settings.exclude_pokemon = next;
        await saveState(env, state);
        return `✅ 已從你的清單移除：${targets.join("、")}\n目前清單：${next.length > 0 ? next.join("、") : "（無）"}`;
      }
      return "用法：<code>/exclude add 波波 小拉達</code>、<code>/exclude remove 波波</code> 或 <code>/exclude clear</code>";
    }

    default:
      return "未識別的指令，輸入 <code>/help</code> 查看可用功能。";
  }
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    if (request.method === "GET") {
      return new Response("OK", { status: 200 });
    }
    if (request.method !== "POST") {
      return new Response("Method Not Allowed", { status: 405 });
    }

    if (env.TELEGRAM_WEBHOOK_SECRET) {
      const headerSecret = request.headers.get("X-Telegram-Bot-Api-Secret-Token");
      if (headerSecret !== env.TELEGRAM_WEBHOOK_SECRET) {
        return new Response("Unauthorized", { status: 401 });
      }
    }

    let update: TelegramUpdate;
    try {
      update = (await request.json()) as TelegramUpdate;
    } catch {
      return new Response("Bad Request", { status: 400 });
    }

    const msg = update.message;
    if (!msg) {
      return new Response("OK", { status: 200 });
    }

    const chatId = String(msg.chat.id);
    const baseIds = parseBaseAllowedIds(env);
    const adminChatId = baseIds[0] || "";

    try {
      const state = await loadState(env, adminChatId, baseIds);
      const allowedSet = new Set<string>([...baseIds, ...state.whitelist]);

      if (!allowedSet.has(chatId)) {
        await sendTelegramReply(
          env,
          chatId,
          `🔒 此機器人僅限白名單親友使用。\n你的 Chat ID 為：<code>${chatId}</code>\n請將這串數字傳給管理員，請對方輸入 <code>/allow ${chatId}</code> 即可開通！`,
        );
        return new Response("OK", { status: 200 });
      }

      if (!state.users[chatId]) {
        state.users[chatId] = defaultUserEntry(null);
      }

      if (msg.location) {
        const { latitude, longitude } = msg.location;
        const user = state.users[chatId];
        user.location = {
          lat: latitude,
          lng: longitude,
          updated_at: nowTaipeiIso(),
        };
        user.tracking.burst_until = nowTaipeiIso(32);
        user.tracking.notify_empty_once = true;
        await saveState(env, state);
        await triggerWorkflow(env, "burst");

        await sendTelegramReply(
          env,
          chatId,
          [
            "📍 <b>已更新你的定位並啟動 30 分鐘即時追蹤！</b>",
            `座標：<code>${latitude.toFixed(6)}, ${longitude.toFixed(6)}</code>`,
            `範圍：定位後按 <code>−</code> ${user.settings.zoom_out_clicks} 次`,
            "⏱️ 接下來 30 分鐘內每 10 分鐘自動掃描一次（首輪完成後會回報結果）。",
          ].join("\n"),
        );
        return new Response("OK", { status: 200 });
      }

      if (msg.text) {
        const reply = await handleTextCommand(env, state, chatId, adminChatId, msg.text);
        await sendTelegramReply(env, chatId, reply);
      }
    } catch (err) {
      console.error("Webhook processing error:", err);
      await sendTelegramReply(
        env,
        chatId,
        `⚠️ 指令處理失敗：<code>${err instanceof Error ? err.message.slice(0, 150) : "Unknown error"}</code>`,
      );
    }

    return new Response("OK", { status: 200 });
  },

  async scheduled(_controller: ScheduledController, env: Env, ctx: ExecutionContext): Promise<void> {
    ctx.waitUntil(
      (async () => {
        const baseIds = parseBaseAllowedIds(env);
        const adminChatId = baseIds[0] || "";
        const state = await loadState(env, adminChatId, baseIds);
        const allowedSet = new Set<string>([...baseIds, ...state.whitelist]);
        const hasActiveDailyUser = Object.entries(state.users).some(
          ([uid, u]) => allowedSet.has(uid) && u.location !== null && !u.settings.schedule_paused,
        );
        if (!hasActiveDailyUser) {
          return;
        }
        await triggerWorkflow(env, "daily");
      })(),
    );
  },
};

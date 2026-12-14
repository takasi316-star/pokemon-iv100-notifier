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

interface StateJson {
  location: {
    lat: number;
    lng: number;
    updated_at: string;
  };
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
    active_run_id: string | null;
  };
  notified_spawns: Record<string, string>;
  health: {
    consecutive_failures: number;
    last_alert_at: string | null;
  };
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

function defaultState(): StateJson {
  return {
    location: {
      lat: 25.033964,
      lng: 121.564468,
      updated_at: nowTaipeiIso(),
    },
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
      active_run_id: null,
    },
    notified_spawns: {},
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

async function loadState(env: Env): Promise<StateJson> {
  const resp = await fetch(`https://api.github.com/gists/${env.GIST_ID}`, {
    headers: githubHeaders(env.GIST_TOKEN),
  });
  if (!resp.ok) {
    throw new Error(`Failed to load Gist (${resp.status})`);
  }
  const data = (await resp.json()) as { files?: Record<string, { content?: string }> };
  const raw = data.files?.[GIST_FILENAME]?.content;
  const base = defaultState();
  if (!raw) return base;

  const parsed = JSON.parse(raw) as Partial<StateJson>;
  return {
    location: { ...base.location, ...(parsed.location || {}) },
    settings: { ...base.settings, ...(parsed.settings || {}) },
    tracking: { ...base.tracking, ...(parsed.tracking || {}) },
    notified_spawns: parsed.notified_spawns || {},
    health: { ...base.health, ...(parsed.health || {}) },
  };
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

async function sendTelegramReply(env: Env, chatId: string, text: string): Promise<void> {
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
  }
}

function formatStatus(state: StateJson): string {
  const { lat, lng, updated_at } = state.location;
  const { zoom_out_clicks, radius_km, min_remaining_minutes, exclude_pokemon, schedule_paused } = state.settings;
  const burstUntil = state.tracking.burst_until ? Date.parse(state.tracking.burst_until) : NaN;
  const burstRemMin = !Number.isNaN(burstUntil) ? Math.ceil((burstUntil - Date.now()) / 60_000) : 0;
  const burstText = burstRemMin > 0 ? `進行中（剩約 ${burstRemMin} 分鐘）` : "未啟動";
  const radiusText = radius_km !== null ? `${radius_km} km` : "不額外限制（完整可視範圍）";
  const excludeText = exclude_pokemon.length > 0 ? exclude_pokemon.join("、") : "（無）";
  const mapsUrl = `https://www.google.com/maps/search/?api=1&query=${lat.toFixed(6)},${lng.toFixed(6)}`;

  return [
    "📊 <b>IV100 追蹤系統目前狀態</b>",
    `📍 <b>定位</b>：<code>${lat.toFixed(6)}, ${lng.toFixed(6)}</code>（更新於 ${updated_at}）`,
    `🗺️ <a href="${mapsUrl}">查看目前定位點</a>`,
    `🔎 <b>縮放範圍</b>：定位後按 <code>−</code> ${zoom_out_clicks} 次`,
    `📏 <b>額外半徑上限</b>：${radiusText}`,
    `⏳ <b>最小剩餘時間</b>：${min_remaining_minutes} 分鐘`,
    `🚫 <b>排除清單</b>：${excludeText}`,
    `🕙 <b>每日 10–12 點排程</b>：${schedule_paused ? "⏸️ 已暫停" : "▶️ 正常啟用"}`,
    `⚡ <b>30 分鐘即時追蹤</b>：${burstText}`,
  ].join("\n");
}

function helpMessage(): string {
  return [
    "🤖 <b>報寶貝 IV100 追蹤 Bot 指令說明</b>",
    "• <b>直接分享「位置」</b>：更新座標並立即啟動 30 分鐘追蹤（每 10 分鐘掃一次）",
    "• <code>/scan</code>：立即執行單次掃描",
    "• <code>/stop</code>：提前中止進行中的 30 分鐘追蹤",
    "• <code>/status</code>：查看目前座標、範圍與排程狀態",
    "• <code>/zoom 3</code>：設定定位後縮小地圖的次數（0～6）",
    "• <code>/radius 1.5</code> 或 <code>/radius off</code>：設定或關閉額外公里數過濾",
    "• <code>/exclude</code>：查看排除清單",
    "• <code>/exclude add 波波 小拉達</code>：新增排除寶可夢",
    "• <code>/exclude remove 波波</code>：移除排除寶可夢",
    "• <code>/exclude clear</code>：清空排除清單",
    "• <code>/pause</code> / <code>/resume</code>：暫停或恢復每日 10:00–12:00 自動排程",
  ].join("\n");
}

async function handleTextCommand(env: Env, state: StateJson, rawText: string): Promise<string> {
  const parts = rawText.trim().split(/\s+/);
  const cmd = parts[0].split("@")[0].toLowerCase();
  const args = parts.slice(1);

  switch (cmd) {
    case "/start":
    case "/help":
      return helpMessage();

    case "/status":
      return formatStatus(state);

    case "/scan":
      state.tracking.notify_empty_once = true;
      await saveState(env, state);
      await triggerWorkflow(env, "scan");
      return "🔍 已觸發單次掃描，約 20～40 秒後會回報結果，請稍候。";

    case "/stop":
      state.tracking.burst_until = null;
      state.tracking.notify_empty_once = false;
      await saveState(env, state);
      return "🛑 已停止目前的 30 分鐘即時追蹤。";

    case "/pause":
      state.settings.schedule_paused = true;
      await saveState(env, state);
      return "⏸️ 已暫停每日 10:00～12:00 自動排程（手動 /scan 與分享位置仍可使用）。";

    case "/resume":
      state.settings.schedule_paused = false;
      await saveState(env, state);
      return "▶️ 已恢復每日 10:00～12:00 自動排程。";

    case "/zoom": {
      const val = Number.parseInt(args[0] ?? "", 10);
      if (Number.isNaN(val) || val < 0 || val > 6) {
        return "用法：<code>/zoom 3</code>（請輸入 0 到 6 之間的整數）";
      }
      state.settings.zoom_out_clicks = val;
      await saveState(env, state);
      return `🔎 已將縮放次數更新為定位後按 <code>−</code> <b>${val} 次</b>。`;
    }

    case "/radius": {
      const arg = (args[0] ?? "").toLowerCase();
      if (!arg) {
        const cur = state.settings.radius_km !== null ? `${state.settings.radius_km} km` : "關閉（掃描完整可視範圍）";
        return `目前額外半徑過濾：<b>${cur}</b>\n用法：<code>/radius 1.5</code> 或 <code>/radius off</code>`;
      }
      if (arg === "off" || arg === "none" || arg === "0") {
        state.settings.radius_km = null;
        await saveState(env, state);
        return "📏 已關閉額外半徑限制，改以縮放後完整可視範圍為準。";
      }
      const km = Number.parseFloat(arg);
      if (Number.isNaN(km) || km <= 0 || km > 20) {
        return "用法：<code>/radius 1.5</code>（0.1～20 公里）或 <code>/radius off</code>";
      }
      state.settings.radius_km = km;
      await saveState(env, state);
      return `📏 已設定額外最大半徑過濾為 <b>${km} km</b>。`;
    }

    case "/exclude": {
      const sub = (args[0] ?? "").toLowerCase();
      const targets = args.slice(1).filter(Boolean);
      const list = state.settings.exclude_pokemon;

      if (!sub || sub === "list") {
        const cur = list.length > 0 ? list.join("、") : "（目前無排除項目）";
        return `🚫 <b>目前排除清單</b>：${cur}\n用法：<code>/exclude add 名稱</code>、<code>/exclude remove 名稱</code>、<code>/exclude clear</code>`;
      }
      if (sub === "clear") {
        state.settings.exclude_pokemon = [];
        await saveState(env, state);
        return "🧹 已清空排除清單。";
      }
      if (sub === "add" && targets.length > 0) {
        const merged = Array.from(new Set([...list, ...targets]));
        state.settings.exclude_pokemon = merged;
        await saveState(env, state);
        return `🚫 已加入排除清單：${targets.join("、")}\n目前清單：${merged.join("、")}`;
      }
      if (sub === "remove" && targets.length > 0) {
        const removeSet = new Set(targets);
        const next = list.filter((item) => !removeSet.has(item));
        state.settings.exclude_pokemon = next;
        await saveState(env, state);
        return `✅ 已移除：${targets.join("、")}\n目前清單：${next.length > 0 ? next.join("、") : "（無）"}`;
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
    if (chatId !== String(env.ALLOWED_CHAT_ID)) {
      return new Response("OK", { status: 200 });
    }

    try {
      const state = await loadState(env);

      if (msg.location) {
        const { latitude, longitude } = msg.location;
        state.location = {
          lat: latitude,
          lng: longitude,
          updated_at: nowTaipeiIso(),
        };
        state.tracking.burst_until = nowTaipeiIso(30);
        state.tracking.notify_empty_once = true;
        await saveState(env, state);
        await triggerWorkflow(env, "burst");

        await sendTelegramReply(
          env,
          chatId,
          [
            "📍 <b>已更新定位並啟動 30 分鐘即時追蹤！</b>",
            `座標：<code>${latitude.toFixed(6)}, ${longitude.toFixed(6)}</code>`,
            `範圍：定位後按 <code>−</code> ${state.settings.zoom_out_clicks} 次`,
            "⏱️ 接下來 30 分鐘內每 10 分鐘自動掃描一次（首輪完成後會回報結果）。",
          ].join("\n"),
        );
        return new Response("OK", { status: 200 });
      }

      if (msg.text) {
        const reply = await handleTextCommand(env, state, msg.text);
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
        const state = await loadState(env);
        if (state.settings.schedule_paused) {
          return;
        }
        await triggerWorkflow(env, "daily");
      })(),
    );
  },
};

/**
 * Real Fetch API client for BloomReserve FastAPI backend.
 *
 * Security & Transaction Invariants:
 * - Relies strictly on server-issued HttpOnly session cookies (`credentials: 'same-origin'`).
 * - Never sends client-supplied workspace IDs or roles as authentication headers.
 * - Never silently retries mutating requests (POST/PATCH) where ambiguity could cause double booking.
 */

export class ApiError extends Error {
  constructor(message, { status = 0, detail = null, networkError = false, timeout = false } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.networkError = networkError;
    this.timeout = timeout;
  }
}

let sessionExpiredHandler = null;

export function setSessionExpiredHandler(fn) {
  sessionExpiredHandler = typeof fn === "function" ? fn : null;
}

function formatErrorDetail(payload, fallback) {
  if (!payload) return fallback;
  if (typeof payload.detail === "string" && payload.detail.trim()) return payload.detail;
  if (payload.detail && typeof payload.detail === "object" && !Array.isArray(payload.detail)) {
    const msg = typeof payload.detail.message === "string" ? payload.detail.message.trim() : "";
    const reasons = Array.isArray(payload.detail.reasons) ? payload.detail.reasons.filter(Boolean) : [];
    if (msg && reasons.length > 0) return `${msg} (${reasons.join(", ")})`;
    if (msg) return msg;
    if (reasons.length > 0) return reasons.join(", ");
  }
  if (Array.isArray(payload.detail) && payload.detail.length > 0) {
    return payload.detail
      .map((item) => {
        const loc = Array.isArray(item.loc) ? item.loc.slice(1).join(".") : "";
        return loc ? `${loc}: ${item.msg}` : item.msg;
      })
      .join("; ");
  }
  if (typeof payload.message === "string" && payload.message.trim()) return payload.message;
  return fallback;
}

async function request(path, options = {}) {
  const {
    method = "GET",
    json = undefined,
    formData = undefined,
    timeoutMs = 20000,
    suppressAuthHandler = false,
  } = options;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  const headers = { Accept: "application/json" };
  let body;
  if (formData !== undefined) {
    body = formData;
  } else if (json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(json);
  }

  let response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body,
      credentials: "same-origin",
      signal: controller.signal,
    });
  } catch (err) {
    clearTimeout(timer);
    if (err && err.name === "AbortError") {
      throw new ApiError("Request timed out. Check connection and verify server state before retrying.", {
        timeout: true,
        networkError: true,
      });
    }
    throw new ApiError("Network unavailable. Changes were not confirmed by the server.", {
      networkError: true,
    });
  } finally {
    clearTimeout(timer);
  }

  const contentType = response.headers.get("content-type") || "";
  let data = null;
  if (contentType.includes("application/json")) {
    try {
      data = await response.json();
    } catch {
      data = null;
    }
  } else {
    try {
      const txt = await response.text();
      data = txt ? { detail: txt.slice(0, 300) } : null;
    } catch {
      data = null;
    }
  }

  if (!response.ok) {
    const message = formatErrorDetail(data, `Request failed (HTTP ${response.status})`);
    const rawDetail = data && data.detail !== undefined ? data.detail : message;
    if (response.status === 401 && !suppressAuthHandler && sessionExpiredHandler) {
      sessionExpiredHandler(message);
    }
    throw new ApiError(message, { status: response.status, detail: rawDetail });
  }

  return data;
}

export const api = {
  health: () => request("/health", { suppressAuthHandler: true, timeoutMs: 8000 }),

  // Sessions & Workspace (server-issued HttpOnly cookie)
  createDemoSession: (role = "farmer") =>
    request("/api/sessions/demo", { method: "POST", json: { role }, suppressAuthHandler: true }),

  getMySession: () => request("/api/sessions/me", { suppressAuthHandler: true }),

  switchDemoRole: (role) =>
    request("/api/sessions/demo/switch-role", { method: "POST", json: { role } }),

  getWorkspace: (workspaceId) => request(`/api/workspaces/${encodeURIComponent(workspaceId)}`),

  // Harvests
  listHarvests: () => request("/api/harvests"),

  getHarvest: (lotId) => request(`/api/harvests/${encodeURIComponent(lotId)}`),

  createHarvest: (payload) =>
    request("/api/harvests", { method: "POST", json: payload }),

  inspectHarvest: (lotId, imageBlob, filename, expectedLotVersion = null) => {
    const fd = new FormData();
    fd.append("image", imageBlob, filename || "harvest.jpg");
    if (expectedLotVersion !== null && expectedLotVersion !== undefined) {
      fd.append("expected_lot_version", String(expectedLotVersion));
    }
    return request(`/api/harvests/${encodeURIComponent(lotId)}/inspect`, {
      method: "POST",
      formData: fd,
      timeoutMs: 35000,
    });
  },

  // Voice STT Extraction & TTS
  voiceSttExtract: (audioBlob, filename, { languageHint = "bn", includeTts = true, ttsContainer = "mp3" } = {}) => {
    const fd = new FormData();
    fd.append("audio", audioBlob, filename || "speech.webm");
    fd.append("language_hint", languageHint);
    fd.append("include_tts_confirmation", includeTts ? "true" : "false");
    fd.append("tts_container", ttsContainer);
    return request("/api/voice/stt-extract", {
      method: "POST",
      formData: fd,
      timeoutMs: 40000,
    });
  },

  voiceTts: ({ proposalId = null, text = null, language = "bn-IN", container = "mp3" }) => {
    const payload = { language, container };
    if (proposalId) payload.proposal_id = proposalId;
    else payload.text = text;
    return request("/api/voice/tts", {
      method: "POST",
      json: payload,
      timeoutMs: 20000,
    });
  },

  // Buyers (role isolated by backend)
  listBuyers: () => request("/api/buyers"),

  createBuyer: (payload) => request("/api/buyers", { method: "POST", json: payload }),

  updateBuyer: (buyerId, updates) =>
    request(`/api/buyers/${encodeURIComponent(buyerId)}`, { method: "PATCH", json: updates }),

  // Orders (never silently retry)
  listOrders: () => request("/api/orders"),

  createOrder: (payload) =>
    request("/api/orders", { method: "POST", json: payload, timeoutMs: 15000 }),

  cancelOrder: (orderId) =>
    request(`/api/orders/${encodeURIComponent(orderId)}/cancel`, { method: "POST", timeoutMs: 20000 }),

  // Recovery proposals (never silently retry approve/reject)
  proposeRecovery: (lotId, { triggerReason = "manual_recheck", includeExternalContacts = true } = {}) =>
    request(`/api/recovery/${encodeURIComponent(lotId)}/propose`, {
      method: "POST",
      json: {
        trigger_reason: triggerReason,
        include_external_contacts: includeExternalContacts,
      },
      timeoutMs: 25000,
    }),

  getRecovery: (proposalId) => request(`/api/recovery/${encodeURIComponent(proposalId)}`),

  approveRecovery: (proposalId) =>
    request(`/api/recovery/${encodeURIComponent(proposalId)}/approve`, {
      method: "POST",
      timeoutMs: 20000,
    }),

  rejectRecovery: (proposalId) =>
    request(`/api/recovery/${encodeURIComponent(proposalId)}/reject`, {
      method: "POST",
      timeoutMs: 20000,
    }),
};

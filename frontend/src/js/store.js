/**
 * Client-side preference & IndexedDB offline draft storage.
 * SECURITY BOUNDARY: Never stores or trusts roles/workspace IDs as auth authority.
 * Server-issued HttpOnly cookie + /api/sessions/me is always authoritative.
 */

const PREF_KEY = "bloomreserve_prefs_v1";
const PROPOSAL_MAP_KEY = "bloomreserve_proposals_v1";
const DB_NAME = "bloomreserve_offline_v1";
const DB_VERSION = 1;
const DRAFT_STORE = "harvest_drafts";

export function loadPrefs() {
  try {
    const raw = JSON.parse(localStorage.getItem(PREF_KEY) || "{}");
    return {
      lang: ["bn", "en", "hi", "sat"].includes(raw.lang) ? raw.lang : "bn",
      speechLang: ["auto", "bn", "hi", "en", "mixed"].includes(raw.speechLang) ? raw.speechLang : "bn",
      audioEnabled: raw.audioEnabled !== false,
      onboarded: Boolean(raw.onboarded),
    };
  } catch {
    return { lang: "bn", speechLang: "bn", audioEnabled: true, onboarded: false };
  }
}

export function savePrefs(patch) {
  const next = { ...loadPrefs(), ...patch };
  try {
    localStorage.setItem(PREF_KEY, JSON.stringify(next));
  } catch {
    // Ignore storage quota errors in restricted browsers.
  }
  return next;
}

/** Remember server-returned proposal IDs strictly per (workspaceId, lotId).
 *  No cross-lot `_latest` fallback is stored or permitted (P3-01).
 */
const FORBIDDEN_KEYS = new Set(["_latest", "__proto__", "constructor", "prototype"]);

function isSafeKey(key) {
  return typeof key === "string" && key.length > 0 && !FORBIDDEN_KEYS.has(key);
}

export function saveProposalRef(workspaceId, lotId, proposalId, trace = null) {
  if (!isSafeKey(workspaceId) || !isSafeKey(lotId) || !isSafeKey(proposalId)) return;
  try {
    const all = JSON.parse(sessionStorage.getItem(PROPOSAL_MAP_KEY) || "{}");
    const wsMap =
      Object.prototype.hasOwnProperty.call(all, workspaceId) && all[workspaceId] && typeof all[workspaceId] === "object"
        ? all[workspaceId]
        : {};
    wsMap[lotId] = { proposalId, lotId, workspaceId, trace, savedAt: new Date().toISOString() };
    all[workspaceId] = wsMap;
    sessionStorage.setItem(PROPOSAL_MAP_KEY, JSON.stringify(all));
  } catch {
    // Ignore storage errors.
  }
}

export function getProposalRef(workspaceId, lotId) {
  if (!isSafeKey(workspaceId) || !isSafeKey(lotId)) return null;
  try {
    const all = JSON.parse(sessionStorage.getItem(PROPOSAL_MAP_KEY) || "{}");
    if (!Object.prototype.hasOwnProperty.call(all, workspaceId)) return null;
    const wsMap = all[workspaceId];
    if (!wsMap || typeof wsMap !== "object") return null;
    if (!Object.prototype.hasOwnProperty.call(wsMap, lotId)) return null;
    const ref = wsMap[lotId];
    if (!ref || typeof ref !== "object" || !ref.proposalId) return null;
    if (ref.workspaceId && ref.workspaceId !== workspaceId) return null;
    if (ref.lotId && ref.lotId !== lotId) return null;
    return ref;
  } catch {
    return null;
  }
}

export function clearWorkspaceProposals(workspaceId) {
  if (!workspaceId) return;
  try {
    const all = JSON.parse(sessionStorage.getItem(PROPOSAL_MAP_KEY) || "{}");
    delete all[workspaceId];
    sessionStorage.setItem(PROPOSAL_MAP_KEY, JSON.stringify(all));
  } catch {
    // Ignore storage errors.
  }
}

function openDraftDb() {
  return new Promise((resolve, reject) => {
    if (!("indexedDB" in window)) {
      reject(new Error("IndexedDB unavailable"));
      return;
    }
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(DRAFT_STORE)) {
        db.createObjectStore(DRAFT_STORE, { keyPath: "client_request_id" });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error("IndexedDB open failed"));
  });
}

export async function saveOfflineDraft(draft) {
  const record = {
    ...draft,
    client_request_id: draft.client_request_id || crypto.randomUUID(),
    saved_at: new Date().toISOString(),
    sync_status: draft.sync_status || "local_draft_unconfirmed",
  };
  const db = await openDraftDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(DRAFT_STORE, "readwrite");
    tx.objectStore(DRAFT_STORE).put(record);
    tx.oncomplete = () => {
      db.close();
      resolve(record);
    };
    tx.onerror = () => {
      db.close();
      reject(tx.error || new Error("Failed to save draft"));
    };
  });
}

export async function listOfflineDrafts() {
  try {
    const db = await openDraftDb();
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(DRAFT_STORE, "readonly");
      const req = tx.objectStore(DRAFT_STORE).getAll();
      req.onsuccess = () => {
        db.close();
        const rows = Array.isArray(req.result) ? req.result : [];
        rows.sort((a, b) => String(b.saved_at || "").localeCompare(String(a.saved_at || "")));
        resolve(rows);
      };
      req.onerror = () => {
        db.close();
        reject(req.error || new Error("Failed to list drafts"));
      };
    });
  } catch {
    return [];
  }
}

export async function deleteOfflineDraft(clientRequestId) {
  if (!clientRequestId) return;
  try {
    const db = await openDraftDb();
    await new Promise((resolve, reject) => {
      const tx = db.transaction(DRAFT_STORE, "readwrite");
      tx.objectStore(DRAFT_STORE).delete(clientRequestId);
      tx.oncomplete = () => {
        db.close();
        resolve();
      };
      tx.onerror = () => {
        db.close();
        reject(tx.error || new Error("Failed to delete draft"));
      };
    });
  } catch {
    // Best-effort cleanup.
  }
}

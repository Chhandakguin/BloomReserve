/**
 * Client-side preference & IndexedDB offline draft storage.
 * SECURITY BOUNDARY: Never stores or trusts roles/workspace IDs as auth authority.
 * Server-issued HttpOnly cookie + /api/sessions/me is always authoritative.
 */

const PREF_KEY = "bloomreserve_prefs_v1";
const PROPOSAL_MAP_KEY = "bloomreserve_proposals_v1";
const DECISION_MARKER_KEY = "bloomreserve_decision_markers_v1";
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

/**
 * Optional sessionStorage persistence for proposal references (P3-01).
 * In-memory RecoveryStateManager is ALWAYS the single source of truth.
 * Storage exceptions (QuotaExceededError, SecurityError, corrupt JSON) are
 * returned explicitly and never allowed to corrupt or roll back in-memory state.
 */
const FORBIDDEN_KEYS = new Set(["_latest", "__proto__", "constructor", "prototype"]);

export function isSafeStorageKey(key) {
  return typeof key === "string" && key.length > 0 && !FORBIDDEN_KEYS.has(key);
}

// In-memory authoritative fallback mirror for direct store.js callers & tests.
const memoryProposalRefs = new Map();
const clearedWorkspaceSet = new Set();

function memKey(workspaceId, lotId) {
  return `${workspaceId}::${lotId}`;
}

export function resetMemoryProposalStore() {
  memoryProposalRefs.clear();
  clearedWorkspaceSet.clear();
}

export function persistProposalRef(workspaceId, lotId, proposalId, trace = null) {
  if (!isSafeStorageKey(workspaceId) || !isSafeStorageKey(lotId) || !isSafeStorageKey(proposalId)) {
    return { ok: false, error: "invalid_key" };
  }
  const entry = { proposalId, lotId, workspaceId, trace, savedAt: new Date().toISOString() };
  try {
    const raw = sessionStorage.getItem(PROPOSAL_MAP_KEY);
    const all = raw ? JSON.parse(raw) : {};
    const safeAll = all && typeof all === "object" && !Array.isArray(all) ? all : {};
    const wsMap =
      Object.prototype.hasOwnProperty.call(safeAll, workspaceId) &&
      safeAll[workspaceId] &&
      typeof safeAll[workspaceId] === "object" &&
      !Array.isArray(safeAll[workspaceId])
        ? safeAll[workspaceId]
        : {};
    wsMap[lotId] = entry;
    safeAll[workspaceId] = wsMap;
    sessionStorage.setItem(PROPOSAL_MAP_KEY, JSON.stringify(safeAll));
    return { ok: true, error: null, entry };
  } catch (err) {
    return { ok: false, error: err?.name || err?.message || "storage_write_failed", entry };
  }
}

export function readPersistedProposalRef(workspaceId, lotId) {
  if (!isSafeStorageKey(workspaceId) || !isSafeStorageKey(lotId)) {
    return { ref: null, error: null };
  }
  try {
    const raw = sessionStorage.getItem(PROPOSAL_MAP_KEY);
    if (!raw) return { ref: null, error: null };
    const all = JSON.parse(raw);
    if (!all || typeof all !== "object" || !Object.prototype.hasOwnProperty.call(all, workspaceId)) {
      return { ref: null, error: null };
    }
    const wsMap = all[workspaceId];
    if (!wsMap || typeof wsMap !== "object" || !Object.prototype.hasOwnProperty.call(wsMap, lotId)) {
      return { ref: null, error: null };
    }
    const ref = wsMap[lotId];
    if (!ref || typeof ref !== "object" || !isSafeStorageKey(ref.proposalId)) {
      return { ref: null, error: null };
    }
    if (ref.workspaceId && ref.workspaceId !== workspaceId) return { ref: null, error: null };
    if (ref.lotId && ref.lotId !== lotId) return { ref: null, error: null };
    return { ref: { ...ref, workspaceId, lotId }, error: null };
  } catch (err) {
    return { ref: null, error: err?.name || err?.message || "storage_read_failed" };
  }
}

export function removePersistedProposalRef(workspaceId, lotId) {
  if (!isSafeStorageKey(workspaceId) || !isSafeStorageKey(lotId)) {
    return { ok: false, error: "invalid_key" };
  }
  try {
    const raw = sessionStorage.getItem(PROPOSAL_MAP_KEY);
    if (raw) {
      const all = JSON.parse(raw);
      if (
        all &&
        typeof all === "object" &&
        !Array.isArray(all) &&
        Object.prototype.hasOwnProperty.call(all, workspaceId) &&
        all[workspaceId] &&
        typeof all[workspaceId] === "object" &&
        Object.prototype.hasOwnProperty.call(all[workspaceId], lotId)
      ) {
        delete all[workspaceId][lotId];
        sessionStorage.setItem(PROPOSAL_MAP_KEY, JSON.stringify(all));
      }
    }
    const verify = readPersistedProposalRef(workspaceId, lotId);
    if (verify.error || verify.ref !== null) {
      return { ok: false, error: verify.error || "storage_remove_verify_failed" };
    }
    return { ok: true, error: null };
  } catch (err) {
    return { ok: false, error: err?.name || err?.message || "storage_remove_failed" };
  }
}

export function readDecisionMarker(workspaceId, lotId) {
  if (!isSafeStorageKey(workspaceId) || !isSafeStorageKey(lotId)) {
    return { marker: null, error: null };
  }
  try {
    const raw = sessionStorage.getItem(DECISION_MARKER_KEY);
    if (!raw) return { marker: null, error: null };
    const all = JSON.parse(raw);
    if (!all || typeof all !== "object" || Array.isArray(all)) {
      return { marker: null, error: "corrupt_decision_markers" };
    }
    if (!Object.prototype.hasOwnProperty.call(all, workspaceId)) {
      return { marker: null, error: null };
    }
    const wsMap = all[workspaceId];
    if (!wsMap || typeof wsMap !== "object" || Array.isArray(wsMap)) {
      return { marker: null, error: "corrupt_decision_markers" };
    }
    if (!Object.prototype.hasOwnProperty.call(wsMap, lotId)) {
      return { marker: null, error: null };
    }
    const marker = wsMap[lotId];
    if (
      !marker ||
      typeof marker !== "object" ||
      !isSafeStorageKey(marker.proposalId) ||
      !["approve", "reject"].includes(marker.action)
    ) {
      return { marker: null, error: "corrupt_decision_marker" };
    }
    if (String(marker.workspaceId) !== String(workspaceId) || String(marker.lotId) !== String(lotId)) {
      return { marker: null, error: "mismatched_decision_marker" };
    }
    return { marker: { ...marker }, error: null };
  } catch (err) {
    return { marker: null, error: err?.name || err?.message || "storage_read_failed" };
  }
}

export function persistDecisionMarker(workspaceId, lotId, proposalId, action) {
  if (
    !isSafeStorageKey(workspaceId) ||
    !isSafeStorageKey(lotId) ||
    !isSafeStorageKey(proposalId) ||
    !["approve", "reject"].includes(action)
  ) {
    return { ok: false, error: "invalid_marker" };
  }
  const marker = {
    workspaceId,
    lotId,
    proposalId,
    action,
    createdAt: new Date().toISOString(),
  };
  try {
    const raw = sessionStorage.getItem(DECISION_MARKER_KEY);
    const all = raw ? JSON.parse(raw) : {};
    if (!all || typeof all !== "object" || Array.isArray(all)) {
      return { ok: false, error: "corrupt_decision_markers" };
    }
    const wsMap =
      Object.prototype.hasOwnProperty.call(all, workspaceId) &&
      all[workspaceId] &&
      typeof all[workspaceId] === "object" &&
      !Array.isArray(all[workspaceId])
        ? all[workspaceId]
        : {};
    wsMap[lotId] = marker;
    all[workspaceId] = wsMap;
    sessionStorage.setItem(DECISION_MARKER_KEY, JSON.stringify(all));
    const verify = readDecisionMarker(workspaceId, lotId);
    if (
      verify.error ||
      !verify.marker ||
      String(verify.marker.proposalId) !== String(proposalId) ||
      verify.marker.action !== action
    ) {
      return { ok: false, error: verify.error || "storage_write_verify_failed" };
    }
    return { ok: true, error: null, marker };
  } catch (err) {
    return { ok: false, error: err?.name || err?.message || "storage_write_failed" };
  }
}

export function removeDecisionMarker(workspaceId, lotId, expectedProposalId = null) {
  if (!isSafeStorageKey(workspaceId) || !isSafeStorageKey(lotId)) {
    return { ok: false, error: "invalid_key" };
  }
  try {
    const raw = sessionStorage.getItem(DECISION_MARKER_KEY);
    if (raw) {
      const all = JSON.parse(raw);
      if (
        all &&
        typeof all === "object" &&
        !Array.isArray(all) &&
        Object.prototype.hasOwnProperty.call(all, workspaceId) &&
        all[workspaceId] &&
        typeof all[workspaceId] === "object" &&
        Object.prototype.hasOwnProperty.call(all[workspaceId], lotId)
      ) {
        const cur = all[workspaceId][lotId];
        if (!expectedProposalId || !cur || String(cur.proposalId) === String(expectedProposalId)) {
          delete all[workspaceId][lotId];
          sessionStorage.setItem(DECISION_MARKER_KEY, JSON.stringify(all));
        }
      }
    }
    const verify = readDecisionMarker(workspaceId, lotId);
    if (verify.error) {
      return { ok: false, error: verify.error };
    }
    if (verify.marker && (!expectedProposalId || String(verify.marker.proposalId) === String(expectedProposalId))) {
      return { ok: false, error: "storage_remove_verify_failed" };
    }
    return { ok: true, error: null };
  } catch (err) {
    return { ok: false, error: err?.name || err?.message || "storage_remove_failed" };
  }
}

export function removePersistedWorkspaceProposals(workspaceId) {
  if (!isSafeStorageKey(workspaceId)) return { ok: false, error: "invalid_key" };
  try {
    const raw = sessionStorage.getItem(PROPOSAL_MAP_KEY);
    if (raw) {
      const all = JSON.parse(raw);
      if (all && typeof all === "object" && Object.prototype.hasOwnProperty.call(all, workspaceId)) {
        delete all[workspaceId];
        sessionStorage.setItem(PROPOSAL_MAP_KEY, JSON.stringify(all));
      }
    }
    const rawMarkers = sessionStorage.getItem(DECISION_MARKER_KEY);
    if (rawMarkers) {
      const allM = JSON.parse(rawMarkers);
      if (allM && typeof allM === "object" && Object.prototype.hasOwnProperty.call(allM, workspaceId)) {
        delete allM[workspaceId];
        sessionStorage.setItem(DECISION_MARKER_KEY, JSON.stringify(allM));
      }
    }
    return { ok: true, error: null };
  } catch (err) {
    return { ok: false, error: err?.name || err?.message || "storage_write_failed" };
  }
}

export function saveProposalRef(workspaceId, lotId, proposalId, trace = null) {
  if (!isSafeStorageKey(workspaceId) || !isSafeStorageKey(lotId) || !isSafeStorageKey(proposalId)) {
    return { ok: false, error: "invalid_key" };
  }
  const res = persistProposalRef(workspaceId, lotId, proposalId, trace);
  memoryProposalRefs.set(memKey(workspaceId, lotId), res.entry);
  return res;
}

export function getProposalRef(workspaceId, lotId) {
  if (!isSafeStorageKey(workspaceId) || !isSafeStorageKey(lotId)) return null;
  const key = memKey(workspaceId, lotId);
  if (memoryProposalRefs.has(key)) {
    return memoryProposalRefs.get(key);
  }
  if (clearedWorkspaceSet.has(workspaceId)) return null;
  const { ref } = readPersistedProposalRef(workspaceId, lotId);
  if (ref) {
    memoryProposalRefs.set(key, ref);
  }
  return ref;
}

export function clearWorkspaceProposals(workspaceId) {
  if (!isSafeStorageKey(workspaceId)) return { ok: false, error: "invalid_key" };
  clearedWorkspaceSet.add(workspaceId);
  const prefix = `${workspaceId}::`;
  for (const k of Array.from(memoryProposalRefs.keys())) {
    if (k.startsWith(prefix)) memoryProposalRefs.delete(k);
  }
  return removePersistedWorkspaceProposals(workspaceId);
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

export async function saveOfflineDraft(workspaceId, draft) {
  let wsId = workspaceId;
  let draftObj = draft;
  if (typeof workspaceId === "object" && workspaceId !== null && draft === undefined) {
    draftObj = workspaceId;
    wsId = draftObj.workspace_id;
  }
  if (!isSafeStorageKey(wsId)) {
    throw new Error("Cannot save offline draft without a verified workspace ID.");
  }
  const record = {
    ...draftObj,
    workspace_id: wsId,
    client_request_id: (draftObj && draftObj.client_request_id) || crypto.randomUUID(),
    saved_at: new Date().toISOString(),
    sync_status: (draftObj && draftObj.sync_status) || "local_draft_unconfirmed",
    submitted_payload:
      draftObj && draftObj.submitted_payload && typeof draftObj.submitted_payload === "object"
        ? { ...draftObj.submitted_payload }
        : null,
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

export async function listOfflineDrafts(workspaceId) {
  if (!isSafeStorageKey(workspaceId)) return [];
  try {
    const db = await openDraftDb();
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(DRAFT_STORE, "readonly");
      const req = tx.objectStore(DRAFT_STORE).getAll();
      req.onsuccess = () => {
        db.close();
        const rows = Array.isArray(req.result) ? req.result : [];
        const scoped = rows.filter(
          (row) => row && typeof row === "object" && String(row.workspace_id) === String(workspaceId)
        );
        scoped.sort((a, b) => String(b.saved_at || "").localeCompare(String(a.saved_at || "")));
        resolve(scoped);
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

export async function deleteOfflineDraft(workspaceId, clientRequestId) {
  if (!isSafeStorageKey(workspaceId) || !clientRequestId) {
    return { ok: true, error: null };
  }
  try {
    const db = await openDraftDb();
    await new Promise((resolve, reject) => {
      const tx = db.transaction(DRAFT_STORE, "readwrite");
      const store = tx.objectStore(DRAFT_STORE);
      const getReq = store.get(clientRequestId);
      getReq.onsuccess = () => {
        const existing = getReq.result;
        if (existing && String(existing.workspace_id) === String(workspaceId)) {
          store.delete(clientRequestId);
        }
      };
      getReq.onerror = () => {
        reject(getReq.error || new Error("Failed to read draft before delete"));
      };
      tx.oncomplete = () => {
        db.close();
        resolve();
      };
      tx.onerror = () => {
        db.close();
        reject(tx.error || new Error("Failed to delete draft"));
      };
    });
    return { ok: true, error: null };
  } catch (err) {
    return { ok: false, error: err?.message || "local_draft_cleanup_failed" };
  }
}

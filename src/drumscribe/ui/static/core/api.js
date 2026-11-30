// The server, from the page: every JSON request goes through request() (an error carries the server's own message;
// no connection says so), with the room token when this page has one; and HTML escaping for the pages that build
// markup from server data. Imports nothing, so any page and module can use it (the follow view too).

export const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

// Another computer as the room's master (the full viewer opened with ?token=…, ui/room.py) sends the token with
// every request; this computer's own pages need none. Kept for this server's address (new tabs, bookmarks keep
// working) and taken out of the address bar at once, so it stays out of the history and of copied links.
export const TOKEN = (() => {
  const url = new URL(location.href);
  let t = url.searchParams.get("token") || "";
  try {
    if (t) localStorage.setItem("drumscribe.token", t);
    else t = localStorage.getItem("drumscribe.token") || sessionStorage.getItem("drumscribe.token") || "";
  } catch {}
  if (url.searchParams.has("token")) {
    url.searchParams.delete("token");
    history.replaceState(history.state, "", url.pathname + url.search + url.hash);
  }
  return t;
})();

// a URL the browser loads by itself (an <img>): the token goes in the query
export const withToken = (url) => (TOKEN ? `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(TOKEN)}` : url);

// The server was started with --read-only (ui/access.py; /api/config says so): a write is refused here, with the
// server's own reason, before it is sent. What still writes: signing in / out, the room's playback (its master only)
let readOnly = false;
export const setReadOnly = (v) => { readOnly = !!v; };
export const isReadOnly = () => readOnly;
export const READ_ONLY_MSG = "只读模式：这里只能看和听，不能修改";
const READ_ONLY_OK = /^\/api\/(login|logout|room\/)/;

// opts: method (GET), json (sent as the JSON body), body (a file, sent as it is), raw (the Response, not its JSON)
export async function request(url, { method = "GET", json, body, raw = false } = {}) {
  if (readOnly && method !== "GET" && !READ_ONLY_OK.test(url)) {
    const err = new Error(READ_ONLY_MSG);
    err.status = 403;
    err.readOnly = true;
    throw err;
  }
  const headers = {};
  if (TOKEN) headers["X-Room-Token"] = TOKEN;
  if (json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(json); }
  let r;
  try {
    r = await fetch(url, { method, headers, body });
  } catch {
    throw new Error("连不上服务器");
  }
  if (r.status === 401) { // --login: signed out (the cookie expired, or the name was taken off): sign in again
    location.href = `login?next=${encodeURIComponent(location.pathname + location.search + location.hash)}`;
  }
  if (!r.ok) {
    // detail: the server's message; a list for a request that does not fit its model (FastAPI's 422)
    let detail = (await r.json().catch(() => ({}))).detail;
    if (Array.isArray(detail)) detail = detail.map((d) => `${(d.loc || []).slice(1).join(".")} ${d.msg}`.trim()).join("；");
    const err = new Error(detail || `服务器错误 ${r.status}`);
    err.status = r.status;
    throw err;
  }
  return raw ? r : r.json();
}

export const get = (url) => request(url);
export const post = (url, json = {}) => request(url, { method: "POST", json });
export const upload = (url, file) => request(url, { method: "POST", body: file });

// a request index.html started before the modules arrived (window.__early): its JSON, once; null when there is none or
// it failed (the caller then asks again the usual way, which reports the error)
export async function early(name) {
  const p = window.__early?.[name];
  if (!p) return null;
  window.__early[name] = null;
  try {
    const r = await p;
    if (r.status === 401) { location.href = `login?next=${encodeURIComponent(location.pathname + location.search + location.hash)}`; return null; }
    return r.ok ? await r.json() : null;
  } catch { return null; }
}

import { settings, check } from "./api.js";

const $ = (id) => document.getElementById(id);
const say = (message, bad = false) => { $("status").textContent = message; $("status").className = bad ? "bad" : ""; };

settings().then((now) => { $("site").value = now.site; $("token").value = now.token; $("agreed").checked = now.agreed; });

$("save").addEventListener("click", async () => {
  let url;
  try { url = new URL($("site").value.trim()); } catch { return say("網址格式不正確", true); }
  const local = ["localhost", "127.0.0.1"].includes(url.hostname);
  if (url.protocol !== "https:" && !local) return say("網址要用 https 開頭，客人的資料才會加密傳送", true);
  if (!$("token").value.trim()) return say("請貼上連線代碼", true);
  if (!$("agreed").checked) return say("請先勾選上面的說明", true);
  // 只要求這一個網站的權限
  const allowed = await chrome.permissions.request({ origins: [`${url.protocol}//${url.hostname}/*`] });
  if (!allowed) return say("需要允許連到這個網址才能使用", true);
  await chrome.storage.local.set({ site: url.origin, token: $("token").value.trim(), agreed: true });
  try {
    say(`連上了：${(await check()).shop}`);
  } catch (error) {
    say(error.message, true);
  }
});

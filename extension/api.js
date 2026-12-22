// 跟收成主機溝通，只會連到使用者自己填的網址。
export async function settings() {
  const { site = "", token = "", agreed = false } = await chrome.storage.local.get(["site", "token", "agreed"]);
  return { site, token, agreed, ready: Boolean(site && token && agreed) };
}

async function request(options) {
  const { site, token, ready } = await settings();
  if (!ready) throw new Error("還沒完成設定");
  let reply;
  try {
    reply = await fetch(`${site}/api/capture`, { ...options, headers: { Authorization: `Bearer ${token}` } });
  } catch {
    throw new Error("連不上收成，請確認網址和網路");
  }
  if (reply.status === 401) throw new Error("連線代碼失效了，請到收成的「設定」重新產生");
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) throw new Error(data.error || "收成沒有接受這次的內容");
  return data;
}

export const check = () => request({ method: "GET" });

export function sendText(text) {
  const body = new FormData();
  body.append("text", text);
  return request({ method: "POST", body });
}

export function sendImage(blob) {
  const body = new FormData();
  body.append("image", blob, "capture.png");
  return request({ method: "POST", body });
}

export function describe(result) {
  const parts = [];
  if (result.drafts) parts.push(`${result.drafts} 張草稿`);
  if (result.slips) parts.push(`${result.slips} 張轉帳截圖`);
  if (result.todo) parts.push(`${result.todo} 則其他訊息`);
  if (result.skipped) parts.push(`${result.skipped} 則之前送過`);
  return parts.length ? `已送出：${parts.join("、")}` : "沒有找到訂單內容";
}

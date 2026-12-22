// 只做一件事：接住手機「分享」進來的截圖，用登入中的身分上傳。
// 刻意不快取任何頁面，因為裡面有客人的資料。
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "POST" || url.pathname !== "/app/share") return;
  event.respondWith((async () => {
    const shared = await event.request.formData();
    const body = new FormData();
    for (const file of shared.getAll("files")) body.append("files", file, file.name || "share.jpg");
    if (!body.has("files")) body.append("files", new Blob([]), "");
    body.append("text", [shared.get("text"), shared.get("url")].filter(Boolean).join("\n"));
    // 不在這裡跟著轉址，交給瀏覽器轉，畫面上才看得到「讀到幾張」的訊息
    return fetch("/app/inbox/images", { method: "POST", body, credentials: "same-origin", redirect: "manual" });
  })());
});

import { settings, sendText, describe } from "./api.js";

chrome.runtime.onInstalled.addListener(({ reason }) => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "text", title: "把選取的文字送到收成", contexts: ["selection"] });
    chrome.contextMenus.create({ id: "area", title: "框選畫面送到收成", contexts: ["page", "image"] });
  });
  if (reason === "install") chrome.runtime.openOptionsPage();
});

async function show(ok, message) {
  await chrome.action.setBadgeBackgroundColor({ color: ok ? "#1f5c40" : "#9c2b23" });
  await chrome.action.setBadgeText({ text: ok ? "✓" : "!" });
  await chrome.action.setTitle({ title: message });
  setTimeout(() => {
    chrome.action.setBadgeText({ text: "" });
    chrome.action.setTitle({ title: "框選畫面送到收成" });
  }, 6000);
}

// 只有在使用者按下按鈕或選單時，才會拍下目前這個分頁看得到的範圍。
async function capture(tab) {
  if (!(await settings()).ready) return chrome.runtime.openOptionsPage();
  try {
    const picture = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "png" });
    await chrome.storage.session.set({ picture });
    await chrome.tabs.create({ url: "crop.html", index: tab.index + 1 });
  } catch {
    await show(false, "這個頁面不允許擷取，請改用選取文字");
  }
}

chrome.action.onClicked.addListener(capture);

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId === "area") return capture(tab);
  if (!(await settings()).ready) return chrome.runtime.openOptionsPage();
  try {
    await show(true, describe(await sendText(info.selectionText || "")));
  } catch (error) {
    await show(false, error.message);
  }
});

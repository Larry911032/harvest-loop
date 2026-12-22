import { sendImage, describe } from "./api.js";

const $ = (id) => document.getElementById(id);
const say = (message, bad = false) => { $("status").textContent = message; $("status").className = bad ? "bad" : ""; };
let from = null;
let area = null;

chrome.storage.session.get("picture").then(({ picture }) => {
  if (!picture) return say("畫面已經過期，請關掉這頁重來一次", true);
  $("shot").src = picture;
  chrome.storage.session.remove("picture"); // 讀進來就刪掉，不留在瀏覽器裡
});

const point = (event) => {
  const edge = $("stage").getBoundingClientRect();
  return { x: Math.min(Math.max(event.clientX - edge.left, 0), edge.width), y: Math.min(Math.max(event.clientY - edge.top, 0), edge.height) };
};

$("stage").addEventListener("pointerdown", (event) => { from = point(event); $("stage").setPointerCapture(event.pointerId); });
$("stage").addEventListener("pointermove", (event) => {
  if (!from) return;
  const to = point(event);
  area = { x: Math.min(from.x, to.x), y: Math.min(from.y, to.y), w: Math.abs(from.x - to.x), h: Math.abs(from.y - to.y) };
  Object.assign($("box").style, { display: "block", left: `${area.x}px`, top: `${area.y}px`, width: `${area.w}px`, height: `${area.h}px` });
});
$("stage").addEventListener("pointerup", () => {
  from = null;
  $("send").disabled = !area || area.w < 40 || area.h < 40;
});

$("cancel").addEventListener("click", () => window.close());
$("send").addEventListener("click", async () => {
  const image = $("shot");
  const scale = image.naturalWidth / image.clientWidth;
  const canvas = new OffscreenCanvas(Math.round(area.w * scale), Math.round(area.h * scale));
  canvas.getContext("2d").drawImage(image, -area.x * scale, -area.y * scale);
  $("send").disabled = true;
  say("讀取中，請稍等");
  try {
    say(describe(await sendImage(await canvas.convertToBlob({ type: "image/png" }))));
    $("cancel").textContent = "關閉";
  } catch (error) {
    say(error.message, true);
    $("send").disabled = false;
  }
});

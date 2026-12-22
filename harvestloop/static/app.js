// 沒有 JavaScript 也能用，這裡只是讓操作更順手。
document.addEventListener("click", async (event) => {
  const copy = event.target.closest("[data-copy]");
  if (copy) {
    const text = document.getElementById(copy.dataset.copy).textContent;
    try {
      await navigator.clipboard.writeText(text);
      copy.textContent = "已複製，去 LINE 貼上";
    } catch {
      const range = document.createRange(); // 不允許自動複製時，至少幫忙選起來
      range.selectNodeContents(document.getElementById(copy.dataset.copy));
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      copy.textContent = "已選取，請按複製";
    }
  }
});

document.addEventListener("submit", (event) => {
  const ask = event.submitter?.dataset.ask || event.target.dataset.ask;
  if (ask && !confirm(ask)) event.preventDefault();
});

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

// 選好圖片就直接上傳，少按一次
document.addEventListener("change", (event) => {
  if (event.target.matches("[data-autosend]") && event.target.files.length) {
    (event.target.form.querySelector("button") || event.target.previousElementSibling).textContent = "讀取中，請稍等";
    event.target.form.requestSubmit();
  }
});

// 簡單模式：加減按鈕
document.addEventListener("click", (event) => {
  const step = event.target.closest("[data-step]");
  if (!step) return;
  const box = step.parentElement.querySelector("input");
  box.value = Math.max(0, Math.min(999, (Number(box.value) || 0) + Number(step.dataset.step)));
});

// 簡單模式：把重點唸出來。用手機內建的聲音，找不到中文聲音就不顯示按鈕
const speak = document.querySelector("[data-speak]");
if (speak && "speechSynthesis" in window) {
  const voice = () => {
    const all = speechSynthesis.getVoices();
    return all.find((v) => /zh[-_]TW/i.test(v.lang)) || all.find((v) => /^zh/i.test(v.lang));
  };
  const ready = () => { speak.hidden = !voice(); };
  ready();
  speechSynthesis.addEventListener?.("voiceschanged", ready);
  speak.addEventListener("click", () => {
    speechSynthesis.cancel();
    const words = [...document.querySelectorAll("[data-read]")].map((e) => e.innerText.trim()).filter(Boolean).join("。");
    const talk = new SpeechSynthesisUtterance(words);
    talk.voice = voice();
    talk.lang = talk.voice.lang;
    talk.rate = 0.85;
    speechSynthesis.speak(talk);
  });
}

// 首頁試算
const calc = document.getElementById("calc");
if (calc) {
  const show = () => {
    const orders = Number(calc.orders.value) || 0;
    const price = Number(calc.price.value) || 0;
    const missed = Number(calc.missed.value) || 0;
    const back = Math.round((orders * missed) / 100) * price;
    document.getElementById("hours").textContent = ((orders * 3) / 60).toFixed(1);
    document.getElementById("back").textContent = back.toLocaleString("zh-TW");
  };
  calc.addEventListener("input", show);
  show();
}

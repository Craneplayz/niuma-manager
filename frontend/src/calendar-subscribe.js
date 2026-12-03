const claim = document.querySelector("[data-subscribe-claim]");
const options = document.querySelector("[data-subscribe-options]");
const status = document.querySelector("[data-subscribe-status]");
const address = document.querySelector("[data-subscribe-url]");
const open = document.querySelector("[data-subscribe-open]");
const copy = document.querySelector("[data-subscribe-copy]");
const entry = new URL(location.href);
let code = entry.hash.slice(1);
entry.hash = "";
history.replaceState(null, "", entry);

if (location.protocol === "https:" && /^[A-Za-z0-9_-]{43}$/.test(code)) {
  claim.hidden = false;
} else {
  status.textContent = "请在牛马管理器的「只读订阅或一次导入」中生成订阅码，再用手机扫码。";
}

claim.addEventListener("click", async () => {
  claim.disabled = true;
  status.textContent = "正在领取订阅地址…";
  try {
    const response = await fetch("/api/phone-calendar/pair/claim", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({code}),
    });
    if (response.status === 404) {
      status.textContent = "订阅码已使用或过期。请在牛马管理器更新订阅码，再扫码。";
      claim.hidden = true;
      return;
    }
    if (response.status === 409) {
      status.textContent = "已达到连接上限。请到牛马管理器撤销不用的连接，再点领取。";
      return;
    }
    if (!response.ok) throw new Error("Subscription unavailable");
    const {url} = await response.json();
    const feed = new URL(url);
    if (feed.origin !== location.origin || !feed.pathname.startsWith("/api/phone-calendar/feed/")) {
      throw new Error("Unexpected subscription URL");
    }
    code = "";
    address.value = feed.href;
    open.href = feed.href.replace(/^https:/, "webcals:");
    claim.hidden = true;
    options.hidden = false;
    status.textContent = "订阅地址已准备好。请继续在设备日历中添加。";
    open.focus();
  } catch {
    status.textContent = "没能领取订阅地址。请检查网络后重试。";
  } finally {
    claim.disabled = false;
  }
});

copy.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(address.value);
    status.textContent = "已复制订阅地址。";
  } catch {
    address.select();
    status.textContent = "已选中地址，可以手动复制。";
  }
});

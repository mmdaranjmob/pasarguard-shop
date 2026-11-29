const launch = window.Telegram?.WebApp;
const statusLine = document.querySelector("#telegram-status");
const loginForm = document.querySelector("#telegram-login");

async function signIn() {
  if (!launch?.initData) {
    statusLine.textContent = "برای ورود با تلگرام، پنل را از داخل ربات باز کن.";
    return;
  }
  launch.ready();
  launch.expand();
  const body = new URLSearchParams(new FormData(loginForm));
  body.set("init_data", launch.initData);
  try {
    const response = await fetch(loginForm.action, { method: "POST", body, credentials: "same-origin" });
    if (response.ok) {
      window.location.replace("/");
      return;
    }
    statusLine.textContent = "ورود تلگرام تأیید نشد. پنل را دوباره از ربات باز کن یا از حساب وب، اتصال را بررسی کن.";
  } catch {
    statusLine.textContent = "ارتباط با فروشگاه برقرار نشد.";
  }
}

signIn();

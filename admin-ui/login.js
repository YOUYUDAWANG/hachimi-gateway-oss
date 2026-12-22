const b64uToBuf = s => {
  const pad = "=".repeat((4 - (s.length % 4)) % 4);
  const bin = atob(s.replace(/-/g, "+").replace(/_/g, "/") + pad);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return bytes.buffer;
};

const bufToB64u = buf => {
  const bytes = new Uint8Array(buf);
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
};

const nextPath = () => "/" + (/^#[a-z]{1,20}$/.test(location.hash) ? location.hash : "");

const errorEl = document.querySelector("#login-error");
const passkeyBox = document.querySelector("#passkey-login-box");
const passkeyBtn = document.querySelector("#passkey-login-btn");
const passkeyHint = document.querySelector("#passkey-hint");
const passwordSubmit = document.querySelector("#password-submit");

async function initPasskeyUi() {
  if (!window.PublicKeyCredential) return;
  try {
    const r = await fetch("/api/passkeys/status", { headers: { Accept: "application/json" } });
    if (!r.ok) return;
    const data = await r.json();
    if (data.has_passkeys) {
      passkeyBox.hidden = false;
      if (passwordSubmit) {
        passwordSubmit.classList.remove("primary");
        passwordSubmit.classList.add("secondary");
      }
    } else if (data.available && passkeyHint) {
      passkeyHint.textContent = "登录后可在「系统 → 维护与健康」中登记 Passkey";
      passkeyHint.hidden = false;
    }
  } catch (_) {}
}

async function loginWithPasskey() {
  if (!passkeyBtn) return;
  passkeyBtn.disabled = true;
  errorEl.textContent = "";
  try {
    const optRes = await fetch("/api/passkeys/login/options", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const optData = await optRes.json();
    if (!optRes.ok) throw Error(optData.error || "无法发起 Passkey 验证");
    const pub = optData.options;
    pub.challenge = b64uToBuf(pub.challenge);
    if (Array.isArray(pub.allowCredentials)) {
      pub.allowCredentials = pub.allowCredentials.map(c => ({ ...c, id: b64uToBuf(c.id) }));
    }
    const cred = await navigator.credentials.get({ publicKey: pub });
    if (!cred) throw Error("未收到通行密钥响应");
    const payload = {
      id: cred.id,
      rawId: bufToB64u(cred.rawId),
      type: cred.type,
      response: {
        authenticatorData: bufToB64u(cred.response.authenticatorData),
        clientDataJSON: bufToB64u(cred.response.clientDataJSON),
        signature: bufToB64u(cred.response.signature),
        userHandle: cred.response.userHandle ? bufToB64u(cred.response.userHandle) : null,
      },
    };
    const verRes = await fetch("/api/passkeys/login/verify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ challenge_id: optData.challenge_id, credential: payload }),
    });
    const verData = await verRes.json();
    if (!verRes.ok) throw Error(verData.error || "Passkey 验证失败");
    location.replace(nextPath());
  } catch (e) {
    if (e && e.name === "NotAllowedError") {
      errorEl.textContent = "已取消 Passkey 验证，可重试或改用管理密码";
    } else {
      errorEl.textContent = (e && e.message) || "Passkey 登录失败";
    }
  } finally {
    passkeyBtn.disabled = false;
  }
}

if (passkeyBtn) {
  passkeyBtn.addEventListener("click", loginWithPasskey);
}

document.querySelector("#login-form").addEventListener("submit", async e => {
  e.preventDefault();
  const button = e.target.querySelector("button[type=submit]");
  button.disabled = true;
  errorEl.textContent = "";
  try {
    const r = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: document.querySelector("#password").value }),
    });
    const data = await r.json();
    if (!r.ok) throw Error(data.error || "登录失败");
    document.querySelector("#password").value = "";
    location.replace(nextPath());
  } catch (e) {
    errorEl.textContent = e.message;
  } finally {
    button.disabled = false;
  }
});

initPasskeyUi();

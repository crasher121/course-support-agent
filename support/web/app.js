const find = selector => document.querySelector(selector);
const chat = find("#history");
const input = find("textarea");
let session = "";
let busy = false;

function add(parent, tag, text, cls = "") {
  const item = document.createElement(tag);
  item.textContent = text;
  if (cls) item.className = cls;
  parent.append(item);
  return item;
}

function bubble(text, user = false) {
  const block = add(chat, "div", "", user ? "bubble user" : "bubble");
  add(block, "p", text, "message");
  return block;
}

function answer(data) {
  const block = bubble(data.text);
  if (data.source) add(block, "small", "Источник · " + data.source);
  if (data.ticket) {
    const actions = add(block, "div", "", "actions");
    for (const [decision, label] of [["confirm", "Подтвердить"], ["cancel", "Отменить"]]) {
      const button = add(actions, "button", label, decision === "confirm" ? "primary" : "");
      button.onclick = () => send({ticket: data.ticket, decision}, label);
    }
  }
  const tokens = data.steps.reduce((n, s) => n + (s.input || 0) + (s.output || 0), 0);
  const info = add(block, "details", "");
  add(info, "summary", `Шаги · ${data.steps.length}   /   Токены · ${tokens}   /   ${Math.round(data.ms)} мс`);
  for (const s of data.steps) {
    add(info, "div", [s.tool, s.stage, s.choice, s.number, s.result, s.decision, s.field].filter(Boolean).join(" · "));
  }
}

async function send(payload, label) {
  if (busy) return;
  busy = true;
  find("#send").disabled = true;
  find("#welcome").hidden = true;
  find(".actions")?.remove();
  bubble(label, true);
  const waiting = bubble("Проверяю…");
  chat.scrollTop = chat.scrollHeight;
  try {
    const res = await fetch("/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({session, ...payload})
    });
    if (!res.ok) throw new Error();
    const data = await res.json();
    if (data.error) bubble(data.error);
    else {
      session = data.session;
      answer(data);
    }
  } catch {
    bubble("Связь с сервером прервалась. Проверьте статус заказа перед повтором.");
  } finally {
    waiting.remove();
    busy = false;
    find("#send").disabled = false;
    chat.scrollTop = chat.scrollHeight;
    input.focus();
  }
}

find("form").onsubmit = event => {
  event.preventDefault();
  const message = input.value.trim();
  if (!message || busy) return;
  input.value = "";
  input.style.height = "auto";
  send({message}, message);
};
input.onkeydown = event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    find("form").requestSubmit();
  }
};
input.oninput = () => {
  input.style.height = "auto";
  input.style.height = input.scrollHeight + "px";
};
for (const button of document.querySelectorAll("[data-q]")) {
  button.onclick = () => send({message: button.dataset.q}, button.dataset.q);
}
find("#restart").onclick = () => location.reload();

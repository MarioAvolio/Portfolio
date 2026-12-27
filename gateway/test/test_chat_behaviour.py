"""Runs chat.js in node against a stub DOM: retry key, logout and budget display."""

import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import pytest

STATIC = Path(__file__).parents[1] / "src" / "gateway" / "webserver" / "static"

HARNESS = r"""
const assert = require("assert");
const fs = require("fs");
const elements = {};
function element() {
  const listeners = {};
  return {
    value: "", files: [], hidden: false, disabled: false, own: "", kids: [],
    set textContent(v) { this.own = String(v); this.kids = []; },
    get textContent() { return this.own + this.kids.map((k) => k.textContent).join(" "); },
    appendChild(k) { this.kids.push(k); },
    addEventListener(name, fn) { listeners[name] = fn; },
    fire(name) { return listeners[name](); },
  };
}
const el = (id) => (elements[id] ||= element());
global.document = { getElementById: el, createElement: element, title: "" };
global.window = {
  location: { origin: "http://127.0.0.1:8000", pathname: "/ui/chat.html", search: "", href: "" },
  history: { replaceState() {} },
};
const store = { demo_chat_token: "t", demo_chat_id_token: "idt" };
global.sessionStorage = {
  getItem: (k) => store[k] ?? null,
  setItem: (k, v) => { store[k] = v; },
  removeItem: (k) => { delete store[k]; },
};
const keys = [];
let reply;
global.fetch = async (path, options) => {
  if (options.headers["Idempotency-Key"]) keys.push(options.headers["Idempotency-Key"]);
  const { status, body } = reply();
  return { ok: status < 300, status, json: async () => {
    if (body === undefined) throw new SyntaxError("truncated");
    return body;
  } };
};
eval(fs.readFileSync(process.argv[1], "utf8"));

(async () => {
  el("message").value = "hi";
  reply = () => { throw new TypeError("network down"); };
  await el("send").fire("click");
  assert(!el("chat-error").hidden, "a lost response is reported");
  reply = () => ({ status: 409, body: { error: { code: "in_progress", message: "wait" } } });
  await el("send").fire("click");
  reply = () => ({ status: 200 });
  await el("send").fire("click");
  assert(!el("chat-error").hidden, "a truncated response is reported");
  reply = () => ({ status: 429, body: { error: { code: "rate_limited", message: "slow" } } });
  await el("send").fire("click");
  reply = () => ({ status: 200, body: { answer: "secret answer" } });
  const first = el("send").fire("click");
  assert(el("send").disabled, "no second send while one is in flight");
  await el("send").fire("click");
  await first;
  assert.strictEqual(keys.length, 5);
  assert.strictEqual(new Set(keys).size, 1, "a retry reuses the pending key");
  await el("send").fire("click");
  assert.notStrictEqual(keys[5], keys[0], "a new request gets a new key");
  reply = () => { throw new TypeError("network down"); };
  await el("send").fire("click");
  el("message").value = "other";
  await el("send").fire("click");
  assert.notStrictEqual(keys[7], keys[6], "a changed message gets a new key");
  reply = () => ({ status: 409, body: { error: { code: "request_failed", message: "new key" } } });
  await el("send").fire("click");
  await el("send").fire("click");
  assert.notStrictEqual(keys[9], keys[8], "a spent key is dropped");

  reply = () => ({ status: 200, body: { budget: { limit: 90, used: 7, reserved: 2 }, models: [] } });
  await el("usage-button").fire("click");
  const shown = el("usage-view").textContent;
  assert(!shown.includes("[object"), shown);
  assert(["90", "7", "2"].every((n) => shown.includes(n)), shown);

  reply = () => ({ status: 200, body: { answer: "secret answer" } });
  await el("send").fire("click");
  reply = () => ({ status: 401, body: { error: { code: "unauthorized", message: "expired" } } });
  await el("usage-button").fire("click");
  for (const id of ["answer", "usage-view", "usage", "tools", "trace"]) {
    assert.strictEqual(el(id).textContent, "", `${id} after expiry`);
  }
  assert.strictEqual(el("message").value, "");
  assert(!el("logout").hidden, "sign out stays available");

  store.demo_chat_token = "t";
  reply = () => ({ status: 200, body: { answer: "late answer" } });
  const late = el("send").fire("click");
  reply = () => ({ status: 401, body: { error: { code: "unauthorized", message: "expired" } } });
  await el("usage-button").fire("click");
  await late;
  assert.strictEqual(el("answer").textContent, "", "a late answer stays hidden");
  await el("logout").fire("click");
  const url = new URL(window.location.href);
  assert.strictEqual(url.pathname, "/realms/demo/protocol/openid-connect/logout");
  assert.strictEqual(url.searchParams.get("id_token_hint"), "idt");
  assert.strictEqual(url.searchParams.get("post_logout_redirect_uri"),
    "http://127.0.0.1:8000/ui/chat.html");
  assert.deepStrictEqual(Object.keys(store), []);
  for (const id of ["answer", "usage-view", "usage", "tools", "trace"]) {
    assert.strictEqual(el(id).textContent, "", id);
  }
  assert.strictEqual(el("message").value, "");
})().catch((error) => { console.error(error.message); process.exit(1); });
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_retry_key_budget_and_logout() -> None:
    run = subprocess.run(
        ["node", "-e", HARNESS, str(STATIC / "chat.js")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr


class Attributes(HTMLParser):
    def __init__(self, text: str) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.links: list[str] = []
        self.feed(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        self.ids += [found["id"]] if found.get("id") else []
        self.links += [found["href"]] if tag == "a" else []


def test_the_links_of_the_chat_page_resolve(client) -> None:
    for link in Attributes(client.get("/ui/").text).links:
        if "://" not in link:  # Mailpit and Jaeger are other containers
            assert client.get(urljoin("/ui/", link)).status_code == 200, link


def test_chat_page_ids_are_unique(client) -> None:
    ids = Attributes(client.get("/ui/chat.html").text).ids
    assert len(ids) == len(set(ids))

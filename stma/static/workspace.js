const workspace = document.querySelector("#workspace");
const workspaceLoginView = document.querySelector("#login-view");
const loginForm = document.querySelector("#login-form");
const clientWorkspace = document.querySelector("#client-workspace");
const adminWorkspace = document.querySelector("#admin-workspace");
const relationshipList = document.querySelector("#relationship-list");
const emptyWorkspace = document.querySelector("#workspace-empty");
const relationshipWorkspace = document.querySelector("#relationship-workspace");
const chatMessages = document.querySelector("#chat-messages");
const chatForm = document.querySelector("#chat-form");
const chatInput = document.querySelector("#chat-input");
const documentList = document.querySelector("#document-list");
const documentInput = document.querySelector("#document-file");
const keyList = document.querySelector("#key-list");
const logoutButton = document.querySelector("#logout-button");
const logoutMessage = document.querySelector("#logout-message");
const addStudentForm = document.querySelector("#add-student-form");
const renewDialog = document.querySelector("#renew-dialog");

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

const state = {
  token: null,
  user: null,
  relationships: [],
  relationship: null,
  keys: [],
  documentIds: "",
  pollTimer: null,
  relationshipTimer: null,
  worker: null,
  operationId: 0,
  pendingCrypto: new Map(),
  loadId: 0,
  // Loaded private keys, in this tab's memory only: public key id -> { pem, fileName }.
  // There is one entry per key file, so the keys of several rotations can be loaded together.
  privateKeys: new Map(),
  // The RSA modulus of each published key, to recognise which key a chosen file belongs to.
  modulusCache: new Map(),
  keysSignature: "",
  adminLogTimer: null,
  logsRendered: "",
  messages: [],
  // Decrypted chat lives only in this tab's memory: message id -> { text } or { error }.
  messageText: new Map(),
  decryptingMessages: new Set(),
  messageCacheVersion: 0,
  messagesRendered: "",
  pollError: false,
};

function showInlineMessage(id, message, success = false) {
  const element = document.querySelector(`#${id}`);
  element.textContent = message;
  element.hidden = false;
  element.classList.toggle("success-message", success);
}

function hideInlineMessage(id) {
  const element = document.querySelector(`#${id}`);
  element.hidden = true;
  element.classList.remove("success-message");
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers: {
        ...(options.body ? { "Content-Type": "application/json" } : {}),
        Authorization: `Bearer ${state.token}`,
        ...options.headers,
      },
    });
  } catch {
    throw new Error("Could not reach STMA. Check your connection and try again.");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (response.status === 401) {
      throw new ApiError("Your session expired. Please sign in again.", 401);
    }
    throw new ApiError(
      typeof body?.detail === "string" ? body.detail : "The request failed.",
      response.status,
    );
  }
  if (response.status === 204) return null;
  return response.json();
}

function startCryptoWorker() {
  state.worker = new Worker("/static/document-crypto.js");
  state.worker.addEventListener("message", (event) => {
    const pending = state.pendingCrypto.get(event.data.id);
    if (!pending) return;
    state.pendingCrypto.delete(event.data.id);
    if (event.data.error) {
      const failure = new Error(event.data.error);
      failure.code = event.data.code;
      pending.reject(failure);
    } else {
      pending.resolve(event.data.result);
    }
  });
  state.worker.addEventListener("error", () => {
    for (const pending of state.pendingCrypto.values()) {
      pending.reject(new Error("Cryptography failed in the browser."));
    }
    state.pendingCrypto.clear();
  });
}

function cryptoRequest(action, payload, transfer = []) {
  if (!state.worker) startCryptoWorker();
  const id = ++state.operationId;
  return new Promise((resolve, reject) => {
    state.pendingCrypto.set(id, { resolve, reject });
    state.worker.postMessage({ id, action, payload }, transfer);
  });
}

function initials(name) {
  return name
    .split(/[_. -]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0].toUpperCase())
    .join("");
}

function latestKey(userId, purpose) {
  return state.keys
    .filter((key) => key.user_id === userId && key.purpose === purpose)
    .sort((a, b) => b.version - a.version)[0];
}

function myKeys(purpose) {
  return state.keys
    .filter((key) => key.user_id === state.user.id && key.purpose === purpose)
    .sort((a, b) => b.version - a.version);
}

function privateKeyFor(keyId) {
  return state.privateKeys.get(keyId)?.pem || null;
}

// New items are always signed with the newest signing key, so only its file can sign.
function signingPrivatePem() {
  const current = latestKey(state.user.id, "signing");
  return current ? privateKeyFor(current.id) : null;
}

function hasDecryptionKey() {
  return myKeys("encryption").some((key) => state.privateKeys.has(key.id));
}

// The encryption key that opens a message for the reader: the receiver's copy of the DES key
// was wrapped with the receiver's key, the sender's copy with the sender's own key.
function readerKeyId(message) {
  return message.sender_id === state.user.id ? message.sender_key_id : message.recipient_key_id;
}

function keyVersion(keyId) {
  return state.keys.find((key) => key.id === keyId)?.version;
}

function keyLifetimeDays(key) {
  return Math.round((Date.parse(key.expires_at) - Date.parse(key.created_at)) / 86400000);
}

function formatDate(value) {
  return new Date(value).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
}

// Changes when a key is added or when a key expires, which happens without any new key id.
function keysSignature(keys) {
  return keys.map((key) => `${key.id}${key.expired ? "!" : ""}`).join(",");
}

function counterpartFor(relationship) {
  const isStudent = state.user.role === "student";
  return {
    id: isStudent ? relationship.evaluator_id : relationship.student_id,
    name: isStudent ? relationship.evaluator_name : relationship.student_name,
    role: isStudent ? "Evaluator" : "Student",
  };
}

function renderRelationships() {
  relationshipList.replaceChildren();
  for (const relationship of state.relationships) {
    const counterpart = counterpartFor(relationship);
    const button = document.createElement("button");
    button.className = "relationship-item";
    button.type = "button";
    button.dataset.relationshipId = relationship.id;
    button.classList.toggle("active", state.relationship?.id === relationship.id);

    const avatar = document.createElement("span");
    avatar.className = "avatar";
    avatar.textContent = initials(counterpart.name);
    const copy = document.createElement("span");
    copy.className = "relationship-copy";
    const name = document.createElement("span");
    name.className = "relationship-name";
    name.textContent = counterpart.name;
    const role = document.createElement("span");
    role.className = "relationship-role";
    role.textContent = counterpart.role;
    copy.append(name, role);
    button.append(avatar, copy);
    button.addEventListener("click", () => selectRelationship(relationship.id));
    relationshipList.append(button);
  }

  if (state.relationships.length === 0) {
    setEmptyWorkspace();
  }
}

function setEmptyWorkspace(message = "") {
  const isEvaluator = state.user?.role === "evaluator";
  const hasRelationships = state.relationships.length > 0;
  let title;
  let description;
  if (message) {
    title = "Relationship ended";
    description = message;
  } else if (hasRelationships) {
    title = "Your workspace is ready";
    description = isEvaluator
      ? "Choose a student on the left to view messages and shared reports, or add another student by School ID."
      : "Choose your teacher on the left to view messages and shared reports.";
  } else if (isEvaluator) {
    title = "Choose a student to work with";
    description = "Add a student using their exact School ID. You can end a relationship at any time.";
  } else {
    title = "No teacher has selected you yet";
    description =
      "A teacher can add you using your School ID. Once they do, your conversation and report exchange will appear here.";
  }
  document.querySelector("#empty-title").textContent = title;
  document.querySelector("#empty-description").textContent = description;
  emptyWorkspace.hidden = false;
  relationshipWorkspace.hidden = true;
  document.querySelector("#disown-student").hidden = true;
}

async function startWorkspace(token, user) {
  state.token = token;
  state.user = user;
  state.relationship = null;
  state.relationships = [];
  state.keys = [];
  state.keysSignature = "";
  state.privateKeys.clear();
  state.modulusCache.clear();
  workspaceLoginView.hidden = true;
  workspace.hidden = false;
  document.querySelector("#workspace-account-name").textContent =
    [user.first_name, user.last_name].filter(Boolean).join(" ") || user.username;
  document.querySelector("#workspace-account-role").textContent = user.role;
  document.title = `STMA Workspace · ${user.username}`;

  if (user.role === "sysadmin") {
    addStudentForm.hidden = true;
    clientWorkspace.hidden = true;
    adminWorkspace.hidden = false;
    await refreshAdminDashboard();
    clearInterval(state.adminLogTimer);
    state.adminLogTimer = setInterval(refreshLogs, 5000);
    return;
  }

  adminWorkspace.hidden = true;
  clientWorkspace.hidden = false;
  addStudentForm.hidden = user.role !== "evaluator";
  state.relationships = await api("/api/relationships");
  renderRelationships();
  setEmptyWorkspace();
  clearInterval(state.relationshipTimer);
  state.relationshipTimer = setInterval(refreshRelationships, 5000);
}

function endSelectedRelationship() {
  state.relationship = null;
  clearInterval(state.pollTimer);
  state.pollTimer = null;
  setEmptyWorkspace("This relationship has ended. Its history remains stored.");
}

// Without this the list only loaded at sign-in, so a student who was already signed in
// never saw the teacher who added them, and a relationship added or ended elsewhere
// stayed out of date until the next sign-in.
async function refreshRelationships() {
  const token = state.token;
  let relationships;
  try {
    relationships = await api("/api/relationships");
  } catch (error) {
    if (error instanceof ApiError && error.status === 401 && state.token === token) {
      await stopWorkspace();
    }
    return;
  }
  if (state.token !== token) return;
  const summary = (items) =>
    JSON.stringify(items.map((item) => [item.id, item.student_name, item.evaluator_name]));
  if (summary(relationships) === summary(state.relationships)) return;

  state.relationships = relationships;
  const selected = state.relationship
    ? relationships.find((item) => item.id === state.relationship.id)
    : null;
  if (state.relationship && !selected) {
    renderRelationships();
    endSelectedRelationship();
    return;
  }
  if (selected) state.relationship = selected;
  renderRelationships();
  if (!state.relationship) setEmptyWorkspace();
}

async function stopWorkspace() {
  clearInterval(state.pollTimer);
  state.pollTimer = null;
  clearInterval(state.relationshipTimer);
  state.relationshipTimer = null;
  clearInterval(state.adminLogTimer);
  state.adminLogTimer = null;
  state.logsRendered = "";
  if (renewDialog.open) renewDialog.close();
  state.worker?.terminate();
  state.worker = null;
  for (const pending of state.pendingCrypto.values()) {
    pending.reject(new Error("Signed out."));
  }
  state.pendingCrypto.clear();
  state.token = null;
  state.user = null;
  window.clearAccessToken?.();
  state.relationship = null;
  state.relationships = [];
  state.keys = [];
  state.keysSignature = "";
  state.privateKeys.clear();
  state.modulusCache.clear();
  state.messages = [];
  state.messageText.clear();
  state.decryptingMessages.clear();
  state.messagesRendered = "";
  state.pollError = false;
  chatMessages.replaceChildren();
  document.querySelector("#chat-key-notice").hidden = true;
  document.querySelector("#private-key-slots").replaceChildren();
  document.querySelector("#log-rows").replaceChildren();
  workspace.hidden = true;
  document.title = "Sign in · STMA";
  logoutMessage.hidden = true;
  workspaceLoginView.hidden = false;
  loginForm.reset();
  document.querySelector("#username").focus();
}

async function selectRelationship(relationshipId) {
  state.relationship = state.relationships.find((item) => item.id === relationshipId) || null;
  if (!state.relationship) return;
  const requestId = ++state.loadId;
  clearInterval(state.pollTimer);
  renderRelationships();
  const counterpart = counterpartFor(state.relationship);
  document.querySelector("#counterpart-role").textContent = counterpart.role;
  document.querySelector("#counterpart-name").textContent = counterpart.name;
  document.querySelector("#disown-student").hidden = state.user.role !== "evaluator";
  emptyWorkspace.hidden = true;
  relationshipWorkspace.hidden = false;
  setActivePanel("chat-panel");
  hideInlineMessage("chat-message");
  hideInlineMessage("document-message");
  hideInlineMessage("key-message");
  state.pollError = false;

  try {
    const [keys, messages, documents] = await Promise.all([
      api(`/api/relationships/${relationshipId}/keys`),
      api(`/api/relationships/${relationshipId}/messages`),
      api(`/api/relationships/${relationshipId}/documents`),
    ]);
    if (requestId !== state.loadId) return;
    state.keys = keys;
    state.keysSignature = keysSignature(keys);
    state.messages = messages;
    renderKeys();
    renderMessages({ force: true });
    updateChatKeyNotice();
    renderDocuments(documents);
    setConnectionStatus(true);
    checkKeyRenewal();
    decryptMessages();
    state.pollTimer = setInterval(() => refreshMessages(relationshipId), 3000);
  } catch (error) {
    if (requestId === state.loadId) {
      showInlineMessage("chat-message", error.message);
    }
  }
}

function setActivePanel(panelId) {
  for (const tab of document.querySelectorAll(".workspace-tab")) {
    const active = tab.dataset.panel === panelId;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
  }
  for (const panel of document.querySelectorAll(".workspace-panel")) {
    panel.hidden = panel.id !== panelId;
  }
}

function setConnectionStatus(connected) {
  const status = document.querySelector(".connection-status");
  status.classList.toggle("offline", !connected);
  status.textContent = connected ? "Connected" : "Connection lost · retrying";
  const indicator = document.createElement("span");
  indicator.setAttribute("aria-hidden", "true");
  status.prepend(indicator);
}

function messageContent(message) {
  const entry = state.messageText.get(message.id);
  if (entry && "text" in entry) return { text: entry.text };
  if (!hasDecryptionKey()) return { placeholder: "Encrypted message" };
  const version = keyVersion(readerKeyId(message));
  const notLoaded = {
    placeholder: `Encrypted for your encryption key${version ? ` v${version}` : ""}, which is not loaded`,
  };
  if (!privateKeyFor(readerKeyId(message))) return notLoaded;
  if (!entry) return { placeholder: "Decrypting…" };
  switch (entry.error) {
    case "wrong-key":
      return notLoaded;
    case "signature":
      return {
        placeholder: "Hidden: the signature check failed, so this message was changed or not signed by its sender",
        warning: true,
      };
    case "damaged":
      return { placeholder: "Damaged message: it cannot be decrypted", warning: true };
    case "private-key":
      return { placeholder: "Cannot decrypt: the loaded decryption key file is not valid" };
    default:
      return { placeholder: "This message could not be decrypted" };
  }
}

// Re-renders only when something visible changed, so polling does not reset scrolling
// or a text selection every three seconds.
function renderMessages({ force = false } = {}) {
  const view = [
    state.relationship?.id,
    state.messages.map((message) => message.id).join(","),
    state.messageCacheVersion,
    [...state.privateKeys.keys()].join(","),
    state.keys.length,
  ].join("|");
  if (!force && view === state.messagesRendered) return;
  state.messagesRendered = view;

  const wasNearBottom =
    chatMessages.scrollHeight - chatMessages.scrollTop - chatMessages.clientHeight < 100;
  chatMessages.replaceChildren();
  if (state.messages.length === 0) {
    const empty = document.createElement("p");
    empty.className = "chat-empty";
    empty.textContent = "No messages yet. Send a message to start the conversation.";
    chatMessages.append(empty);
    return;
  }

  for (const message of state.messages) {
    const own = message.sender_id === state.user.id;
    const row = document.createElement("article");
    row.className = `chat-row${own ? " own" : ""}`;
    const bubble = document.createElement("div");
    bubble.className = "chat-bubble";
    const meta = document.createElement("div");
    meta.className = "chat-meta";
    const author = document.createElement("span");
    author.textContent = own ? "You" : counterpartFor(state.relationship).name;
    const date = new Date(message.created_at);
    const time = document.createElement("time");
    time.dateTime = message.created_at;
    time.textContent = date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    meta.append(author, time);
    const body = document.createElement("div");
    const content = messageContent(message);
    if (content.text !== undefined) {
      body.textContent = content.text;
      const verified = document.createElement("span");
      verified.className = "chat-verified";
      verified.textContent = "✓ Verified";
      verified.title = "Decrypted in this browser; the sender's signature is valid.";
      meta.append(verified);
    } else {
      body.className = `chat-placeholder${content.warning ? " warning" : ""}`;
      body.textContent = content.placeholder;
    }
    bubble.append(meta, body);
    row.append(bubble);
    chatMessages.append(row);
  }
  if (wasNearBottom) chatMessages.scrollTop = chatMessages.scrollHeight;
}

function chatKeyNotice() {
  if (!state.relationship || !state.user) return null;
  const counterpart = counterpartFor(state.relationship);
  if (!latestKey(state.user.id, "signing") || !latestKey(state.user.id, "encryption")) {
    return {
      text: "Messages are end-to-end encrypted, like reports. Generate your keys in the Security keys tab to start chatting.",
      action: true,
    };
  }
  const partnerKey = latestKey(counterpart.id, "encryption");
  if (!partnerKey) {
    return {
      text: `Messages are end-to-end encrypted. You can send messages once ${counterpart.name} generates their keys.`,
      action: false,
    };
  }
  if (partnerKey.expired) {
    return {
      text: `${counterpart.name}’s keys are more than ${keyLifetimeDays(partnerKey)} days old, so nothing new can be encrypted for them. You can send messages and reports again after they generate new keys; STMA asks them to when they next open this conversation.`,
      action: false,
    };
  }
  const needsSigning = !signingPrivatePem();
  const needsDecryption = !hasDecryptionKey();
  if (needsSigning && needsDecryption) {
    return {
      text: "Messages are end-to-end encrypted. Load your signing and decryption private keys in the Security keys tab to send and read them.",
      action: true,
    };
  }
  if (needsDecryption) {
    return { text: "Load your decryption private key in the Security keys tab to read messages.", action: true };
  }
  if (needsSigning) {
    return { text: "Load your signing private key in the Security keys tab to send messages.", action: true };
  }
  if (
    state.messages.some(
      (message) => !state.messageText.has(message.id) && !privateKeyFor(readerKeyId(message)),
    )
  ) {
    return {
      text: "Some messages were encrypted for an older version of your encryption key. Load that version's decryption key file in the Security keys tab to read them.",
      action: true,
    };
  }
  return null;
}

function updateChatKeyNotice() {
  const notice = chatKeyNotice();
  document.querySelector("#chat-key-notice").hidden = !notice;
  if (!notice) return;
  document.querySelector("#chat-key-notice-text").textContent = notice.text;
  document.querySelector("#chat-key-notice-open").hidden = !notice.action;
}

async function decryptMessage(message) {
  const signerKey = state.keys.find((key) => key.id === message.signing_key_id);
  // The key list can lag one poll behind a new message; the next poll retries it.
  if (!signerKey) return;
  const keyId = readerKeyId(message);
  const privatePem = privateKeyFor(keyId);
  if (!privatePem) return;
  const own = message.sender_id === state.user.id;
  state.decryptingMessages.add(message.id);
  try {
    const text = await cryptoRequest("decrypt-message", {
      ciphertext: base64ToBytes(message.ciphertext_b64),
      iv: base64ToBytes(message.iv_b64),
      // Your own messages are opened through the copy of the DES key wrapped for you.
      wrappedKey: base64ToBytes(own ? message.sender_wrapped_des_key_b64 : message.wrapped_des_key_b64),
      privatePem,
      signerPublicPem: signerKey.public_key_pem,
    });
    state.messageText.set(message.id, { text });
  } catch (error) {
    // A failure only counts for the key file it was tried with: loading another file retries it.
    if (error.code && privateKeyFor(keyId) === privatePem) {
      state.messageText.set(message.id, { error: error.code });
    }
  } finally {
    state.decryptingMessages.delete(message.id);
  }
}

async function decryptMessages() {
  const relationshipId = state.relationship?.id;
  if (!relationshipId) return;
  // Each message is opened with the loaded key file of the key version it names.
  const waiting = state.messages.filter(
    (message) =>
      !state.messageText.has(message.id) &&
      !state.decryptingMessages.has(message.id) &&
      privateKeyFor(readerKeyId(message)),
  );
  if (waiting.length === 0) return;
  await Promise.all(waiting.map((message) => decryptMessage(message)));
  if (state.relationship?.id !== relationshipId) return;
  state.messageCacheVersion += 1;
  renderMessages();
  updateChatKeyNotice();
}

function retryMessageDecryption() {
  for (const [id, entry] of state.messageText) {
    if ("error" in entry) state.messageText.delete(id);
  }
  state.messageCacheVersion += 1;
  renderMessages();
  updateChatKeyNotice();
  decryptMessages();
}

async function sealMessage(text) {
  const signingPem = signingPrivatePem();
  if (!signingPem) {
    throw new Error("Load your signing private key in the Security keys tab before sending messages.");
  }
  const counterpart = counterpartFor(state.relationship);
  const recipientKey = latestKey(counterpart.id, "encryption");
  const senderKey = latestKey(state.user.id, "encryption");
  const signingKey = latestKey(state.user.id, "signing");
  if (!senderKey || !signingKey) {
    throw new Error("Generate your keys in the Security keys tab before sending messages.");
  }
  if (!recipientKey) {
    throw new Error(`${counterpart.name} has not generated keys yet, so messages to them cannot be encrypted.`);
  }
  const sealed = await cryptoRequest("encrypt-message", {
    text,
    signingPrivatePem: signingPem,
    signingPublicPem: signingKey.public_key_pem,
    recipientPublicPem: recipientKey.public_key_pem,
    senderPublicPem: senderKey.public_key_pem,
  });
  return {
    ...sealed,
    recipient_key_id: recipientKey.id,
    sender_key_id: senderKey.id,
    signing_key_id: signingKey.id,
  };
}

async function reloadKeys() {
  const keys = await api(`/api/relationships/${state.relationship.id}/keys`);
  state.keys = keys;
  state.keysSignature = keysSignature(keys);
  renderKeys();
  updateChatKeyNotice();
  checkKeyRenewal();
}

// The server accepts only the newest, unexpired key of each user (409 otherwise). The key list
// can be one poll behind a partner's new keys, so after a 409 the list is reloaded and the item
// is sealed once more if a key changed; otherwise the server's explanation is shown.
async function sendWithCurrentKeys(send) {
  const before = state.keysSignature;
  try {
    return await send();
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 409)) throw error;
    await reloadKeys();
    if (state.keysSignature === before || !latestKey(state.user.id, "signing")) throw error;
    return send();
  }
}

async function refreshMessages(relationshipId) {
  if (state.relationship?.id !== relationshipId) return;
  try {
    const base = `/api/relationships/${relationshipId}`;
    const [messages, keys, documentIds] = await Promise.all([
      api(`${base}/messages`),
      api(`${base}/keys`),
      api(`${base}/documents/ids`),
    ]);
    if (state.relationship?.id !== relationshipId) return;
    setConnectionStatus(true);
    if (state.pollError) {
      hideInlineMessage("chat-message");
      state.pollError = false;
    }
    // Keys first: a new message may be signed with a key that arrived in this same poll.
    // Re-render only on change so in-progress buttons and key download links survive polling.
    if (keysSignature(keys) !== state.keysSignature) {
      state.keys = keys;
      state.keysSignature = keysSignature(keys);
      renderKeys();
      checkKeyRenewal();
    }
    state.messages = messages;
    renderMessages();
    updateChatKeyNotice();
    decryptMessages();
    if (documentIds.join(",") !== state.documentIds) {
      const documents = await api(`${base}/documents`);
      if (state.relationship?.id === relationshipId) renderDocuments(documents);
    }
  } catch (error) {
    setConnectionStatus(false);
    if (error instanceof ApiError && error.status === 404) {
      try {
        state.relationships = await api("/api/relationships");
        const stillAssigned = state.relationships.some((item) => item.id === relationshipId);
        renderRelationships();
        if (!stillAssigned && state.relationship?.id === relationshipId) {
          endSelectedRelationship();
        }
      } catch (refreshError) {
        showInlineMessage("chat-message", refreshError.message);
        state.pollError = true;
      }
    } else if (error instanceof ApiError && error.status === 401) {
      await stopWorkspace();
    } else {
      showInlineMessage("chat-message", error.message);
      state.pollError = true;
    }
  }
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function renderDocuments(documents) {
  state.documentIds = documents.map((item) => item.id).join(",");
  document.querySelector("#document-count").textContent = String(documents.length);
  documentList.replaceChildren();
  if (documents.length === 0) {
    const empty = document.createElement("p");
    empty.className = "empty-list";
    empty.textContent = "No reports have been shared in this relationship yet.";
    documentList.append(empty);
    return;
  }
  for (const documentRecord of documents) {
    const item = document.createElement("article");
    item.className = "document-item";
    const icon = document.createElement("span");
    icon.className = "file-icon";
    icon.textContent = "▤";
    const info = document.createElement("div");
    info.className = "document-info";
    const name = document.createElement("div");
    name.className = "document-name";
    name.textContent = documentRecord.filename;
    const subtitle = document.createElement("div");
    subtitle.className = "document-subtitle";
    const senderName =
      documentRecord.sender_id === state.user.id ? "You" : counterpartFor(state.relationship).name;
    const recipientKey = state.keys.find((key) => key.id === documentRecord.recipient_key_id);
    const recipientKeyVersion = recipientKey
      ? ` · Recipient encryption key v${recipientKey.version}`
      : "";
    subtitle.textContent = `${senderName} · ${formatBytes(
      documentRecord.ciphertext_size,
    )}${recipientKeyVersion} · ${new Date(documentRecord.created_at).toLocaleDateString()}`;
    const sentByCurrentUser = documentRecord.sender_id === state.user.id;
    const download = document.createElement("span");
    download.className = sentByCurrentUser ? "document-state" : "download-button";
    if (sentByCurrentUser) {
      download.textContent = "Sent";
    } else {
      const downloadButton = document.createElement("button");
      downloadButton.type = "button";
      downloadButton.className = "download-button";
      downloadButton.textContent = "Verify & download";
      downloadButton.addEventListener("click", () => receiveDocument(documentRecord, downloadButton));
      info.append(name, subtitle);
      item.append(icon, info, downloadButton);
      documentList.append(item);
      continue;
    }
    info.append(name, subtitle);
    item.append(icon, info, download);
    documentList.append(item);
  }
}

function pemToBytes(pem) {
  const body = pem.replace(/-----BEGIN [^-]+-----|-----END [^-]+-----|\s/g, "");
  const binary = atob(body);
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

function base64ToBytes(value) {
  const binary = atob(value);
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

async function receiveDocument(record, button) {
  hideInlineMessage("document-message");
  button.disabled = true;
  const originalLabel = button.textContent;
  button.textContent = "Verifying…";
  try {
    const privatePem = privateKeyFor(record.recipient_key_id);
    if (!privatePem) {
      throw new Error(
        hasDecryptionKey()
          ? `This report was encrypted for your encryption key v${keyVersion(record.recipient_key_id)}. Load that version's decryption key file in the Security keys tab, then verify it again.`
          : "Load your decryption private key in the Security keys tab, then verify this report again.",
      );
    }
    const signerKey = state.keys.find((key) => key.id === record.signing_key_id);
    if (!signerKey) throw new Error("The sender's signing public key is unavailable.");
    const ciphertext = base64ToBytes(record.ciphertext_b64);
    const decrypted = await cryptoRequest(
      "decrypt",
      {
        ciphertext,
        iv: base64ToBytes(record.iv_b64),
        wrappedKey: base64ToBytes(record.wrapped_des_key_b64),
        recipientPrivatePem: privatePem,
        signerPublicPem: signerKey.public_key_pem,
      },
      [ciphertext.buffer],
    );
    const blob = new Blob([decrypted]);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = record.filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showInlineMessage("document-message", "Signature verified. The report was downloaded.", true);
  } catch (error) {
    showInlineMessage("document-message", error.message);
  } finally {
    button.disabled = false;
    button.textContent = originalLabel;
  }
}

function renderKeys() {
  keyList.replaceChildren();
  renderPrivateKeySlots();
  if (state.keys.length === 0) {
    const empty = document.createElement("p");
    empty.className = "empty-list";
    empty.textContent = "No public keys have been published for this relationship.";
    keyList.append(empty);
    return;
  }
  const latest = new Map();
  for (const key of state.keys) {
    const slot = `${key.user_id}:${key.purpose}`;
    if (!latest.has(slot) || latest.get(slot).version < key.version) latest.set(slot, key);
  }

  for (const key of [...latest.values()].sort((a, b) => a.created_at.localeCompare(b.created_at))) {
    const item = document.createElement("article");
    item.className = "key-item";
    const icon = document.createElement("span");
    icon.className = "file-icon";
    icon.textContent = "⌑";
    const info = document.createElement("div");
    info.className = "key-info";
    const title = document.createElement("div");
    title.className = "key-title";
    const owner = key.user_id === state.user.id ? "You" : counterpartFor(state.relationship).name;
    title.textContent = `${owner} · ${key.purpose} key · v${key.version}`;
    const subtitle = document.createElement("div");
    subtitle.className = "key-subtitle";
    subtitle.textContent = "Fingerprint: calculating…";
    const dates = document.createElement("div");
    dates.className = `key-subtitle key-dates${key.expired ? " expired" : ""}`;
    dates.textContent = key.expired
      ? `Created ${formatDate(key.created_at)} · expired on ${formatDate(key.expires_at)}`
      : `Created ${formatDate(key.created_at)} · valid until ${formatDate(key.expires_at)}`;
    info.append(title, subtitle, dates);
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "copy-button";
    copy.textContent = "Copy public key";
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(key.public_key_pem);
        showInlineMessage("key-message", "Public key copied. Share fingerprints through a trusted channel.", true);
      } catch {
        showInlineMessage("key-message", "Clipboard access is unavailable in this browser.");
      }
    });
    item.append(icon, info, copy);
    keyList.append(item);
    fingerprint(key.public_key_pem)
      .then((value) => {
        subtitle.textContent = `Fingerprint: ${value}`;
      })
      .catch(() => {
        subtitle.textContent = "Fingerprint unavailable";
      });
  }
}

// One row per key version of the signed-in user, newest first. Each row takes the private key
// files of that version, so the files of several rotations can be loaded at the same time.
function renderPrivateKeySlots() {
  const container = document.querySelector("#private-key-slots");
  container.replaceChildren();
  if (!state.user || !state.relationship) return;
  const signing = myKeys("signing");
  const encryption = myKeys("encryption");
  const versions = [...new Set([...signing, ...encryption].map((key) => key.version))].sort(
    (a, b) => b - a,
  );
  if (versions.length === 0) {
    const empty = document.createElement("p");
    empty.className = "key-slot-empty";
    empty.textContent = "You have no keys yet. Generate keys to create your first key version.";
    container.append(empty);
    return;
  }
  versions.forEach((version, index) => {
    const signingKey = signing.find((key) => key.version === version);
    const encryptionKey = encryption.find((key) => key.version === version);
    const reference = encryptionKey || signingKey;
    const newest = index === 0;
    const card = document.createElement("section");
    card.className = `key-version${newest ? " newest" : ""}`;
    card.dataset.version = String(version);
    const heading = document.createElement("div");
    heading.className = "key-version-heading";
    const title = document.createElement("strong");
    title.textContent = `Key version ${version}`;
    const badge = document.createElement("span");
    const dates = document.createElement("span");
    dates.className = "key-version-dates";
    if (newest) {
      badge.className = `key-badge${reference.expired ? " expired" : ""}`;
      badge.textContent = reference.expired ? "expired" : "current";
      dates.textContent = `Created ${formatDate(reference.created_at)} · ${reference.expired ? "expired on" : "valid until"} ${formatDate(reference.expires_at)}`;
    } else {
      const replacement = [...signing, ...encryption].find((key) => key.version === versions[index - 1]);
      badge.className = "key-badge old";
      badge.textContent = "replaced";
      dates.textContent = `Created ${formatDate(reference.created_at)} · replaced on ${formatDate(replacement.created_at)}`;
    }
    heading.append(title, badge, dates);
    card.append(
      heading,
      keySlot(signingKey, "signing", newest),
      keySlot(encryptionKey, "encryption", true),
    );
    container.append(card);
  });
}

function keySlot(key, purpose, usable) {
  const row = document.createElement("div");
  row.className = "key-slot";
  const label = document.createElement("span");
  label.className = "key-slot-label";
  label.textContent = purpose === "signing" ? "Signing private key" : "Decryption private key";
  const status = document.createElement("span");
  status.className = "key-slot-status";
  row.append(label, status);
  if (!key) {
    status.textContent = "Not published";
    return row;
  }
  if (!usable) {
    status.textContent = "Not needed: new items are signed with your newest key";
    return row;
  }
  const loaded = state.privateKeys.get(key.id);
  status.classList.toggle("loaded", Boolean(loaded));
  status.textContent = !loaded
    ? "Not loaded"
    : loaded.fileName
      ? `✓ Loaded: ${loaded.fileName}`
      : "✓ Generated in this tab";
  const input = document.createElement("input");
  input.type = "file";
  input.accept = ".pem,.key";
  input.hidden = true;
  input.id = `private-key-${purpose}-v${key.version}`;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "copy-button";
  button.textContent = loaded ? "Replace file" : "Load file";
  button.setAttribute(
    "aria-label",
    `Load your version ${key.version} ${purpose === "signing" ? "signing" : "decryption"} private key file`,
  );
  button.addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    if (input.files[0]) loadPrivateKeyFile(input.files[0], key);
  });
  row.append(button, input);
  return row;
}

async function rsaModulus(format, pem) {
  const key = await crypto.subtle.importKey(
    format,
    pemToBytes(pem),
    { name: "RSA-OAEP", hash: "SHA-256" },
    true,
    [format === "pkcs8" ? "decrypt" : "encrypt"],
  );
  return (await crypto.subtle.exportKey("jwk", key)).n;
}

async function publicModulus(key) {
  if (!state.modulusCache.has(key.id)) {
    state.modulusCache.set(key.id, await rsaModulus("spki", key.public_key_pem));
  }
  return state.modulusCache.get(key.id);
}

function keyName(key) {
  return `your version ${key.version} ${key.purpose === "signing" ? "signing" : "decryption"} key`;
}

// A private key file is accepted only for the published key it belongs to: both share the RSA
// modulus n. So a file of another version, or the signing file in a decryption row, is refused.
async function loadPrivateKeyFile(file, key) {
  hideInlineMessage("key-message");
  let pem;
  let modulus;
  try {
    pem = await file.text();
    modulus = await rsaModulus("pkcs8", pem);
  } catch {
    showInlineMessage(
      "key-message",
      `${file.name} is not a private key file. Choose the “${key.purpose}-private” PEM file you downloaded when generating keys.`,
    );
    return;
  }
  if ((await publicModulus(key)) !== modulus) {
    let match = null;
    for (const candidate of state.keys.filter((item) => item.user_id === state.user.id)) {
      if ((await publicModulus(candidate)) === modulus) match = candidate;
    }
    showInlineMessage(
      "key-message",
      match
        ? `${file.name} is ${keyName(match)}, not ${keyName(key)}. Load it in its own row.`
        : `${file.name} does not belong to any of your published keys.`,
    );
    return;
  }
  state.privateKeys.set(key.id, { pem, fileName: file.name });
  renderPrivateKeySlots();
  showInlineMessage(
    "key-message",
    `${keyName(key)[0].toUpperCase()}${keyName(key).slice(1)} is loaded in this tab only.`,
    true,
  );
  if (key.purpose === "encryption") retryMessageDecryption();
  else updateChatKeyNotice();
}

async function fingerprint(pem) {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", pemToBytes(pem)));
  return [...digest].map((byte) => byte.toString(16).padStart(2, "0")).join(":");
}

function downloadPrivateKey(filename, pem) {
  const blob = new Blob([pem], { type: "application/x-pem-file" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.textContent = `Download ${filename}`;
  link.className = "key-download-link";
  link.addEventListener(
    "click",
    () => {
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
    { once: true },
  );
  return link;
}

// Makes two new RSA key pairs in this browser, publishes the public keys as the next version and
// keeps the private keys in this tab. Returns the names and contents of the two private key files.
async function createKeyVersion() {
  const keys = await cryptoRequest("generate", {});
  const path = `/api/relationships/${state.relationship.id}/keys`;
  const signing = await api(path, {
    method: "POST",
    body: JSON.stringify({ purpose: "signing", public_key_pem: keys.signingPublicPem }),
  });
  state.privateKeys.set(signing.id, { pem: keys.signingPrivatePem, fileName: null });
  let encryption;
  try {
    encryption = await api(path, {
      method: "POST",
      body: JSON.stringify({ purpose: "encryption", public_key_pem: keys.encryptionPublicPem }),
    });
  } catch (error) {
    throw new Error(
      `Signing key v${signing.version} was published, but the encryption key failed: ${error.message}. Generate keys again.`,
    );
  }
  state.privateKeys.set(encryption.id, { pem: keys.encryptionPrivatePem, fileName: null });
  await reloadKeys();
  retryMessageDecryption();
  const name = state.user.username;
  return [
    [`${name}-signing-private-v${signing.version}.pem`, keys.signingPrivatePem],
    [`${name}-encryption-private-v${encryption.version}.pem`, keys.encryptionPrivatePem],
  ];
}

function downloadLinks(files) {
  const block = document.createElement("div");
  block.className = "private-key-downloads";
  block.append(...files.map(([filename, pem]) => downloadPrivateKey(filename, pem)));
  return block;
}

async function generateAndPublishKeys() {
  const button = document.querySelector("#generate-keys-button");
  hideInlineMessage("key-message");
  button.disabled = true;
  button.textContent = "Generating RSA keys…";
  try {
    keyList.prepend(downloadLinks(await createKeyVersion()));
    showInlineMessage(
      "key-message",
      "New public keys published. Download both private-key files now. You will need them to sign and decrypt reports and messages. Keep the files of older versions too: they open older items. Protect them and keep a secure backup.",
      true,
    );
  } catch (error) {
    showInlineMessage("key-message", error.message);
  } finally {
    button.disabled = false;
    button.innerHTML = "<span>Generate keys</span>";
  }
}

// Keys may be used for a limited time (90 days). When the newest key of the signed-in user has
// expired, this dialog blocks the workspace until new keys are generated, or the user signs out.
function checkKeyRenewal() {
  if (!state.user || !state.relationship || renewDialog.open) return;
  const expired = ["signing", "encryption"]
    .map((purpose) => latestKey(state.user.id, purpose))
    .find((key) => key?.expired);
  if (!expired) return;
  const days = Math.floor((Date.now() - Date.parse(expired.created_at)) / 86400000);
  document.querySelector("#renew-title").textContent = "Time to renew your keys";
  document.querySelector("#renew-text").textContent =
    `Your keys (version ${expired.version}) were created on ${formatDate(expired.created_at)}, ${days} days ago. STMA keys are valid for ${keyLifetimeDays(expired)} days, so new messages and reports can no longer use them. Generate new keys to continue. Your older key files still open older messages and reports: load them under their version in the Security keys tab.`;
  hideInlineMessage("renew-message");
  document.querySelector("#renew-downloads").hidden = true;
  document.querySelector("#renew-downloads").replaceChildren();
  const generate = document.querySelector("#renew-generate");
  generate.hidden = false;
  generate.disabled = false;
  generate.textContent = "Generate new keys";
  document.querySelector("#renew-continue").hidden = true;
  document.querySelector("#renew-sign-out").hidden = false;
  renewDialog.showModal();
}

async function uploadDocument(file) {
  hideInlineMessage("document-message");
  const button = document.querySelector("#upload-document-button");
  button.disabled = true;
  button.textContent = "Encrypting…";
  try {
    if (file.size > 14 * 1024 * 1024) {
      throw new Error("Please choose a report smaller than 14 MiB.");
    }
    await sendWithCurrentKeys(async () => {
      const signingPem = signingPrivatePem();
      if (!signingPem) {
        throw new Error("Load your signing private key in the Security keys tab before sending a report.");
      }
      const recipientKey = latestKey(counterpartFor(state.relationship).id, "encryption");
      const signingKey = latestKey(state.user.id, "signing");
      if (!recipientKey || !signingKey) {
        throw new Error("Both participants need published public keys before exchanging reports.");
      }
      const documentBytes = await file.arrayBuffer();
      const encrypted = await cryptoRequest(
        "encrypt",
        {
          document: documentBytes,
          signingPrivatePem: signingPem,
          signingPublicPem: signingKey.public_key_pem,
          recipientPublicPem: recipientKey.public_key_pem,
        },
        [documentBytes],
      );
      await api(`/api/relationships/${state.relationship.id}/documents`, {
        method: "POST",
        body: JSON.stringify({
          filename: file.name,
          ...encrypted,
          recipient_key_id: recipientKey.id,
          signing_key_id: signingKey.id,
        }),
      });
    });
    const documents = await api(`/api/relationships/${state.relationship.id}/documents`);
    renderDocuments(documents);
    showInlineMessage(
      "document-message",
      "Report encrypted, signed, and uploaded successfully.",
      true,
    );
  } catch (error) {
    showInlineMessage("document-message", error.message);
  } finally {
    button.disabled = false;
    button.innerHTML = "<span aria-hidden=\"true\">＋</span><span>Send a report</span>";
    documentInput.value = "";
  }
}

async function refreshHealth() {
  hideInlineMessage("health-message");
  try {
    const health = await api("/api/admin/health");
    const stats = document.querySelector("#health-stats");
    stats.replaceChildren();
    for (const [label, value] of [
      ["Service", health.status === "ok" ? "Online" : health.status],
      ["User accounts", health.users],
      ["Relationships", health.relationships],
      ["Stored documents", health.documents],
    ]) {
      const card = document.createElement("div");
      card.className = "health-stat";
      const strong = document.createElement("strong");
      strong.textContent = String(value);
      const caption = document.createElement("span");
      caption.textContent = label;
      card.append(strong, caption);
      stats.append(card);
    }
  } catch (error) {
    showInlineMessage("health-message", error.message);
  }
}

async function refreshAdminUsers() {
  hideInlineMessage("admin-users-message");
  try {
    const users = await api("/api/admin/users");
    const list = document.querySelector("#admin-user-list");
    list.replaceChildren();
    if (users.length === 0) {
      const empty = document.createElement("p");
      empty.className = "admin-users-empty";
      empty.textContent = "No student or evaluator accounts have registered yet.";
      list.append(empty);
      return;
    }

    for (const account of users) {
      const row = document.createElement("div");
      row.className = "admin-user-row";
      const identity = document.createElement("div");
      identity.className = "admin-user-identity";
      const name = document.createElement("strong");
      name.textContent =
        [account.first_name, account.last_name].filter(Boolean).join(" ") || account.username;
      const schoolId = document.createElement("span");
      schoolId.textContent = account.school_id || account.username;
      identity.append(name, schoolId);
      row.append(identity);

      const roleSelect = document.createElement("select");
      roleSelect.setAttribute("aria-label", `Role for ${name.textContent}`);
      roleSelect.innerHTML =
        '<option value="">Select role</option><option value="student">Student</option><option value="evaluator">Teacher / evaluator</option>';
      roleSelect.value = ["student", "evaluator"].includes(account.role) ? account.role : "";
      const assignButton = document.createElement("button");
      assignButton.type = "button";
      assignButton.className = "secondary-button";
      assignButton.textContent = account.role === "pending" ? "Assign role" : "Save role";
      assignButton.disabled = account.role === roleSelect.value;
      roleSelect.addEventListener("change", () => {
        assignButton.disabled = !roleSelect.value || account.role === roleSelect.value;
      });
      assignButton.addEventListener("click", async () => {
        if (!roleSelect.value) {
          showInlineMessage("admin-users-message", "Select a role before assigning it.");
          return;
        }
        assignButton.disabled = true;
        hideInlineMessage("admin-users-message");
        try {
          await api(`/api/admin/users/${account.id}/role`, {
            method: "PATCH",
            body: JSON.stringify({ role: roleSelect.value }),
          });
          await refreshAdminUsers();
        } catch (error) {
          showInlineMessage("admin-users-message", error.message);
          assignButton.disabled = false;
        }
      });
      const deleteButton = document.createElement("button");
      deleteButton.type = "button";
      deleteButton.className = "admin-delete-button";
      deleteButton.textContent = "Delete user";
      deleteButton.setAttribute("aria-label", `Delete ${name.textContent}`);
      deleteButton.addEventListener("click", async () => {
        const confirmed = window.confirm(
          `Permanently delete ${name.textContent} (${schoolId.textContent})? This also deletes all of their relationships, messages, public keys, reports, and stored encrypted report files. This cannot be undone.`,
        );
        if (!confirmed) return;
        deleteButton.disabled = true;
        hideInlineMessage("admin-users-message");
        try {
          await api(`/api/admin/users/${account.id}`, { method: "DELETE" });
          await refreshAdminDashboard();
          showInlineMessage(
            "admin-users-message",
            `${name.textContent} and associated data were permanently deleted.`,
            true,
          );
        } catch (error) {
          if (error instanceof ApiError && error.status === 500) {
            await refreshAdminDashboard();
            showInlineMessage("admin-users-message", error.message);
          } else {
            showInlineMessage("admin-users-message", error.message);
            deleteButton.disabled = false;
          }
        }
      });
      row.append(roleSelect, assignButton, deleteButton);
      list.append(row);
    }
  } catch (error) {
    showInlineMessage("admin-users-message", error.message);
  }
}

function logTime(value) {
  const date = new Date(value);
  const pad = (number) => String(number).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

// IDs in paths are long UUIDs; their first 8 characters are enough to tell them apart here.
function shortPath(path) {
  return path.replace(/([0-9a-f]{8})-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/g, "$1…");
}

// The request log of the server (GET /api/admin/logs), newest first, refreshed every 5 seconds.
async function refreshLogs() {
  const failuresOnly = document.querySelector("#log-filter").value === "failures";
  let entries;
  try {
    entries = await api(`/api/admin/logs?limit=100${failuresOnly ? "&failures_only=true" : ""}`);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      await stopWorkspace();
    } else {
      showInlineMessage("logs-message", error.message);
    }
    return;
  }
  hideInlineMessage("logs-message");
  const view = `${failuresOnly}|${entries.map((entry) => entry.id).join(",")}`;
  if (view === state.logsRendered) return;
  state.logsRendered = view;
  const rows = document.querySelector("#log-rows");
  rows.replaceChildren();
  if (entries.length === 0) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 6;
    cell.className = "log-empty";
    cell.textContent = failuresOnly ? "No refused requests." : "No requests recorded yet.";
    row.append(cell);
    rows.append(row);
    return;
  }
  for (const entry of entries) {
    const row = document.createElement("tr");
    const account = entry.username
      ? `${entry.username}${entry.role ? ` (${entry.role})` : ""}`
      : "–";
    const values = [
      logTime(entry.created_at),
      account,
      entry.client_ip || "–",
      `${entry.method} ${shortPath(entry.path)}`,
      String(entry.status_code),
      String(entry.duration_ms),
    ];
    values.forEach((value, index) => {
      const cell = document.createElement("td");
      cell.textContent = value;
      if (index === 3) {
        cell.className = "log-request";
        cell.title = `${entry.method} ${entry.path}`;
      }
      if (index === 4) {
        const kind = entry.status_code >= 500 ? "error" : entry.status_code >= 400 ? "refused" : "ok";
        cell.className = `log-status ${kind}`;
      }
      row.append(cell);
    });
    rows.append(row);
  }
}

async function refreshAdminDashboard() {
  const button = document.querySelector("#refresh-admin-data");
  button.disabled = true;
  try {
    await Promise.all([refreshAdminUsers(), refreshHealth(), refreshLogs()]);
  } finally {
    button.disabled = false;
  }
}

for (const tab of document.querySelectorAll(".workspace-tab")) {
  tab.addEventListener("click", () => setActivePanel(tab.dataset.panel));
}

chatForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!state.relationship) return;
  const button = document.querySelector("#send-button");
  const text = chatInput.value.trim();
  if (!text) return;
  hideInlineMessage("chat-message");
  state.pollError = false;
  button.disabled = true;
  const relationshipId = state.relationship.id;
  try {
    const created = await sendWithCurrentKeys(async () =>
      api(`/api/relationships/${relationshipId}/messages`, {
        method: "POST",
        body: JSON.stringify(await sealMessage(text)),
      }),
    );
    // The sender already knows the text, so their new message needs no decryption.
    state.messageText.set(created.id, { text });
    chatInput.value = "";
    await refreshMessages(relationshipId);
  } catch (error) {
    showInlineMessage("chat-message", error.message);
  } finally {
    button.disabled = false;
    chatInput.focus();
  }
});

document.querySelector("#chat-key-notice-open").addEventListener("click", () => {
  setActivePanel("keys-panel");
});

document.querySelector("#upload-document-button").addEventListener("click", () => {
  documentInput.click();
});
documentInput.addEventListener("change", () => {
  if (documentInput.files[0] && state.relationship) uploadDocument(documentInput.files[0]);
});

document.querySelector("#generate-keys-button").addEventListener("click", generateAndPublishKeys);
document.querySelector("#refresh-admin-data").addEventListener("click", refreshAdminDashboard);
document.querySelector("#log-filter").addEventListener("change", refreshLogs);

// The renewal dialog cannot be dismissed with Escape: new keys or sign out. Chrome closes a
// dialog on Escape anyway when the user has not clicked recently, so while the keys are still
// expired a closed dialog opens again at once.
renewDialog.addEventListener("cancel", (event) => event.preventDefault());
renewDialog.addEventListener("close", () => setTimeout(checkKeyRenewal, 0));
document.querySelector("#renew-generate").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  button.textContent = "Generating RSA keys…";
  hideInlineMessage("renew-message");
  try {
    const files = await createKeyVersion();
    const version = latestKey(state.user.id, "encryption").version;
    document.querySelector("#renew-title").textContent = `New keys published: version ${version}`;
    document.querySelector("#renew-text").textContent =
      "Download both private key files now and keep them with your older ones. You need the newest files to send and to read new items, and the older files to read older items.";
    const downloads = document.querySelector("#renew-downloads");
    downloads.replaceChildren(...downloadLinks(files).children);
    downloads.hidden = false;
    // The same files stay offered in the Security keys tab, in case the dialog is closed early.
    keyList.prepend(downloadLinks(files));
    button.hidden = true;
    document.querySelector("#renew-sign-out").hidden = true;
    document.querySelector("#renew-continue").hidden = false;
  } catch (error) {
    showInlineMessage("renew-message", error.message);
    button.disabled = false;
    button.textContent = "Generate new keys";
  }
});
document.querySelector("#renew-continue").addEventListener("click", () => {
  renewDialog.close();
  updateChatKeyNotice();
});
document.querySelector("#renew-sign-out").addEventListener("click", () => {
  renewDialog.close();
  logoutButton.click();
});

addStudentForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const schoolIdInput = document.querySelector("#student-school-id");
  const addButton = addStudentForm.querySelector("button");
  const message = document.querySelector("#add-student-message");
  message.hidden = true;
  addButton.disabled = true;
  try {
    const relationship = await api("/api/relationships", {
      method: "POST",
      body: JSON.stringify({ school_id: schoolIdInput.value.trim() }),
    });
    state.relationships = [
      ...state.relationships.filter((item) => item.id !== relationship.id),
      relationship,
    ];
    schoolIdInput.value = "";
    renderRelationships();
    await selectRelationship(relationship.id);
  } catch (error) {
    message.textContent = error.message;
    message.hidden = false;
  } finally {
    addButton.disabled = false;
  }
});

document.querySelector("#disown-student").addEventListener("click", async (event) => {
  if (!state.relationship || state.user.role !== "evaluator") return;
  const relationship = state.relationship;
  const student = counterpartFor(relationship);
  if (
    !window.confirm(
      `End your relationship with ${student.name}? They will lose access to this conversation and its reports. History will be retained. You can add them again later using their School ID.`,
    )
  ) {
    return;
  }

  const button = event.currentTarget;
  button.disabled = true;
  hideInlineMessage("chat-message");
  try {
    await api(`/api/relationships/${relationship.id}`, { method: "DELETE" });
    state.relationships = state.relationships.filter((item) => item.id !== relationship.id);
    state.relationship = null;
    clearInterval(state.pollTimer);
    state.pollTimer = null;
    renderRelationships();
    setEmptyWorkspace(
      `${student.name} was removed from your active relationships. Past messages and encrypted reports remain stored.`,
    );
  } catch (error) {
    showInlineMessage("chat-message", error.message);
  } finally {
    button.disabled = false;
  }
});

logoutButton.addEventListener("click", async () => {
  logoutMessage.hidden = true;
  logoutButton.disabled = true;
  let logoutWarning = null;
  try {
    await api("/api/auth/logout", { method: "POST" });
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 401)) {
      logoutWarning =
        "You were signed out on this device, but the server could not confirm session revocation. The session will expire automatically.";
    }
  } finally {
    await stopWorkspace();
    logoutButton.disabled = false;
  }
  if (logoutWarning) {
    const message = document.querySelector("#login-message");
    message.textContent = logoutWarning;
    message.hidden = false;
  }
});

window.startWorkspace = startWorkspace;

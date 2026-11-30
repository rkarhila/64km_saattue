(() => {
  const convoyTransport = window.convoyTransport || fetch.bind(window);
  const $ = (id) => document.getElementById(id);

  /**
   * Configurable status marker glyphs/colors.
   * Empty glyph + color → solid circle (used for tiredness).
   * Override here or via CSS --symbol-* variables.
   */
  const STATUS_SYMBOLS = {
    tired: { glyph: "", color: "#3dce6a" },
    under_influence: { glyph: "🍸", color: "#e6c84a" },
    atrocity: { glyph: "💀", color: "#ffffff" },
  };

  function applyStatusSymbolVars() {
    const root = document.documentElement;
    root.style.setProperty("--symbol-tired", JSON.stringify(STATUS_SYMBOLS.tired.glyph || ""));
    root.style.setProperty("--symbol-tired-color", STATUS_SYMBOLS.tired.color);
    root.style.setProperty(
      "--symbol-influence",
      JSON.stringify(STATUS_SYMBOLS.under_influence.glyph || "")
    );
    root.style.setProperty(
      "--symbol-influence-color",
      STATUS_SYMBOLS.under_influence.color
    );
    root.style.setProperty(
      "--symbol-atrocity",
      JSON.stringify(STATUS_SYMBOLS.atrocity.glyph || "")
    );
    root.style.setProperty("--symbol-atrocity-color", STATUS_SYMBOLS.atrocity.color);
  }
  applyStatusSymbolVars();

  const CT = {
    CHOOSE_CARD: 0,
    CHOOSE_ACTION: 1,
    CHOOSE_CARDS_TO_DISCARD: 2,
    CASH_IN_CARDS: 3,
    CHOOSE_QUEUE_TO_SCOUT: 4,
    CHOOSE_PILLAGE_CARD: 5,
    CHOOSE_OFFICER: 6,
    CHOOSE_SERVICE: 7,
    YES_NO: 8,
    PLACE_UNITS: 9,
    CHOOSE_CARDS_TO_SCOUT: 10,
    REORDER_SCOUTED_CARDS: 11,
    LOG_PAUSE: 12,
    DISCARD_UNITS: 13,
  };

  let gameId = null;
  let seatNum = 0;
  /** @type {Record<number, number|null>} unitIndex -> cardId */
  let slotCards = {};
  /** @type {Record<number, number|null>} convoySlot -> unit_type */
  let placementMap = {};
  let assignCommitted = false;
  let assignFlushKey = "";
  let botBusy = false;
  let botWaiters = 0;
  /** @type {number[]} */
  let payPicks = [];
  /** @type {any} */
  let lastSnap = null;
  let tableId = null;
  let pollTimer = null;
  let isHost = false;
  /** @type {Record<string, boolean[]>} deckKey -> visibility flags */
  let prevQueueVis = {};
  /** @type {Record<string, {tired:number,influence:number,damage:number,atrocity:number}>} */
  let prevStatus = {};
  /** Round number for which marker/action halos are kept. */
  let fxRound = null;
  /**
   * Static halo kinds gained this round: targetKey -> Set(kind).
   * Survives continue; cleared when the round advances.
   * @type {Record<string, Set<string>>}
   */
  let markerHalo = {};
  /**
   * Blink FX only while awaiting continue for the latest pause.
   * @type {Record<string, {addedKinds:string[], removedCounts:Record<string,number>}>}
   */
  let markerBlink = {};
  /**
   * Chosen action face halo this round: `${unitIdx}:${cardId}` -> {faceIndex, frustrated}.
   * @type {Record<string, {faceIndex:number|null, frustrated:boolean}>}
   */
  let actionHalo = {};
  /** Unit/card keys whose chosen action is currently blinking. */
  let actionBlink = new Set();
  /**
   * Last seen resolution signature per unit stack entry, to detect new resolves.
   * @type {Record<string, string>}
   */
  let prevActionSig = {};
  /** Just-revealed queue keys for flip animation: "pillage:0" */
  let pendingReveals = new Set();

  function syncBotLobbyUi() {
    const kind = $("botKind") ? $("botKind").value : "random";
    const sel = $("botId");
    if (sel) {
      const hasBots = [...sel.options].some((o) => o.value);
      sel.disabled = kind !== "rl" || !hasBots;
    }
  }

  async function loadLeagueBots() {
    const hint = $("botHint");
    const sel = $("botId");
    if (!sel) return;
    try {
      const res = await convoyTransport("/league/bots");
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      sel.innerHTML = "";
      const bots = data.bots || [];
      if (data.error) {
        if (hint) hint.textContent = data.error;
      }
      if (!bots.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "(ei checkpointteja)";
        sel.appendChild(opt);
        if (hint && !data.error) {
          const searched = (data.searched || []).slice(0, 3).join(" · ");
          hint.textContent = data.exists
            ? `League ${data.league}: ei aktiivisia botteja.`
            : `Leaguea ei löydy (${data.league}). Etsittiin: ${searched}. Aja convoy-train tai CONVOY_LEAGUE.`;
        }
        syncBotLobbyUi();
        return;
      }
      window.__leagueBots = bots;
      bots.forEach((b) => {
        const opt = document.createElement("option");
        opt.value = b.id;
        opt.textContent = (b.label || b.name) + (b.warning ? " — säännöt muuttuneet" : "");
        sel.appendChild(opt);
      });
      if ($("botKind") && $("botKind").value === "random") {
        $("botKind").value = "rl";
      }
      if (hint) {
        hint.textContent = `League: ${data.league} — ${bots.length} bottia.`;
      }
      syncBotLobbyUi();
      showBotWarning();
    } catch (err) {
      sel.innerHTML = "";
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "(lataus epäonnistui)";
      sel.appendChild(opt);
      if (hint) hint.textContent = "League-botteja ei voitu ladata: " + err;
      syncBotLobbyUi();
    }
  }

  function showBotWarning() {
    const el = $("botWarning");
    if (!el) return;
    const kind = $("botKind") ? $("botKind").value : "random";
    const sel = $("botId");
    const bots = window.__leagueBots || [];
    const bot = bots.find((row) => row.id === (sel ? sel.value : ""));
    const text = kind === "rl" && bot && bot.warning ? bot.warning : "";
    el.hidden = !text;
    el.textContent = text;
  }

  if ($("botKind")) {
    $("botKind").addEventListener("change", () => {
      syncBotLobbyUi();
      showBotWarning();
    });
    syncBotLobbyUi();
    loadLeagueBots();
  }
  if ($("botId")) {
    $("botId").addEventListener("change", showBotWarning);
  }

  // On page load, check for imported state in URL
  const urlParams = new URLSearchParams(window.location.search);
  const importState = urlParams.get("state");
  if (importState) {
    (async () => {
      try {
        const res = await convoyTransport("/games/import", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ state: importState }),
        });
        if (!res.ok) {
          alert("Pelin lataaminen epäonnistui: " + await res.text());
          return;
        }
        const data = await res.json();
        beginGame(data);

        // Clean query parameter from address bar
        const cleanUrl = new URL(window.location.href);
        cleanUrl.searchParams.delete("state");
        window.history.replaceState({}, document.title, cleanUrl.toString());
      } catch (err) {
        alert("Virhe pelin latauksessa: " + err);
      }
    })();
  } else {
    bootLobby();
  }

  if ($("playerName")) {
    $("playerName").addEventListener("input", () => {
      const err = $("nameError");
      if (err) err.textContent = "";
    });
  }

  if ($("unlockBtn")) {
    $("unlockBtn").addEventListener("click", unlockLobby);
  }
  if ($("lobbyPassword")) {
    $("lobbyPassword").addEventListener("keydown", (event) => {
      if (event.key === "Enter") unlockLobby();
    });
  }

  function randomGameSeed() {
    return Math.floor(Math.random() * 1000000);
  }

  function fillNewGameSeed() {
    const input = $("seed");
    if (input) input.value = String(randomGameSeed());
  }

  if ($("showCreate")) {
    $("showCreate").addEventListener("click", () => {
      if (!requireName()) return;
      fillNewGameSeed();
      $("gate").classList.add("hidden");
      $("createForm").classList.remove("hidden");
      $("waitingRoom").classList.add("hidden");
    });
  }
  if ($("cancelCreate")) {
    $("cancelCreate").addEventListener("click", () => {
      $("createForm").classList.add("hidden");
      $("gate").classList.remove("hidden");
      refreshLobby();
    });
  }
  if ($("launchBtn")) {
    $("launchBtn").addEventListener("click", launchTable);
  }

  $("startBtn").addEventListener("click", async () => {
    const name = requireName();
    if (!name) return;
    const botKind = $("botKind") ? $("botKind").value : "random";
    const seedText = String($("seed").value || "").trim();
    const body = {
      num_players: Number($("numPlayers").value),
      name,
      seed: seedText === "" ? null : Number(seedText),
      pause_after_actions: $("lobbyPauseToggle")
        ? $("lobbyPauseToggle").checked
        : true,
      bot_kind: botKind,
    };
    if (botKind === "rl") {
      const botId = $("botId") ? $("botId").value : "";
      if (!botId) {
        alert("Valitse league-botti tai vaihda satunnaisiin.");
        return;
      }
      body.bot_id = botId;
    }
    const res = await convoyTransport("/tables", {
      method: "POST",
      headers: gateHeaders(true),
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      alert(await res.text());
      return;
    }
    const data = await res.json();
    showWaiting(data.table, data.seat, true);
  });

  function playerName() {
    const el = $("playerName");
    return el ? el.value.trim() : "";
  }

  function requireName() {
    const name = playerName();
    const err = $("nameError");
    if (!name) {
      if (err) err.textContent = "Anna nimi.";
      const el = $("playerName");
      if (el) el.focus();
      return "";
    }
    if (err) err.textContent = "";
    return name;
  }

  function gateToken() {
    try {
      return sessionStorage.getItem("convoyGate") || "";
    } catch (err) {
      return "";
    }
  }

  function gateHeaders(json) {
    const headers = { "X-Convoy-Token": gateToken() };
    if (json) headers["Content-Type"] = "application/json";
    return headers;
  }

  function showPasswordGate(message) {
    const gate = $("passwordGate");
    if (gate) gate.classList.remove("hidden");
    if ($("gate")) $("gate").classList.add("hidden");
    const err = $("passwordError");
    if (err) err.textContent = message || "";
    stopPoll();
  }

  function revealLobby() {
    const gate = $("passwordGate");
    if (gate) gate.classList.add("hidden");
    if ($("gate")) $("gate").classList.remove("hidden");
    const err = $("passwordError");
    if (err) err.textContent = "";
    refreshLobby();
    startPoll(() => {
      if (gameId || tableId) return;
      const open = $("gate");
      if (open && !open.classList.contains("hidden")) refreshLobby();
    }, 5000);
  }

  async function unlockLobby() {
    const field = $("lobbyPassword");
    const password = field ? field.value : "";
    const err = $("passwordError");
    if (err) err.textContent = "";
    try {
      const res = await convoyTransport("/lobby/unlock", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      if (!res.ok) {
        if (err) err.textContent = "Väärä salasana.";
        if (field) field.focus();
        return;
      }
      const data = await res.json();
      sessionStorage.setItem("convoyGate", data.token || "");
      if (field) field.value = "";
      if (await restoreLive()) return;
      revealLobby();
    } catch (error) {
      if (err) err.textContent = "Salasanaa ei voitu tarkistaa.";
    }
  }

  async function bootLobby() {
    if (await confirmVersion()) await bootAfterVersion();
  }

  async function confirmVersion() {
    const gate = $("versionGate");
    if (window.CONVOY_LOCAL || !gate) return true;
    let data = null;
    try {
      const res = await convoyTransport("/versions", { cache: "no-store" });
      if (res.ok) data = await res.json();
    } catch (err) {
      data = null;
    }
    if (!data) {
      gate.classList.add("hidden");
      return true;
    }
    let saved = "";
    try {
      saved = sessionStorage.getItem("convoyVersion") || "";
    } catch (err) {
      saved = "";
    }
    if (saved && saved === data.current) {
      gate.classList.add("hidden");
      return true;
    }
    const box = $("versionChoices");
    const status = $("versionStatus");
    if (box) box.innerHTML = "";
    const versions = Array.isArray(data.versions) ? data.versions : [];
    versions.forEach((version) => {
      const id = String(version.id || "");
      if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,40}$/.test(id)) return;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "version-choice";
      const title = document.createElement("strong");
      title.textContent = version.title || id;
      const summary = document.createElement("span");
      const running = id === data.current ? " Tämä palvelin." : "";
      summary.textContent = `${version.summary || ""}${running}`.trim();
      button.append(title, summary);
      button.addEventListener("click", () => selectVersion(id));
      if (box) box.appendChild(button);
    });
    gate.classList.remove("hidden");
    if ($("passwordGate")) $("passwordGate").classList.add("hidden");
    if ($("gate")) $("gate").classList.add("hidden");
    if (status) status.textContent = "";
    return false;
  }

  async function selectVersion(id) {
    const status = $("versionStatus");
    if (status) status.textContent = "Käynnistetään versiota…";
    let res;
    try {
      res = await convoyTransport("/version", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: id }),
      });
    } catch (err) {
      if (status) status.textContent = "Versiota ei voitu vaihtaa.";
      return;
    }
    if (!res.ok) {
      if (status) status.textContent = await res.text();
      return;
    }
    const data = await res.json();
    try {
      sessionStorage.setItem("convoyVersion", id);
    } catch (err) {
      /* ignore */
    }
    if (!data.restarting) {
      if ($("versionGate")) $("versionGate").classList.add("hidden");
      await bootAfterVersion();
      return;
    }
    if (status) status.textContent = "Palvelin vaihtaa versiota…";
    for (let i = 0; i < 40; i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 250));
      try {
        const check = await fetch("/versions", { cache: "no-store" });
        if (!check.ok) continue;
        const body = await check.json();
        if (body.current === id) {
          location.reload();
          return;
        }
      } catch (err) {
        /* the process is restarting */
      }
    }
    if (status) status.textContent = "Version vaihto ei valmistunut. Lataa sivu uudelleen.";
  }

  async function bootAfterVersion() {
    if (!gateToken()) {
      showPasswordGate();
      return;
    }
    if (await restoreLive()) return;
    const ok = await refreshLobby();
    if (!ok) {
      try {
        sessionStorage.removeItem("convoyGate");
      } catch (err) {
        /* ignore */
      }
      showPasswordGate();
      return;
    }
    revealLobby();
  }

  function rememberLive(payload) {
    try {
      sessionStorage.setItem("convoyLive", JSON.stringify(payload));
    } catch (err) {
      /* ignore */
    }
  }

  function stopPoll() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPoll(fn, intervalMs) {
    stopPoll();
    pollTimer = setInterval(fn, intervalMs || 1200);
  }

  async function refreshLobby() {
    const box = $("openGames");
    const status = $("lobbyStatus");
    if (!box) return false;
    try {
      const res = await convoyTransport("/lobby", { headers: gateHeaders(false) });
      if (res.status === 401) return false;
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      if (status) {
        status.textContent = `Pelejä käynnissä ${data.games_in_use}/${data.max_games}.`;
      }
      box.innerHTML = "";
      const tables = data.tables || [];
      if (!tables.length) {
        const empty = document.createElement("p");
        empty.className = "hint muted";
        empty.textContent = "Ei avoimia pelejä.";
        box.appendChild(empty);
        return true;
      }
      tables.forEach((table) => {
        const card = document.createElement("div");
        card.className = "table-card";
        const names = (table.seats || [])
          .filter((s) => s.name)
          .map((s) => s.name)
          .join(", ");
        card.innerHTML =
          `<p><strong>${escapeHtml(names || "Pöytä")}</strong></p>` +
          `<p>${table.num_players} paikkaa · vapaita ${table.open_count} · seed ${table.seed}</p>`;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.textContent = table.open_count ? "Liity" : "Täynnä";
        btn.disabled = !table.open_count;
        btn.addEventListener("click", () => joinTable(table.table_id));
        card.appendChild(btn);
        box.appendChild(card);
      });
    } catch (err) {
      if (status) status.textContent = "Pöytälistaa ei saatu: " + err;
      return false;
    }
    return true;
  }

  async function joinTable(id) {
    const name = requireName();
    if (!name) return;
    const res = await convoyTransport(`/tables/${id}/join`, {
      method: "POST",
      headers: gateHeaders(true),
      body: JSON.stringify({ name }),
    });
    if (!res.ok) {
      alert(await res.text());
      refreshLobby();
      return;
    }
    const data = await res.json();
    showWaiting(data.table, data.seat, false);
  }

  function showWaiting(table, seat, host) {
    tableId = table.table_id;
    seatNum = seat;
    isHost = host;
    gameId = null;
    rememberLive({ kind: "table", tableId, seat, host });
    $("gate").classList.add("hidden");
    if ($("passwordGate")) $("passwordGate").classList.add("hidden");
    $("createForm").classList.add("hidden");
    $("waitingRoom").classList.remove("hidden");
    $("lobby").classList.remove("hidden");
    $("game").classList.add("hidden");
    renderWaiting(table);
    startPoll(pollTable);
  }

  function renderWaiting(table) {
    const summary = $("waitSummary");
    if (summary) {
      summary.textContent =
        `Pöytä ${table.table_id} · ${table.num_players} paikkaa · seed ${table.seed}`;
    }
    const box = $("waitSeats");
    if (box) {
      box.innerHTML = "";
      (table.seats || []).forEach((s) => {
        const chip = document.createElement("span");
        chip.className = `seat-chip player-color-${s.seat}`;
        chip.textContent = s.open
          ? `${s.color}: vapaa`
          : `${s.color}: ${s.name}`;
        box.appendChild(chip);
      });
    }
    const launch = $("launchBtn");
    if (launch) {
      launch.classList.toggle("hidden", !isHost);
    }
  }

  async function pollTable() {
    if (!tableId) return;
    try {
      const res = await convoyTransport(`/tables/${tableId}`, { headers: gateHeaders(false) });
      if (!res.ok) return;
      const table = await res.json();
      if (table.started_game_id) {
        const gameRes = await convoyTransport(
          `/games/${table.started_game_id}?seat=${seatNum}`
        );
        if (!gameRes.ok) return;
        beginGame({
          game_id: table.started_game_id,
          human_seat: `player_${seatNum}`,
          snapshot: await gameRes.json(),
        });
        return;
      }
      renderWaiting(table);
    } catch (err) {
      /* next poll */
    }
  }

  async function launchTable() {
    if (!tableId) return;
    const res = await convoyTransport(`/tables/${tableId}/start?seat=${seatNum}`, {
      method: "POST",
      headers: gateHeaders(false),
    });
    if (!res.ok) {
      alert(await res.text());
      return;
    }
    beginGame(await res.json());
  }

  function beginGame(data) {
    stopPoll();
    gameId = data.game_id;
    seatNum = Number(String(data.human_seat).split("_")[1]);
    tableId = null;
    rememberLive({ kind: "game", gameId, seat: seatNum });
    $("lobby").classList.add("hidden");
    $("game").classList.remove("hidden");
    if ($("pauseToggle")) {
      $("pauseToggle").checked = data.snapshot.pause_after_actions !== false;
    }
    resetLocal();
    render(data.snapshot);
    startPoll(pollGame);
  }

  async function pollGame() {
    if (!gameId) return;
    try {
      const res = await convoyTransport(`/games/${gameId}?seat=${seatNum}`);
      if (!res.ok) return;
      const snap = await res.json();
      if (lastSnap && viewKey(snap) === viewKey(lastSnap)) return;
      const keepPicks = choiceSig(lastSnap) !== "" && choiceSig(lastSnap) === choiceSig(snap);
      if (!keepPicks) resetPicks();
      render(snap, { keepPicks });
    } catch (err) {
      /* next poll */
    }
  }

  function choiceSig(snap) {
    if (!snap) return "";
    const p = snap.pending;
    const wait = snap.awaiting_continue ? "1" : "0";
    if (!p) return `none|${wait}`;
    return [p.choicetype, p.player_id || "", p.description || "", p.num_choice || "", wait].join("|");
  }

  function viewKey(snap) {
    if (!snap) return "";
    const log = (snap.state && snap.state.log) || [];
    const units = (snap.state && snap.state.convoy) || [];
    const acted = units.map((u) => {
      const cards = (u && u.action && u.action.cards) || [];
      return cards
        .map((c) => (c && c.resolved ? (c.frustrated ? "f" : "r") : "."))
        .join("");
    }).join(",");
    return [
      snap.revision,
      snap.log_cursor || 0,
      log.length,
      snap.waiting_for || "",
      snap.awaiting_continue ? 1 : 0,
      choiceSig(snap),
      acted,
    ].join("|");
  }

  async function restoreLive() {
    let saved = null;
    try {
      saved = JSON.parse(sessionStorage.getItem("convoyLive") || "null");
    } catch (err) {
      saved = null;
    }
    if (!saved) return false;
    if (saved.kind === "game" && saved.gameId != null) {
      const res = await convoyTransport(`/games/${saved.gameId}?seat=${saved.seat}`);
      if (!res.ok) {
        sessionStorage.removeItem("convoyLive");
        return false;
      }
      beginGame({
        game_id: saved.gameId,
        human_seat: `player_${saved.seat}`,
        snapshot: await res.json(),
      });
      return true;
    }
    if (saved.kind === "table" && saved.tableId) {
      const res = await convoyTransport(`/tables/${saved.tableId}`, {
        headers: gateHeaders(false),
      });
      if (!res.ok) {
        sessionStorage.removeItem("convoyLive");
        return false;
      }
      const table = await res.json();
      if (table.started_game_id) {
        const gameRes = await convoyTransport(
          `/games/${table.started_game_id}?seat=${saved.seat}`
        );
        if (!gameRes.ok) return false;
        beginGame({
          game_id: table.started_game_id,
          human_seat: `player_${saved.seat}`,
          snapshot: await gameRes.json(),
        });
        return true;
      }
      showWaiting(table, saved.seat, Boolean(saved.host));
      return true;
    }
    return false;
  }

  $("continueBtn").addEventListener("click", () => sendContinue());

  $("shareBtn").addEventListener("click", async () => {
    console.log("lastSnap status:", lastSnap);
    if (!lastSnap || !lastSnap.shareable_state) {
      alert("Ei jaettavaa pelitilaa saatavilla. Varmista, että olet käynnistänyt FastAPI-taustapalvelimen (python-palvelimen) uudelleen koodimuutosten jälkeen ja päivittänyt selaimen sivun (Ctrl+F5) tyhjentääksesi välimuistin.");
      return;
    }
    const url = new URL(window.location.href);
    url.searchParams.set("state", lastSnap.shareable_state);

    try {
      await navigator.clipboard.writeText(url.toString());
      const originalText = $("shareBtn").textContent;
      $("shareBtn").textContent = "Kopioitu!";
      $("shareBtn").disabled = true;
      setTimeout(() => {
        $("shareBtn").textContent = originalText;
        $("shareBtn").disabled = false;
      }, 2000);
    } catch (err) {
      alert("Linkin kopiointi epäonnistui: " + err);
    }
  });

  $("pauseToggle").addEventListener("change", async () => {
    if (!gameId) return;
    const res = await convoyTransport(`/games/${gameId}/settings?seat=${seatNum}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pause_after_actions: $("pauseToggle").checked }),
    });
    if (!res.ok) {
      alert(await res.text());
      return;
    }
    resetLocal();
    render(await res.json());
  });

  function clearRoundFx() {
    markerHalo = {};
    markerBlink = {};
    actionHalo = {};
    actionBlink = new Set();
  }

  function demoteBlinkToHalo() {
    // Continue clicked (or pause ended): stop blinking; static halo remains.
    markerBlink = {};
    actionBlink = new Set();
  }

  function resetPicks() {
    slotCards = {};
    placementMap = {};
    payPicks = [];
  }

  let lastLogSig = "";

  function resetLocal() {
    resetPicks();
    lastLogSig = "";
    prevQueueVis = {};
    prevStatus = {};
    prevActionSig = {};
    fxRound = null;
    clearRoundFx();
    pendingReveals = new Set();
  }

  function choiceSpinner(host) {
    if (!host) return;
    let wait = host.querySelector(":scope > .choice-bot-wait");
    const show = botBusy && !host.classList.contains("hidden");
    if (!show) {
      if (wait) wait.remove();
      return;
    }
    if (!wait) {
      wait = document.createElement("div");
      wait.className = "bot-wait choice-bot-wait";
      wait.setAttribute("role", "status");
      wait.innerHTML =
        `<span class="bot-spinner" aria-hidden="true"></span>` +
        `<span>Botti miettii…</span>`;
      host.appendChild(wait);
    }
  }

  function applyBotWait() {
    const btn = $("continueBtn");
    const wait = $("botWait");
    const awaiting = Boolean(lastSnap && lastSnap.awaiting_continue && !lastSnap.terminal);
    if (btn) btn.classList.toggle("hidden", botBusy || !awaiting);
    if (wait) wait.classList.toggle("hidden", !botBusy);
    document.querySelectorAll(".choice-actions").forEach((el) => {
      el.classList.toggle("hidden", botBusy);
    });
    choiceSpinner($("choicePanel"));
    choiceSpinner($("sideChoice"));
    choiceSpinner($("infoActionButtons"));
  }

  function setBotBusy(on) {
    botWaiters += on ? 1 : -1;
    if (botWaiters < 0) botWaiters = 0;
    botBusy = botWaiters > 0;
    applyBotWait();
  }

  async function sendChoice(choice, options) {
    const fromFlush = Boolean(options && options.fromFlush);
    if (botBusy && !fromFlush) return;
    const keepAssign = Boolean(options && options.keepAssign);
    const savedCards = keepAssign ? { ...slotCards } : null;
    setBotBusy(true);
    try {
      const res = await convoyTransport(`/games/${gameId}/choice?seat=${seatNum}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ choice }),
      });
      if (!res.ok) {
        assignCommitted = false;
        assignFlushKey = "";
        alert(await res.text());
        return;
      }
      resetPicks();
      if (savedCards) slotCards = savedCards;
      render(await res.json());
    } finally {
      setBotBusy(false);
    }
  }

  function flushPlannedAssign(snap) {
    if (!assignCommitted || !isAssignFlow(snap)) return;
    const current = (snap.pending.payload || {}).assign_unit;
    if (!current) return;
    const cid = slotCards[current.index];
    const options = snap.pending.options || [];
    if (!options.includes(cid)) {
      assignCommitted = false;
      return;
    }
    const key = `${current.index}:${cid}`;
    if (key === assignFlushKey) return;
    assignFlushKey = key;
    sendChoice([cid], { keepAssign: true, fromFlush: true });
  }

  async function sendContinue() {
    if (botBusy) return;
    if (isAssignFlow(lastSnap)) {
      const units = lastSnap.pending.assign_units || [];
      const cards = units.map((u) => slotCards[u.index]);
      if (units.length > 1 && cards.every((cid) => cid != null)) {
        assignCommitted = false;
        assignFlushKey = "";
        await sendChoice(cards);
        return;
      }
    }
    setBotBusy(true);
    try {
      const res = await convoyTransport(`/games/${gameId}/continue?seat=${seatNum}`, {
        method: "POST",
      });
      if (!res.ok) {
        alert(await res.text());
        return;
      }
      resetPicks();
      // Stop prior blinks; static round halos stay. New pause in this snap can blink again.
      demoteBlinkToHalo();
      render(await res.json());
    } finally {
      setBotBusy(false);
    }
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // Client-side Finnish strings (mirror core/i18n.py keys).
  const I18N = {
    "deck.resistance": "Vastarinta",
    "deck.pillage": "Ryöstö",
    "unit.free_cargo": "Vapaata tavaratilaa: {n}",
    "unit.damage": "Vahinko",
    "unit.damage_category": "Luokka {n}",
    "deck.mauling": "Moukarointi",
    "resistance.ambush": "Väijytys",
    "resistance.counterattack": "Vastahyökkäys",
    "resistance.hitpoints": "Osumapisteet",
    "resistance.durability": "Kestävyys",
    "resistance.pillage_cards": "Ryöstökortteja",
    "resistance.damage": "Vahinko",
    "mauling.target_type": "Kohde / tyyppi",
    "mauling.target": "Kohde",
    "mauling.type": "Tyyppi",
    "mauling.damage": "Vahinko",
    "mauling.draw_1": "1 kortti",
    "mauling.draw_2": "2 korttia",
    "mauling.draw_3": "3 korttia",
    "mauling.draw_2L": "Heikompi kahdesta",
    "mauling.draw_2H": "Parempi kahdesta",
    "mauling.draw_3H": "Paras kolmesta",
    "mauling.draw_T": "Väsyttää",
    "mauling.hit_category": "Osumaluokka",
    "mauling.discard": "Korttien poisto",
    "mauling.must_discard": "Poista {n} korttia.",
    "mauling.fail_hit": "Jos kortteja ei ole tarpeeksi, ota osumaluokan {m} vahinko.",
    "attack.A": "A (ilma)",
    "attack.G": "G (maa)",
    "attack.S": "S (sabotaasi)",
    "attack.R": "R (vastarinta)",
    "pillage.cash": "Rahaa",
    "pillage.loot": "Ryöstösaalis",
    "pillage.atrocities": "Hirmutekoja",
    "pillage.atrocities_if_under_influence": "Hirmuteko, jos humalassa",
    "pillage.cards": "Kortteja",
    "pillage.intoxicate": "Humalaannuttaa",
    "ui.service.pick_marker": "Valitse väsymysmerkki poistoon",
    "ui.service.pick_markers": "Valitse {n} väsymysmerkkiä poistoon",
    "ui.service.pick_hint": "Napsauta huollettavan yksikön väsymysmerkittyä korttia.",
    "deck.officer": "Upseeri",
    "officer.always_on": "Aina päällä",
    "officer.discard": "Poista",
    "officer.troop": "Joukko",
    "officer.zone": "Alue",
    "officer.cost": "Hinta",
    "resistance.destroy_cash": "Tuhoaminen",
    "ui.verb.scout": "Tiedustelu",
    "ui.verb.search": "Etsintä",
    "ui.verb.sigint": "Signaalitiedustelu",
    "ui.queue.pillage": "ryöstö",
    "ui.queue.mauling": "moukarointi",
    "ui.queue.resistance": "vastarinta",
    "ui.scout.select_title": "{verb}: valitse paljastettavat kortit",
    "ui.scout.select_hint": "Valitse täsmälleen {n} selällään olevaa korttia napsauttamalla niitä jonoissa. Valitut kortit saavat keltaisen reunuksen.",
    "ui.scout.selected": "Valittu: {have} / {need}",
    "ui.scout.clear": "Tyhjennä",
    "ui.scout.confirm_selection": "Vahvista valinta",
    "ui.scout.reorder_title": "{verb}: järjestä {queue}jonon kortit",
    "ui.scout.reorder_hint": "Vedä kortteja jonossa toistensa päälle, jos haluat vaihtaa järjestystä. Voit myös vahvistaa nykyisen järjestyksen muuttamatta sitä. Vasemmanpuoleisin käännetty kortti tulee etummaiseen vapaaseen paikkaan.",
    "ui.scout.reorder_status": "Nykyinen järjestys on valmis vahvistettavaksi.",
    "ui.scout.reset_order": "Palauta järjestys",
    "ui.scout.confirm_order": "Vahvista järjestys",
    "ui.scout.choose_deck_title": "{verb}: valitse pakka",
    "ui.scout.choose_deck_hint": "Kaikki jonokortit on jo paljastettu. Valitse pakka, josta nostetaan {n} korttia; yksi niistä menee jonoon kuvapuoli ylöspäin.",
    "ui.scout.deck_button": "{queue} (pakka {deck}, poisto {discard})",
    "ui.scout.deck_pick_title": "Valitse kortti jonoon ({queue})",
    "ui.scout.deck_pick_hint": "Napsauta yksi nostetuista korteista. Se menee {queue}jonoon kuvapuoli ylöspäin; muut poistetaan.",
    "ui.scout.unknown_card": "Tuntematon (paikka {n})",
    "ui.cash_unit": "$",
    "log.cash_many": "{n} $",
    "ui.attack.draw_one": "Vedä vahinkopakasta (yksi kortti)",
    "ui.attack.draw_two": "Vedä vahinkopakasta (kaksi korttia)",
    "ui.attack.draw_three": "Vedä vahinkopakasta (kolme korttia)",
    "ui.attack.rule_infantry": "Valitse yksi kortti rahaksi; toinen on vahinkoa.",
    "ui.attack.rule_panzer": "Valitse yksi kortti rahaksi; kaksi muuta ovat vahinkoa.",
    "ui.attack.rule_logistics": "Kortti menee suoraan vahingoksi; ei rahaa.",
    "ui.attack.continue": "Hyökkää",
    "ui.attack.kept": "Raha",
    "ui.attack.damage": "Vahinko",
    "ui.attack.pick_money": "Valitse kortti, jonka pidät rahana",
    "ui.attack.pick_damage": "Valitse {n} korttia vahingoksi",
    "ui.attack.take_from_deck": "Nosta {n} korttia vahinkopakasta",
    "ui.attack.take_hint": "Napsauta vahinkopakkaa nostaaksesi kortit.",
    "ui.attack.confirm_damage": "Vahinkokortit — kiinnitä vastarintaan",
    "ui.attack.keep_hint": "Valitsemasi kortti on rahakortti (käteisarvo kuvakkeessa). Muut kortit kiinnitetään vastarintaan vahinkona.",
    "ui.attack.assign_damage_hint": "Valitse vahinkokortit. Jäljelle jäävä kortti tulee rahaksi.",
    "ui.attack.damage_only_hint": "Nämä kortit kiinnitetään vastarintaan vahinkona. Rahaa ei tule.",
    "ui.mauling.take_from_deck": "Nosta {n} korttia vahinkopakasta (moukarointi)",
    "ui.mauling.confirm_damage": "Moukaroinnin vahinkokortit",
    "ui.mauling.applied_hint": "Korostetut kortit vaikuttavat kohteeseen. T-kortit poistetaan ja yksikkö väsyy.",
    "deck.damage": "Vahinko / raha",
    "ui.money_tokens": "Rahakortit",
    "ui.promotion_pool": "Ylennyspooli: {n}",
    "ui.mauling.pause_title": "Moukarointi",
    "ui.mauling.effect_label": "Vaikutus",
    "ui.resistance.loot_pause": "*{name}* tuhottu — uudet ryöstökortit jonoon.",
    "ui.scout.selected_title": "Valittu kortti ({queue})",
    "ui.scout.revealed_title": "Paljastetut kortit",
    "ui.scout.choose_from_drawn": "Valitse yksi kortti jonoon.",
    "ui.cash_in.title": "Vaihda kortteja rahaksi?",
    "ui.cash_in.discard_hint": "Hylkää {n} korttia ja saa {cash}. Kortit menevät poistopakkaan.",
    "ui.cash_in.remove_hint": "Poista {n} korttia pelistä ja saa {cash}. Kortit eivät palaa pakkaan.",
    "ui.cash_in.yes": "Kyllä",
    "ui.cash_in.no": "Ei",
    "ui.sell.discard_hint": "Valitse {n} korttia. Ne menevät poistopakkaan ja saat {cash}.",
    "ui.sell.remove_hint": "Valitse {n} korttia. Ne poistuvat pelistä ja saat {cash}.",
    "ui.game_over.title": "Hurraa — peli päättyi!",
    "ui.game_over.winner": "Voittaja on {name}!",
    "ui.game_over.winner_you": "Sinä voitit — onnea matkaan mutavellistä!",
    "ui.game_over.tie": "Tasapeli! Kukaan ei vienyt voittoa yksin.",
    "ui.game_over.fallback": "Peli on ohi. Kiitos matkasta!",
  };

  // Active UI language. Add a sibling of `fi` to support another language.
  const UI_LANG = "fi";
  const UI_TABLES = {
    fi: I18N,
    en: {
      "unit.free_cargo": "Free cargo space: {n}",
      "unit.damage": "Damage",
      "unit.damage_category": "Category {n}",
      "mauling.draw_1": "1 card",
      "mauling.draw_2": "2 cards",
      "mauling.draw_3": "3 cards",
      "mauling.draw_2L": "Lesser of 2",
      "mauling.draw_2H": "Better of 2",
      "mauling.draw_3H": "Best of 3",
      "mauling.draw_T": "Tire",
      "ui.verb.scout": "Scout",
      "ui.verb.search": "Search",
      "ui.verb.sigint": "Sigint",
      "ui.queue.pillage": "pillage",
      "ui.queue.mauling": "mauling",
      "ui.queue.resistance": "resistance",
      "ui.scout.select_title": "{verb}: choose cards to reveal",
      "ui.scout.select_hint": "Select exactly {n} face-down cards by clicking them in the queues. Selected cards get a yellow border.",
      "ui.scout.selected": "Selected: {have} / {need}",
      "ui.scout.clear": "Clear",
      "ui.scout.confirm_selection": "Confirm selection",
      "ui.scout.reorder_title": "{verb}: order the {queue} cards",
      "ui.scout.reorder_hint": "Drag the cards onto each other in the queue if you want a new order. You can also confirm the current order without moving anything. The leftmost turned card goes into the frontmost open slot.",
      "ui.scout.reorder_status": "The current order is ready to confirm.",
      "ui.scout.reset_order": "Reset order",
      "ui.scout.confirm_order": "Confirm order",
      "ui.scout.choose_deck_title": "{verb}: choose a deck",
      "ui.scout.choose_deck_hint": "Every queued card is already face up. Choose a deck to draw {n} cards from; one of them goes into the queue face up.",
      "ui.scout.deck_button": "{queue} (deck {deck}, discard {discard})",
      "ui.scout.deck_pick_title": "Choose a card for the {queue} queue",
      "ui.scout.deck_pick_hint": "Click one of the drawn cards. It goes into the {queue} queue face up; the rest are discarded.",
      "ui.scout.unknown_card": "Unknown (slot {n})",
      "ui.cash_unit": "$",
      "log.cash_many": "{n} $",
      "ui.attack.draw_one": "Draw from the damage deck (one card)",
      "ui.attack.draw_two": "Draw from the damage deck (two cards)",
      "ui.attack.draw_three": "Draw from the damage deck (three cards)",
      "ui.attack.rule_infantry": "Keep one card as money; the other is damage.",
      "ui.attack.rule_panzer": "Keep one card as money; the other two are damage.",
      "ui.attack.rule_logistics": "The card goes straight to damage; no money.",
      "ui.attack.continue": "Attack",
      "ui.attack.kept": "Money",
      "ui.attack.damage": "Damage",
      "ui.attack.pick_money": "Choose the card to keep as money",
      "ui.attack.pick_damage": "Choose {n} card(s) as damage",
      "ui.attack.take_from_deck": "Draw {n} card(s) from the damage deck",
      "ui.attack.take_hint": "Click the damage deck to draw the cards.",
      "ui.attack.confirm_damage": "Damage cards — attach to the resistance",
      "ui.attack.keep_hint": "The card you pick is a money token (cash value on the icon). The other cards stick to the resistance as damage.",
      "ui.attack.assign_damage_hint": "Choose the damage cards. The remaining card becomes money.",
      "ui.attack.damage_only_hint": "These cards stick to the resistance as damage. No money.",
      "ui.mauling.take_from_deck": "Draw {n} card(s) from the damage deck (mauling)",
      "ui.mauling.confirm_damage": "Mauling damage cards",
      "ui.mauling.applied_hint": "Highlighted cards affect the target. T cards are discarded and the unit tires.",
      "deck.damage": "Damage / money",
      "ui.money_tokens": "Money cards",
      "ui.promotion_pool": "Promotion pool: {n}",
      "ui.mauling.pause_title": "Mauling",
      "ui.mauling.effect_label": "Effect",
      "ui.resistance.loot_pause": "*{name}* destroyed — new pillage cards enter the queue.",
      "ui.scout.selected_title": "Selected card ({queue})",
      "ui.scout.revealed_title": "Revealed cards",
      "ui.scout.choose_from_drawn": "Choose one card for the queue.",
      "ui.cash_in.title": "Cash cards in?",
      "ui.cash_in.discard_hint": "Discard {n} cards and gain {cash}. The cards go to the discard pile.",
      "ui.cash_in.remove_hint": "Remove {n} cards from the game and gain {cash}. They do not return to the deck.",
      "ui.cash_in.yes": "Yes",
      "ui.cash_in.no": "No",
      "ui.sell.discard_hint": "Choose {n} cards. They go to the discard pile and you gain {cash}.",
      "ui.sell.remove_hint": "Choose {n} cards. They leave the game and you gain {cash}.",
      "ui.game_over.title": "Hooray — the game is over!",
      "ui.game_over.winner": "The winner is {name}!",
      "ui.game_over.winner_you": "You won — time to leave the mud behind!",
      "ui.game_over.tie": "It's a tie! Nobody took the win alone.",
      "ui.game_over.fallback": "Game over. Thanks for the ride!",
    },
  };

  function formatCash(amount) {
    const n = Number(amount);
    return t("log.cash_many", { n: Number.isFinite(n) ? n : 0 });
  }

  function t(key, vars) {
    const active = UI_TABLES[UI_LANG] || UI_TABLES.fi;
    let s = (active && active[key]) || UI_TABLES.fi[key] || key;
    if (vars) {
      Object.keys(vars).forEach((k) => {
        s = s.replaceAll(`{${k}}`, String(vars[k]));
      });
    }
    return s;
  }

  function scoutVerbLabel(verb) {
    const key = `ui.verb.${verb || "scout"}`;
    const label = t(key);
    return label === key ? t("ui.verb.scout") : label;
  }

  function queueLabel(key) {
    const id = `ui.queue.${key || ""}`;
    const label = t(id);
    return label === id ? String(key || "") : label;
  }

  function ensureReorderPicks(snap) {
    if (!snap || !snap.pending || snap.pending.choicetype !== CT.REORDER_SCOUTED_CARDS) return;
    const optsList = snap.pending.options || [];
    const same = Array.isArray(payPicks)
      && payPicks.length === optsList.length
      && optsList.every((o) => payPicks.includes(o));
    if (!same) payPicks = [...optsList];
  }

  function attackTypeLabel(atype) {
    const letter = String(atype || "G").charAt(0).toUpperCase();
    return t(`attack.${letter}`) !== `attack.${letter}`
      ? t(`attack.${letter}`)
      : letter;
  }

  function fancyBox(title, linesHtml) {
    return (
      `<div class="fancy-section-box">` +
      (title ? `<span class="section-title">${escapeHtml(title)}</span>` : "") +
      linesHtml +
      `</div>`
    );
  }

  function renderResistanceFancyHtml(data, { eyebrow } = {}) {
    const name = data.name || "?";
    const ambushName = data.ambush_attack_name || data.effect?.ambush_attack || "-";
    const ambushDmg = data.ambush_damage ?? data.effect?.ambush_damage ?? "?";
    const ambushTarget =
      data.ambush_target_label ||
      data.effect?.ambush_target_label ||
      data.ambush_target ||
      data.effect?.ambush_target ||
      "";
    const counterName =
      data.resistance_attack_name || data.effect?.resistance_attack || "-";
    const counterDmg =
      data.resistance_damage ?? data.effect?.resistance_damage ?? "?";
    const durability = data.durability ?? data.effect?.durability ?? "?";
    const loot = data.loot ?? data.effect?.loot ?? 0;

    const ambushBox = fancyBox(
      t("resistance.ambush"),
      `<span><strong>${escapeHtml(String(ambushName))}</strong></span>` +
        `<span>${escapeHtml(t("resistance.damage"))}: <strong>${escapeHtml(String(ambushDmg))}</strong></span>` +
        (ambushTarget
          ? `<span>${escapeHtml(t("mauling.target"))}: <strong>${escapeHtml(String(ambushTarget))}</strong></span>`
          : "")
    );
    const counterBox = fancyBox(
      t("resistance.counterattack"),
      `<span><strong>${escapeHtml(String(counterName))}</strong></span>` +
        `<span>${escapeHtml(t("resistance.damage"))}: <strong>${escapeHtml(String(counterDmg))}</strong></span>`
    );
    const destroyCash = Number(
      data.cash_for_destroying ?? data.effect?.cash_for_destroying ?? 0
    );
    const destroyBadge =
      destroyCash > 0
        ? moneyCircleBadge(destroyCash, {
            title: t("resistance.destroy_cash"),
            corner: "right",
          })
        : "";
    const durBox = fancyBox(
      t("resistance.hitpoints"),
      `<span>${escapeHtml(t("resistance.durability"))}: <strong>${escapeHtml(String(durability))}</strong></span>` +
        (loot
          ? `<span>${escapeHtml(t("resistance.pillage_cards"))}: <strong>${escapeHtml(String(loot))} kpl</strong></span>`
          : "")
    );

    return (
      destroyBadge +
      (eyebrow
        ? `<div class="fancy-eyebrow">${escapeHtml(eyebrow)}</div>`
        : `<div class="fancy-eyebrow">${escapeHtml(t("deck.resistance"))}</div>`) +
      `<div class="fancy-title">${escapeHtml(name)}</div>` +
      `<div class="fancy-body">${ambushBox}${counterBox}${durBox}</div>`
    );
  }

  function moneyCircleBadge(amount, { title = "", corner = "left" } = {}) {
    const n = Number(amount);
    if (!(n > 0)) return "";
    const cornerClass = corner === "right" ? "badge-corner-right" : "badge-corner-left";
    return (
      `<span class="money-circle-badge ${cornerClass}"` +
      (title ? ` title="${escapeHtml(title)}"` : "") +
      `>${escapeHtml(String(n))}$</span>`
    );
  }

  function statusChipHtml(kind) {
    return `<span class="status-chip ${kind}" aria-hidden="true"></span>`;
  }

  /** Turn cost/effect glyphs into STATUS_SYMBOLS chips (green ● / 🍸 / 💀). */
  function decorateStatusSymbols(text) {
    if (text == null || text === "") return "";
    const pairs = [
      [STATUS_SYMBOLS.under_influence.glyph, "influence"],
      [STATUS_SYMBOLS.atrocity.glyph, "atrocity"],
      [STATUS_SYMBOLS.tired.glyph, "tired"],
      ["🟢", "tired"],
      ["🟡", "influence"],
      ["⚪", "atrocity"],
      ["🍸", "influence"],
      ["💀", "atrocity"],
    ];
    const seen = new Set();
    const ordered = [];
    for (const [glyph, kind] of pairs) {
      if (!glyph || seen.has(glyph)) continue;
      seen.add(glyph);
      ordered.push([glyph, kind]);
    }
    ordered.sort((a, b) => b[0].length - a[0].length);
    let out = escapeHtml(String(text));
    for (const [glyph, kind] of ordered) {
      out = out.split(glyph).join(statusChipHtml(kind));
    }
    return out;
  }

  function lootLuggageBadge(value, { corner = "right" } = {}) {
    const n = Number(value);
    if (!(n > 0)) return "";
    const cornerClass = corner === "left" ? "badge-corner-left" : "badge-corner-right";
    return (
      `<span class="loot-luggage-badge ${cornerClass}" title="${escapeHtml(
        t("pillage.loot")
      )}">` +
      `<span class="loot-luggage-mark" aria-hidden="true">🛄</span>` +
      `<span class="loot-luggage-value">${escapeHtml(String(n))}</span>` +
      `</span>`
    );
  }

  function damageExplosionStrip(damage) {
    const raw = String(damage ?? "").trim().toUpperCase();
    if (raw === "T") {
      return (
        `<div class="mauling-damage-strip mauling-damage-strip-tire" aria-label="T">` +
        `<span class="status-chip tired" title="Väsymys"></span>` +
        `</div>`
      );
    }
    const n = Math.max(0, Math.min(12, Number(damage) || 0));
    if (n <= 0) return "";
    const marks = Array.from({ length: n }, () =>
      `<span class="mauling-damage-burst" aria-hidden="true">💥</span>`
    ).join("");
    return `<div class="mauling-damage-strip" aria-label="${n}">${marks}</div>`;
  }

  /** Damage-card face: 💥×n, tired symbol for T, blank for 0. */
  function damageFaceGlyphs(damage) {
    const raw = String(damage ?? "").trim().toUpperCase();
    if (raw === "T") {
      const tireGlyph = STATUS_SYMBOLS.tired.glyph || "●";
      return {
        html:
          `<span class="damage-face-tire" title="T">` +
          `<span class="status-chip tired" aria-hidden="true"></span>` +
          `<span class="sr-only">${escapeHtml(tireGlyph)}</span>` +
          `</span>`,
        label: "T",
      };
    }
    const n = Number(raw);
    if (!Number.isFinite(n) || n <= 0) {
      return { html: `<span class="damage-face-blank" aria-hidden="true"></span>`, label: "0" };
    }
    const capped = Math.min(8, Math.max(0, Math.floor(n)));
    const marks = Array.from({ length: capped }, () => "💥").join("");
    return {
      html: `<span class="damage-face-blasts" aria-label="${capped}">${marks}</span>`,
      label: String(capped),
    };
  }

  /**
   * Mauling damage-draw badge.
   * Together: 🂠 / 🂠+🂠 / 🂠+🂠+🂠
   * Pick: 🂠🂠↓ lesser of 2, 🂠🂠↑ better of 2, 🂠🂠🂠↑ best of 3.
   */
  function maulingDrawBadge(mode) {
    const key = String(mode || "").trim().toUpperCase();
    const map = {
      "1": { glyphs: "🂠", labelKey: "mauling.draw_1" },
      "2": { glyphs: "🂠+🂠", labelKey: "mauling.draw_2" },
      "3": { glyphs: "🂠+🂠+🂠", labelKey: "mauling.draw_3" },
      "2L": { glyphs: "🂠🂠↓", labelKey: "mauling.draw_2L" },
      "2H": { glyphs: "🂠🂠↑", labelKey: "mauling.draw_2H" },
      "3H": { glyphs: "🂠🂠🂠↑", labelKey: "mauling.draw_3H" },
      T: {
        glyphs: STATUS_SYMBOLS.tired.glyph || "●",
        labelKey: "mauling.draw_T",
        className: "mauling-draw-tired",
      },
    };
    const entry = map[key];
    if (!entry) return "";
    const label = t(entry.labelKey);
    const glyphsHtml =
      key === "T"
        ? `<span class="status-chip tired" aria-hidden="true"></span>`
        : escapeHtml(entry.glyphs);
    return (
      `<div class="mauling-draw-badge${entry.className ? " " + entry.className : ""}" title="${escapeHtml(label)}">` +
      `<span class="mauling-draw-glyphs" aria-hidden="true">${glyphsHtml}</span>` +
      `<span class="mauling-draw-label">${escapeHtml(label)}</span>` +
      `</div>`
    );
  }

  function inferMaulingDrawMode(effect) {
    if (!effect) return "";
    if (effect.damage_draw) return String(effect.damage_draw);
    const raw = effect.big_damage;
    if (raw == null) return "";
    const text = String(raw).trim().toUpperCase();
    if (["T", "1", "2", "3", "2L", "2H", "3H"].includes(text)) return text;
    return "";
  }

  function renderMaulingFancyHtml(card) {
    const effect = card.effect || {};
    const target = effect.target_label || effect.target || "?";
    const atype = effect.attack_type || "G";
    const rawDmg =
      effect.big_damage != null
        ? effect.big_damage
        : effect.damage != null
          ? effect.damage
          : effect.hit_category || 0;
    const isTire = String(rawDmg).toUpperCase() === "T";
    const bigDmgLabel = isTire ? "T" : String(Number(rawDmg) || 0);
    const discardN = Number(effect.discard || 0);
    const failHit = Number(effect.fail_hit_category || 0);
    const targetBox = fancyBox(
      t("mauling.target_type"),
      `<span>${escapeHtml(t("mauling.target"))}: <strong>${escapeHtml(String(target))}</strong></span>` +
        `<span>${escapeHtml(t("mauling.type"))}: <strong>${escapeHtml(attackTypeLabel(atype))}</strong></span>`
    );

    const drawMode = inferMaulingDrawMode(effect);
    let effectBox = "";
    if (discardN > 0) {
      effectBox = fancyBox(
        t("mauling.discard"),
        `<span>${escapeHtml(t("mauling.must_discard", { n: discardN }))}</span>` +
          (failHit > 0
            ? `<span>${escapeHtml(t("mauling.fail_hit", { m: failHit }))}</span>`
            : "")
      );
    } else if (drawMode && drawMode !== "0") {
      const drawKeys = {
        "1": "mauling.draw_1",
        "2": "mauling.draw_2",
        "3": "mauling.draw_3",
        "2L": "mauling.draw_2L",
        "2H": "mauling.draw_2H",
        "3H": "mauling.draw_3H",
        T: "mauling.draw_T",
      };
      const drawLabel = drawKeys[drawMode]
        ? t(drawKeys[drawMode])
        : bigDmgLabel;
      effectBox = fancyBox(
        t("mauling.damage"),
        `<span><strong>${escapeHtml(drawLabel)}</strong></span>`
      );
    } else {
      effectBox = fancyBox(
        t("mauling.damage"),
        `<span><strong>${escapeHtml(bigDmgLabel)}</strong></span>`
      );
    }

    const drawBadge = discardN > 0 ? "" : maulingDrawBadge(drawMode);
    const damageStrip =
      discardN > 0 || drawBadge ? "" : damageExplosionStrip(rawDmg);

    return (
      `<div class="fancy-eyebrow">${escapeHtml(t("deck.mauling"))}</div>` +
      `<div class="fancy-title">${escapeHtml(card.name || "?")}</div>` +
      `<div class="fancy-body">${targetBox}${effectBox}</div>` +
      drawBadge +
      damageStrip
    );
  }

  function renderDamageFancyHtml(card) {
    const rawDmg = card.damage != null ? card.damage : 0;
    const isTire = rawDmg === "T" || String(rawDmg).toUpperCase() === "T";
    const face = damageFaceGlyphs(rawDmg);
    const cash = Number(card.cash != null ? card.cash : 1);
    return (
      moneyCircleBadge(cash, { corner: "left" }) +
      (isTire
        ? `<span class="corner-mark corner-br symbol-tired" title="Väsymys" aria-hidden="true"></span>`
        : "") +
      `<div class="fancy-eyebrow">${escapeHtml(t("deck.damage"))}</div>` +
      `<div class="fancy-title damage-face-title">${face.html}</div>` +
      `<div class="fancy-body">` +
      fancyBox(t("mauling.damage"), `<span><strong>${escapeHtml(face.label)}</strong></span>`) +
      `</div>`
    );
  }

  function renderPillageFancyHtml(card) {
    const reward = card.reward || {};
    const cash = Number(reward.cash || 0);
    const lootList = Array.isArray(reward.loot) ? reward.loot : [];
    const atrocities = Number(reward.atrocities || 0);
    const atrocitiesIfDrunk = Number(reward.atrocities_if_under_influence || 0);
    const cards = Number(reward.cards || 0);
    const intoxicate = Number(reward.intoxicate || 0);
    const lootChips = lootList.filter((v) => Number(v) > 0);
    const lootTotal = lootChips.reduce((sum, v) => sum + Number(v), 0);
    const lines = [];
    if (cash > 0) {
      lines.push(
        `<span>${escapeHtml(t("pillage.cash"))}: <strong>${cash}</strong></span>`
      );
    }
    if (lootChips.length) {
      lines.push(
        `<span>${escapeHtml(t("pillage.loot"))}: <strong>${escapeHtml(lootChips.join(" · "))}</strong></span>`
      );
    }
    if (atrocities > 0) {
      lines.push(
        `<span>${escapeHtml(t("pillage.atrocities"))}: <strong>${atrocities}</strong></span>`
      );
    }
    if (atrocitiesIfDrunk > 0) {
      lines.push(
        `<span>${escapeHtml(t("pillage.atrocities_if_under_influence"))}: <strong>${atrocitiesIfDrunk}</strong></span>`
      );
    }
    if (cards > 0) {
      lines.push(
        `<span>${escapeHtml(t("pillage.cards"))}: <strong>${cards}</strong></span>`
      );
    }
    if (intoxicate > 0) {
      lines.push(
        `<span>${escapeHtml(t("pillage.intoxicate"))}</span>`
      );
    }
    const body = lines.length
      ? fancyBox("", lines.join(""))
      : fancyBox("", `<span class="muted">—</span>`);

    const lootCorner = cash > 0 ? "right" : "left";
    const cashBadge = moneyCircleBadge(cash, {
      title: t("pillage.cash"),
      corner: "left",
    });
    const lootBadge = lootLuggageBadge(lootTotal, { corner: lootCorner });
    const titlePad =
      (cash > 0 || (lootTotal > 0 && lootCorner === "left") ? " has-badge-left" : "") +
      (lootTotal > 0 && lootCorner === "right" ? " has-badge-right" : "");

    return (
      cashBadge +
      lootBadge +
      `<div class="fancy-eyebrow">${escapeHtml(t("deck.pillage"))}</div>` +
      `<div class="fancy-title${titlePad}">${escapeHtml(card.name || "?")}</div>` +
      `<div class="fancy-body">${body}</div>`
    );
  }

  function officerMode(card) {
    const hasDiscard = Boolean(
      card.discard_effect || card.action_type || card.discard_description
    );
    const hasPassive = Boolean(card.passive_effect || card.passive_description);
    if (hasDiscard && !hasPassive) return "discard";
    if (hasPassive && !hasDiscard) return "always_on";
    // Prefer discard if both somehow present; else always-on.
    if (hasDiscard) return "discard";
    return "always_on";
  }

  function officerActionDescription(card) {
    const mode = officerMode(card);
    if (mode === "discard") {
      return (
        card.discard_description ||
        card.action_type ||
        card.discard_effect ||
        "—"
      );
    }
    return card.passive_description || card.passive_effect || "—";
  }

  function officerTroopLabel(troop) {
    const raw = String(troop || "A").toUpperCase();
    if (raw === "A") return "P/I/L";
    return raw.split("").join("/");
  }

  function officerFaceHtml(card) {
    const face = card.display || {};
    const troop = face.troop_label || officerTroopLabel(card.troop_type);
    const zone = face.zone || card.zone || "";
    const title = face.title || card.name || "Upseeri";
    const cost = face.cost || "";
    const effects = face.effects || (face.mode === "passive" ? "✦" : "");
    const detail = face.detail || "";
    const mark =
      face.mode === "passive"
        ? `<span class="passive-clue" title="Muokkaa toista toimintoa">✦</span>`
        : "";
    return (
      `<div class="face officer-face troop-${escapeHtml(face.troop_key || "any")}">` +
      `<div class="face-head"><span>${escapeHtml(troop)}</span><span>${escapeHtml(zone)}</span></div>` +
      `<div class="face-title">${escapeHtml(title)}${mark}</div>` +
      `<div class="face-meta">` +
      `<span class="cost">${decorateStatusSymbols(cost)}</span>` +
      `<span class="effects">${decorateStatusSymbols(effects)}</span>` +
      `</div>` +
      (detail ? `<div class="officer-detail">${escapeHtml(detail)}</div>` : "") +
      `</div>`
    );
  }

  function renderOfficerFancyHtml(card) {
    return (
      `<div class="fancy-eyebrow">${escapeHtml(t("deck.officer"))}</div>` +
      officerFaceHtml(card)
    );
  }

  function freeCargoCount(carry) {
    return (carry || []).filter((slot) => Number(slot) === 0).length;
  }

  function renderPillageTuckHtml(card) {
    const reward = card.reward || {};
    const loot = Array.isArray(reward.loot)
      ? reward.loot.filter((v) => Number(v) > 0)
      : Number(reward.loot) > 0
        ? [reward.loot]
        : [];
    const bits = [];
    if (Number(reward.cash) > 0) bits.push(formatCash(reward.cash));
    if (loot.length) bits.push(loot.join(" · "));
    return (
      `<div class="officer-tuck-name">${escapeHtml(card.name || t("deck.pillage"))}</div>` +
      (bits.length
        ? `<div class="officer-tuck-action">${escapeHtml(bits.join(" · "))}</div>`
        : "")
    );
  }

  function renderDamageTuckHtml(marker) {
    const face =
      marker.damage_face != null ? marker.damage_face : marker.damage;
    if (face === "T" || String(face).toUpperCase() === "T") {
      return (
        `<div class="officer-tuck-name">${escapeHtml(t("unit.damage"))}</div>` +
        `<div class="damage-tuck-num damage-tuck-tire">T</div>` +
        `<span class="corner-mark corner-br symbol-tired" title="Väsymys" aria-hidden="true"></span>`
      );
    }
    const n = Number(face);
    const shown = Number.isFinite(n) ? n : String(face || "");
    const bursts =
      Number.isFinite(n) && n > 0
        ? Array.from(
            { length: Math.min(12, n) },
            () => `<span class="mauling-damage-burst" aria-hidden="true">💥</span>`
          ).join("")
        : "";
    return (
      `<div class="officer-tuck-name">${escapeHtml(t("unit.damage"))}</div>` +
      (bursts
        ? `<div class="damage-tuck-bursts">${bursts}</div>`
        : `<div class="damage-tuck-num">${escapeHtml(String(shown))}</div>`)
    );
  }

  function renderOfficerTuckHtml(card) {
    const face = card.display || {};
    const title = face.title || card.name || "Upseeri";
    const cost = face.cost || "";
    const effects = face.effects || (officerMode(card) === "always_on" ? "✦" : "");
    const detail = face.detail || officerActionDescription(card);
    return (
      `<div class="officer-tuck-name">${escapeHtml(title)}</div>` +
      `<div class="face-meta officer-tuck-meta">` +
      `<span class="cost">${decorateStatusSymbols(cost)}</span>` +
      `<span class="effects">${decorateStatusSymbols(effects)}</span>` +
      `</div>` +
      (detail ? `<div class="officer-tuck-action">${escapeHtml(detail)}</div>` : "")
    );
  }

  function fillFancyQueueCard(el, card, deckKey) {
    el.classList.add("fancy-queue-card", `fancy-${deckKey}`);
    if (deckKey === "resistance" && (card.effect || card.ambush_attack_name != null)) {
      el.innerHTML = renderResistanceFancyHtml(card);
    } else if (deckKey === "mauling" && card.effect) {
      el.innerHTML = renderMaulingFancyHtml(card);
    } else if (deckKey === "damage" || (card.damage != null && card.cash != null && !card.effect)) {
      el.classList.add("fancy-damage");
      el.innerHTML = renderDamageFancyHtml(card);
    } else if (deckKey === "pillage" && card.reward) {
      el.innerHTML = renderPillageFancyHtml(card);
    } else if (
      deckKey === "officer" &&
      (card.officer_id != null ||
        card.passive_effect != null ||
        card.discard_effect != null ||
        card.passive_description ||
        card.action_type)
    ) {
      el.innerHTML = renderOfficerFancyHtml(card);
    } else {
      el.classList.remove("fancy-queue-card", `fancy-${deckKey}`);
      el.innerHTML =
        `<div class="queue-card-name">${escapeHtml(card.name || `#${card.id}`)}</div>` +
        (card.detail
          ? `<div class="queue-card-detail">${escapeHtml(card.detail)}</div>`
          : "");
    }
  }

  function catalog(snap) {
    return {
      ...(snap.hand_cards || {}),
      ...(snap.placed_cards || {}),
      ...((snap.pending && snap.pending.card_catalog) || {}),
    };
  }

  function playerColorClass(playerNum) {
    return `player-color-${playerNum}`;
  }

  function buildFaceEl(
    face,
    {
      clickable = false,
      strikethrough = false,
      chosen = false,
      available = false,
      halo = false,
      blink = false,
      onClick = null,
    } = {}
  ) {
    const faceEl = document.createElement(clickable ? "button" : "div");
    if (clickable) faceEl.type = "button";
    faceEl.className =
      `face troop-${face.troop_key || "any"}` +
      (clickable ? " face-clickable" : "") +
      (strikethrough ? " face-strike" : "") +
      (available && !strikethrough ? " face-available" : "") +
      (chosen ? " face-chosen" : "") +
      (halo ? " halo" : "") +
      (blink ? " blink" : "");

    const head = document.createElement("div");
    head.className = "face-head";
    head.innerHTML = `<span>${escapeHtml(face.troop_label)}</span><span>${escapeHtml(face.zone || "")}</span>`;

    const title = document.createElement("div");
    title.className = "face-title";
    const reward = face.reward || {};
    const rewardLabel =
      reward.label ||
      (Number(face.cash_bonus || 0) > 0 ? `(+${face.cash_bonus})` : "");
    if (rewardLabel) {
      title.innerHTML =
        `${escapeHtml(face.title)}` +
        `<span class="reward-chip contingent" title="Vain jos toiminto onnistuu / on merkityksellinen">${decorateStatusSymbols(
          rewardLabel
        )}</span>`;
    } else {
      title.textContent = face.title;
    }
    const clues = Array.isArray(face.passive_clues) ? face.passive_clues : [];
    if (clues.length) {
      const clue = document.createElement("span");
      clue.className = "passive-clue";
      clue.textContent = "✦";
      clue.title = clues
        .map((c) => c.name || c.effect || "Upseeri")
        .join(", ");
      title.appendChild(clue);
    }

    const meta = document.createElement("div");
    meta.className = "face-meta";
    meta.innerHTML =
      `<span class="cost">${decorateStatusSymbols(face.cost || "")}</span>` +
      `<span class="effects">${decorateStatusSymbols(face.effects || "")}</span>`;

    faceEl.appendChild(head);
    faceEl.appendChild(title);
    faceEl.appendChild(meta);
    if (onClick && clickable) faceEl.addEventListener("click", onClick);
    bindActionTip(faceEl, face.help);
    return faceEl;
  }

  const actionTipHover = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
  let actionTipEl = null;

  function actionTip() {
    if (actionTipEl) return actionTipEl;
    actionTipEl = document.createElement("div");
    actionTipEl.id = "actionTip";
    actionTipEl.className = "action-tip hidden";
    actionTipEl.setAttribute("role", "tooltip");
    document.body.appendChild(actionTipEl);
    return actionTipEl;
  }

  function hideActionTip() {
    const tip = actionTip();
    tip.classList.add("hidden");
    tip.innerHTML = "";
  }

  function showActionTip(anchor, help) {
    const tip = actionTip();
    tip.innerHTML =
      `<div class="tip-fi-title">${escapeHtml(help.finnish_title || "")}</div>` +
      `<p class="tip-fi">${escapeHtml(help.finnish_explanation || "")}</p>`;
    tip.classList.remove("hidden");
    const rect = anchor.getBoundingClientRect();
    const width = tip.offsetWidth;
    const height = tip.offsetHeight;
    let left = rect.right + 10;
    if (left + width > window.innerWidth - 8) left = rect.left - width - 10;
    if (left < 8) left = 8;
    let top = rect.top;
    if (top + height > window.innerHeight - 8) top = window.innerHeight - height - 8;
    if (top < 8) top = 8;
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  }

  function bindActionTip(faceEl, help) {
    if (!actionTipHover || !help) return;
    if (!help.finnish_explanation) return;
    faceEl.classList.add("has-action-tip");
    faceEl.addEventListener("mouseenter", () => showActionTip(faceEl, help));
    faceEl.addEventListener("mouseleave", hideActionTip);
  }

  function buildCardBack(playerNum) {
    const el = document.createElement("div");
    el.className = `action-card card-back ${playerColorClass(playerNum)}`;
    el.innerHTML =
      `<div class="card-back-inner">` +
      `<div class="card-back-mark">🂠</div>` +
      `<div class="card-back-label">P${playerNum}</div>` +
      `</div>`;
    return el;
  }

  function buildActionCard(
    cardData,
    {
      draggable = false,
      selectable = false,
      selected = false,
      disabled = false,
      compact = false,
      highlightOptions = null,
      legalFaceIndices = null,
      chosenFaceIndex = null,
      resolved = false,
      frustrated = false,
      tiring = false,
      flipped = false,
      chosenHalo = false,
      chosenBlink = false,
      onFaceClick = null,
      onClick = null,
    } = {}
  ) {
    const el = document.createElement(selectable && !onFaceClick ? "button" : "div");
    if (el.tagName === "BUTTON") el.type = "button";
    el.className =
      "action-card" +
      (selected ? " selected" : "") +
      (compact ? " compact" : "") +
      (draggable ? " draggable" : "") +
      (frustrated ? " frustrated" : "") +
      (tiring ? " is-tiring" : "") +
      (flipped ? " is-flipped" : "") +
      (frustrated && chosenHalo ? " halo" : "") +
      (frustrated && chosenBlink ? " blink" : "");
    if (disabled && el.tagName === "BUTTON") el.disabled = true;
    if (flipped) el.title = (el.title ? el.title + " — " : "") + "päihtynyt";

    if (draggable) {
      el.draggable = true;
      el.addEventListener("dragstart", (ev) => {
        ev.dataTransfer.setData("text/card-id", String(cardData.id));
        ev.dataTransfer.effectAllowed = "move";
        el.classList.add("dragging");
      });
      el.addEventListener("dragend", () => el.classList.remove("dragging"));
    }

    const idBar = document.createElement("div");
    idBar.className = "card-id";
    idBar.textContent = `#${cardData.id}`;
    el.appendChild(idBar);
    // Corner decorations: influence TL, tired BR (glyphs from STATUS_SYMBOLS).
    // When the card is rotated 180°, influence sits at the table's bottom-right.
    const tl = document.createElement("span");
    tl.className = "corner-mark corner-tl symbol-influence";
    tl.title = "päihtynyt";
    tl.setAttribute("aria-label", "päihtynyt");
    el.appendChild(tl);
    const br = document.createElement("span");
    br.className = "corner-mark corner-br symbol-tired";
    br.title = tiring ? "Väsymys" : "";
    br.setAttribute("aria-hidden", "true");
    el.appendChild(br);

    const choosing = Boolean(onFaceClick && highlightOptions);
    const legalSet = Array.isArray(legalFaceIndices)
      ? new Set(legalFaceIndices)
      : null;
    const contrastMode = choosing || Boolean(legalSet) || resolved || frustrated;

    const facesList = cardData.faces || [];
    const troopSlots = facesInTroopSlots(facesList);
    const faceEntries = troopSlots
      ? troopSlots.map((slot, slotIndex) =>
          slot
            ? { face: slot.face, faceIndex: slot.faceIndex }
            : { emptyKey: TROOP_SLOT_ORDER[slotIndex] }
        )
      : facesList.map((face, faceIndex) => ({ face, faceIndex }));

    faceEntries.forEach((entry) => {
      if (entry.emptyKey) {
        const emptyFaceEl = document.createElement("div");
        emptyFaceEl.className = `face empty-face troop-${entry.emptyKey}`;
        emptyFaceEl.setAttribute("aria-hidden", "true");
        el.appendChild(emptyFaceEl);
        return;
      }
      const face = entry.face;
      const faceIndex = entry.faceIndex;
      let clickable = false;
      let strike = false;
      let chosen = false;
      let handler = null;

      if (choosing) {
        const match = highlightOptions.find(
          (a) => a.kind === "card" && a.face_index === faceIndex
        );
        if (match) {
          clickable = true;
          handler = () => onFaceClick(match.option);
        } else {
          strike = true; // impossible
        }
      } else if (legalSet) {
        // Assign-time preview: strike faces that are not currently legal
        strike = !legalSet.has(faceIndex);
      } else if (resolved && !frustrated) {
        if (chosenFaceIndex != null && faceIndex === chosenFaceIndex) {
          chosen = true;
        } else {
          strike = true; // not chosen
        }
      } else if (frustrated) {
        strike = true;
      }

      const faceEl = buildFaceEl(face, {
        clickable,
        strikethrough: strike,
        chosen,
        available: contrastMode && !strike,
        halo: Boolean(chosen && chosenHalo),
        blink: Boolean(chosen && chosenBlink),
        onClick: handler,
      });

      el.appendChild(faceEl);
    });

    if (choosing && highlightOptions) {
      highlightOptions
        .filter((a) => a.kind === "officer")
        .forEach((a) => {
          const wrap = document.createElement("div");
          wrap.className = "officer-action";
          const tag = document.createElement("div");
          tag.className = "officer-tag";
          tag.textContent = "Upseeri";
          wrap.appendChild(tag);
          wrap.appendChild(
            buildFaceEl(a.face, {
              clickable: true,
              onClick: () => onFaceClick(a.option),
            })
          );
          el.appendChild(wrap);
        });
    }

    if (onClick && !onFaceClick) el.addEventListener("click", onClick);
    return el;
  }

  function isPlaceUnits(snap) {
    return snap.pending && snap.pending.choicetype === CT.PLACE_UNITS;
  }

  function isDiscardUnits(snap) {
    const p = snap.pending;
    return p && p.choicetype === CT.DISCARD_UNITS && (p.num_choice || 0) > 0;
  }

  function isAssignFlow(snap) {
    const p = snap.pending;
    return (
      p &&
      p.choicetype === CT.CHOOSE_CARD &&
      (p.payload || {}).reason === "assign" &&
      (p.assign_units || []).length >= 1
    );
  }

  const TROOP_SLOT_ORDER = ["panzer", "infantry", "logistics", "any"];

  function facesInTroopSlots(faces) {
    // Always map into the four troop rows (P/I/L/A); missing rows stay empty.
    if (!Array.isArray(faces) || !faces.length || faces.length > 4) return null;
    const slots = TROOP_SLOT_ORDER.map(() => null);
    for (let faceIndex = 0; faceIndex < faces.length; faceIndex++) {
      const face = faces[faceIndex];
      const slot = TROOP_SLOT_ORDER.indexOf(face.troop_key || "");
      if (slot < 0 || slots[slot]) return null;
      slots[slot] = { face, faceIndex };
    }
    return slots;
  }

  function isActionSelect(snap) {
    return snap.pending && snap.pending.choicetype === CT.CHOOSE_ACTION;
  }

  function isPillagePick(snap) {
    return snap.pending && snap.pending.choicetype === CT.CHOOSE_PILLAGE_CARD;
  }

  function isOfficerPick(snap) {
    return snap.pending && snap.pending.choicetype === CT.CHOOSE_OFFICER;
  }

  function normalizeOfficers(raw) {
    if (!Array.isArray(raw)) return [];
    return raw
      .map((o) => {
        if (o && typeof o === "object") return o;
        if (typeof o === "string") return { name: o };
        return null;
      })
      .filter(Boolean);
  }

  function isPayCost(snap) {
    const p = snap.pending;
    return (
      p &&
      p.choicetype === CT.CHOOSE_CARDS_TO_DISCARD &&
      (p.payload || {}).reason === "pay_cost"
    );
  }

  function isDiscardPick(snap) {
    const p = snap.pending;
    return (
      p &&
      p.choicetype === CT.CHOOSE_CARDS_TO_DISCARD &&
      !isPayCost(snap) &&
      !isServiceMarkerPick(snap)
    );
  }

  function isServiceMarkerPick(snap) {
    const p = snap.pending;
    return p && (p.payload || {}).reason === "service_marker";
  }

  function isSingleCardPick(snap) {
    const p = snap.pending;
    const reason = (p && p.payload && p.payload.reason) || "";
    return (
      p &&
      !isAssignFlow(snap) &&
      !isServiceMarkerPick(snap) &&
      reason !== "attack_assign_money" &&
      reason !== "attack_assign_damage" &&
      p.choicetype === CT.CHOOSE_CARD &&
      p.num_choice === 1 &&
      Array.isArray(p.options) &&
      p.options.every((o) => typeof o === "number")
    );
  }

  function assignedCardIds() {
    return new Set(Object.values(slotCards).filter((v) => v != null));
  }

  function wireDropZone(zoneEl, unitIndex, snap) {
    zoneEl.addEventListener("dragover", (ev) => {
      ev.preventDefault();
      ev.dataTransfer.dropEffect = "move";
      zoneEl.classList.add("drag-over");
    });
    zoneEl.addEventListener("dragleave", () => zoneEl.classList.remove("drag-over"));
    zoneEl.addEventListener("drop", (ev) => {
      ev.preventDefault();
      zoneEl.classList.remove("drag-over");
      const cid = Number(ev.dataTransfer.getData("text/card-id"));
      if (!Number.isFinite(cid)) return;
      if (!(snap.pending.options || []).includes(cid)) return;
      const fromUnit = ev.dataTransfer.getData("text/from-unit");
      if (fromUnit !== "") slotCards[Number(fromUnit)] = null;
      Object.keys(slotCards).forEach((k) => {
        if (Number(k) !== unitIndex && slotCards[k] === cid) slotCards[k] = null;
      });
      slotCards[unitIndex] = cid;
      render(lastSnap);
    });
    zoneEl.addEventListener("click", () => {
      if (slotCards[unitIndex] != null) {
        slotCards[unitIndex] = null;
        render(lastSnap);
      }
    });
  }

  // 0-based layouts matching core.models._zones_for_players (E = last eCount).
  const ZONE_LAYOUT = {
    2: { A: [0], B: [1, 2], C: [3, 4], eCount: 1 },
    3: { A: [0, 1], B: [2, 3, 4], C: [5, 6], eCount: 2 },
    4: { A: [0, 1, 2], B: [3, 4, 5], C: [6, 7, 8], eCount: 3 },
    5: { A: [0, 1, 2, 3], B: [4, 5, 6, 7], C: [8, 9, 10, 11], eCount: 3 },
  };

  function zoneAtIndex(index, total, numPlayers) {
    const layout = ZONE_LAYOUT[numPlayers];
    if (!layout || total <= 0) return "?";
    if (index >= total - layout.eCount) return "E";
    for (const z of ["A", "B", "C"]) {
      if (layout[z].includes(index)) return z;
    }
    return "?";
  }

  function groupConsecutiveByZone(items) {
    const groups = [];
    items.forEach((item) => {
      if (!groups.length || groups[groups.length - 1].zone !== item.zone) {
        groups.push({ zone: item.zone, items: [item] });
      } else {
        groups[groups.length - 1].items.push(item);
      }
    });
    return groups;
  }

  function appendZoneGroups(el, groups, renderItem) {
    el.style.gridTemplateColumns = "";
    const table = document.createElement("table");
    table.className = "convoy-table";

    const headRow = document.createElement("tr");
    groups.forEach((g) => {
      const th = document.createElement("th");
      th.className = `zone-bar zone-${g.zone}`;
      th.colSpan = Math.max(1, g.items.length);
      th.scope = "colgroup";
      th.setAttribute("aria-label", `Vyöhyke ${g.zone}`);
      th.innerHTML = `<span class="zone-bar-label">${escapeHtml(g.zone)}</span>`;
      headRow.appendChild(th);
    });
    const thead = document.createElement("thead");
    thead.appendChild(headRow);
    table.appendChild(thead);

    const bodyRow = document.createElement("tr");
    groups.forEach((g) => {
      g.items.forEach((item) => {
        const td = document.createElement("td");
        td.className = `zone-${g.zone}`;
        td.appendChild(renderItem(item));
        bodyRow.appendChild(td);
      });
    });
    const tbody = document.createElement("tbody");
    tbody.appendChild(bodyRow);
    table.appendChild(tbody);

    el.appendChild(table);
  }

  function renderSetupConvoy(snap) {
    const el = $("convoy");
    el.innerHTML = "";
    const pattern = (snap.pending && snap.pending.payload && snap.pending.payload.pattern) ||
      snap.setup_pattern ||
      [];
    const mySlots = new Set(
      (snap.pending && snap.pending.payload && snap.pending.payload.slots) || []
    );
    const troops = (snap.pending && snap.pending.payload && snap.pending.payload.troops) || [];
    const labelByType = Object.fromEntries(
      troops.map((t) => [t.unit_type, t.unit_type_label])
    );
    const numPlayers = (snap.state.players || []).length || 3;

    const items = pattern.map((owner, i) => ({
      zone: zoneAtIndex(i, pattern.length, numPlayers),
      owner,
      i,
    }));

    appendZoneGroups(el, groupConsecutiveByZone(items), ({ owner, i }) => {
      const wrap = document.createElement("div");
      wrap.className =
        "unit-wrap setup-slot" +
        (owner === seatNum ? " yours" : "") +
        ` ${playerColorClass(owner)}`;

      const unit = document.createElement("div");
      unit.className =
        "unit" +
        (owner === seatNum ? " yours" : "") +
        ` ${playerColorClass(owner)}`;
      unit.innerHTML =
        `<strong>#${i + 1}</strong><br/>${escapeHtml(playerColorName(owner))}`;
      wrap.appendChild(unit);

      const slot = document.createElement("div");
      slot.className = "card-slot troop-slot";
      if (mySlots.has(i)) {
        slot.classList.add("drop-target");
        wireTroopDropZone(slot, i);
        const ut = placementMap[i];
        if (ut != null) {
          slot.appendChild(buildTroopChip(ut, labelByType[ut] || String(ut), true));
        } else {
          slot.innerHTML =
            `<div class="slot-placeholder">Pudota joukko<br/><small>paikka ${i + 1}</small></div>`;
        }
      } else {
        slot.classList.add("empty-slot");
        slot.innerHTML = `<div class="slot-placeholder muted">${escapeHtml(playerColorName(owner))}</div>`;
      }
      wrap.appendChild(slot);
      return wrap;
    });
  }

  function buildTroopChip(unitType, label, draggable) {
    const chip = document.createElement("div");
    chip.className = `troop-chip troop-type-${unitType}`;
    chip.textContent = label;
    if (draggable) chip.title = "Vedä paikkaan";
    chip.dataset.unitType = String(unitType);
    if (draggable) {
      chip.draggable = true;
      chip.addEventListener("dragstart", (ev) => {
        ev.dataTransfer.setData("text/unit-type", String(unitType));
        const from = Object.keys(placementMap).find(
          (k) => placementMap[k] === unitType
        );
        if (from != null) ev.dataTransfer.setData("text/from-slot", from);
        ev.dataTransfer.effectAllowed = "move";
      });
    }
    return chip;
  }

  function wireTroopDropZone(zoneEl, slotIndex) {
    zoneEl.addEventListener("dragover", (ev) => {
      ev.preventDefault();
      zoneEl.classList.add("drag-over");
    });
    zoneEl.addEventListener("dragleave", () => zoneEl.classList.remove("drag-over"));
    zoneEl.addEventListener("drop", (ev) => {
      ev.preventDefault();
      zoneEl.classList.remove("drag-over");
      const ut = Number(ev.dataTransfer.getData("text/unit-type"));
      if (![0, 1, 2].includes(ut)) return;
      const from = ev.dataTransfer.getData("text/from-slot");
      if (from !== "") placementMap[Number(from)] = null;
      Object.keys(placementMap).forEach((k) => {
        if (Number(k) !== slotIndex && placementMap[k] === ut) {
          placementMap[k] = null;
        }
      });
      placementMap[slotIndex] = ut;
      render(lastSnap);
    });
    zoneEl.addEventListener("click", () => {
      if (placementMap[slotIndex] != null) {
        placementMap[slotIndex] = null;
        render(lastSnap);
      }
    });
  }

  function repeatToken(token, n) {
    const count = Math.max(0, Number(n) || 0);
    return token.repeat(count);
  }

  function statusCountsForUnit(u) {
    // Tiredness = tiring marks on cards; influence = upside-down cards.
    return {
      tired: 0,
      influence: 0,
      atrocity: Math.max(0, Number(u.atrocities) || 0),
    };
  }

  function statusCountsForResistance(_res) {
    return { tired: 0, influence: 0, atrocity: 0 };
  }

  function statusRowLabel(kind, n) {
    if (kind === "tired") return `Väsymys: ${n}`;
    if (kind === "influence") return "päihtynyt";
    if (kind === "atrocity") return `hirmutekoja: ${n}`;
    return "";
  }

  function chipsHtml(
    counts,
    { haloKinds, blinkKinds, removedCounts, damageMarkers, blinkDamage, skipDamage } = {}
  ) {
    const rows = [];
    const order = [
      ["tired", counts.tired],
      ["influence", counts.influence],
      ["atrocity", counts.atrocity],
    ];
    order.forEach(([kind, n]) => {
      const removed = (removedCounts && removedCounts[kind]) || 0;
      if (n <= 0 && removed <= 0) return;
      const chips = [];
      for (let i = 0; i < n; i++) {
        const classes = ["status-chip", kind];
        if (haloKinds && haloKinds.has(kind)) {
          classes.push("halo");
          if (blinkKinds && blinkKinds.has(kind)) classes.push("blink");
        }
        chips.push(`<span class="${classes.join(" ")}"></span>`);
      }
      for (let i = 0; i < removed; i++) {
        chips.push(
          `<span class="status-chip ${kind} removed blink" aria-hidden="true">` +
            `<span class="chip-x">×</span></span>`
        );
      }
      const labelN = n > 0 ? n : removed;
      rows.push(
        `<div class="status-row status-row-${kind}">` +
          `<span class="status-row-chips">${chips.join("")}</span>` +
          `<span class="status-row-label">${escapeHtml(statusRowLabel(kind, labelN))}</span>` +
          `</div>`
      );
    });
    const cards = skipDamage
      ? ""
      : damageCardsHtml(damageMarkers, {
          blinkFresh: Boolean(blinkDamage),
        });
    if (cards) {
      rows.push(`<div class="status-row status-row-damage">${cards}</div>`);
    }
    return rows.length
      ? `<div class="status-overlay">${rows.join("")}</div>`
      : `<div class="status-overlay"><span class="muted">—</span></div>`;
  }

  function damageCardsHtml(markers, { blinkFresh } = {}) {
    return (markers || [])
      .filter((marker) => marker.mauling_id == null && !marker.card)
      .map((marker) => {
        const damage = Number(marker.damage);
        const blink = blinkFresh && marker.fresh ? " blink" : "";
        const shown = Number.isFinite(damage) ? damage : "";
        return (
          `<span class="dmg-card${blink}" title="vahinko">` +
          `<span class="dmg-boom" aria-hidden="true">💥</span>` +
          `<span class="dmg-num">${shown}</span></span>`
        );
      })
      .join("");
  }

  function appendMaulingDamageTucks(host, markers, { blinkFresh } = {}) {
    const tucked = (markers || []).filter(
      (marker) =>
        marker.mauling_id != null ||
        marker.damage_card_id != null ||
        marker.card
    );
    if (!tucked.length || !host) return;
    const row = document.createElement("div");
    row.className = "resistance-damage-tucks";
    tucked.forEach((marker) => {
      const isDamageDeck = marker.damage_card_id != null ||
        (marker.card && marker.card.damage != null && !marker.card.effect);
      const card = marker.card || (isDamageDeck
        ? {
            id: marker.damage_card_id,
            damage: marker.damage_face != null ? marker.damage_face : marker.damage,
            cash: 1,
          }
        : {
            id: marker.mauling_id,
            effect: { big_damage: marker.damage, attack_reward: 1 },
            name: t("deck.mauling"),
          });
      const el = document.createElement("div");
      el.className =
        "queue-card face-up fancy-queue-card resistance-mauling-tuck" +
        (isDamageDeck ? " fancy-damage" : " fancy-mauling") +
        (blinkFresh && marker.fresh ? " blink" : "");
      if (marker.owner != null) {
        el.classList.add(playerColorClass(marker.owner));
      }
      fillFancyQueueCard(el, card, isDamageDeck ? "damage" : "mauling");
      row.appendChild(el);
    });
    host.appendChild(row);
  }

  function unitTokenHtml(u, opts) {
    return chipsHtml(statusCountsForUnit(u), {
      ...opts,
      skipDamage: true,
    });
  }

  function pileOrigin(kind) {
    const pile = document.querySelector(`#markerTray .marker-pile[data-kind="${kind}"]`);
    if (!pile) return null;
    const r = pile.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  }

  function flyChipsTo(targetEl, kind, count) {
    if (!targetEl || count <= 0) return;
    const origin = pileOrigin(kind);
    const destBox = targetEl.getBoundingClientRect();
    if (!origin || !destBox.width) return;
    for (let i = 0; i < count; i++) {
      const chip = document.createElement("span");
      chip.className = `status-chip ${kind} flying`;
      const jitter = (Math.random() - 0.5) * 10;
      chip.style.left = `${origin.x - 6}px`;
      chip.style.top = `${origin.y - 6}px`;
      document.body.appendChild(chip);
      // Force layout then animate to target.
      void chip.offsetWidth;
      const dx = destBox.left + destBox.width * 0.35 + jitter - 6;
      const dy = destBox.top + 8 + i * 3;
      chip.style.left = `${dx}px`;
      chip.style.top = `${dy}px`;
      setTimeout(() => chip.remove(), 600);
    }
  }

  function syncFxRound(snap) {
    const round = snap.state && snap.state.round;
    if (fxRound != null && round != null && round !== fxRound) {
      clearRoundFx();
      prevActionSig = {};
    }
    if (round != null) fxRound = round;
  }

  function animateStatusDeltas(key, nextCounts, targetEl, { pauseActive, trackHalo } = {}) {
    // First sighting: baseline only (avoid flying/haloing every existing marker).
    if (prevStatus[key] == null) {
      prevStatus[key] = { ...nextCounts };
      return {
        haloKinds: new Set(markerHalo[key] || []),
        blinkKinds: new Set(),
        removedCounts: null,
      };
    }
    const prev = prevStatus[key];
    const addedKinds = new Set();
    const removedCounts = { tired: 0, influence: 0, atrocity: 0 };
    ["tired", "influence", "atrocity"].forEach((kind) => {
      const delta = (nextCounts[kind] || 0) - (prev[kind] || 0);
      if (delta > 0) {
        addedKinds.add(kind);
        flyChipsTo(targetEl, kind, delta);
      } else if (delta < 0) {
        removedCounts[kind] = -delta;
      }
    });
    prevStatus[key] = { ...nextCounts };

    if (trackHalo) {
      if (!markerHalo[key]) markerHalo[key] = new Set();
      addedKinds.forEach((kind) => markerHalo[key].add(kind));
    }

    if (pauseActive) {
      if (addedKinds.size || Object.values(removedCounts).some((n) => n > 0)) {
        markerBlink[key] = {
          addedKinds: [...addedKinds],
          removedCounts: { ...removedCounts },
        };
      }
    }

    const blink = markerBlink[key];
    return {
      haloKinds: new Set(markerHalo[key] || []),
      blinkKinds: new Set((blink && blink.addedKinds) || []),
      removedCounts: blink ? { ...blink.removedCounts } : null,
    };
  }

  function noteResolvedAction(unitIdx, entry, pauseActive) {
    if (!entry || !entry.resolved || entry.card == null) return;
    const key = `${unitIdx}:${entry.card}`;
    const sig = [
      entry.resolved ? 1 : 0,
      entry.frustrated ? 1 : 0,
      entry.chosen_face_index == null ? "x" : entry.chosen_face_index,
    ].join(":");
    const prev = prevActionSig[key];
    prevActionSig[key] = sig;
    if (prev === sig) {
      // Unchanged; keep existing halo/blink state.
      return;
    }
    if (prev == null && !pauseActive) {
      // First sighting outside a pause (e.g. page load) — no FX.
      return;
    }
    if (entry.resolved && (prev == null || prev !== sig)) {
      actionHalo[key] = {
        faceIndex:
          entry.chosen_face_index != null ? entry.chosen_face_index : null,
        frustrated: Boolean(entry.frustrated),
      };
      if (pauseActive) actionBlink.add(key);
    }
  }

  function actionFxFor(unitIdx, cardId) {
    const key = `${unitIdx}:${cardId}`;
    const halo = actionHalo[key];
    if (!halo) return { chosenHalo: false, chosenBlink: false };
    return {
      chosenHalo: true,
      chosenBlink: actionBlink.has(key),
      haloFaceIndex: halo.faceIndex,
      haloFrustrated: halo.frustrated,
    };
  }

  function noteQueueReveals(snap) {
    const rows =
      (snap.state && snap.state.decks && snap.state.decks.rows) || [];
    rows.forEach((row) => {
      if (!row || !row.key) return;
      const queue = row.queue || [];
      const prev = prevQueueVis[row.key] || [];
      queue.forEach((card, i) => {
        const vis = !!(card && card.visible);
        if (vis && prev[i] === false) {
          pendingReveals.add(`${row.key}:${i}`);
        }
      });
      prevQueueVis[row.key] = queue.map((c) => !!(c && c.visible));
    });
  }

  function renderResistance(snap) {
    const el = $("resistanceBlock");
    if (!el) return;
    el.innerHTML = "";
    const res = (snap.state && snap.state.resistance) || {};
    const struck = Boolean(snap.awaiting_continue && snap.state && snap.state.resistance_struck);
    const card = document.createElement("div");
    if ((!res.active || !res.name) && !struck) {
      card.className = "resistance-card inactive";
      card.innerHTML =
        `<div class="resistance-eyebrow">Vastarinta</div>` +
        `<div class="resistance-empty">Ei aktiivista</div>`;
      el.appendChild(card);
      return;
    }
    const destroyed = struck && !res.active;
    card.className =
      "resistance-card fancy-queue-card fancy-resistance" +
      (struck ? " hit-halo" : "") +
      (destroyed ? " destroyed-wait" : "");
    card.dataset.statusTarget = "resistance";
    card.innerHTML = renderResistanceFancyHtml(res, {
      eyebrow: `${t("deck.resistance")} · este`,
    });
    el.appendChild(card);
    const counts = statusCountsForResistance(res);
    const pauseActive = Boolean(
      snap.pause_after_actions && snap.awaiting_continue
    );
    const deltaOpts = animateStatusDeltas("resistance", counts, card, {
      pauseActive,
      trackHalo: Boolean(snap.pause_after_actions),
    });
    const overlay = document.createElement("div");
    overlay.innerHTML = chipsHtml(counts, {
      ...deltaOpts,
      damageMarkers: res.damage_markers || [],
      blinkDamage: pauseActive,
    });
    card.appendChild(overlay.firstChild);
    appendMaulingDamageTucks(el, res.damage_markers || [], {
      blinkFresh: pauseActive,
    });
    if (destroyed) {
      const cross = document.createElement("div");
      cross.className = "resistance-cross";
      cross.setAttribute("aria-hidden", "true");
      cross.textContent = "✕";
      card.appendChild(cross);
    }
  }

  function renderConvoy(snap) {
    renderResistance(snap);

    if (isPlaceUnits(snap)) {
      renderSetupConvoy(snap);
      return;
    }

    const el = $("convoy");
    el.innerHTML = "";
    const cats = catalog(snap);
    const assign = isAssignFlow(snap);
    const assignSet = new Set((snap.pending && snap.pending.assign_units || []).map((u) => u.index));
    const discardUnits = isDiscardUnits(snap);
    const discardSet = new Set(
      discardUnits ? (snap.pending.options || []) : []
    );
    const convoy = snap.state.convoy || [];
    const numPlayers = (snap.state.players || []).length || 3;
    const struckUnits = new Set(
      snap.awaiting_continue ? (snap.state.struck_units || []) : []
    );

    const items = convoy.map((u, i) => ({
      zone: u.zone || zoneAtIndex(i, convoy.length, numPlayers),
      u,
      i,
    }));

    appendZoneGroups(el, groupConsecutiveByZone(items), ({ u, i }) => {
      const wrap = document.createElement("div");
      wrap.className =
        "unit-wrap" +
        (u.player === seatNum ? " yours" : "") +
        ` ${playerColorClass(u.player)}`;

      const unit = document.createElement("div");
      unit.className =
        "unit" +
        (u.player === seatNum ? " yours" : "") +
        ` ${playerColorClass(u.player)}` +
        (struckUnits.has(i) ? " unit-hit" : "");
      const typeLabel = u.unit_type_label || u.unit_type;
      const discardMarked = discardUnits && payPicks.includes(i);
      if (discardSet.has(i)) {
        unit.classList.add("discard-target");
        if (discardMarked) unit.classList.add("discard-marked");
      }
      unit.dataset.statusTarget = `unit-${i}`;
      const counts = statusCountsForUnit(u);
      // Animate after element is in DOM (below).
      unit.innerHTML =
        `<strong>#${i + 1}</strong> ${escapeHtml(playerColorName(u.player))} ${escapeHtml(typeLabel)}` +
        (discardMarked ? `<div class="discard-flag">Hylätään</div>` : "") +
        `<div class="unit-tokens"></div>` +
        `<div class="unit-meta">${escapeHtml(t("unit.free_cargo", { n: freeCargoCount(u.carry) }))}</div>`;
      if (discardSet.has(i)) {
        unit.addEventListener("click", () => {
          const need = snap.pending.num_choice;
          const at = payPicks.indexOf(i);
          if (at >= 0) payPicks.splice(at, 1);
          else if (payPicks.length < need) payPicks.push(i);
          render(lastSnap);
        });
      }
      wrap.appendChild(unit);
      const pauseActive = Boolean(
        snap.pause_after_actions && snap.awaiting_continue
      );
      const deltaOpts = animateStatusDeltas(`unit-${i}`, counts, unit, {
        pauseActive,
        trackHalo: Boolean(snap.pause_after_actions),
      });
      unit.querySelector(".unit-tokens").innerHTML = unitTokenHtml(u, {
        ...deltaOpts,
        blinkDamage: pauseActive,
      });

      const action = u.action || {};
      const fullStack = (action.cards && action.cards.length
        ? action.cards
        : action.card != null || action.face_up
          ? [action]
          : []);
      const tuckedEntries = fullStack.filter((entry) => Boolean(entry.tucked));
      const servicePickForUnit =
        isServiceMarkerPick(snap) &&
        snap.pending.payload &&
        Number(snap.pending.payload.target_index) === i;
      const serviceMarkersForUnit = servicePickForUnit
        ? snap.pending.payload.markers || []
        : [];
      const officers = normalizeOfficers(u.officers);
      const lootCards = Array.isArray(u.pillage_cards) ? u.pillage_cards : [];
      const tireDamageCards = Array.isArray(u.tiring_damage_cards)
        ? u.tiring_damage_cards
        : [];
      const damageCards = Array.isArray(u.damage_markers) ? u.damage_markers : [];
      if (tuckedEntries.length || tireDamageCards.length) {
        const markerRow = document.createElement("div");
        markerRow.className = "action-marker-tucks";
        tuckedEntries.forEach((entry) => {
          const influenced = Boolean(entry.flipped || entry.under_influence);
          const tired = Boolean(entry.tiring || entry.increases_tiredness);
          const strip = document.createElement(
            servicePickForUnit && tired ? "button" : "div"
          );
          if (strip.tagName === "BUTTON") strip.type = "button";
          strip.className =
            "action-marker-strip" +
            (influenced ? " is-influence" : "") +
            (tired ? " is-tired" : "");
          strip.title = influenced
            ? "päihtynyt"
            : tired
              ? "Väsymys"
              : "toimintokortti";
          const dot = document.createElement("span");
          dot.className =
            "corner-mark " +
            (influenced ? "symbol-influence" : "symbol-tired");
          dot.setAttribute("aria-hidden", "true");
          strip.appendChild(dot);
          if (servicePickForUnit && tired) {
            const markerKind = entry.marker_kind || "old_action";
            const opt = serviceMarkersForUnit.find(
              (m) =>
                (m.kind === markerKind ||
                  m.kind === "action" ||
                  m.kind === "old_action" ||
                  m.kind == null) &&
                Number(m.index) === Number(entry.index)
            );
            if (opt) {
              strip.classList.add("service-marker-choice");
              strip.addEventListener("click", () =>
                sendChoice([Number(opt.option)])
              );
            }
          }
          markerRow.appendChild(strip);
        });
        tireDamageCards.forEach((marker, damageIdx) => {
          const serviceDamageOpt = servicePickForUnit
            ? serviceMarkersForUnit.find(
                (m) =>
                  m.kind === "damage" && Number(m.index) === damageIdx
              )
            : null;
          const strip = document.createElement(
            serviceDamageOpt ? "button" : "div"
          );
          if (strip.tagName === "BUTTON") strip.type = "button";
          strip.className =
            "action-marker-strip is-tired damage-tire-strip" +
            (serviceDamageOpt ? " service-marker-choice" : "") +
            (pauseActive && marker.fresh ? " blink" : "");
          strip.title = "Väsymys (T)";
          const dot = document.createElement("span");
          dot.className = "corner-mark symbol-tired";
          dot.setAttribute("aria-hidden", "true");
          strip.appendChild(dot);
          if (serviceDamageOpt) {
            strip.addEventListener("click", () =>
              sendChoice([Number(serviceDamageOpt.option)])
            );
          }
          markerRow.appendChild(strip);
        });
        wrap.appendChild(markerRow);
      }

      const slot = document.createElement("div");
      slot.className = "card-slot";
      if (officers.length || lootCards.length || damageCards.length) {
        slot.classList.add("has-officer", "has-tucks");
      }
      const isDropTarget = assign && assignSet.has(i);

      if (isDropTarget) {
        slot.classList.add("drop-target");
        wireDropZone(slot, i, snap);
        const cid = slotCards[i];
        if (cid != null && cats[String(cid)]) {
          const legality =
            (snap.pending &&
              snap.pending.assign_legality &&
              snap.pending.assign_legality[String(i)] &&
              snap.pending.assign_legality[String(i)][String(cid)]) ||
            null;
          slot.appendChild(
            buildActionCard(cats[String(cid)], {
              compact: true,
              draggable: true,
              legalFaceIndices: legality,
            })
          );
          const inner = slot.querySelector(".action-card");
          if (inner) {
            inner.addEventListener("dragstart", (ev) => {
              ev.dataTransfer.setData("text/card-id", String(cid));
              ev.dataTransfer.setData("text/from-unit", String(i));
              ev.dataTransfer.effectAllowed = "move";
            });
          }
        } else {
          slot.innerHTML = `<div class="slot-placeholder">Pudota kortti<br/><small>${escapeHtml(typeLabel)}</small></div>`;
        }
      } else if (action.has_card) {
        const choosing =
          isActionSelect(snap) &&
          snap.pending.payload &&
          snap.pending.payload.unit_index === i;
        const highlight = choosing ? snap.pending.payload.actions : null;
        const activeCardId =
          choosing && snap.pending.payload.card_id != null
            ? snap.pending.payload.card_id
            : null;

        // Full-size cards only: tucked markers already peek under the unit box.
        const stack = fullStack.filter((entry) => !entry.tucked);

        if (!stack.length) {
          if (!tuckedEntries.length) {
            slot.appendChild(buildCardBack(u.player));
          } else {
            slot.classList.add("empty-slot");
            slot.innerHTML = `<div class="slot-placeholder muted">—</div>`;
          }
        } else {
          const stackEl = document.createElement("div");
          stackEl.className =
            "card-stack" + (stack.length > 1 ? ` stack-n-${Math.min(stack.length, 4)}` : "");
          let anyChoosing = false;
          const servicePick = servicePickForUnit;
          const serviceMarkers = serviceMarkersForUnit;
          const serviceActionOptByStack = new Map();
          serviceMarkers.forEach((m) => {
            if (m.kind === "action" || m.kind == null) {
              serviceActionOptByStack.set(Number(m.index), Number(m.option));
            }
          });
          stack.forEach((entry, stackIdx) => {
            const layer = document.createElement("div");
            layer.className = "stack-layer";
            layer.style.setProperty("--stack-i", String(stackIdx));

            if (entry.face_up && entry.card != null && cats[String(entry.card)]) {
              const isActive =
                choosing &&
                (activeCardId == null
                  ? stackIdx === stack.length - 1
                  : entry.card === activeCardId);
              const stackIndex =
                entry.index != null ? Number(entry.index) : stackIdx;
              const serviceOption = serviceActionOptByStack.get(stackIndex);
              const serviceSelectable =
                servicePick &&
                Boolean(entry.tiring) &&
                serviceOption != null;
              if (isActive || serviceSelectable) anyChoosing = true;
              noteResolvedAction(i, entry, pauseActive);
              const fx = actionFxFor(i, entry.card);
              const cardEl = buildActionCard(cats[String(entry.card)], {
                compact: false,
                highlightOptions: isActive ? highlight : null,
                onFaceClick:
                  isActive && highlight
                    ? (option) => sendChoice([option])
                    : null,
                chosenFaceIndex:
                  entry.resolved && entry.chosen_face_index != null
                    ? entry.chosen_face_index
                    : fx.haloFaceIndex != null
                      ? fx.haloFaceIndex
                      : null,
                resolved: Boolean(entry.resolved) || Boolean(fx.chosenHalo),
                frustrated:
                  Boolean(entry.frustrated) || Boolean(fx.haloFrustrated),
                tiring: Boolean(entry.tiring),
                flipped: Boolean(entry.flipped),
                chosenHalo: Boolean(fx.chosenHalo),
                chosenBlink: Boolean(fx.chosenBlink),
                selectable: Boolean(serviceSelectable),
                onClick: serviceSelectable
                  ? () => sendChoice([serviceOption])
                  : null,
              });
              if (serviceSelectable) {
                cardEl.classList.add("service-marker-choice");
              }
              layer.appendChild(cardEl);
            } else {
              layer.appendChild(buildCardBack(u.player));
            }
            stackEl.appendChild(layer);
          });
          slot.appendChild(stackEl);
          if (anyChoosing) slot.classList.add("choosing-action");
        }
      } else if (!officers.length) {
        slot.classList.add("empty-slot");
        slot.innerHTML = `<div class="slot-placeholder muted">—</div>`;
      } else {
        slot.innerHTML = `<div class="slot-placeholder muted">—</div>`;
      }

      if (officers.length || lootCards.length || damageCards.length) {
        const tuckRow = document.createElement("div");
        tuckRow.className = "officer-tucks";
        officers.forEach((off) => {
          const tuck = document.createElement("div");
          tuck.className = "officer-tuck";
          tuck.title = [
            off.name,
            off.passive_description || off.passive_effect,
            officerActionDescription(off) || off.discard_description,
          ]
            .filter(Boolean)
            .join(" — ");
          tuck.innerHTML = renderOfficerTuckHtml(off);
          tuckRow.appendChild(tuck);
        });
        lootCards.forEach((card) => {
          const tuck = document.createElement("div");
          tuck.className = "officer-tuck pillage-tuck";
          tuck.title = card.name || t("deck.pillage");
          tuck.innerHTML = renderPillageTuckHtml(card);
          tuckRow.appendChild(tuck);
        });
        damageCards.forEach((marker) => {
          const tuck = document.createElement("div");
          tuck.className =
            "officer-tuck damage-tuck" +
            (pauseActive && marker.fresh ? " blink" : "");
          tuck.title = t("unit.damage");
          tuck.innerHTML = renderDamageTuckHtml(marker);
          tuckRow.appendChild(tuck);
        });
        slot.appendChild(tuckRow);
      }

      wrap.appendChild(slot);
      return wrap;
    });
  }

  function renderHand(snap) {
    const handEl = $("handCards");
    handEl.innerHTML = "";
    const cats = catalog(snap);
    const used = assignedCardIds();
    const payMode = isPayCost(snap) || isDiscardPick(snap);
    const singlePick = isSingleCardPick(snap);
    const need = snap.pending ? snap.pending.num_choice : 0;
    const payOpts = new Set((snap.pending && snap.pending.options) || []);
    const singleOpts = singlePick ? new Set(snap.pending.options) : null;

    Object.keys(snap.hand_cards || {})
      .map(Number)
      .sort((a, b) => a - b)
      .forEach((cid) => {
        if (used.has(cid)) return; // shown under a unit slot
        const selected = payPicks.includes(cid);
        const canSingle = Boolean(singleOpts && singleOpts.has(cid));
        const card = buildActionCard(cats[String(cid)] || snap.hand_cards[String(cid)], {
          draggable: isAssignFlow(snap),
          selectable: payMode || canSingle,
          selected,
          disabled: (payMode && !payOpts.has(cid)) || (singlePick && !canSingle),
          onClick: payMode
            ? () => {
                if (!payOpts.has(cid)) return;
                if (selected) {
                  payPicks = payPicks.filter((x) => x !== cid);
                } else if (payPicks.length < need) {
                  payPicks = [...payPicks, cid];
                }
                render(lastSnap);
              }
            : canSingle
              ? () => sendChoice([cid])
              : null,
        });
        handEl.appendChild(card);
      });
  }

  function prettifyLogLine(text) {
    return String(text || "")
      .replace(/\s+/g, " ")
      .replace(/\s*Jatka\.?\s*$/i, "")
      .trim();
  }

  const PLAYER_COLOR_NAMES = [
    "Punainen",
    "Vihreä",
    "Sininen",
    "Oranssi",
    "Violetti",
  ];

  function playerColorName(playerNum) {
    const n = Number(playerNum);
    const idx = ((n % PLAYER_COLOR_NAMES.length) + PLAYER_COLOR_NAMES.length) % PLAYER_COLOR_NAMES.length;
    return PLAYER_COLOR_NAMES[idx] || "";
  }

  function colorizeLogHtml(text) {
    let html = escapeHtml(prettifyLogLine(text));
    html = html.replace(/\*([^*]+)\*/g, "<strong>$1</strong>");
    const colorWords = [
      ["punaiset", "punainen"],
      ["vihreät", "vihreä"],
      ["siniset", "sininen"],
      ["oranssit", "oranssi"],
      ["violetit", "violetti"],
    ];
    colorWords.forEach((words, num) => {
      words.forEach((word) => {
        const regex = new RegExp(`(^|\\s)(${word})(?=\\s|$)`, "gi");
        html = html.replace(
          regex,
          `$1<span class="player-color-${num}" style="color: var(--pc); font-weight: bold;">$2</span>`
        );
      });
      const playerRegex = new RegExp(`\\b(Pelaaja\\s+${num})\\b`, "g");
      html = html.replace(
        playerRegex,
        `<span class="player-color-${num}" style="color: var(--pc); font-weight: bold;">$1</span>`
      );
    });
    return html;
  }

  function deckKeyForReveal(reveal) {
    return (
      reveal.deck_key ||
      (reveal.card && reveal.card.queue) ||
      (Array.isArray(reveal.cards) && reveal.cards[0] && reveal.cards[0].queue) ||
      "mauling"
    );
  }

  function mountInfoRevealCards(cards, deckKey) {
    const list = Array.isArray(cards) ? cards.filter(Boolean) : [];
    if (!list.length) return;
    const row = document.createElement("div");
    row.className = "info-reveal-cards";
    list.forEach((card) => {
      const key = card.queue || deckKey || "mauling";
      const el = document.createElement("div");
      el.className = `queue-card face-up fancy-queue-card fancy-${key} info-reveal-card`;
      fillFancyQueueCard(el, card, key);
      row.appendChild(el);
    });
    mountSide(row);
  }

  function renderInfoReveal(snap) {
    const reveal = snap && snap.info_reveal;
    if (!reveal || !snap.awaiting_continue || snap.terminal) return false;

    const title =
      reveal.title ||
      (reveal.reason === "mauling_pause"
        ? t("ui.mauling.pause_title")
        : reveal.reason === "resistance_loot"
          ? t("deck.pillage")
          : reveal.reason === "scout_selected"
            ? t("ui.scout.selected_title", {
                queue: queueLabel(reveal.deck_key || "resistance"),
              })
            : t("ui.scout.revealed_title"));

    const box = $("playerPrompt");
    if (box) {
      box.classList.remove("hidden", "game-over-prompt");
      $("playerPromptTitle").textContent = title;
      const body = $("playerPromptBody");
      const bits = [];
      if (reveal.effect) {
        bits.push(
          `<p><strong>${escapeHtml(t("ui.mauling.effect_label"))}:</strong> ${colorizeLogHtml(
            reveal.effect
          )}</p>`
        );
      }
      if (reveal.description && !reveal.effect) {
        bits.push(`<p>${colorizeLogHtml(reveal.description)}</p>`);
      } else if (reveal.description && reveal.effect) {
        bits.push(`<p class="info-reveal-log">${colorizeLogHtml(reveal.description)}</p>`);
      }
      body.innerHTML = bits.join("") || "";
    }

    const cards = [];
    if (reveal.card) cards.push(reveal.card);
    if (Array.isArray(reveal.cards)) {
      reveal.cards.forEach((c) => {
        if (c && !cards.some((x) => x && x.id === c.id)) cards.push(c);
      });
    }
    mountInfoRevealCards(cards, deckKeyForReveal(reveal));
    return true;
  }

  function renderContinuePanel(snap) {
    const panel = $("continuePanel");
    if (!panel) return;
    panel.classList.remove("hidden");
    const awaiting = Boolean(snap.awaiting_continue && !snap.terminal);
    panel.classList.toggle("awaiting", awaiting);
    const hint = $("continueHint");
    const btn = $("continueBtn");
    const showedReveal = awaiting ? renderInfoReveal(snap) : false;
    if (hint) {
      if (awaiting && !showedReveal) {
        const raw =
          snap.continue_hint ||
          ((snap.state && snap.state.log && snap.state.log.length)
            ? snap.state.log[snap.state.log.length - 1]
            : "");
        hint.innerHTML = raw
          ? colorizeLogHtml(raw)
          : "Toiminto kirjattu lokiin. Klikkaa jatkaaksesi.";
        hint.classList.remove("hidden");
      } else if (awaiting && showedReveal) {
        hint.classList.add("hidden");
        hint.textContent = "";
      } else {
        hint.classList.add("hidden");
        hint.textContent = "";
      }
    }
    if (btn) btn.classList.toggle("hidden", !awaiting || botBusy);
    applyBotWait();
  }

  function renderGameOverPrompt(snap) {
    const box = $("playerPrompt");
    if (!box) return;
    const titleEl = $("playerPromptTitle");
    const bodyEl = $("playerPromptBody");
    if (!titleEl || !bodyEl) return;

    const reason = String(snap.end_reason || "");
    const endMsg = String(snap.end_message || "").trim();
    const ranking = snap.ranking || [];
    const isTie = reason === "tie" || reason === "cash_tie";

    titleEl.textContent = t("ui.game_over.title");
    box.classList.add("game-over-prompt");
    box.classList.remove("hidden");

    if (isTie) {
      bodyEl.textContent = [t("ui.game_over.tie"), endMsg].filter(Boolean).join(" ");
      return;
    }

    const winner = ranking[0];
    if (!winner) {
      bodyEl.textContent = endMsg || t("ui.game_over.fallback");
      return;
    }

    const name = playerDisplayName(winner);
    const youWon = Number(winner.number) === seatNum;
    const cheer = youWon
      ? t("ui.game_over.winner_you")
      : t("ui.game_over.winner", { name });
    const colorClass = playerColorClass(winner.number);
    bodyEl.innerHTML =
      `<span class="game-over-winner ${colorClass}">${escapeHtml(cheer)}</span>` +
      (endMsg ? `<span class="game-over-detail">${escapeHtml(endMsg)}</span>` : "");
  }

  function syncPlayerPrompt() {
    const box = $("playerPrompt");
    const panel = $("choicePanel");
    if (!box || !panel) return;
    box.classList.remove("game-over-prompt");
    if (panel.classList.contains("hidden")) {
      // Keep continue/info-reveal copy while the table is paused.
      if (lastSnap && lastSnap.awaiting_continue && lastSnap.info_reveal) {
        return;
      }
      box.classList.add("hidden");
      $("playerPromptTitle").textContent = "";
      $("playerPromptBody").textContent = "";
      return;
    }
    const title = ($("choiceTitle").textContent || "").trim();
    const desc = ($("choiceDesc").textContent || "").trim();
    const rich = panel.querySelector(".hint.rich");
    $("playerPromptTitle").textContent = title;
    if (rich) {
      $("playerPromptBody").innerHTML = rich.innerHTML;
    } else {
      const hints = [...panel.querySelectorAll(".hint")]
        .map((el) => (el.textContent || "").trim())
        .filter(Boolean);
      $("playerPromptBody").textContent = hints.length ? hints.join("\n\n") : desc;
    }
    const bodyEl = $("playerPromptBody");
    const hasBody = Boolean(
      (bodyEl.textContent || "").trim() || bodyEl.querySelector("*")
    );
    box.classList.toggle("hidden", !title && !hasBody);
    panel.querySelectorAll(".hint").forEach((el) => el.classList.add("hidden"));
    const opts = $("choiceOptions");
    const hasControls = opts
      ? [...opts.children].some((el) => !el.classList.contains("hidden"))
      : false;
    panel.classList.toggle("hidden", !hasControls);
  }

  function clearSideChoice() {
    const el = $("sideChoice");
    if (el) el.innerHTML = "";
    const actions = $("infoActionButtons");
    if (actions) actions.innerHTML = "";
  }

  function mountSide(node) {
    const isActions =
      node &&
      node.classList &&
      node.classList.contains("choice-actions");
    const host = isActions
      ? $("infoActionButtons") || $("sideChoice")
      : $("sideChoice");
    if (host) host.appendChild(node);
    else $("choiceOptions").appendChild(node);
  }

  function renderChoicePanel(snap) {
    const panel = $("choicePanel");
    const opts = $("choiceOptions");
    const title = $("choiceTitle");
    opts.innerHTML = "";
    clearSideChoice();

    if (snap.awaiting_continue || !snap.pending || snap.terminal) {
      panel.classList.add("hidden");
      return;
    }
    panel.classList.remove("hidden");
    $("choiceDesc").textContent = snap.pending.description || "";

    if (isPlaceUnits(snap)) {
      title.textContent = "Sijoita joukot";
      const slots = snap.pending.payload.slots || [];
      const troops = snap.pending.payload.troops || [];
      const used = new Set(
        Object.values(placementMap).filter((v) => v != null)
      );
      const hint = document.createElement("div");
      hint.className = "hint rich";
      hint.innerHTML =
        "<p>Vedä panssarit, jalkaväki ja huolto omiin korostettuihin paikkoihisi (yksi jokaiseen kolmannekseen).</p>" +
        "<p>Kun sijoitat joukkoja, muista:</p>" +
        "<ul>" +
        "<li>Jalkaväki voi tiedustella ja hyökätä vain A-vyöhykkeeltä.</li>" +
        "<li>Panssarit voivat hyökätä A- tai B-vyöhykkeeltä.</li>" +
        "<li>Huoltojoukot voivat huoltaa muita joukkoja mistä vain, mutta hyökätä vain A-vyöhykkeeltä.</li>" +
        "<li>Kaikki joukot voivat lähteä saattueesta E-vyöhykkeeltä.</li>" +
        "<li>Ohittaminen, peruuttaminen, lepo ja ryöstely ovat mahdollisia kaikilla vyöhykkeillä.</li>" +
        "<li>Joukkojen ei kannata viettää liian kauaa saattueen kärjessä, vaikka kärkietenijä saakin bonuksia.</li>" +
        "</ul>";
      opts.appendChild(hint);

      const tray = document.createElement("div");
      tray.className = "troop-tray";
      troops.forEach((t) => {
        if (used.has(t.unit_type)) return;
        tray.appendChild(
          buildTroopChip(t.unit_type, t.unit_type_label, true)
        );
      });
      mountSide(tray);

      const allFilled = slots.every((s) => placementMap[s] != null);
      const actions = document.createElement("div");
      actions.className = "choice-actions";
      const clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "secondary";
      clearBtn.textContent = "Tyhjennä";
      clearBtn.addEventListener("click", () => {
        placementMap = {};
        render(lastSnap);
      });
      const okBtn = document.createElement("button");
      okBtn.type = "button";
      okBtn.textContent = "Vahvista";
      okBtn.disabled = !allFilled;
      okBtn.addEventListener("click", () => {
        const choice = slots.map((s) => placementMap[s]);
        sendChoice(choice);
      });
      actions.appendChild(clearBtn);
      actions.appendChild(okBtn);
      mountSide(actions);
      return;
    }

    if (isDiscardUnits(snap)) {
      const need = snap.pending.num_choice;
      title.textContent = "Hylkää yksiköt";
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent =
        need === 1
          ? "Napsauta yksikkö, jolle ei riitä toimintokorttia."
          : `Napsauta ${need} yksikköä, joille ei riitä toimintokorttia.`;
      opts.appendChild(hint);
      const status = document.createElement("p");
      status.className = "pick-status";
      status.textContent = `Valittu: ${payPicks.length} / ${need}`;
      mountSide(status);
      const actions = document.createElement("div");
      actions.className = "choice-actions";
      const clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "secondary";
      clearBtn.textContent = "Tyhjennä";
      clearBtn.addEventListener("click", () => {
        payPicks = [];
        render(lastSnap);
      });
      const okBtn = document.createElement("button");
      okBtn.type = "button";
      okBtn.textContent = "Vahvista";
      okBtn.disabled = payPicks.length !== need;
      okBtn.addEventListener("click", () => {
        if (payPicks.length === need) sendChoice([...payPicks]);
      });
      actions.appendChild(clearBtn);
      actions.appendChild(okBtn);
      mountSide(actions);
      return;
    }

    if (isAssignFlow(snap)) {
      title.textContent = "Jaa toimintakortit";
      const units = snap.pending.assign_units;
      const allFilled = units.every((u) => slotCards[u.index] != null);
      const actions = document.createElement("div");
      actions.className = "choice-actions";
      const clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "secondary";
      clearBtn.textContent = "Tyhjennä";
      clearBtn.addEventListener("click", () => {
        slotCards = {};
        render(lastSnap);
      });
      const okBtn = document.createElement("button");
      okBtn.type = "button";
      okBtn.textContent = "Vahvista";
      okBtn.disabled = !allFilled;
      okBtn.addEventListener("click", () => {
        const cards = units.map((u) => slotCards[u.index]);
        if (cards.some((cid) => cid == null)) return;
        assignCommitted = false;
        assignFlushKey = "";
        sendChoice(cards);
      });
      actions.appendChild(clearBtn);
      actions.appendChild(okBtn);
      mountSide(actions);
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent =
        units.length === 1
          ? "Vedä kortti kädestä yksikön alle."
          : "Vedä kortti jokaisen yksikön alle.";
      opts.appendChild(hint);
      return;
    }

    if (isActionSelect(snap)) {
      const payload = snap.pending.payload || {};
      const actions = payload.actions || [];
      title.textContent = "Valitse toiminto";
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent = actions.length === 1
        ? `Napsauta ainoaa toimintoa kortilla (${payload.unit_type_label || "yksikkö"}).`
        : `Napsauta toimintoa kortilla (${payload.unit_type_label || "yksikkö"}).`;
      opts.appendChild(hint);
      // Card is also shown under the unit with clickable faces
      return;
    }

    if (
      snap.pending.choicetype === CT.YES_NO &&
      ["attack_take_from_deck", "mauling_take_from_deck"].includes(
        (snap.pending.payload || {}).reason
      )
    ) {
      const payload = snap.pending.payload || {};
      const count = Number(payload.count) || 1;
      const isMaul = payload.reason === "mauling_take_from_deck";
      title.textContent =
        snap.pending.description ||
        t(isMaul ? "ui.mauling.take_from_deck" : "ui.attack.take_from_deck", {
          n: count,
        });
      const hint = document.createElement("div");
      hint.className = "hint rich";
      const bits = [];
      if (payload.rule) bits.push(`<p>${escapeHtml(payload.rule)}</p>`);
      if (payload.mauling_name) {
        bits.push(
          `<p class="attack-draw-unit">${escapeHtml(payload.mauling_name)}` +
            (payload.target ? ` → ${escapeHtml(String(payload.target))}` : "") +
            `</p>`
        );
      } else if (payload.unit_type_label) {
        bits.push(
          `<p class="attack-draw-unit">${escapeHtml(payload.unit_type_label)}</p>`
        );
      }
      bits.push(
        `<p class="attack-keep-hint">${escapeHtml(
          payload.keep_hint || t("ui.attack.take_hint")
        )}</p>`
      );
      hint.innerHTML = bits.join("");
      opts.appendChild(hint);
      const actions = document.createElement("div");
      actions.className = "choice-actions";
      const okBtn = document.createElement("button");
      okBtn.type = "button";
      okBtn.textContent = t("ui.attack.continue");
      okBtn.addEventListener("click", () => sendChoice([0]));
      actions.appendChild(okBtn);
      mountSide(actions);
      return;
    }

    if (
      snap.pending.choicetype === CT.YES_NO &&
      ["attack_confirm_damage", "mauling_confirm_damage", "attack_draw_mauling"].includes(
        (snap.pending.payload || {}).reason
      )
    ) {
      const payload = snap.pending.payload || {};
      const isMaul = payload.reason === "mauling_confirm_damage";
      const deckKey =
        payload.reason === "attack_draw_mauling" ? "mauling" : "damage";
      const applied = new Set(
        Array.isArray(payload.applied_ids) ? payload.applied_ids : []
      );
      title.textContent =
        snap.pending.description ||
        (isMaul ? t("ui.mauling.confirm_damage") : t("ui.attack.confirm_damage"));
      const hint = document.createElement("div");
      hint.className = "hint rich";
      const bits = [];
      if (payload.rule) bits.push(`<p>${escapeHtml(payload.rule)}</p>`);
      if (payload.mauling_name) {
        bits.push(
          `<p class="attack-draw-unit">${escapeHtml(payload.mauling_name)}` +
            (payload.target ? ` → ${escapeHtml(String(payload.target))}` : "") +
            `</p>`
        );
      } else if (payload.unit_type_label) {
        bits.push(
          `<p class="attack-draw-unit">${escapeHtml(payload.unit_type_label)}</p>`
        );
      }
      bits.push(
        `<p class="attack-keep-hint">${escapeHtml(
          payload.keep_hint ||
            (isMaul ? t("ui.mauling.applied_hint") : t("ui.attack.damage_only_hint"))
        )}</p>`
      );
      hint.innerHTML = bits.join("");
      opts.appendChild(hint);

      const cards = Array.isArray(payload.cards) ? payload.cards : [];
      if (cards.length) {
        const row = document.createElement("div");
        row.className = "attack-draw-cards";
        cards.forEach((card) => {
          const appliedCard =
            card.applied || card.kept || applied.has(card.id);
          const el = document.createElement("div");
          el.className =
            `queue-card face-up fancy-queue-card fancy-${deckKey} attack-draw-card` +
            (appliedCard ? " is-kept" : " is-discarded");
          fillFancyQueueCard(el, card, deckKey);
          if (appliedCard) {
            const mark = document.createElement("div");
            mark.className = "attack-draw-kept-label";
            mark.textContent = isMaul
              ? t("ui.attack.damage")
              : t("ui.attack.damage");
            el.appendChild(mark);
          }
          row.appendChild(el);
        });
        mountSide(row);
      }

      const actions = document.createElement("div");
      actions.className = "choice-actions";
      const okBtn = document.createElement("button");
      okBtn.type = "button";
      okBtn.textContent = t("ui.attack.continue");
      okBtn.addEventListener("click", () => sendChoice([0]));
      actions.appendChild(okBtn);
      mountSide(actions);
      return;
    }

    if (
      snap.pending.choicetype === CT.CHOOSE_CARD &&
      ["attack_assign_damage", "attack_assign_money"].includes(
        (snap.pending.payload || {}).reason
      )
    ) {
      const payload = snap.pending.payload || {};
      const need = Number(snap.pending.num_choice) || 1;
      const assignDamage = payload.reason === "attack_assign_damage";
      title.textContent =
        snap.pending.description ||
        (assignDamage
          ? t("ui.attack.pick_damage", { n: need })
          : t("ui.attack.pick_money"));
      const hint = document.createElement("div");
      hint.className = "hint rich";
      const rule =
        payload.rule ||
        (payload.unit_type === "panzer"
          ? t("ui.attack.rule_panzer")
          : t("ui.attack.rule_infantry"));
      const unitLabel = payload.unit_type_label || payload.unit_type || "";
      const keepHint =
        payload.keep_hint ||
        (assignDamage
          ? t("ui.attack.assign_damage_hint")
          : t("ui.attack.keep_hint"));
      hint.innerHTML =
        `<p>${escapeHtml(rule)}</p>` +
        (unitLabel
          ? `<p class="attack-draw-unit">${escapeHtml(unitLabel)}</p>`
          : "") +
        `<p class="attack-keep-hint">${escapeHtml(keepHint)}</p>`;
      opts.appendChild(hint);

      const cards = Array.isArray(payload.cards) ? payload.cards : [];
      const options = Array.isArray(snap.pending.options)
        ? snap.pending.options
        : cards.map((c) => c.id);
      if (!Array.isArray(payPicks)) payPicks = [];
      payPicks = payPicks.filter((id) => options.includes(id));

      const row = document.createElement("div");
      row.className = "attack-draw-cards";
      cards.forEach((card) => {
        const cid = card.id;
        const selected = payPicks.includes(cid);
        const el = document.createElement("button");
        el.type = "button";
        el.className =
          "queue-card face-up fancy-queue-card fancy-damage attack-draw-card attack-pick-card" +
          (selected ? " is-kept" : "");
        fillFancyQueueCard(el, card, "damage");
        if (selected) {
          const mark = document.createElement("div");
          mark.className = "attack-draw-kept-label";
          mark.textContent = assignDamage
            ? t("ui.attack.damage")
            : t("ui.attack.kept");
          el.appendChild(mark);
        }
        el.addEventListener("click", () => {
          if (payPicks.includes(cid)) {
            payPicks = payPicks.filter((id) => id !== cid);
          } else if (need <= 1) {
            payPicks = [cid];
          } else if (payPicks.length < need) {
            payPicks = [...payPicks, cid];
          }
          render(lastSnap);
        });
        row.appendChild(el);
      });
      mountSide(row);

      const status = document.createElement("p");
      status.className = "pick-status";
      status.textContent = t("ui.scout.selected", {
        have: payPicks.length,
        need,
      });
      mountSide(status);

      const actions = document.createElement("div");
      actions.className = "choice-actions";
      const okBtn = document.createElement("button");
      okBtn.type = "button";
      okBtn.textContent = t("ui.attack.continue");
      okBtn.disabled = payPicks.length !== need;
      okBtn.addEventListener("click", () => {
        if (payPicks.length === need) {
          const choice = [...payPicks];
          payPicks = [];
          sendChoice(choice);
        }
      });
      actions.appendChild(okBtn);
      mountSide(actions);
      return;
    }

    if (
      snap.pending.choicetype === CT.YES_NO &&
      (snap.pending.payload || {}).reason === "no_action"
    ) {
      const payload = snap.pending.payload || {};
      title.textContent = "Ei kelvollista toimintoa";
      const hint = document.createElement("p");
      hint.className = "hint";
      const blocked = Array.isArray(payload.blocked) ? payload.blocked : [];
      const reasons = blocked
        .map((face) => {
          const name = face.name || face.action_name || "?";
          const why = (face.reasons || []).join(", ");
          return why ? `${name} (${why})` : name;
        })
        .filter(Boolean);
      hint.textContent = reasons.length
        ? `Yksiköllä (${payload.unit_type_label || "yksikkö"}) ei ole kelvollista toimintoa. Yksikkö turhautuu.\n${reasons.join("\n")}`
        : `Yksiköllä (${payload.unit_type_label || "yksikkö"}) ei ole kelvollista toimintoa. Yksikkö turhautuu.`;
      opts.appendChild(hint);
      const actions = document.createElement("div");
      actions.className = "choice-actions";
      const okBtn = document.createElement("button");
      okBtn.type = "button";
      okBtn.textContent = "Turhaudu";
      okBtn.addEventListener("click", () => sendChoice([0]));
      actions.appendChild(okBtn);
      mountSide(actions);
      return;
    }

    if (isOfficerPick(snap)) {
      title.textContent = "Ylennä upseeri";
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent =
        "Napsauta upseerikorttia upseerijonossa ylentääksesi sen tälle yksikölle.";
      opts.appendChild(hint);
      return;
    }

    if (isPillagePick(snap)) {
      const payload = snap.pending.payload || {};
      const deckPick = payload.reason === "scout_deck_pick";
      const queueKey = payload.queue || "pillage";
      const queueName = queueLabel(queueKey);
      title.textContent = deckPick
        ? t("ui.scout.deck_pick_title", { queue: queueName })
        : "Valitse ryöstökortti";
      const hint = document.createElement("div");
      hint.className = "hint rich";
      const cards = payload.pillage_cards || [];
      const hintText = deckPick
        ? cards.length === 1
          ? `Napsauta korttia, joka menee ${queueName}jonoon.`
          : t("ui.scout.choose_from_drawn")
        : cards.length === 1
          ? "Napsauta ainoaa ryöstökorttia."
          : "Napsauta jonon ensimmäistä korttia tai mitä tahansa paljastettua korttia.";
      hint.innerHTML = `<p>${escapeHtml(hintText)}</p>`;
      opts.appendChild(hint);
      const row = document.createElement("div");
      row.className = "card-row pillage-choices info-reveal-cards";
      cards.forEach((c, idx) => {
        const el = document.createElement("button");
        el.type = "button";
        if (c.visible) {
          el.className = `queue-card face-up pillage-choice fancy-queue-card fancy-${queueKey}`;
          fillFancyQueueCard(el, c, queueKey);
        } else {
          el.className = "queue-card face-down pillage-choice";
          el.innerHTML = `<div class="queue-card-mark">🂠</div><div class="queue-card-detail" style="margin-top: 5px; text-align: center;">${escapeHtml(t("ui.scout.unknown_card", { n: idx + 1 }))}</div>`;
        }
        el.addEventListener("click", () => sendChoice([c.id]));
        row.appendChild(el);
      });
      // Deck picks and multi-card choices live in the info panel.
      if (deckPick || cards.length > 1) mountSide(row);
      else opts.appendChild(row);
      return;
    }

    if (snap.pending.choicetype === CT.CHOOSE_QUEUE_TO_SCOUT) {
      const payload = snap.pending.payload || {};
      const verb = scoutVerbLabel(payload.verb);
      const need = payload.count || 2;
      title.textContent = t("ui.scout.choose_deck_title", { verb });
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent = t("ui.scout.choose_deck_hint", { n: need });
      opts.appendChild(hint);
      const actions = document.createElement("div");
      actions.className = "choice-actions";
      (payload.queues || []).forEach((q) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.textContent = t("ui.scout.deck_button", {
          queue: queueLabel(q.queue),
          deck: q.deck,
          discard: q.discard,
        });
        btn.addEventListener("click", () => sendChoice([q.option]));
        actions.appendChild(btn);
      });
      mountSide(actions);
      return;
    }

    if (isPayCost(snap) || isDiscardPick(snap)) {
      const need = snap.pending.num_choice;
      const payload = snap.pending.payload || {};
      title.textContent = payload.sell
        ? payload.action_name || "Myy varusteita"
        : isPayCost(snap)
          ? "Maksa hinta"
          : "Valitse kortit";
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent = payload.sell
        ? t(payload.removes ? "ui.sell.remove_hint" : "ui.sell.discard_hint", {
            n: need,
            cash: formatCash(payload.reward || 0),
          })
        : isPayCost(snap)
          ? `Valitse ${need} korttia kädestä maksaaksesi: ${payload.action_name || ""}`
          : `Valitse ${need} korttia.`;
      opts.appendChild(hint);
      const status = document.createElement("p");
      status.className = "pick-status";
      status.textContent = `Valittu: ${payPicks.length} / ${need}`;
      mountSide(status);
      const actions = document.createElement("div");
      actions.className = "choice-actions";
      const clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "secondary";
      clearBtn.textContent = "Tyhjennä";
      clearBtn.addEventListener("click", () => {
        payPicks = [];
        render(lastSnap);
      });
      const okBtn = document.createElement("button");
      okBtn.type = "button";
      okBtn.textContent = "Vahvista";
      okBtn.disabled = payPicks.length !== need;
      okBtn.addEventListener("click", () => {
        if (payPicks.length === need) sendChoice([...payPicks]);
      });
      actions.appendChild(clearBtn);
      actions.appendChild(okBtn);
      mountSide(actions);
      return;
    }

    if (snap.pending.choicetype === CT.CHOOSE_CARDS_TO_SCOUT) {
      const payload = snap.pending.payload || {};
      title.textContent = t("ui.scout.select_title", {
        verb: scoutVerbLabel(payload.verb),
      });
      const need = payload.count;
      
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent = t("ui.scout.select_hint", { n: need });
      opts.appendChild(hint);

      const status = document.createElement("p");
      status.className = "pick-status";
      status.textContent = t("ui.scout.selected", { have: payPicks.length, need });
      mountSide(status);

      const actions = document.createElement("div");
      actions.className = "choice-actions";
      
      const clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "secondary";
      clearBtn.textContent = t("ui.scout.clear");
      clearBtn.addEventListener("click", () => {
        payPicks = [];
        render(lastSnap);
      });

      const okBtn = document.createElement("button");
      okBtn.type = "button";
      okBtn.textContent = t("ui.scout.confirm_selection");
      okBtn.disabled = payPicks.length !== need;
      okBtn.addEventListener("click", () => {
        if (payPicks.length === need) {
          const choice = [...payPicks];
          payPicks = []; // clear selection
          sendChoice(choice);
        }
      });

      actions.appendChild(clearBtn);
      actions.appendChild(okBtn);
      mountSide(actions);
      return;
    }

    if (snap.pending.choicetype === CT.REORDER_SCOUTED_CARDS) {
      ensureReorderPicks(snap);
      const payload = snap.pending.payload || {};
      const queueName = queueLabel(payload.queue);
      title.textContent = t("ui.scout.reorder_title", {
        verb: scoutVerbLabel(payload.verb),
        queue: queueName,
      });
      const need = (snap.pending.options || []).length;

      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent = t("ui.scout.reorder_hint");
      opts.appendChild(hint);

      const status = document.createElement("p");
      status.className = "pick-status";
      status.textContent = t("ui.scout.reorder_status");
      mountSide(status);

      const actions = document.createElement("div");
      actions.className = "choice-actions";
      
      const clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "secondary";
      clearBtn.textContent = t("ui.scout.reset_order");
      clearBtn.addEventListener("click", () => {
        payPicks = [...snap.pending.options];
        render(lastSnap);
      });

      const okBtn = document.createElement("button");
      okBtn.type = "button";
      okBtn.textContent = t("ui.scout.confirm_order");
      okBtn.disabled = payPicks.length !== need;
      okBtn.addEventListener("click", () => {
        if (payPicks.length === need) {
          const choice = [...payPicks];
          payPicks = []; // clear selection
          sendChoice(choice);
        }
      });

      actions.appendChild(clearBtn);
      actions.appendChild(okBtn);
      mountSide(actions);
      return;
    }

    if (snap.pending.choicetype === CT.LOG_PAUSE) {
      const payload = snap.pending.payload || {};
      const isReveal = payload.reason === "reveal_pause";
      title.textContent = isReveal ? "Kortti paljastettu" : "Peli pysäytetty";
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent = isReveal
        ? snap.pending.description || "Katso paljastettu kortti ja jatka."
        : "Lue loki ja napsauta Seuraava jatkaaksesi peliä.";
      opts.appendChild(hint);

      const actions = document.createElement("div");
      actions.className = "choice-actions";

      const contBtn = document.createElement("button");
      contBtn.type = "button";
      contBtn.textContent = "Seuraava (Continue)";
      contBtn.addEventListener("click", () => sendChoice([0]));

      actions.appendChild(contBtn);
      mountSide(actions);
      return;
    }

    if (snap.pending.choicetype === CT.CASH_IN_CARDS) {
      const payload = snap.pending.payload || {};
      const count = payload.count || 4;
      const reward = payload.reward || 1;
      title.textContent = t("ui.cash_in.title");
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent = t(
        payload.removes ? "ui.cash_in.remove_hint" : "ui.cash_in.discard_hint",
        { n: count, cash: formatCash(reward) }
      );
      opts.appendChild(hint);

      const actions = document.createElement("div");
      actions.className = "choice-actions";

      const yesBtn = document.createElement("button");
      yesBtn.type = "button";
      yesBtn.textContent = t("ui.cash_in.yes");
      yesBtn.addEventListener("click", () => sendChoice([1]));

      const noBtn = document.createElement("button");
      noBtn.type = "button";
      noBtn.className = "secondary";
      noBtn.textContent = t("ui.cash_in.no");
      noBtn.addEventListener("click", () => sendChoice([0]));

      actions.appendChild(yesBtn);
      actions.appendChild(noBtn);
      mountSide(actions);
      return;
    }

    if (isServiceMarkerPick(snap)) {
      const payload = snap.pending.payload || {};
      const need = Number(payload.count || snap.pending.num_choice || 1) || 1;
      title.textContent =
        need === 1 ? t("ui.service.pick_marker") : t("ui.service.pick_markers", { n: need });
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent = t("ui.service.pick_hint");
      opts.appendChild(hint);
      const markers = Array.isArray(payload.markers) ? payload.markers : [];
      const row = document.createElement("div");
      row.className = "service-marker-options";
      markers.forEach((m) => {
        const opt = Number(m.option != null ? m.option : m.index);
        if (m.kind === "damage" || m.damage_face === "T") {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className =
            "action-marker-strip is-tired damage-tire-strip service-marker-choice";
          btn.title = "Väsymys (T)";
          btn.innerHTML =
            `<span class="corner-mark symbol-tired" aria-hidden="true"></span>`;
          btn.addEventListener("click", () => sendChoice([opt]));
          row.appendChild(btn);
          return;
        }
        if (m.kind === "old_action") {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className =
            "action-marker-strip is-tired service-marker-choice" +
            (m.flipped ? " is-influence" : "");
          btn.title = m.flipped ? "päihtynyt / Väsymys" : "Väsymys";
          const dot = document.createElement("span");
          dot.className =
            "corner-mark " + (m.flipped ? "symbol-influence" : "symbol-tired");
          dot.setAttribute("aria-hidden", "true");
          btn.appendChild(dot);
          btn.addEventListener("click", () => sendChoice([opt]));
          row.appendChild(btn);
          return;
        }
        const cid = m.card_id;
        if (!cats[String(cid)]) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "plain-opt secondary";
          btn.textContent = `#${cid} ${m.names || ""}`;
          btn.addEventListener("click", () => sendChoice([opt]));
          row.appendChild(btn);
          return;
        }
        row.appendChild(
          buildActionCard(cats[String(cid)], {
            compact: true,
            selectable: true,
            tiring: true,
            flipped: Boolean(m.flipped),
            onClick: () => sendChoice([opt]),
          })
        );
      });
      opts.appendChild(row);
      return;
    }

    if (isSingleCardPick(snap)) {
      const reason = (snap.pending.payload || {}).reason;
      const waiting = /WAIT/i.test(snap.pending.description || "");
      title.textContent = reason === "order_assign_card" ? "Käskytä" : "Valitse kortti";
      const hint = document.createElement("p");
      hint.className = "hint";
      hint.textContent =
        reason === "order_assign_card"
          ? "Napsauta kädestä kortti, joka annetaan odottavalle naapurille."
          : waiting
            ? "Napsauta kädestä kortti, joka lisätään tälle yksikölle."
            : "Napsauta korttia kädestä.";
      opts.appendChild(hint);
      return;
    }

    // Fallback: legal action buttons (yes/no, cash-in, etc.)
    title.textContent = "Valintasi";
    (snap.legal_actions || []).slice(0, 80).forEach((vec, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "plain-opt secondary";
      btn.textContent = `[${idx}] ${JSON.stringify(vec)}`;
      btn.addEventListener("click", () => sendChoice(vec));
      opts.appendChild(btn);
    });
  }

  function pileCountHtml(n) {
    return `<span class="pile-count">${Number(n) || 0} korttia</span>`;
  }

  function makePileBox(kind, label, count, { clickable = false, onClick = null } = {}) {
    const pile = document.createElement(clickable ? "button" : "div");
    if (clickable) pile.type = "button";
    pile.className = `pile-box ${kind}` + (clickable ? " pile-box-clickable" : "");
    pile.innerHTML =
      `<span class="pile-kind">${kind === "discard" ? "Poisto" : "Pakka"}</span>` +
      `<span class="pile-name">${escapeHtml(label || "")}</span>` +
      pileCountHtml(count);
    if (clickable && typeof onClick === "function") {
      pile.addEventListener("click", onClick);
    }
    return pile;
  }

  function damageDeckTakePending(snap) {
    const p = snap && snap.pending;
    if (!p || p.choicetype !== CT.YES_NO) return null;
    const reason = (p.payload || {}).reason;
    if (reason === "attack_take_from_deck" || reason === "mauling_take_from_deck") {
      return p.payload || {};
    }
    return null;
  }

  function renderActionDeck(snap) {
    const el = $("actionDeckPiles");
    if (!el) return;
    el.innerHTML = "";
    const rows = (snap.state && snap.state.decks && snap.state.decks.rows) || [];
    const row = rows.find((r) => r.key === "action");
    const decks = (snap.state && snap.state.decks && snap.state.decks.decks) || {};
    const action = decks.action || {};
    const you = ((snap.state && snap.state.players) || []).find(
      (p) => p.number === seatNum
    );
    const label = (row && row.label) || "Toiminto";
    // Prefer the viewer's live pile sizes (per-player action decks).
    const discard =
      you && you.discard != null
        ? you.discard
        : row
          ? row.discard
          : action.discard;
    const draw =
      you && you.deck != null ? you.deck : row ? row.deck : action.deck;
    el.appendChild(makePileBox("discard", label, discard));
    el.appendChild(makePileBox("draw", label, draw));
  }

  function renderDeckRows(snap) {
    const el = $("deckRows");
    if (!el) return;
    el.innerHTML = "";
    const rows =
      (snap.state && snap.state.decks && snap.state.decks.rows) || [];

    // Check if we are in CHOOSE_CARDS_TO_SCOUT or REORDER_SCOUTED_CARDS states
    const isScoutingSelection = snap.pending && snap.pending.choicetype === CT.CHOOSE_CARDS_TO_SCOUT;
    const isScoutingReorder = snap.pending && snap.pending.choicetype === CT.REORDER_SCOUTED_CARDS;

    ensureReorderPicks(snap);

    rows.forEach((row) => {
      // Action pack sits beside the hand, not in the table rows.
      if (row.key === "action") return;

      const rowEl = document.createElement("div");
      rowEl.className = `deck-row deck-key-${row.key || "unknown"}`;

      const takePayload =
        row.key === "damage" ? damageDeckTakePending(snap) : null;
      rowEl.appendChild(makePileBox("discard", row.label, row.discard));
      rowEl.appendChild(
        makePileBox("draw", row.label, row.deck, {
          clickable: Boolean(takePayload),
          onClick: takePayload
            ? () => sendChoice([0])
            : null,
        })
      );
      if (takePayload) {
        rowEl.classList.add("deck-row-take-active");
      }

      // Damage/money has no queue — piles only, pinned above the other rows.
      if (row.key === "damage") {
        rowEl.classList.add("deck-row-piles-only");
        el.appendChild(rowEl);
        return;
      }

      // Queue: render back→front so index 0 (front) is rightmost
      const track = document.createElement("div");
      track.className = "queue-track";
      const queue = row.queue || [];

      let queueCode = null;
      if (row.key === "pillage") queueCode = 0;
      else if (row.key === "mauling") queueCode = 1;
      else if (row.key === "resistance") queueCode = 2;

      if (!queue.length) {
        const empty = document.createElement("div");
        empty.className = "queue-empty";
        empty.textContent = "—";
        track.appendChild(empty);
      } else {
        // Reordering specific variables
        const reorderIndices = (isScoutingReorder && row.key === snap.pending.payload.queue)
          ? [...snap.pending.options].sort((a,b) => a-b)
          : [];

        for (let i = queue.length - 1; i >= 0; i--) {
          const isFront = i === 0;

          let cardIdx = i;
          if (isScoutingReorder && row.key === snap.pending.payload.queue && reorderIndices.includes(i)) {
            const pos = reorderIndices.indexOf(i);
            cardIdx = payPicks[pos];
          }

          const card = queue[cardIdx];
          const cardEl = document.createElement("div");

          if (card && card.visible) {
            const revealKey = `${row.key}:${i}`;
            const justRevealed = pendingReveals.has(revealKey);
            cardEl.className =
              "queue-card face-up" +
              (isFront ? " is-front" : "") +
              (justRevealed ? " revealing" : "");
            if (justRevealed) pendingReveals.delete(revealKey);
            if (
              row.key === "resistance" ||
              row.key === "mauling" ||
              row.key === "pillage" ||
              row.key === "officer"
            ) {
              fillFancyQueueCard(cardEl, card, row.key);
            } else {
              cardEl.innerHTML =
                `<div class="queue-card-name">${escapeHtml(card.name || `#${card.id}`)}</div>` +
                (card.detail
                  ? `<div class="queue-card-detail">${escapeHtml(card.detail)}</div>`
                  : "");
            }
          } else {
            cardEl.className =
              "queue-card face-down" + (isFront ? " is-front" : "");
            cardEl.innerHTML = `<div class="queue-card-mark">🂠</div>`;
          }

          if (
            isPillagePick(snap) &&
            row.key === "pillage" &&
            (snap.pending.payload || {}).reason === "pillage"
          ) {
            const offered = (snap.pending.payload || {}).pillage_cards || [];
            const match = offered.find((c) => c.index === i);
            if (match) {
              cardEl.classList.add("scout-selectable");
              cardEl.setAttribute("role", "button");
              cardEl.tabIndex = 0;
              cardEl.addEventListener("click", () => sendChoice([match.id]));
            }
          }

          // --- 0. OFFICER PROMOTE: click queue card (option = queue index) ---
          if (isOfficerPick(snap) && row.key === "officer" && card && card.visible) {
            const optsList = snap.pending.options || [];
            if (optsList.includes(i)) {
              cardEl.classList.add("officer-selectable");
              cardEl.setAttribute("role", "button");
              cardEl.tabIndex = 0;
              cardEl.addEventListener("click", () => sendChoice([i]));
              cardEl.addEventListener("keydown", (ev) => {
                if (ev.key === "Enter" || ev.key === " ") {
                  ev.preventDefault();
                  sendChoice([i]);
                }
              });
            } else {
              // Wrong troop type for this promote — not a legal target.
              cardEl.classList.add("officer-ineligible");
            }
          }

          // --- 1. SELECTION FLOW (Yellow border direct click) ---
          if (isScoutingSelection && queueCode !== null && card && !card.visible) {
            const option = queueCode * 100 + i;
            if ((snap.pending.options || []).includes(option)) {
              cardEl.classList.add("scout-selectable");

              const isSelected = payPicks.includes(option);
              if (isSelected) {
                cardEl.classList.add("scout-selected");
              }

              cardEl.addEventListener("click", () => {
                const need = snap.pending.payload.count;
                if (isSelected) {
                  payPicks = payPicks.filter((x) => x !== option);
                } else if (payPicks.length < need) {
                  payPicks = [...payPicks, option];
                }
                render(lastSnap);
              });
            }
          }

          // --- 2. REORDER FLOW (Drag-and-drop to switch places) ---
          if (isScoutingReorder && row.key === snap.pending.payload.queue && reorderIndices.includes(i)) {
            cardEl.classList.add("scout-reorderable");
            cardEl.draggable = true;

            // Drag Start
            cardEl.addEventListener("dragstart", (ev) => {
              ev.dataTransfer.setData("text/scout-reorder-value", cardIdx);
              cardEl.classList.add("dragging");
            });

            // Drag End
            cardEl.addEventListener("dragend", () => {
              cardEl.classList.remove("dragging");
            });

            // Drag Over
            cardEl.addEventListener("dragover", (ev) => {
              ev.preventDefault();
              cardEl.classList.add("drag-over");
            });

            // Drag Leave
            cardEl.addEventListener("dragleave", () => {
              cardEl.classList.remove("drag-over");
            });

            // Drop
            cardEl.addEventListener("drop", (ev) => {
              ev.preventDefault();
              cardEl.classList.remove("drag-over");

              const fromVal = Number(ev.dataTransfer.getData("text/scout-reorder-value"));
              const toVal = cardIdx;

              if (Number.isInteger(fromVal) && fromVal !== toVal) {
                const idxFrom = payPicks.indexOf(fromVal);
                const idxTo = payPicks.indexOf(toVal);
                if (idxFrom !== -1 && idxTo !== -1) {
                  const temp = payPicks[idxFrom];
                  payPicks[idxFrom] = payPicks[idxTo];
                  payPicks[idxTo] = temp;
                  render(lastSnap);
                }
              }
            });
          }

          track.appendChild(cardEl);
        }
      }
      rowEl.appendChild(track);
      el.appendChild(rowEl);
    });
  }

  function renderLog(snap) {
    const logEl = $("gameLog");
    if (!logEl) return;
    const lines = (snap.state && snap.state.log) || [];
    const sig = lines.join("\n");
    if (sig === lastLogSig && logEl.childElementCount === lines.length) return;
    lastLogSig = sig;
    const atBottom =
      logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 40;
    logEl.innerHTML = "";
    lines.forEach((text) => {
      const line = document.createElement("div");
      line.className = "log-line";
      if (/kierros|alkaa|päättyy|——|=====/i.test(text)) {
        line.classList.add("round-marker");
      }

      line.innerHTML = colorizeLogHtml(text);
      logEl.appendChild(line);
    });
    if (atBottom || lines.length) {
      logEl.scrollTop = logEl.scrollHeight;
    }
  }

  const ROUND_PHASES = [
    "Nosta kortit",
    "Valitse toimintokortit",
    "Paljasta ja pelaa",
    "Saattue etenee",
    "Moukarointi",
    "Hylkää ylimääräiset",
    "Laske voitot",
  ];

  // Finnish phase help — edit freely.
  // Phase 0: $N = cards dealt this round.
  // Phase 5: $M = base hand keep, $N = max keep with full free logistics cargo.
  // Phase 6: scoring blurb (with live PP/cash targets) is appended in code.
  const ROUND_PHASE_HELP = [
    "Jokainen pelaaja nostaa omasta toimintakorttipakastaan $N korttia.",
    "Aseta jokaiselle omalle yksiköllesi yksi toimintokortti kuvapuoli alaspäin. Toimintakorteissa on useita eri toimintoja: Osa on tietylle joukkotyypille tarkoitettu, osa kaikille. Monet toiminnot on rajoitettu tietylle vyöhykkeelle eli sijainnille saattueessa — joukon vyöhykkeen näet saattueen yläpuolella olevista ABCE-kirjaimista. Toiminnoista maksetaan käsikorteilla: Hinta riippuu yksikön väsymyksestä, päihtyneisyydestä ja verenhimoisuudesta. Yksikkö turhautuu (päihtyy tai väsyy), jos se ei voi tehdä mitään kortissa olevista toiminnoista. Muista, että yksikön on pakko tehdä jokin mahdollisista toiminnoista.",
    "Käy saattue läpi kärjestä perään. Paljasta yksikön kortti ja valitse siitä mahdollinen toiminto (vyöhyke, joukkotyyppi ja hinta rajoittavat). Maksa hinta, käy läpi vaikutus ja siirry seuraavaan. Jos mikään toiminto ei ole mahdollinen, yksikkö turhautuu (päihtyy tai väsyy).",
    "Jos aktiivinen vastarinta on murrettu, saattue etenee seuraavaan vastarintaan. Uusi kortti voi laukaista väijytyksen, jos sitä ei ole tiedusteltu.",
    "Käsittele moukarointijonon kärkikortti: vihollisen isku saattuetta vastaan. Kohde ja vahinko ovat näkyvissä kortissa, mahdollistaen varautumisen iskuun jo muutamaa kierrosta aiemmin.",
    "Pelaaja saa vuoron lopussa pitää kädessään $M korttia sekä yhden jokaista huoltojoukkojen vapaata tavaratilaa kohden (eli korkeintaan $N).",
    "Laske voitot ja tarkista voittoehdot.",
  ];

  let phaseHelpEl = null;
  let phaseHelpIndex = -1;
  let phaseHelpAnchor = null;

  function phaseHelpBox() {
    if (phaseHelpEl) return phaseHelpEl;
    phaseHelpEl = document.createElement("div");
    phaseHelpEl.id = "phaseHelpTip";
    phaseHelpEl.className = "phase-help-tip hidden";
    phaseHelpEl.setAttribute("role", "dialog");
    phaseHelpEl.setAttribute("aria-modal", "false");
    phaseHelpEl.innerHTML =
      `<button type="button" class="phase-help-close" aria-label="Sulje">×</button>` +
      `<h3 class="phase-help-title"></h3>` +
      `<div class="phase-help-body"></div>`;
    document.body.appendChild(phaseHelpEl);
    phaseHelpEl.querySelector(".phase-help-close").addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      hidePhaseHelp();
    });
    phaseHelpEl.addEventListener("click", (ev) => ev.stopPropagation());
    return phaseHelpEl;
  }

  function hidePhaseHelp() {
    const tip = phaseHelpBox();
    tip.classList.add("hidden");
    phaseHelpIndex = -1;
    phaseHelpAnchor = null;
  }

  function placePhaseHelp(anchor) {
    const tip = phaseHelpBox();
    if (!anchor) return;
    const rect = anchor.getBoundingClientRect();
    const tipRect = tip.getBoundingClientRect();
    const margin = 8;
    let left = rect.left + rect.width / 2 - tipRect.width / 2;
    let top = rect.top - tipRect.height - margin;
    if (top < margin) top = rect.bottom + margin;
    left = Math.max(margin, Math.min(left, window.innerWidth - tipRect.width - margin));
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
  }

  function scoringHelpText(state) {
    const points = Number(state && state.promotions_to_win);
    const cash = Number(state && state.cash_to_win);
    const endRound = Boolean(state && state.cash_win_at_end_of_round);
    const pp = Number.isFinite(points) ? `${points} ylennyspistettä` : "ylennykset";
    const money = Number.isFinite(cash) ? formatCash(cash) : "raja";
    const lead = "Raha on rahaa. Ylennyspiste kierroksen suurimmalle kassalle, ei tasatilanteessa.";
    let ending = "Peli päättyy, kun saattueesta on jäljellä kolmannes: eniten rahaa voittaa.";
    if (points > 0 && cash > 0) {
      ending = endRound
        ? `Peli päättyy kierroksen lopussa, kun jollakin on vähintään ${money} (eniten rahaa voittaa), pelaaja saavuttaa ${pp}, tai saattueesta on jäljellä kolmannes. Rahavoitto ja ylennysvoitto eri pelaajille samalla kierroksella: tasapeli.`
        : `Peli päättyy, kun pelaaja saavuttaa ${pp}, jollakin on vähintään ${money}, tai saattueesta on jäljellä kolmannes (eniten rahaa voittaa). Molemmat rajat samalla kierroksella: tasapeli.`;
    } else if (cash > 0) {
      ending = endRound
        ? `Peli päättyy kierroksen lopussa, kun jollakin on vähintään ${money} (eniten rahaa voittaa), tai saattueesta on jäljellä kolmannes.`
        : `Peli päättyy, kun jollakin on vähintään ${money}, tai saattueesta on jäljellä kolmannes: eniten rahaa voittaa.`;
    } else if (points > 0) {
      ending = `Peli päättyy, kun pelaaja saavuttaa ${pp}, tai saattueesta on jäljellä kolmannes: eniten rahaa voittaa.`;
    }
    return `${lead} ${ending}`;
  }

  function showPhaseHelp(index, anchor) {
    const tip = phaseHelpBox();
    const title = ROUND_PHASES[index] || "";
    const state = (lastSnap && lastSnap.state) || {};
    let body = String(ROUND_PHASE_HELP[index] || "");
    if (index === 0) {
      const deal = state.cards_to_deal != null ? String(state.cards_to_deal) : "?";
      body = body.split("$N").join(deal);
    } else if (index === 5) {
      const base = state.hand_keep_base != null ? String(state.hand_keep_base) : "2";
      const max = state.hand_keep_max != null ? String(state.hand_keep_max) : "5";
      body = body.split("$M").join(base).split("$N").join(max);
    } else if (index === 6) {
      body = `${body} ${scoringHelpText(state)}`;
    }
    tip.querySelector(".phase-help-title").textContent = title;
    tip.querySelector(".phase-help-body").textContent = body;
    tip.classList.remove("hidden");
    phaseHelpIndex = index;
    phaseHelpAnchor = anchor;
    placePhaseHelp(anchor);
  }

  function togglePhaseHelp(index, anchor) {
    if (phaseHelpIndex === index && !phaseHelpBox().classList.contains("hidden")) {
      hidePhaseHelp();
      return;
    }
    showPhaseHelp(index, anchor);
  }

  if (!window.__phaseHelpOutsideBound) {
    window.__phaseHelpOutsideBound = true;
    document.addEventListener("click", () => hidePhaseHelp());
    window.addEventListener("resize", () => {
      if (phaseHelpAnchor && phaseHelpIndex >= 0) placePhaseHelp(phaseHelpAnchor);
    });
  }

  function currentPhaseIndex(snap) {
    const state = (snap && snap.state) || {};
    if (!state.setup_complete) return -1;
    const stage = Number(state.stage);
    if (!Number.isFinite(stage) || stage < 0) return -1;
    if (stage <= 0) return 0;
    if (stage === 1) return 1;
    if (stage === 2) return 2;
    if (stage === 3) return 3;
    if (stage === 4) return 4;
    const pending = snap.pending;
    if (pending && pending.choicetype === CT.CHOOSE_CARDS_TO_DISCARD) return 5;
    return 6;
  }

  function playerDisplayName(p) {
    const raw = String((p && p.name) || "").trim();
    if (!raw || /^player_\d+$/i.test(raw) || /^botti$/i.test(raw)) return "Botti";
    return raw;
  }

  function maxAmong(players, read) {
    let best = -Infinity;
    players.forEach((p) => {
      const n = Number(read(p));
      if (Number.isFinite(n) && n > best) best = n;
    });
    return best;
  }

  function renderInfoPlayers(snap) {
    const box = $("infoPlayers");
    if (!box) return;
    const players = ((snap && snap.state && snap.state.players) || []);
    box.innerHTML = "";
    if (!players.length) return;
    const topCards = maxAmong(players, (p) => p.card_count);
    const topPp = maxAmong(players, (p) => p.promotion_points);
    const topRound = maxAmong(players, (p) => p.cash_this_round);
    const topCash = maxAmong(players, (p) => p.total_cash);
    const poolSize = Number((snap.state || {}).promotion_pool) || 0;
    const poolLeft = Number((snap.state || {}).promotion_pool_remaining);
    if (poolSize > 0) {
      const poolEl = document.createElement("div");
      poolEl.className = "info-promotion-pool";
      poolEl.textContent = t("ui.promotion_pool", {
        n: Number.isFinite(poolLeft) ? poolLeft : poolSize,
      });
      box.appendChild(poolEl);
    }
    players.forEach((p) => {
      const cards = Number(p.card_count) || 0;
      const pp = Number(p.promotion_points) || 0;
      const roundCash = Number(p.cash_this_round) || 0;
      const total = Number(p.total_cash) || 0;
      const div = document.createElement("div");
      div.className =
        "info-player" +
        (p.number === seatNum ? " you" : "") +
        ` ${playerColorClass(p.number)}`;
      const name = playerDisplayName(p);
      const color = playerColorName(p.number);
      const hi = (value, top) =>
        top > 0 && value === top ? " info-stat-high" : "";
      const moneyCards = Array.isArray(p.money_cards) ? p.money_cards : [];
      div.innerHTML =
        `<div class="info-player-head">` +
        `<span class="info-player-swatch" aria-hidden="true"></span>` +
        `<span class="info-player-name">${escapeHtml(name)}</span>` +
        `<span class="info-player-color">${escapeHtml(color)}</span>` +
        (p.number === seatNum ? `<span class="info-player-you">sinä</span>` : "") +
        `</div>` +
        `<div class="info-player-grid">` +
        `<div class="info-stat${hi(cards, topCards)}"><span class="info-stat-label">Kortteja kädessä:</span> <strong>${cards}</strong></div>` +
        `<div class="info-stat${hi(roundCash, topRound)}"><span class="info-stat-label">Kierroksen tulot:</span> <strong>${escapeHtml(formatCash(roundCash))}</strong></div>` +
        `<div class="info-stat${hi(pp, topPp)}"><span class="info-stat-label">Ylennyspisteet:</span> <strong>${pp}</strong></div>` +
        `<div class="info-stat${hi(total, topCash)}"><span class="info-stat-label">Kassa:</span> <strong>${escapeHtml(formatCash(total))}</strong></div>` +
        `</div>`;
      if (moneyCards.length) {
        const tokens = document.createElement("div");
        tokens.className = "info-money-tokens";
        tokens.innerHTML = `<div class="info-money-tokens-label">${escapeHtml(
          t("ui.money_tokens")
        )}</div>`;
        const row = document.createElement("div");
        row.className = "info-money-token-row";
        moneyCards.forEach((card) => {
          const isDamage =
            card && card.damage != null && card.cash != null && !card.effect;
          const el = document.createElement("div");
          el.className =
            "queue-card face-up fancy-queue-card money-token-card" +
            (isDamage ? " fancy-damage" : " fancy-mauling");
          fillFancyQueueCard(el, card, isDamage ? "damage" : "mauling");
          row.appendChild(el);
        });
        tokens.appendChild(row);
        div.appendChild(tokens);
      }
      box.appendChild(div);
    });
  }

  function renderPhaseTrack(snap) {
    const track = $("phaseTrack");
    if (!track) return;
    const state = (snap && snap.state) || {};
    const current = currentPhaseIndex(snap);
    const deal = state.cards_to_deal;
    const units = Array.isArray(state.convoy) ? state.convoy : [];
    const pendingUnit = snap.pending && snap.pending.payload
      ? snap.pending.payload.unit_index
      : null;
    const acting = state.acting_unit != null ? state.acting_unit : pendingUnit;
    track.innerHTML = "";
    ROUND_PHASES.forEach((label, index) => {
      const step = document.createElement("li");
      step.className = "phase-step";
      if (current > index) step.classList.add("done");
      if (current === index) step.classList.add("current");
      if (index === 2 && units.length) {
        step.classList.add("phase-step-units");
        const dots = document.createElement("span");
        dots.className = "unit-dots";
        dots.setAttribute("aria-hidden", "true");
        units.forEach((unit, unitIndex) => {
          const mark = document.createElement("span");
          const player = Number(unit && unit.player);
          mark.className = `unit-dot player-color-${player}`;
          if (current === 2 && acting === unitIndex) mark.classList.add("current");
          const typeLabel = (unit && unit.unit_type_label) || "";
          mark.title = `#${unitIndex + 1} ${typeLabel}`.trim();
          dots.appendChild(mark);
        });
        step.appendChild(dots);
      } else {
        const dot = document.createElement("span");
        dot.className = "phase-dot";
        dot.setAttribute("aria-hidden", "true");
        step.appendChild(dot);
      }
      const labelRow = document.createElement("span");
      labelRow.className = "phase-label-row";
      const text = document.createElement("span");
      text.className = "phase-label";
      text.textContent = index === 0 && deal != null
        ? `${label} (${deal})`
        : label;
      const helpBtn = document.createElement("button");
      helpBtn.type = "button";
      helpBtn.className = "phase-help-btn";
      helpBtn.textContent = "?";
      helpBtn.setAttribute("aria-label", `Ohje: ${label}`);
      helpBtn.title = "Näytä vaiheen ohje";
      helpBtn.addEventListener("click", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        togglePhaseHelp(index, helpBtn);
      });
      helpBtn.addEventListener("mouseenter", () => {
        if (window.matchMedia("(hover: hover) and (pointer: fine)").matches) {
          showPhaseHelp(index, helpBtn);
        }
      });
      labelRow.appendChild(text);
      labelRow.appendChild(helpBtn);
      step.appendChild(labelRow);
      track.appendChild(step);
    });
  }

  function render(snap, options) {
    const keepPicks = Boolean(options && options.keepPicks);
    ensureReorderPicks(snap);
    hideActionTip();
    hidePhaseHelp();
    noteQueueReveals(snap);
    lastSnap = snap;
    const state = snap.state || {};
    const botMeta = snap.bots || {};
    let botLine = "";
    if (botMeta.bot_kind === "rl" && botMeta.bot_name) {
      botLine = ` · vs ${botMeta.bot_name}`;
    } else if (botMeta.bot_kind === "random") {
      botLine = " · vs random";
    }
    $("roundInfo").textContent = `Kierros ${state.round ?? "?"}${botLine}`;
    renderPhaseTrack(snap);
    const rulesWarning = $("rulesWarning");
    if (rulesWarning) {
      const text = botMeta.warning || "";
      rulesWarning.hidden = !text;
      rulesWarning.textContent = text;
    }
    $("message").textContent = state.message || "";
    const youAct = !snap.terminal && (Boolean(snap.pending) || Boolean(snap.awaiting_continue));
    const waitText = youAct ? "" : (snap.waiting_for || "");
    if ($("waitingFor")) $("waitingFor").textContent = waitText;
    if ($("sideWaiting")) {
      $("sideWaiting").textContent = waitText;
      $("sideWaiting").classList.toggle("hidden", !waitText);
    }

    if ($("pauseToggle") && typeof snap.pause_after_actions === "boolean") {
      $("pauseToggle").checked = snap.pause_after_actions;
    }

    syncFxRound(snap);
    // If pause ended without going through continueBtn (e.g. settings), stop blinks.
    if (!snap.awaiting_continue) demoteBlinkToHalo();

    if (!isPlaceUnits(snap)) placementMap = {};
    if (!isAssignFlow(snap)) {
      assignCommitted = false;
      assignFlushKey = "";
      slotCards = {};
    }

    renderConvoy(snap);
    renderHand(snap);
    // Choice first (clears side mounts), then continue/info reveals fill the panel.
    if (!keepPicks) renderChoicePanel(snap);
    renderContinuePanel(snap);
    syncPlayerPrompt();

    renderInfoPlayers(snap);
    renderDeckRows(snap);
    renderActionDeck(snap);
    renderLog(snap);

    if (snap.terminal) {
      $("choicePanel").classList.add("hidden");
      renderGameOverPrompt(snap);
      $("endPanel").classList.remove("hidden");
      $("ranking").textContent = JSON.stringify(snap.ranking || snap.stats, null, 2);
    } else {
      $("endPanel").classList.add("hidden");
    }
    applyBotWait();
    flushPlannedAssign(snap);
  }
})();

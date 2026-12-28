/*
 * Chat panel (chat/templates/chat/_nav.html).
 *
 * The server renders every piece (list, conversation, people); this file only fetches them, posts actions and
 * listens on one websocket per page (ws/chat-inbox/) that says "conversation N changed". With no websocket
 * (Redis down, old proxy) it falls back to polling. Works for employees and for the candidate portal: the
 * endpoints work out who is chatting from the session.
 */
(function () {
  "use strict";

  var drawer = document.getElementById("chatDrawer");
  var navBtn = document.getElementById("chatNavBtn");
  if (!drawer || !navBtn || drawer.dataset.ready) return;
  drawer.dataset.ready = "1";
  document.body.appendChild(drawer); // out of the header, so no parent's stacking context can clip it

  var base = drawer.dataset.base.replace(/unread\/$/, "");
  var dot = document.getElementById("chatNavDot");
  var panel = drawer.querySelector(".ch-panel");
  var side = document.getElementById("chSide");
  var main = document.getElementById("chMain");
  var t = drawer.dataset;
  var csrf = (drawer.querySelector("input[name=csrfmiddlewaretoken]") || {}).value || "";
  var touchKeyboard = window.matchMedia("(hover: none) and (pointer: coarse)");

  var state = {
    open: false,
    view: "list",
    conversation: null,
    socket: null,
    socketOpen: false,
    picked: {},
    lastTyping: 0,
    typingTimers: {},
    listQuery: "",
    candidatesOnly: false, // the people picker's "Candidates only" switch; kept while the page is open
    renders: 0, // each conversation fetch takes a number; an older response never overwrites a newer one
  };

  // ---------------------------------------------------------------- helpers

  function request(url, options) {
    options = options || {};
    options.credentials = "same-origin";
    options.headers = Object.assign({ "X-Requested-With": "XMLHttpRequest" }, options.headers || {});
    if (options.method === "POST") options.headers["X-CSRFToken"] = csrf;
    return fetch(url, options).then(function (response) {
      var type = response.headers.get("Content-Type") || "";
      var body = type.indexOf("application/json") >= 0 ? response.json() : response.text();
      return body.then(function (data) {
        if (!response.ok) {
          var error = new Error((data && data.error) || t.i18nError);
          error.status = response.status;
          throw error;
        }
        return data;
      });
    });
  }

  function post(url, fields) {
    // multipart only when a file goes along: an empty multipart body is refused with a 400 before it reaches Django
    if (fields instanceof FormData) return request(url, { method: "POST", body: fields });
    var form = new URLSearchParams();
    Object.keys(fields || {}).forEach(function (key) {
      [].concat(fields[key]).forEach(function (value) { form.append(key, value); });
    });
    return request(url, {
      method: "POST",
      body: form.toString(),
      headers: { "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8" },
    });
  }

  function debounce(fn, wait) {
    var timer;
    return function () {
      var args = arguments, self = this;
      clearTimeout(timer);
      timer = setTimeout(function () { fn.apply(self, args); }, wait);
    };
  }

  function escapeHtml(text) {
    var div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
  }

  function askConfirm(text, okLabel) {
    // a small dialog inside the panel instead of the browser's confirm(), which looks out of place and which
    // some embedded browsers close on their own
    return new Promise(function (resolve) {
      var old = drawer.querySelector(".ch-confirm");
      if (old) old.remove();
      var box = document.createElement("div");
      box.className = "ch-confirm";
      box.setAttribute("role", "alertdialog");
      box.setAttribute("aria-modal", "true");
      box.innerHTML =
        '<div class="ch-confirm__card"><p>' + escapeHtml(text) + "</p>" +
        '<div class="ch-confirm__actions"><button type="button" class="ch-btn ch-btn--ghost" data-answer="no">' +
        escapeHtml(t.i18nCancel || "Cancel") + '</button><button type="button" class="ch-btn ch-btn--danger-solid" data-answer="yes">' +
        escapeHtml(okLabel || "OK") + "</button></div></div>";
      function finish(answer) {
        box.remove();
        document.removeEventListener("keydown", onKey, true);
        resolve(answer);
      }
      function onKey(event) {
        if (event.key === "Escape") { event.stopPropagation(); finish(false); }
      }
      box.addEventListener("click", function (event) {
        event.stopPropagation();
        var button = event.target.closest("[data-answer]");
        if (button) finish(button.dataset.answer === "yes");
        else if (event.target === box) finish(false);
      });
      document.addEventListener("keydown", onKey, true);
      panel.appendChild(box);
      box.querySelector('[data-answer="yes"]').focus();
    });
  }

  function setDot(on) {
    dot.hidden = !on;
    // other places that show the same dot (the candidate portal's bottom bar)
    document.querySelectorAll("[data-ch-dot]").forEach(function (el) { el.hidden = !on; });
  }

  function refreshDot() {
    return request(base + "unread/").then(function (data) { setDot(data.unread); }).catch(function () {});
  }

  // ---------------------------------------------------------------- open / close

  function openDrawer() {
    state.open = true;
    drawer.classList.add("is-open");
    drawer.setAttribute("aria-hidden", "false");
    document.documentElement.style.overflow = "hidden";
    showList();
    if (state.conversation) openConversation(state.conversation);
  }

  function closeDrawer() {
    state.open = false;
    drawer.classList.remove("is-open");
    drawer.setAttribute("aria-hidden", "true");
    document.documentElement.style.overflow = "";
    refreshDot();
    // the next open starts on the chat list; folded once the slide-out is over, so the panel does not jump
    setTimeout(function () { if (!state.open) backToList(); }, 300);
  }

  // ---------------------------------------------------------------- left column

  function showList() {
    state.view = "list";
    return request(base + "list/?q=" + encodeURIComponent(state.listQuery)).then(function (html) {
      if (state.view !== "list") return;
      side.innerHTML = html;
      markActive();
      var search = document.getElementById("chListSearch");
      if (search && state.listQuery) {
        search.focus();
        search.setSelectionRange(search.value.length, search.value.length);
      }
    }).catch(showSideError);
  }

  function refreshList() {
    if (!state.open || state.view !== "list") return;
    request(base + "list/?q=" + encodeURIComponent(state.listQuery)).then(function (html) {
      if (state.view !== "list") return;
      var doc = new DOMParser().parseFromString(html, "text/html");
      var rows = doc.getElementById("chRows");
      var current = document.getElementById("chRows");
      if (rows && current) current.replaceWith(rows);
      else side.innerHTML = html;
      markActive();
    }).catch(function () {});
  }

  function markActive() {
    side.querySelectorAll(".ch-conv").forEach(function (row) {
      row.classList.toggle("ch-conv--active", String(row.dataset.chOpen) === String(state.conversation));
    });
  }

  function showSideError(error) {
    side.innerHTML = '<div class="ch-empty-list"><p>' + escapeHtml(error.message || t.i18nError) + "</p></div>";
  }

  function showPicker(mode, conversationId) {
    // mode: "new-chat" (click one person) or "new-group" (pick several, then name it)
    state.view = mode;
    state.picked = {};
    var group = mode === "new-group";
    side.innerHTML =
      '<div class="ch-side__head"><h2><button type="button" class="ch-icon-btn" data-ch-view="list" aria-label="Back"><i class="fas fa-arrow-left"></i></button>' +
      escapeHtml(group ? t.i18nNewGroup : t.i18nNewChat) + "</h2>" +
      '<label class="ch-switch"><input type="checkbox" id="chCandidatesOnly"' + (state.candidatesOnly ? " checked" : "") + ' />' +
      '<span class="ch-switch__track" aria-hidden="true"></span><span>' + escapeHtml(t.i18nCandidatesOnly) + "</span></label></div>" +
      (group ? '<div class="ch-field"><input type="text" id="chGroupTitle" maxlength="80" placeholder="' + escapeHtml(t.i18nGroupName) + '" /></div>' : "") +
      '<div class="ch-search"><i class="fas fa-search"></i><input type="search" id="chPeopleSearch" placeholder="' + escapeHtml(t.i18nSearch) + '" autocomplete="off" /></div>' +
      (group ? '<div class="ch-chips" id="chChips"></div>' : "") +
      '<div class="ch-people" id="chPeople"><div class="ch-loading"><span class="ch-spinner"></span></div></div>' +
      (group ? '<div class="ch-side__foot"><button type="button" class="ch-btn ch-btn--block" id="chCreateGroup">' + escapeHtml(t.i18nCreate) + "</button></div>" : "");
    loadPeople(group ? "group" : "start", "", "chPeople");
    var focus = document.getElementById(group ? "chGroupTitle" : "chPeopleSearch");
    if (focus) focus.focus();
  }

  function loadPeople(mode, query, targetId, conversationId) {
    var url = base + "people/?mode=" + mode + "&q=" + encodeURIComponent(query || "");
    if (state.candidatesOnly && mode !== "add") url += "&only=candidates";
    if (conversationId) url += "&conversation=" + conversationId;
    return request(url).then(function (html) {
      var target = document.getElementById(targetId);
      if (!target) return;
      target.innerHTML = html;
      target.querySelectorAll("[data-ch-person]").forEach(function (button) {
        if (state.picked[button.dataset.kind + ":" + button.dataset.id]) button.classList.add("is-picked");
      });
    }).catch(function (error) {
      var target = document.getElementById(targetId);
      if (target) target.innerHTML = '<div class="ch-empty-list"><p>' + escapeHtml(error.message) + "</p></div>";
    });
  }

  function renderChips() {
    var chips = document.getElementById("chChips");
    if (!chips) return;
    chips.innerHTML = Object.keys(state.picked).map(function (key) {
      return '<button type="button" class="ch-chip" data-ch-unpick="' + key + '">' + escapeHtml(state.picked[key]) + ' <i class="fas fa-times"></i></button>';
    }).join("");
  }

  function pickedFields() {
    var fields = { employees: [], candidates: [] };
    Object.keys(state.picked).forEach(function (key) {
      var parts = key.split(":");
      fields[parts[0]].push(parts[1]);
    });
    return fields;
  }

  // ---------------------------------------------------------------- right column

  function openConversation(id) {
    state.conversation = id;
    markActive();
    panel.classList.add("is-thread");
    var render = ++state.renders;
    return request(base + "c/" + id + "/").then(function (html) {
      if (String(state.conversation) !== String(id) || render !== state.renders) return;
      main.innerHTML = html;
      scrollToBottom();
      bindComposer();
      refreshList();
      refreshDot();
    }).catch(function (error) {
      if (error.status === 404) {
        state.conversation = null;
        backToList();
        refreshList();
        return;
      }
      main.innerHTML = '<div class="ch-empty-main"><p>' + escapeHtml(error.message) + "</p></div>";
    });
  }

  function backToList() {
    panel.classList.remove("is-thread");
    state.conversation = null;
    main.innerHTML = "";
    markActive();
  }

  function refreshMessages() {
    var body = document.getElementById("chThreadBody");
    if (!body || !state.conversation) return Promise.resolve();
    var nearBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 120;
    var render = ++state.renders;
    return request(base + "c/" + state.conversation + "/messages/?read=" + (state.open ? "1" : "0")).then(function (html) {
      var current = document.getElementById("chThreadBody");
      if (!current || render !== state.renders) return;
      current.innerHTML = html;
      if (nearBottom) scrollToBottom();
    }).catch(function (error) {
      if (error.status === 404) openConversation(state.conversation);
    });
  }

  function scrollToBottom() {
    var body = document.getElementById("chThreadBody");
    if (body) body.scrollTop = body.scrollHeight;
  }

  function bindComposer() {
    var form = document.getElementById("chComposer");
    if (!form) return;
    var input = document.getElementById("chInput");
    var file = document.getElementById("chFile");
    var counter = document.getElementById("chCounter");
    var max = parseInt(form.dataset.max, 10) || 2000;
    var maxMb = parseInt(form.dataset.maxMb, 10) || 10;

    function autosize() {
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 140) + "px";
      input.style.overflowY = input.scrollHeight > 140 ? "auto" : "hidden";
      var length = input.value.length;
      counter.hidden = length < max * 0.8;
      counter.textContent = length + " / " + max;
      counter.classList.toggle("is-over", length > max);
    }

    input.addEventListener("input", function () {
      autosize();
      sendTyping();
    });
    input.addEventListener("keydown", function (event) {
      // on touch keyboards Enter is a new line, as in other chat apps; the send button sends
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && !touchKeyboard.matches) {
        event.preventDefault();
        form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event("submit", { cancelable: true }));
      }
    });
    file.addEventListener("change", function () {
      var chip = document.getElementById("chFileChip");
      if (file.files.length) {
        if (file.files[0].size > maxMb * 1024 * 1024) {
          showComposerError(drawer.dataset.i18nError);
          file.value = "";
          chip.hidden = true;
          return;
        }
        document.getElementById("chFileName").textContent = file.files[0].name;
        chip.hidden = false;
      } else {
        chip.hidden = true;
      }
    });
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var text = input.value.trim();
      if (!text && !file.files.length) return;
      var send = document.getElementById("chSend");
      send.disabled = true;
      var data = new FormData();
      data.append("body", text);
      if (file.files.length) data.append("attachment", file.files[0]);
      var render = ++state.renders;
      post(base + "c/" + state.conversation + "/send/", data).then(function (html) {
        input.value = "";
        file.value = "";
        document.getElementById("chFileChip").hidden = true;
        hideComposerError();
        autosize();
        var body = document.getElementById("chThreadBody");
        if (body && render === state.renders) body.innerHTML = html;
        scrollToBottom();
        refreshList();
        // the "messages left today" line, if any, changes with each send
        if (form.querySelector(".ch-composer__foot span:not(.ch-hint):not(.ch-counter)")) {
          openConversation(state.conversation);
        }
      }).catch(function (error) {
        showComposerError(error.message);
      }).finally(function () {
        send.disabled = false;
        input.focus();
      });
    });
    input.focus();
  }

  function showComposerError(text) {
    var box = document.getElementById("chComposerError");
    if (!box) return alert(text);
    box.textContent = text;
    box.hidden = false;
  }

  function hideComposerError() {
    var box = document.getElementById("chComposerError");
    if (box) box.hidden = true;
  }

  function showGroupInfo(id) {
    request(base + "c/" + id + "/info/").then(function (html) {
      main.innerHTML = html;
      var search = document.getElementById("chAddSearch");
      if (search) {
        state.picked = {};
        search.addEventListener("input", debounce(function () {
          if (!search.value.trim()) {
            document.getElementById("chAddResults").innerHTML = "";
            return;
          }
          loadPeople("add", search.value, "chAddResults", id);
        }, 250));
      }
    }).catch(function (error) { alert(error.message); });
  }

  // ---------------------------------------------------------------- typing

  function sendTyping() {
    var now = Date.now();
    if (!state.socketOpen || !state.conversation || now - state.lastTyping < 2500) return;
    state.lastTyping = now;
    try {
      state.socket.send(JSON.stringify({ type: "typing", conversation: state.conversation }));
    } catch (e) { /* closed between the check and the send */ }
  }

  function showTyping(conversation, name) {
    var key = String(conversation);
    var label = (name ? name.split(" ")[0] + " " : "") + t.i18nTyping;
    var sub = document.getElementById("chThreadSub");
    var preview = side.querySelector('[data-ch-preview="' + key + '"]');
    var previewText = preview ? preview.innerHTML : null;
    if (String(state.conversation) === key && sub) {
      sub.textContent = label;
      sub.classList.add("is-typing");
    }
    if (preview) {
      if (!preview.dataset.original) preview.dataset.original = previewText;
      preview.textContent = label;
      preview.classList.add("is-typing");
    }
    clearTimeout(state.typingTimers[key]);
    state.typingTimers[key] = setTimeout(function () {
      var currentSub = document.getElementById("chThreadSub");
      if (currentSub && String(state.conversation) === key) {
        currentSub.textContent = currentSub.dataset.default || "";
        currentSub.classList.remove("is-typing");
      }
      var currentPreview = side.querySelector('[data-ch-preview="' + key + '"]');
      if (currentPreview && currentPreview.dataset.original) {
        currentPreview.innerHTML = currentPreview.dataset.original;
        delete currentPreview.dataset.original;
        currentPreview.classList.remove("is-typing");
      }
    }, 4000);
  }

  // ---------------------------------------------------------------- websocket + fallback poll

  function connect() {
    if (!window.WebSocket) return;
    var protocol = location.protocol === "https:" ? "wss:" : "ws:";
    var socket;
    try {
      socket = new WebSocket(protocol + "//" + location.host + "/ws/chat-inbox/");
    } catch (e) {
      return;
    }
    state.socket = socket;
    socket.onopen = function () {
      state.socketOpen = true;
      state.socketRetries = 0;
    };
    socket.onclose = function () {
      state.socketOpen = false;
      // back off while the server is unreachable (5s, 10s, 20s ... up to 2 min) instead of
      // retrying every few seconds forever; the fallback poll keeps the dot fresh meanwhile
      var retries = state.socketRetries = (state.socketRetries || 0) + 1;
      var wait = Math.min(120000, 5000 * Math.pow(2, retries - 1));
      setTimeout(connect, wait + Math.random() * 3000);
    };
    socket.onmessage = function (event) {
      var data;
      try { data = JSON.parse(event.data); } catch (e) { return; }
      if (data.type === "typing") return showTyping(data.conversation, data.name);
      if (data.type === "read") return refreshDot();
      // "message" or "conversation"
      if (state.open && String(data.conversation) === String(state.conversation)) {
        // read the open conversation first, so the list and the dot do not count it as unread
        if (data.type === "conversation") openConversation(state.conversation);
        else refreshMessages().then(function () { refreshList(); refreshDot(); });
        return;
      }
      if (state.open) refreshList();
      refreshDot();
    };
  }

  setInterval(function () {
    if (state.socketOpen || document.hidden) return;
    refreshDot();
    if (state.open) refreshMessages().then(refreshList);
  }, 20000);

  // ---------------------------------------------------------------- clicks and inputs

  navBtn.addEventListener("click", function (event) {
    event.preventDefault();
    state.open ? closeDrawer() : openDrawer();
  });

  // any other button on the page can open the panel: data-ch-launch, or data-ch-launch="<conversation id>"
  document.addEventListener("click", function (event) {
    var launcher = event.target.closest("[data-ch-launch]");
    if (!launcher || drawer.contains(launcher)) return;
    event.preventDefault();
    if (launcher.dataset.chLaunch) state.conversation = launcher.dataset.chLaunch;
    if (!state.open) openDrawer();
    else if (state.conversation) openConversation(state.conversation);
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && state.open && !drawer.querySelector(".ch-confirm")) closeDrawer();
  });

  drawer.addEventListener("click", function (event) {
    var target = event.target.closest(
      "[data-ch-close],[data-ch-open],[data-ch-view],[data-ch-back],[data-ch-person],[data-ch-unpick]," +
      "[data-ch-delete],[data-ch-info],[data-ch-leave],[data-ch-remove],[data-ch-admin],[data-ch-clear-file],[data-ch-rm],#chCreateGroup"
    );
    if (!target || !drawer.contains(target)) return;
    var d = target.dataset;

    if ("chClose" in d) return closeDrawer();
    if ("chOpen" in d) return openConversation(d.chOpen);
    if ("chBack" in d) return backToList();
    if ("chRm" in d) {
      return post(base + "reporting-manager/", {}).then(function (data) {
        showList();
        openConversation(data.conversation);
      }).catch(function (error) { alert(error.message); });
    }
    if ("chView" in d) {
      if (d.chView === "list") return showList();
      return showPicker(d.chView);
    }
    if ("chClearFile" in d) {
      var file = document.getElementById("chFile");
      if (file) file.value = "";
      document.getElementById("chFileChip").hidden = true;
      return;
    }
    if ("chPerson" in d) {
      var key = d.kind + ":" + d.id;
      if (state.view === "new-chat") {
        var fields = {};
        fields[d.kind] = d.id;
        return post(base + "start/", fields).then(function (data) {
          showList();
          openConversation(data.conversation);
        }).catch(function (error) { alert(error.message); });
      }
      if (document.getElementById("chAddResults") && document.getElementById("chAddResults").contains(target)) {
        var conversation = document.getElementById("chAddSearch").dataset.conversation;
        var addFields = {};
        addFields[d.kind] = d.id;
        return post(base + "c/" + conversation + "/members/add/", addFields).then(function () {
          showGroupInfo(conversation);
        }).catch(function (error) { alert(error.message); });
      }
      if (state.picked[key]) delete state.picked[key];
      else state.picked[key] = d.name;
      target.classList.toggle("is-picked", !!state.picked[key]);
      return renderChips();
    }
    if ("chUnpick" in d) {
      delete state.picked[d.chUnpick];
      var button = side.querySelector('[data-ch-person][data-kind="' + d.chUnpick.split(":")[0] + '"][data-id="' + d.chUnpick.split(":")[1] + '"]');
      if (button) button.classList.remove("is-picked");
      return renderChips();
    }
    if (target.id === "chCreateGroup") {
      var title = (document.getElementById("chGroupTitle") || {}).value || "";
      var picked = pickedFields();
      if (!picked.employees.length && !picked.candidates.length) return alert(t.i18nPick);
      target.disabled = true;
      return post(base + "group/new/", Object.assign({ title: title }, picked)).then(function (data) {
        showList();
        openConversation(data.conversation);
      }).catch(function (error) {
        alert(error.message);
        target.disabled = false;
      });
    }
    if ("chDelete" in d) {
      return askConfirm(t.i18nDelete, t.i18nDeleteOk).then(function (yes) {
        if (!yes) return;
        return post(base + "m/" + d.chDelete + "/delete/", {}).then(function () {
          refreshMessages();
          refreshList();
        });
      }).catch(function (error) { alert(error.message); });
    }
    if ("chInfo" in d) return showGroupInfo(d.chInfo);
    if ("chLeave" in d) {
      return askConfirm(t.i18nLeave, t.i18nLeaveOk).then(function (yes) {
        if (!yes) return;
        return post(base + "c/" + d.chLeave + "/leave/", {}).then(function () {
          backToList();
          showList();
        });
      }).catch(function (error) { alert(error.message); });
    }
    if ("chRemove" in d || "chAdmin" in d) {
      var id = state.conversation;
      var action = "chRemove" in d ? "remove" : "admin";
      var asked = action === "remove" ? askConfirm(t.i18nRemove, t.i18nRemoveOk) : Promise.resolve(true);
      return asked.then(function (yes) {
        if (!yes) return;
        return post(base + "c/" + id + "/members/" + (d.chRemove || d.chAdmin) + "/" + action + "/", {}).then(function () {
          showGroupInfo(id);
        });
      }).catch(function (error) { alert(error.message); });
    }
  });

  drawer.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && event.target.matches("[data-ch-info]")) showGroupInfo(event.target.dataset.chInfo);
  });

  drawer.addEventListener("submit", function (event) {
    var form = event.target.closest("[data-ch-rename]");
    if (!form) return;
    event.preventDefault();
    var id = form.dataset.chRename;
    post(base + "c/" + id + "/rename/", { title: form.title.value }).then(function () {
      showGroupInfo(id);
      refreshList();
    }).catch(function (error) { alert(error.message); });
  });

  drawer.addEventListener("change", function (event) {
    if (event.target.id !== "chCandidatesOnly") return;
    state.candidatesOnly = event.target.checked;
    var search = document.getElementById("chPeopleSearch");
    loadPeople(state.view === "new-group" ? "group" : "start", search ? search.value : "", "chPeople");
  });

  drawer.addEventListener("input", debounce(function (event) {
    if (event.target.id === "chListSearch") {
      state.listQuery = event.target.value;
      refreshList();
    } else if (event.target.id === "chPeopleSearch") {
      loadPeople(state.view === "new-group" ? "group" : "start", event.target.value, "chPeople");
    }
  }, 250));

  refreshDot();
  connect();
})();

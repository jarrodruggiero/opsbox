/* The live half of the manager page: the terminals, keeping the state current
   without a reload, the confirm, and uploading several files at once. Everything
   else on the page is a plain form that works without this file, one file's
   upload included. */
(function () {
  "use strict";

  var tokenMeta = document.querySelector('meta[name="csrf-token"]');
  var csrf = tokenMeta ? tokenMeta.content : "";

  function post(path, fields) {
    var form = new URLSearchParams(fields || {});
    form.set("csrf", csrf);
    return fetch(path, { method: "POST", body: form, headers: { "X-Opsbox-Fetch": "1" } });
  }

  function notice(text, bad) {
    var box = document.getElementById("notice");
    if (!box) { return; }
    box.textContent = text;
    box.classList.toggle("bad", Boolean(bad));
    box.hidden = false;
  }

  /* ── the confirm: a form with data-confirm asks first, in its own words ── */

  var dialog = document.getElementById("confirm");
  var waiting = null;

  function ask(form) {
    waiting = form;
    document.getElementById("confirm-text").textContent = form.dataset.confirm;
    document.getElementById("confirm-ok").textContent = form.querySelector("button").textContent;
    dialog.showModal();
  }

  // Dismissed with Escape or a phone's back gesture: nothing to carry out later.
  if (dialog) { dialog.addEventListener("cancel", function () { waiting = null; }); }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (form.getAttribute("method") === "dialog") {
      // Only this popup's buttons answer it: Paste's has an OK of its own.
      if (form.closest("dialog") !== dialog) { return; }
      // The popup's own buttons say which, and it closes itself. Not its close
      // event: Chrome fires that in an animation frame, which may never come.
      var asked = waiting;
      waiting = null;
      if (asked && event.submitter && event.submitter.value === "ok") {
        asked.dataset.confirmed = "1";
        setTimeout(function () { asked.requestSubmit(); }, 0);
      }
      return;
    }
    if (form.dataset.confirm && form.dataset.confirmed !== "1" && dialog) {
      event.preventDefault();
      ask(form);
      return;
    }
    delete form.dataset.confirmed;
    if (form.hasAttribute("data-fetch")) {
      // A button that changes Remote Control leaves the page, and so the
      // terminal and its scrollback, where they are.
      event.preventDefault();
      fetch(form.action, {
        method: "POST",
        body: new URLSearchParams(new FormData(form)),
        headers: { "X-Opsbox-Fetch": "1" }
      }).then(function (response) {
        if (response.ok) { return null; }
        return response.json().then(function (reply) { notice(reply.error, true); });
      }).catch(function () {}).then(refresh);
    }
  });

  /* ── signing in: pasting the code is the last step ─────────────────────── */

  var code = document.getElementById("code");
  if (code) {
    code.addEventListener("paste", function () {
      // After the paste has landed in the field.
      setTimeout(function () {
        if (code.value.trim().length >= 8) { code.form.requestSubmit(); }
      }, 0);
    });
    // Back from the claude.ai tab, ready for the paste.
    window.addEventListener("focus", function () { code.focus(); });
    code.form.addEventListener("submit", function () {
      var finish = code.form.querySelector("button");
      finish.textContent = "Signing in\u2026";
      finish.disabled = true;
      code.readOnly = true;
    });
  }

  var finishingCodexSignIn = false;
  var codexFinish = document.querySelector('form[action="/signin/codex/finish"]');
  if (codexFinish) {
    codexFinish.addEventListener("submit", function (event) {
      if (finishingCodexSignIn) { event.preventDefault(); }
      finishingCodexSignIn = true;
    });
    window.addEventListener("pageshow", function () { finishingCodexSignIn = false; });
  }

  /* ── small things ──────────────────────────────────────────────────────── */

  var faded = document.querySelector("[data-fades]");
  if (faded) { setTimeout(function () { faded.hidden = true; }, 5000); }

  // navigator.clipboard only exists in a secure context, and this page is
  // usually plain HTTP on a LAN address, so fall back to selecting the text.
  function copyText(text) {
    if (window.isSecureContext && navigator.clipboard) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.className = "offscreen";
      document.body.appendChild(area);
      area.select();
      var copied = false;
      try { copied = document.execCommand("copy"); } catch (err) { copied = false; }
      document.body.removeChild(area);
      if (copied) { resolve(); } else { reject(new Error("copy refused")); }
    });
  }

  document.querySelectorAll("[data-copy]").forEach(function (button) {
    button.addEventListener("click", function () {
      var label = button.textContent;
      function show(text) {
        button.textContent = text;
        setTimeout(function () { button.textContent = label; }, 1500);
      }
      copyText(button.dataset.copy).then(function () { show("Copied"); }).catch(function () { show("Copy failed"); });
    });
  });

  /* ── uploading: several files or a folder, each file its own request ───── */

  var uploadForm = document.getElementById("upload-form");

  if (uploadForm) {
    // More than this is more likely the wrong folder than a plan.
    var MAX_PICK = 1000;
    var fileInput = document.getElementById("file-input");
    var filePath = document.getElementById("file-path");
    var pathLabel = document.getElementById("path-label");
    var pickedText = document.getElementById("file-picked");
    var uploadResult = document.getElementById("upload-result");
    var uploadButton = uploadForm.querySelector("button.primary");
    var chooseFiles = document.getElementById("choose-files");
    var chooseFolder = document.getElementById("choose-folder");
    var folderInput = document.createElement("input");
    var nothingPicked = pickedText.textContent;
    var pathWord = pathLabel.textContent;
    var pathExample = filePath.placeholder;
    var picked = [];
    var pickedFolder = false;
    var suggested = "";
    // Where Replace's file goes. Kept apart from what's chosen, so that a Replace,
    // refused or cancelled, leaves the next Upload as it was.
    var replaceTo = null;
    var uploading = false;

    // A browser's dialog picks files or a folder, never both, so there are two.
    // No name on this one: what's sent is put together below, a file at a time.
    folderInput.type = "file";
    folderInput.webkitdirectory = true;
    folderInput.hidden = true;
    uploadForm.appendChild(folderInput);
    fileInput.multiple = true;
    fileInput.required = false;
    filePath.required = false;
    fileInput.hidden = true;
    document.getElementById("file-pickers").hidden = false;
    var fileLabel = document.querySelector('label[for="file-input"]');
    fileLabel.htmlFor = "choose-files";
    fileLabel.textContent = "Files";

    // In the form, by the button: the notice at the top of the page is out of sight.
    var say = function (text, bad) {
      uploadResult.textContent = text;
      uploadResult.classList.toggle("bad", Boolean(bad));
      uploadResult.hidden = false;
      uploadResult.scrollIntoView({ block: "nearest" });
    };

    var forget = function () {
      picked = [];
      pickedFolder = false;
      suggested = "";
      filePath.value = "";
      fileInput.value = "";
      folderInput.value = "";
      pickedText.textContent = nothingPicked;
      pathLabel.textContent = pathWord;
      filePath.placeholder = pathExample;
    };

    var choose = function (list, fromFolder) {
      var files = Array.prototype.slice.call(list);
      if (files.length > MAX_PICK) {
        say("That's " + files.length + " files, and the page takes " + MAX_PICK + " at a time.", true);
        return;
      }
      uploadResult.hidden = true;
      picked = files;
      // A browser with no folder picker hands back plain files.
      pickedFolder = fromFolder && Boolean(files[0].webkitRelativePath);
      var one = files.length === 1 && !pickedFolder;
      var count = files.length + (files.length === 1 ? " file" : " files");
      pickedText.textContent = one ? files[0].name
        : pickedFolder ? files[0].webkitRelativePath.split("/")[0] + ": " + count : count;
      // One file's path is the file's own. Otherwise it's the folder they go in.
      pathLabel.textContent = one ? pathWord : "Folder on the box";
      filePath.placeholder = one ? pathExample : "~/.kube/";
      // Typed over, the path is the person's. Otherwise it follows what's chosen.
      if (!filePath.value || filePath.value === suggested) {
        suggested = one ? "~/" + files[0].name : "~/";
        filePath.value = suggested;
      }
      filePath.focus();
    };

    // What to send for what's chosen, or null when it has nowhere to go.
    var jobsForChoice = function () {
      if (picked.length === 1 && !pickedFolder) {
        return [{ file: picked[0], path: filePath.value, folder: false }];
      }
      var folder = filePath.value.trim();
      if (!folder) { return null; }
      if (folder.slice(-1) !== "/") { folder += "/"; }
      return picked.map(function (file) {
        return { file: file, path: folder + (file.webkitRelativePath || file.name), folder: pickedFolder };
      });
    };

    // In place, so that the terminal and its scrollback stay where they are.
    var redrawList = function () {
      fetch("/").then(function (response) {
        return response.ok ? response.text() : null;
      }).then(function (page) {
        if (!page) { return; }
        var list = "#files .rows, #files .empty";
        var fresh = new DOMParser().parseFromString(page, "text/html").querySelector(list);
        var current = document.querySelector(list);
        // Not under an open confirm: the form it answers for would be gone.
        if (fresh && current && !dialog.open) {
          var scrolled = current.scrollTop;
          current.replaceWith(fresh);
          fresh.scrollTop = scrolled;
        }
      }).catch(function () {});
    };

    var busy = function (on) {
      uploading = on;
      uploadButton.disabled = on;
      chooseFiles.disabled = on;
      chooseFolder.disabled = on;
      filePath.readOnly = on;
    };

    // keepChoice: Replace's file, sent without disturbing what's chosen.
    var uploadAll = function (jobs, keepChoice) {
      var label = uploadButton.textContent;
      var limit = Number(uploadForm.dataset.maxFile);
      var refused = [];
      var done = 0;
      var stopped = false;
      busy(true);
      uploadResult.hidden = true;

      var finish = function () {
        busy(false);
        uploadButton.textContent = label;
        if (!refused.length) {
          say(jobs.length === 1 ? "Uploaded." : "Uploaded " + jobs.length + " files.");
        } else {
          // Every reason, for whoever opens the browser's console.
          refused.forEach(function (reason) { console.warn(reason); });
          var more = refused.length > 3 ? " And " + (refused.length - 3) + " more." : "";
          say((done ? "Uploaded " + done + " of " + jobs.length + ". " : "") + refused.slice(0, 3).join(" ") + more, true);
        }
        // With nothing saved the choice stays, so that the path can be corrected.
        if (done) {
          if (!keepChoice) { forget(); }
          redrawList();
        }
      };

      var refuse = function (job, why) {
        refused.push((job.path ? job.path + ": " : "") + why);
      };

      var send = function (job) {
        var body = new FormData();
        body.append("csrf", csrf);
        body.append("path", job.path);
        if (job.folder) { body.append("folder", "1"); }
        body.append("file", job.file);
        return fetch(uploadForm.action, {
          method: "POST",
          body: body,
          headers: { "X-Opsbox-Fetch": "1" }
        }).then(function (response) {
          if (response.ok) {
            done += 1;
            return null;
          }
          // Signed out: every other file would only fail the same way.
          stopped = response.status === 403;
          return response.text().then(function (text) {
            var why = text;
            try { why = JSON.parse(text).error || text; } catch (err) { why = text; }
            refuse(job, why);
          });
        }).catch(function () {
          refuse(job, "Couldn't be sent.");
        });
      };

      var next = function (index) {
        if (index >= jobs.length || stopped) {
          finish();
          return;
        }
        uploadButton.textContent = "Uploading " + (index + 1) + " of " + jobs.length + "…";
        var job = jobs[index];
        // Not sent: it would only be refused, after all of it had gone.
        if (job.file.size > limit) {
          var displayLimit = limit % 1048576 === 0 ? (limit / 1048576) + " MiB" : limit + " byte";
          refuse(job, "That file is over the " + displayLimit + " limit.");
          next(index + 1);
          return;
        }
        send(job).then(function () { next(index + 1); });
      };
      next(0);
    };

    var openFiles = function () {
      // A browser may never have said that Replace's dialog was cancelled.
      replaceTo = null;
      fileInput.multiple = true;
      // So that choosing the same file again still counts as a change.
      fileInput.value = "";
      fileInput.click();
    };

    chooseFiles.addEventListener("click", openFiles);
    chooseFolder.addEventListener("click", function () {
      folderInput.value = "";
      folderInput.click();
    });

    // Replace knows where the file goes, so choosing one is the last step. On the
    // document, because uploading redraws the list these buttons are in.
    document.addEventListener("click", function (event) {
      var button = event.target.closest("[data-replace]");
      if (!button || uploading) { return; }
      replaceTo = button.dataset.replace;
      fileInput.multiple = false;
      fileInput.value = "";
      fileInput.click();
    });

    fileInput.addEventListener("cancel", function () {
      replaceTo = null;
      fileInput.multiple = true;
    });
    fileInput.addEventListener("change", function () {
      if (!fileInput.files.length || uploading) { return; }
      if (replaceTo !== null) {
        var to = replaceTo;
        replaceTo = null;
        fileInput.multiple = true;
        uploadAll([{ file: fileInput.files[0], path: to, folder: false }], true);
        return;
      }
      choose(fileInput.files, false);
    });
    folderInput.addEventListener("change", function () {
      if (uploading) { return; }
      if (folderInput.files.length) {
        choose(folderInput.files, true);
      } else {
        say("That folder has no files.", true);
      }
    });

    uploadForm.addEventListener("submit", function (event) {
      event.preventDefault();
      if (!picked.length) {
        openFiles();
        return;
      }
      var jobs = jobsForChoice();
      if (jobs) {
        uploadAll(jobs, false);
      } else {
        say("Say where they go, such as ~/.kube/.", true);
      }
    });

    // Leaving now would drop the files not sent yet, with nothing to say so.
    window.addEventListener("beforeunload", function (event) {
      if (uploading) {
        event.preventDefault();
        event.returnValue = "";
      }
    });
  }

  var envName = document.getElementById("env-name");
  var envValue = document.getElementById("env-value");
  var envHidden = document.getElementById("env-hidden");
  if (envName && envValue && envHidden) {
    // The server hides these whatever the box says; ticking it shows that early.
    var secretName = /token|secret|passw|passphrase|credential|private|api_?key|_key$|^key$|_pat$|auth$/i;
    envName.addEventListener("input", function () {
      if (secretName.test(envName.value)) { envHidden.checked = true; }
      showHidden();
    });
    envHidden.addEventListener("change", showHidden);
    function showHidden() { envValue.type = envHidden.checked ? "password" : "text"; }
  }

  /* ── the terminals ─────────────────────────────────────────────────────── */

  function b64(text) {
    var raw = atob(text);
    var bytes = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) { bytes[i] = raw.charCodeAt(i); }
    return bytes;
  }

  function makeTerminal(pane, routes, hooks) {
    var term = new window.Terminal({
      cursorBlink: true,
      disableStdin: !routes.input,
      fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace',
      fontSize: 13,
      scrollback: 5000,
      theme: {
        background: "#0b0f11",
        foreground: "#e6ebec",
        cursor: "#2dd4bf",
        cursorAccent: "#0b0f11",
        selectionBackground: "rgba(45, 212, 191, 0.3)"
      }
    });
    var fit = window.FitAddon ? new window.FitAddon.FitAddon() : null;
    if (fit) { term.loadAddon(fit); }
    term.open(pane);

    // A tap brings up a phone's keyboard. The focus has to come from inside the
    // touch itself, since a phone opens one only for focus a person gave, and
    // xterm keeps touches for its own scrolling, so the click a tap usually
    // becomes may never come. A swipe or a long press leaves the keyboard down,
    // and so does any touch on a terminal that takes no typing.
    var touched = null;
    pane.addEventListener("touchstart", function (event) {
      var touch = event.touches[0];
      touched = event.touches.length === 1 && routes.input ? { x: touch.clientX, y: touch.clientY, at: Date.now() } : null;
    }, { passive: true });
    pane.addEventListener("touchend", function (event) {
      var touch = event.changedTouches[0];
      if (touched && touch && Date.now() - touched.at < 500 &&
          Math.abs(touch.clientX - touched.x) < 10 && Math.abs(touch.clientY - touched.y) < 10) {
        term.focus();
      }
      touched = null;
    });
    pane.addEventListener("click", function () { term.focus(); });

    // Ctrl+C stays the terminal's. With text selected, Ctrl+Shift+C copies it.
    // Ctrl+V pastes, as everywhere else on Windows and Linux: left to the browser
    // it becomes the paste event xterm listens for, rather than a typed ^V.
    term.attachCustomKeyEventHandler(function (event) {
      if (event.type === "keydown" && event.ctrlKey && event.shiftKey && event.code === "KeyC" && term.hasSelection()) {
        copyText(term.getSelection()).catch(function () {});
        event.preventDefault();
        return false;
      }
      return !(event.type === "keydown" && event.ctrlKey && !event.altKey && event.code === "KeyV");
    });

    // One request at a time: separate connections could overtake each other,
    // and keystrokes arriving out of order are worse than a little latency.
    var typed = "";
    var sending = false;
    // xterm answers terminal queries it finds in what it's shown, as if typed.
    // In old output replayed after a reload, nobody asked: those answers would
    // land in whatever the process is waiting for now.
    var replaying = false;
    function send() {
      if (sending || !typed) { return; }
      var data = typed.slice(0, 1024);
      typed = typed.slice(data.length);
      sending = true;
      post(routes.input, Object.assign({ data: data }, routes.fields)).catch(function () {}).then(function () {
        sending = false;
        send();
      });
    }
    term.onData(function (data) {
      if (!routes.input || replaying || (hooks.onType && hooks.onType(data))) { return; }
      typed += data;
      send();
    });

    var resizing = null;
    term.onResize(function (size) {
      if (!routes.resize) { return; }
      clearTimeout(resizing);
      resizing = setTimeout(function () {
        post(routes.resize, Object.assign({ cols: size.cols, rows: size.rows }, routes.fields)).catch(function () {});
      }, 150);
    });

    var source = null;
    return {
      term: term,
      fit: function () { if (fit && !pane.hidden) { fit.fit(); } },
      connected: function () { return source !== null; },
      connect: function () {
        if (source) { return; }
        source = new EventSource(routes.stream);
        source.addEventListener("reset", function (event) {
          term.reset();
          replaying = true;
          term.write(b64(event.data), function () { replaying = false; });
        });
        source.onmessage = function (event) { term.write(b64(event.data)); };
        source.addEventListener("end", function () {
          source.close();
          source = null;
          if (hooks.onEnd) { hooks.onEnd(); }
        });
        // Refused outright rather than dropped, which the browser retries by itself.
        // The next status says whether that's worth another try (see reconnect).
        source.onerror = function () {
          if (source && source.readyState === EventSource.CLOSED) { source = null; }
        };
      },
      disconnect: function () {
        if (source) { source.close(); source = null; }
      }
    };
  }

  var panes = {};
  var tabs = {};
  var actions = {};
  document.querySelectorAll("[data-tab]").forEach(function (tab) {
    var name = tab.dataset.tab;
    panes[name] = document.getElementById(tab.getAttribute("aria-controls"));
    tabs[name] = tab;
    actions[name] = document.getElementById(name + "-actions");
  });
  var names = Object.keys(tabs);
  var terminals = {};
  var active = names[0];
  var remoteStatus = {};
  var pairing = document.getElementById("pair-result");
  var pairMessage = document.getElementById("pair-message");
  var shellEnded = false;
  var shellOpening = false;
  // Held conversations' states from the last status, by id, and each tab's title.
  var heldStatus = {};
  // What each of Codex's loaded conversations is doing, by id, and each Codex
  // tab's console: being opened, or ended.
  var codexStatus = {};
  var codexConsoles = {};
  // Codex tabs saved before a reload while Codex's list couldn't be had: kept
  // for when it can, rather than forgotten.
  var keptTabs = [];
  var titles = {};
  var strip = document.querySelector('#console [role="tablist"]');
  var frame = document.querySelector("#console .termframe");
  var panelhead = document.querySelector("#console .panelhead");
  var pasteButton = document.getElementById("term-paste");
  // A conversation's tab is named one of these and its id. Set here, with the
  // console's state: the tabs open before a reload come back before the code
  // for them further down has run.
  var CONVERSATION = "conversation:";
  var CODEX_CONVERSATION = "codex-conversation:";
  // What the conversation is doing, coloured as in Claude Code's own list of
  // sessions; Codex's states use the same words. Shapes as well as colours:
  // never colour alone.
  var ACTIVITY = {
    working: ["◐", "Working…"],
    ready: ["●", "Ready"],
    waiting: ["?", "Waiting for you"],
    shell: ["$", "Running a shell command"],
    error: ["!", "Stopped by an error"]
  };

  function clearPairing() {
    if (pairing && !pairing.hidden) {
      pairing.hidden = true;
      pairMessage.textContent = "";
    }
  }

  function openShell(replace) {
    if (shellOpening) { return; }
    var shell = terminals.shell;
    var ended = shellEnded;
    shellEnded = false;
    shellOpening = true;
    shell.fit();
    if (replace) { shell.disconnect(); }
    post(replace ? "/shell/restart" : "/shell/open", { cols: shell.term.cols, rows: shell.term.rows }).then(function (response) {
      shellOpening = false;
      if (response.ok) {
        if (replace) { shell.term.reset(); }
        if (active === "shell" && !document.hidden) { shell.connect(); }
      } else {
        shellEnded = ended;
        response.json().then(function (reply) { notice(reply.error, true); });
        refresh();
      }
    }).catch(function () {
      shellOpening = false;
      shellEnded = ended;
      notice("Couldn't reach the shell.", true);
      refresh();
    });
  }

  function shellGone() {
    shellEnded = true;
    terminals.shell.term.write("\r\n\x1b[2mThe shell has ended. Press Enter for a new one.\x1b[0m\r\n");
  }

  // A stream the server refused stays closed, whatever the reason (a proxy's 503
  // during a restart, say), so the status decides: Remote Control's always comes
  // back, and a shell's only if the shell is still there.
  function reconnect(status) {
    var current = terminals[active];
    if (!current || current.connected() || document.hidden) { return; }
    if (codexConversationOf(active)) {
      if (!codexConsoles[active].ended) { openCodexConsole(active); }
    } else if (active !== "shell") {
      current.connect();
    } else if (!shellEnded && !shellOpening) {
      if (status.shell.open) { current.connect(); } else { shellGone(); }
    }
  }

  function terminal(name) {
    if (terminals[name]) { return terminals[name]; }
    var id = conversationOf(name);
    if (id) {
      terminals[name] = makeTerminal(panes[name], {
        stream: "/conversations/console?id=" + encodeURIComponent(id),
        input: "/conversations/input",
        resize: "/conversations/resize",
        fields: { id: id }
      // Ended, in the app or on another page: its tab has nothing more to show.
      }, { onEnd: function () { removeConversationTab(name); } });
    } else if (codexConversationOf(name)) {
      var codexId = codexConversationOf(name);
      codexConsoles[name] = { opening: false, ended: false };
      terminals[name] = makeTerminal(panes[name], {
        stream: "/codex/conversations/console?id=" + encodeURIComponent(codexId),
        input: "/codex/conversations/input",
        resize: "/codex/conversations/resize",
        fields: { id: codexId }
      }, {
        onEnd: function () { codexConsoleEnded(name); },
        onType: function (data) {
          var state = codexConsoles[name];
          if (state.opening) { return true; }
          if (!state.ended) { return false; }
          if (data === "\r") { terminals[name].term.reset(); openCodexConsole(name); }
          return true;
        }
      });
    } else if (name === "rc") {
      terminals.rc = makeTerminal(panes.rc, { stream: "/console", input: "/console/input", resize: "/console/resize" }, {});
    } else if (name === "codex") {
      terminals.codex = makeTerminal(panes.codex, { stream: "/codex/console" }, {});
    } else {
      terminals.shell = makeTerminal(panes.shell, { stream: "/shell/stream", input: "/shell/input", resize: "/shell/resize" }, {
        onEnd: shellGone,
        onType: function (data) {
          if (shellOpening) { return true; }
          if (!shellEnded) { return false; }
          if (data === "\r") { terminals.shell.term.reset(); openShell(); }
          return true;
        }
      });
    }
    return terminals[name];
  }

  // Focus goes to the terminal shown, unless *focus* is false.
  function show(name, focus) {
    active = name;
    names.forEach(function (other) {
      panes[other].hidden = other !== name;
      actions[other].hidden = other !== name;
      tabs[other].setAttribute("aria-selected", other === name ? "true" : "false");
      // Only the visible terminal holds a stream: a browser allows six
      // connections to a server over plain HTTP, and every tab shares them.
      if (other !== name && terminals[other]) { terminals[other].disconnect(); }
    });
    var isNew = !terminals[name];
    var current = terminal(name);
    current.fit();
    if (name === "shell" && (isNew || !current.connected()) && !shellEnded) {
      openShell();
    } else if (codexConversationOf(name)) {
      if (!current.connected() && !codexConsoles[name].ended) { openCodexConsole(name); }
    } else if (name !== "shell") {
      current.connect();
    }
    showStatus();
    remember("opsbox-console-tab", name);
    reveal(tabs[name]);
    // Codex's console only shows: nothing to paste into.
    if (pasteButton) { pasteButton.hidden = name === "codex"; }
    if (focus !== false) { current.term.focus(); }
  }

  // The chosen tab brought into the strip's view. Sideways only: scrollIntoView
  // would move the page as well.
  function reveal(tab) {
    var box = strip.getBoundingClientRect();
    var place = tab.getBoundingClientRect();
    if (place.left < box.left) {
      strip.scrollLeft -= box.left - place.left;
    } else if (place.right > box.right) {
      strip.scrollLeft += place.right - box.right;
    }
  }

  function wireTab(name) {
    tabs[name].addEventListener("click", function () { show(name); });
    tabs[name].addEventListener("keydown", function (event) {
      var delta = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!delta) { return; }
      event.preventDefault();
      var next = names[(names.indexOf(name) + delta + names.length) % names.length];
      show(next);
      tabs[next].focus();
    });
  }

  if (active && window.Terminal) {
    names.forEach(wireTab);
    restoreConversationTabs();
    // What each conversation is doing, now rather than at the next poll. Once
    // this script has finished: the poll's own state is set up further down.
    if (names.some(isConversationTab)) { setTimeout(refresh, 0); }
    document.addEventListener("click", function (event) {
      var button = event.target.closest("[data-console], [data-codex-console]");
      if (!button) { return; }
      var name = addConversationTab(tabFor(button), openConversations()[tabFor(button)] || "Untitled");
      // Scrolled first: focus then leaves the prompt where the browser puts
      // it, clear of a phone's keyboard.
      document.getElementById("console").scrollIntoView({ block: "start" });
      show(name);
      refresh();
    });
    document.getElementById("shell-restart").addEventListener("click", function () { openShell(true); });
    if (pairing) {
      var pairButton = document.getElementById("codex-pair");
      document.getElementById("pair-dismiss").addEventListener("click", function () {
        clearPairing();
        (pairButton.disabled ? tabs.codex : pairButton).focus();
      });
      pairButton.addEventListener("click", function () {
        pairButton.disabled = true;
        pairing.hidden = false;
        pairMessage.textContent = "Creating a pairing code…";
        post("/codex/pair", {}).then(function (response) { return response.json(); }).then(function (reply) {
          if (!pairing.hidden) {
            pairMessage.textContent = reply.code ? "Enter " + reply.code + " in the ChatGPT app to pair this box." : reply.error;
          }
        }).catch(function () {
          if (!pairing.hidden) { pairMessage.textContent = "Couldn't create a pairing code."; }
        }).finally(function () { pairButton.disabled = false; });
      });
    }
    window.addEventListener("resize", function () {
      if (terminals[active]) { terminals[active].fit(); }
    });
    show(active);
    // The page opens with its forms in reach, not with the keyboard in a terminal.
    if (document.activeElement) { document.activeElement.blur(); }

    document.addEventListener("visibilitychange", function () {
      // Hidden tabs give their connections back; coming back replays what was missed.
      Object.keys(terminals).forEach(function (name) {
        if (document.hidden) {
          terminals[name].disconnect();
        } else if (name === active && codexConversationOf(name)) {
          // Opened first: it may have been closed while nobody was looking.
          if (!codexConsoles[name].ended) { openCodexConsole(name); }
        } else if (name === active && !(name === "shell" && (shellEnded || shellOpening))) {
          terminals[name].connect();
        }
      });
      if (!document.hidden) { refresh(); }
    });
  }

  /* ── a held conversation's console: a tab of its own, beside the others ── */

  // Only for the conversations whose Console was clicked, and kept through a
  // reload, as Open and Close on this page are. How
  // they're named and shown is with the console's own state, above.

  function has(map, key) { return Object.prototype.hasOwnProperty.call(map, key); }

  function idAfter(prefix, name) {
    return typeof name === "string" && name.indexOf(prefix) === 0 && name.length > prefix.length ? name.slice(prefix.length) : null;
  }

  // A Claude Code conversation's id, from its tab's name; null for any other tab.
  function conversationOf(name) { return idAfter(CONVERSATION, name); }

  // The same for one of Codex's.
  function codexConversationOf(name) { return idAfter(CODEX_CONVERSATION, name); }

  function isConversationTab(name) { return Boolean(conversationOf(name) || codexConversationOf(name)); }

  // The tab a row's Console button opens.
  function tabFor(button) {
    return "console" in button.dataset ? CONVERSATION + button.dataset.console : CODEX_CONVERSATION + button.dataset.codexConsole;
  }

  // The conversations a tab can be opened for, by tab name, with the titles
  // their rows show: Claude Code's held open, and Codex's listed.
  function openConversations() {
    var open = {};
    document.querySelectorAll("li[data-conversation] [data-console], li[data-codex-conversation] [data-codex-console]").forEach(function (button) {
      var title = button.closest("li").querySelector(".rowname");
      open[tabFor(button)] = title ? title.textContent.trim() : "Untitled";
    });
    return open;
  }

  function rememberConversationTabs() {
    remember("opsbox-console-conversations", JSON.stringify(names.filter(isConversationTab).concat(keptTabs)));
  }

  function addConversationTab(name, title) {
    if (has(tabs, name)) { return name; }
    // A tab's name with the colon made a hyphen: "conversation-<id>".
    var key = name.replace(":", "-");
    var tab = document.createElement("button");
    tab.type = "button";
    tab.className = "tab conversation-tab";
    tab.id = "tab-" + key;
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-selected", "false");
    tab.setAttribute("aria-controls", "pane-" + key);
    var icon = document.createElement("span");
    icon.className = "activity";
    icon.setAttribute("aria-hidden", "true");
    var label = document.createElement("span");
    label.className = "label";
    label.textContent = title;
    tab.append(icon, label);
    strip.appendChild(tab);
    var pane = document.createElement("div");
    pane.className = "terminal";
    pane.id = "pane-" + key;
    pane.setAttribute("role", "tabpanel");
    pane.setAttribute("aria-labelledby", tab.id);
    pane.hidden = true;
    frame.appendChild(pane);
    // Closing the tab leaves the conversation open: Close in a Claude Code
    // conversation's row ends it. Codex's console is this browser's own, so
    // it closes with its tab; Codex keeps the conversation.
    var bar = document.createElement("div");
    bar.className = "actions";
    bar.hidden = true;
    var close = document.createElement("button");
    close.type = "button";
    close.className = "secondary";
    close.textContent = "Close tab";
    close.addEventListener("click", function () {
      var codexId = codexConversationOf(name);
      if (codexId) { post("/codex/conversations/console/close", { id: codexId }).catch(function () {}); }
      removeConversationTab(name);
    });
    bar.appendChild(close);
    panelhead.appendChild(bar);
    tabs[name] = tab;
    panes[name] = pane;
    actions[name] = bar;
    titles[name] = title;
    names.push(name);
    wireTab(name);
    showActivity(name);
    rememberConversationTabs();
    return name;
  }

  function removeConversationTab(name) {
    if (!has(tabs, name)) { return; }
    // Focus follows only from the tab itself: a conversation ended in the app
    // mustn't take what's being typed elsewhere on the page.
    var focused = document.activeElement;
    var hadFocus = [tabs, panes, actions].some(function (map) { return map[name].contains(focused); });
    if (terminals[name]) {
      terminals[name].disconnect();
      terminals[name].term.dispose();
      delete terminals[name];
    }
    [tabs, panes, actions].forEach(function (map) {
      map[name].remove();
      delete map[name];
    });
    delete titles[name];
    delete codexConsoles[name];
    names.splice(names.indexOf(name), 1);
    rememberConversationTabs();
    if (active === name) { show(names[0], hadFocus); }
  }

  function showActivity(name) {
    var id = conversationOf(name);
    var codexId = codexConversationOf(name);
    var held = id && has(heldStatus, id) ? heldStatus[id] : codexId && has(codexStatus, codexId) ? codexStatus[codexId] : null;
    var known = held && typeof held.activity === "string" && has(ACTIVITY, held.activity) ? held.activity : null;
    var icon = tabs[name].querySelector(".activity");
    icon.hidden = !known;
    icon.className = "activity" + (known ? " activity-" + known : "");
    icon.textContent = known ? ACTIVITY[known][0] : "";
    // The whole title on hover, as the tab cuts it short, and what it's doing in words.
    tabs[name].title = titles[name] + (known ? " — " + ACTIVITY[known][1] : "");
    tabs[name].setAttribute("aria-label", titles[name] + (known ? ", " + ACTIVITY[known][1] : ""));
  }

  // A provider's tab: its Remote Control's state, as a conversation's tab shows its own.
  function showRemote(name) {
    var state = remoteStatus[name];
    if (!has(tabs, name) || !state || typeof state.state !== "string") { return; }
    var mark = tabs[name].querySelector(".activity");
    var label = tabs[name].querySelector(".label").textContent;
    mark.className = "activity remote-" + state.state;
    mark.textContent = state.symbol;
    tabs[name].title = label + " — " + state.word;
    tabs[name].setAttribute("aria-label", label + ", " + state.word);
  }

  // The tabs open before the reload, for conversations still on the page, and
  // the one that was in view if it was one of them. Not Shell: showing it
  // would open a shell.
  function restoreConversationTabs() {
    var open = openConversations();
    var saved;
    try { saved = JSON.parse(remembered("opsbox-console-conversations") || "[]"); } catch (err) { saved = []; }
    var codexUnlisted = Boolean(document.querySelector("[data-codex-unlisted]"));
    (Array.isArray(saved) ? saved : []).forEach(function (name) {
      if (typeof name !== "string") { return; }
      if (has(open, name)) {
        addConversationTab(name, open[name]);
      } else if (codexUnlisted && codexConversationOf(name) && keptTabs.indexOf(name) < 0) {
        keptTabs.push(name);
      }
    });
    rememberConversationTabs();
    var last = remembered("opsbox-console-tab");
    if (isConversationTab(last) && has(tabs, last)) { active = last; }
  }

  // Codex's console for a conversation: this browser's own, started if it has
  // none or its last one ended, then streamed.
  function openCodexConsole(name) {
    var state = codexConsoles[name];
    var current = terminals[name];
    if (state.opening) { return; }
    state.ended = false;
    state.opening = true;
    current.fit();
    post("/codex/conversations/console/open", {
      id: codexConversationOf(name), cols: current.term.cols, rows: current.term.rows
    }).then(function (response) {
      state.opening = false;
      // Its tab was closed meanwhile, before there was a console to close.
      if (terminals[name] !== current) {
        if (response.ok) { post("/codex/conversations/console/close", { id: codexConversationOf(name) }).catch(function () {}); }
        return;
      }
      if (response.ok) {
        if (active === name && !document.hidden) { current.connect(); }
      } else {
        codexConsoleEnded(name);
        response.json().then(function (reply) { notice(reply.error, true); }).catch(function () {});
      }
    }).catch(function () {
      state.opening = false;
      if (terminals[name] !== current) { return; }
      codexConsoleEnded(name);
      notice("Couldn't reach Codex.", true);
    });
  }

  // Not tried again by itself: whatever stopped it would likely stop the next one.
  function codexConsoleEnded(name) {
    codexConsoles[name].ended = true;
    terminals[name].term.write("\r\n\x1b[2mThis console has ended. Press Enter to open it again.\x1b[0m\r\n");
  }

  /* ── copy and paste, for a phone ───────────────────────────────────────── */

  // A phone can't select a terminal's text or reach its paste menu. A box of
  // plain text can do both, and needs no clipboard permission, which this page
  // (plain HTTP) couldn't ask for anyway.
  var pasteDialog = document.getElementById("paste-dialog");
  var copyDialog = document.getElementById("copy-dialog");
  if (pasteDialog && copyDialog && window.Terminal) {
    document.querySelector("#console .termtools").hidden = false;
    var pasteArea = document.getElementById("paste-text");
    var pastingInto = null;
    pasteButton.addEventListener("click", function () {
      pastingInto = active;
      pasteArea.value = "";
      pasteDialog.showModal();
      pasteArea.focus();
    });
    pasteDialog.querySelector("form").addEventListener("submit", function (event) {
      var target = terminals[pastingInto];
      if (target && event.submitter && event.submitter.value === "ok" && pasteArea.value) {
        // As a paste, not as typing: with bracketed paste on, a newline in it
        // doesn't send a prompt half-written.
        target.term.paste(pasteArea.value);
      }
      // After the dialog has closed and handed focus back to the button.
      if (target) { setTimeout(function () { target.term.focus(); }, 0); }
    });

    var copyArea = document.getElementById("copy-text");
    var copyAll = document.getElementById("copy-all");
    var said = function (text) {
      copyAll.textContent = text;
      setTimeout(function () { copyAll.textContent = "Copy all"; }, 1500);
    };
    document.getElementById("term-copy").addEventListener("click", function () {
      var current = terminals[active];
      copyArea.value = current ? screenText(current.term) : "";
      copyDialog.showModal();
      copyArea.scrollTop = copyArea.scrollHeight;
    });
    copyAll.addEventListener("click", function () {
      if (window.isSecureContext && navigator.clipboard) {
        navigator.clipboard.writeText(copyArea.value).then(function () { said("Copied"); }, function () { said("Copy failed"); });
        return;
      }
      // Selected where it is: behind a modal dialog, the page can't be selected.
      var copied = false;
      copyArea.focus();
      copyArea.setSelectionRange(0, copyArea.value.length);
      try { copied = document.execCommand("copy"); } catch (err) { copied = false; }
      said(copied ? "Copied" : "Copy failed");
    });
  }

  // Everything the terminal holds, scrollback too, as lines of plain text. A
  // line the terminal wrapped is still one line of what was written.
  function screenText(term) {
    var buffer = term.buffer.active;
    var lines = [];
    for (var i = 0; i < buffer.length; i++) {
      var line = buffer.getLine(i);
      if (!line) { continue; }
      var text = line.translateToString(false);
      if (line.isWrapped && lines.length) { lines[lines.length - 1] += text; } else { lines.push(text); }
    }
    lines = lines.map(function (text) { return text.replace(/\s+$/, ""); });
    while (lines.length && !lines[lines.length - 1]) { lines.pop(); }
    return lines.join("\n");
  }

  /* ── Manage active conversations: folded away, and a tab per provider ─── */

  // Remembered in this browser only, so a reload after Open or Archive keeps
  // the tab. Storage can be missing (a private window): then nothing is remembered.
  function remembered(key) {
    try { return window.localStorage.getItem(key); } catch (err) { return null; }
  }
  function remember(key, value) {
    try { window.localStorage.setItem(key, value); } catch (err) { /* not remembered */ }
  }

  var conversationsToggle = document.getElementById("conversations-toggle");
  var conversationsBody = document.getElementById("conversations-body");
  var conversationsTabList = document.querySelector('#conversations [role="tablist"]');
  function foldConversations(folded) {
    conversationsToggle.setAttribute("aria-expanded", folded ? "false" : "true");
    conversationsBody.hidden = folded;
    // Folded, the tabs would switch panes no one can see.
    if (conversationsTabList) { conversationsTabList.hidden = folded; }
  }
  // Folded whenever opsbox is opened. Only a load the page itself causes (a
  // button like Open or Close, Show all, a reload of its own) leaves it unfolded:
  // it says so just before, for that one load, in this tab's own storage.
  var UNFOLDED = "opsbox-conversations-unfolded";
  function keepUnfolded() {
    if (!conversationsToggle || conversationsToggle.getAttribute("aria-expanded") !== "true") { return; }
    try { window.sessionStorage.setItem(UNFOLDED, "1"); } catch (err) { /* it folds */ }
  }
  function reloadPage() {
    keepUnfolded();
    location.reload();
  }
  var staysUnfolded = false;
  try {
    staysUnfolded = window.sessionStorage.getItem(UNFOLDED) === "1";
    window.sessionStorage.removeItem(UNFOLDED);
  } catch (err) { /* it folds */ }
  // On the window, so after every other listener has had its say: a form that's
  // asked about first, or sent without leaving the page, isn't a load.
  window.addEventListener("submit", function (event) {
    if (!event.defaultPrevented && event.target.getAttribute("method") !== "dialog") { keepUnfolded(); }
  });
  if (conversationsToggle && conversationsBody) {
    foldConversations(!staysUnfolded);
    conversationsBody.addEventListener("click", function (event) {
      if (event.target.closest(".more a") && !event.ctrlKey && !event.metaKey && !event.shiftKey) { keepUnfolded(); }
    });
    conversationsToggle.addEventListener("click", function () {
      var fold = conversationsToggle.getAttribute("aria-expanded") === "true";
      foldConversations(fold);
    });
  }

  // Not [data-tab]: those are the console's.
  var conversationTabs = {};
  document.querySelectorAll("[data-conversations-tab]").forEach(function (tab) {
    conversationTabs[tab.dataset.conversationsTab] = tab;
  });
  var conversationTabNames = Object.keys(conversationTabs);
  function showConversations(name) {
    conversationTabNames.forEach(function (other) {
      conversationTabs[other].setAttribute("aria-selected", other === name ? "true" : "false");
      document.getElementById(conversationTabs[other].getAttribute("aria-controls")).hidden = other !== name;
    });
    remember("opsbox-conversations-tab", name);
  }
  if (conversationTabNames.length) {
    var lastTab = remembered("opsbox-conversations-tab");
    if (Object.prototype.hasOwnProperty.call(conversationTabs, lastTab)) { showConversations(lastTab); }
    conversationTabNames.forEach(function (name) {
      conversationTabs[name].addEventListener("click", function () { showConversations(name); });
      conversationTabs[name].addEventListener("keydown", function (event) {
        var delta = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
        if (!delta) { return; }
        event.preventDefault();
        var count = conversationTabNames.length;
        var next = conversationTabNames[(conversationTabNames.indexOf(name) + delta + count) % count];
        showConversations(next);
        conversationTabs[next].focus();
      });
    });
  }

  // Each held conversation's state, on its row.
  function applyConversations(held) {
    document.querySelectorAll("li[data-conversation]").forEach(function (row) {
      var id = row.dataset.conversation;
      var badge = row.querySelector("[data-conversation-status]");
      if (!badge || !has(held, id)) { return; }
      badge.className = "status state-" + held[id].state;
      badge.querySelector(".symbol").textContent = held[id].symbol;
      badge.querySelector(".word").textContent = held[id].word;
    });
  }

  // The same control in the new list: that row's, or Show past conversations or Show all.
  function sameControl(pane, control) {
    var rowOf = function (element) {
      var row = element.closest("li.conversation");
      return row ? row.dataset.conversation || row.dataset.codexConversation : null;
    };
    return Array.prototype.find.call(pane.querySelectorAll("button, summary, a"), function (other) {
      return other.tagName === control.tagName && rowOf(other) === rowOf(control) &&
        (rowOf(control) === null || other.textContent === control.textContent);
    });
  }

  function replaceConversations(fresh) {
    ["conversations-claude", "conversations-codex"].forEach(function (id) {
      var current = document.getElementById(id);
      var next = fresh.querySelector("#" + id);
      if (!current || !next || current.innerHTML === next.innerHTML) { return; }
      var past = current.querySelector("details.past");
      var unfolded = past && past.open;
      var focused = current.contains(document.activeElement) ? document.activeElement : null;
      current.replaceChildren.apply(current, Array.from(next.childNodes));
      if (unfolded && current.querySelector("details.past")) { current.querySelector("details.past").open = true; }
      if (focused) {
        var same = sameControl(current, focused);
        if (same) { same.focus({ preventScroll: true }); }
        // Gone, or now folded away with the past ones, where it can't take focus.
        if (!same || document.activeElement !== same) { conversationsToggle.focus({ preventScroll: true }); }
      }
    });
    document.getElementById("conversations").dataset.version = fresh.dataset.version;
    // One closed elsewhere (/exit in the app, another browser) has no console now.
    var open = openConversations();
    names.slice().forEach(function (name) {
      if (conversationOf(name) && !has(open, name)) { removeConversationTab(name); }
    });
    // Codex's list can be had again: the tabs kept for it come back.
    if (keptTabs.length && !document.querySelector("[data-codex-unlisted]")) {
      var kept = keptTabs;
      keptTabs = [];
      kept.forEach(function (name) { if (has(open, name)) { addConversationTab(name, open[name]); } });
      rememberConversationTabs();
    }
  }

  // The list when it's no longer what the box has: a chat begun in the app, one
  // that ended, a new title. In place, as a reload would lose what's half typed
  // elsewhere on the page.
  var fetchingConversations = false;
  // The version last fetched for. Once each: should the page and the status
  // ever disagree for good, that mustn't become a fetch with every poll.
  var fetchedFor = null;
  function refreshConversations(version) {
    var section = document.getElementById("conversations");
    if (!section || !version) { return; }
    if (version === section.dataset.version) { fetchedFor = null; return; }
    // Not under an open confirm: the form it answers for would be gone.
    if (version === fetchedFor || fetchingConversations || anyDialogOpen()) { return; }
    fetchingConversations = true;
    fetchedFor = version;
    fetch("/" + location.search).then(function (response) {
      return response.ok ? response.text() : null;
    }).then(function (page) {
      var fresh = page && new DOMParser().parseFromString(page, "text/html").getElementById("conversations");
      // Nor one just answered, whose form is about to be sent.
      var sending = document.querySelector("#conversations form[data-confirmed]");
      if (fresh && !anyDialogOpen() && !sending) { replaceConversations(fresh); } else { fetchedFor = null; }
    }).catch(function () { fetchedFor = null; }).then(function () { fetchingConversations = false; });
  }

  /* ── keeping the state current, without a reload ───────────────────────── */

  // A reload would lose what's half done in one.
  function anyDialogOpen() { return Boolean(document.querySelector("dialog[open]")); }

  function showStatus() {
    var badge = document.getElementById("rc-status");
    var detail = document.getElementById("rc-detail");
    var id = conversationOf(active);
    var state = id ? (has(heldStatus, id) ? heldStatus[id] : null) : remoteStatus[active];
    // A Claude Code conversation's tab shows that conversation's state, once
    // there is one. A Codex one's has only its tab's mark.
    badge.hidden = active === "shell" || codexConversationOf(active) !== null || (id !== null && !state);
    detail.hidden = active !== "rc";
    if (state) {
      badge.className = "status state-" + state.state;
      badge.querySelector(".symbol").textContent = state.symbol;
      badge.querySelector(".word").textContent = state.word;
      if (active === "rc") { detail.textContent = state.detail || ""; }
    }
    if (active !== "codex") { clearPairing(); }
    var question = document.getElementById("rc-question");
    if (question) {
      if (remoteStatus.rc) {
        question.hidden = active !== "rc" || !remoteStatus.rc.question;
      } else if (active !== "rc") {
        question.hidden = true;
      }
    }
  }

  function apply(status) {
    var rc = status.rc;
    remoteStatus = { rc: rc, codex: status.codex };
    if (status.conversations) { heldStatus = status.conversations; }
    if (status.codexConversations) { codexStatus = status.codexConversations; }
    names.forEach(function (name) { if (isConversationTab(name)) { showActivity(name); } });
    ["rc", "codex"].forEach(showRemote);
    var questionText = document.getElementById("rc-question-text");
    if (questionText) { questionText.textContent = rc.question || ""; }
    // What a click answers: the question on the screen, not whichever comes next.
    document.querySelectorAll('#rc-question input[name="question"]').forEach(function (field) {
      field.value = rc.question || "";
    });
    names.forEach(function (name) {
      if (!remoteStatus[name]) { return; }
      actions[name].querySelectorAll("[data-show]").forEach(function (control) {
        control.hidden = !control.dataset.show.split(" ").includes(remoteStatus[name].state);
      });
    });
    if (status.codex && status.codex.state !== "running") { clearPairing(); }
    showStatus();
    reconnect(status);
    if (status.conversations) { applyConversations(status.conversations); }
    refreshConversations(status.conversationsVersion);
    // "Couldn't tell" isn't a change: reloading on one failed check would lose
    // whatever is half typed.
    var signedIn = status.box.loggedIn ? "1" : "0";
    var codexSignedIn = status.codexSignedIn ? "1" : "0";
    if ((!status.box.unknown && signedIn !== document.body.dataset.signedIn ||
         codexSignedIn !== document.body.dataset.signedCodex) && !anyDialogOpen()) { reloadPage(); }
  }

  // One at a time: a slow answer must not pile up polls until they hold all the
  // browser's connections, and keystrokes queue behind them.
  var polling = false;

  function refresh() {
    // Adding Codex invalidates the old Claude-only cookie before the finish
    // response sets the new cookie. A status response must not cancel that navigation.
    if (!document.body.dataset.state || document.hidden || polling || finishingCodexSignIn) { return; }
    polling = true;
    // With the page's own query, so that after Show all the version is of the whole list.
    fetch("/api/status" + location.search).then(function (response) {
      if (finishingCodexSignIn) { return null; }
      if (response.status === 401) { reloadPage(); return null; }
      return response.ok ? response.json() : null;
    }).then(function (status) {
      if (status && !finishingCodexSignIn) { apply(status); }
    }).catch(function () {}).then(function () { polling = false; });
  }

  if (document.body.dataset.state) { setInterval(refresh, 3000); }
})();

/* Drives the real page in a real browser, with the real scripts under the real
   Content-Security-Policy, and reports what it saw into the title. The server in
   test_visual.py records what reached it. Loaded as a file, because the CSP
   allows no inline script. */
(function () {
  "use strict";
  var report = { violations: [] };
  document.addEventListener("securitypolicyviolation", function (ev) {
    report.violations.push(ev.violatedDirective + " " + (ev.blockedURI || "inline"));
  });

  function finish() { document.title = "VC" + JSON.stringify(report); }
  function byId(id) { return document.getElementById(id); }

  function typeInto(pane, text) {
    var area = document.querySelector(pane + " .xterm-helper-textarea");
    area.focus();
    area.value = text;
    area.dispatchEvent(new InputEvent("input", { data: text, inputType: "insertText", bubbles: true }));
  }

  // What a browser does when a tab goes to the background and comes back.
  function setHidden(hidden) {
    Object.defineProperty(document, "hidden", { value: hidden, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
  }

  /* Run the steps in order, each once its condition holds or after a while. */
  function steps(list) {
    var waited = 0;
    (function next() {
      if (!list.length) { finish(); return; }
      var step = list[0];
      if (step.when && !step.when() && waited < 7000) {
        waited += 100;
        setTimeout(next, 100);
        return;
      }
      waited = 0;
      list.shift();
      if (step.run) { step.run(); }
      setTimeout(next, step.pause || 200);
    })();
  }

  function signedInPage() {
    return [
      { when: function () { return document.querySelector("#pane-rc .xterm-rows"); }, run: function () {
        var rows = document.querySelector("#pane-rc .xterm-rows");
        var style = getComputedStyle(rows);
        report.font = style.fontFamily;
        report.color = style.color;
      }, pause: 800 },
      { run: function () {
        // A danger button opens the popup and sends nothing, and Cancel sends nothing.
        document.querySelector('form[action="/ssh/remove"] button').click();
        var dialog = byId("confirm");
        report.dialogOpen = dialog.open;
        report.dialogText = byId("confirm-text").textContent;
        report.dialogOk = byId("confirm-ok").textContent;
        dialog.querySelector('button[value="cancel"]').click();
        report.closedByCancel = !dialog.open;
      } },
      { run: function () { typeInto("#pane-rc", "y"); } },
      // The status poll brings the question without a reload.
      { when: function () { return !byId("rc-question").hidden; }, run: function () {
        report.question = byId("rc-question-text").textContent;
        report.word = document.querySelector("#rc-status .word").textContent;
        report.stateClass = byId("rc-status").className;
      } },
      { run: function () { document.querySelector('form[action="/rc/answer"] button').click(); } },
      { run: function () { byId("tab-shell").click(); }, pause: 800 },
      { when: function () { return document.querySelector("#pane-shell .xterm-helper-textarea"); }, run: function () {
        report.rcHidden = byId("pane-rc").hidden;
        report.shellHidden = byId("pane-shell").hidden;
        report.actionsHidden = byId("rc-actions").hidden;
        report.shellSelected = byId("tab-shell").getAttribute("aria-selected");
      } },
      { run: function () { typeInto("#pane-shell", "z"); } },
      // Away and back: the stream closes and reopens, and this time the server says the shell has ended.
      { run: function () { setHidden(true); }, pause: 300 },
      { run: function () { setHidden(false); }, pause: 800 },
      // Ended: a key goes nowhere, and Enter opens a new shell, which takes typing.
      { run: function () { typeInto("#pane-shell", "q"); } },
      { run: function () { typeInto("#pane-shell", "\r"); }, pause: 800 },
      { run: function () { typeInto("#pane-shell", "w"); } },
      // Back to Remote Control, whose stream the server refuses once: the next status brings it back.
      { run: function () { byId("tab-rc").click(); }, pause: 3500 },
      { run: function () {
        // Confirmed this time: the popup's own button lets the form go.
        var form = document.querySelector('form[action="/env/remove"]');
        form.querySelector("button").click();
        byId("confirm-ok").click();
        report.stillHere = true;
      } }
    ];
  }

  function providerConsoles() {
    return [
      { run: function () { byId("tab-codex").click(); }, pause: 400 },
      { run: function () {
        report.codexControls = !byId("codex-actions").hidden && byId("rc-actions").hidden;
        report.codexDetailHidden = byId("rc-detail").hidden;
        byId("codex-pair").click();
        byId("pair-dismiss").click();
      }, pause: 400 },
      { run: function () {
        report.dismissedWhileCreating = byId("pair-result").hidden && !byId("pair-message").textContent;
        byId("codex-pair").click();
      }, pause: 400 },
      { run: function () {
        var message = byId("pair-message");
        var dismiss = byId("pair-dismiss");
        report.pairCode = message.textContent;
        report.dismissOnRight = dismiss.getBoundingClientRect().left >= message.getBoundingClientRect().right;
        dismiss.click();
        report.dismissed = byId("pair-result").hidden && !message.textContent &&
          document.activeElement === byId("codex-pair") && !byId("pane-codex").hidden;
        byId("codex-pair").click();
      }, pause: 400 },
      { run: function () {
        report.pairedAgain = !byId("pair-result").hidden && byId("pair-message").textContent === report.pairCode;
        byId("codex-actions").querySelector('form[action="/codex/restart"] button').click();
      } },
      { run: function () { byId("tab-shell").click(); }, pause: 600 },
      { run: function () {
        report.shellControls = !byId("shell-actions").hidden && byId("codex-actions").hidden;
        report.clearedOnSwitch = byId("pair-result").hidden && !byId("pair-message").textContent;
        byId("shell-restart").click();
      }, pause: 600 }
    ];
  }

  // A file dialog can't be driven, so what it would hand back is set directly.
  function pick(input, files) {
    Object.defineProperty(input, "files", { value: files, configurable: true, writable: true });
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function inFolder(name, text, relative) {
    var file = new File([text], name);
    Object.defineProperty(file, "webkitRelativePath", { value: relative });
    return file;
  }

  function idle() {
    var button = document.querySelector("#upload-form button.primary");
    return !button.disabled;
  }

  // Whether doing act clicks input, the way opening its dialog does.
  function opened(input, act) {
    var clicked = false;
    var watch = function () { clicked = true; };
    input.addEventListener("click", watch);
    act();
    input.removeEventListener("click", watch);
    return clicked;
  }

  function leavingIsWarned() {
    var leaving = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(leaving);
    return leaving.defaultPrevented;
  }

  function uploadPage() {
    var fileInput = byId("file-input");
    var folderInput = document.querySelector("#upload-form input[webkitdirectory]");
    var result = function () { var box = byId("upload-result"); return box.hidden ? "" : box.textContent; };
    var chosen = function () { return byId("file-picked").textContent; };
    var path = function (value) { if (value !== undefined) { byId("file-path").value = value; } return byId("file-path").value; };
    var submit = function () { document.querySelector("#upload-form button.primary").click(); };
    var replace = function () { document.querySelector("[data-replace]").click(); };
    var markList = function () { document.querySelector("#files .rows").dataset.stale = "1"; };
    var redrawn = function () { return !document.querySelector("#files .rows").dataset.stale; };
    return [
      { run: function () {
        report.heading = document.querySelector("#files h2").textContent;
        report.nativeHidden = fileInput.hidden;
        report.buttons = Array.prototype.map.call(byId("file-pickers").querySelectorAll("button"), function (b) { return b.textContent; });
        report.nothing = chosen();
        report.fileLabel = document.querySelector('label[for="choose-files"]').textContent;
        var tops = Array.prototype.map.call(byId("file-pickers").querySelectorAll("button"), function (b) { return b.getBoundingClientRect().top; });
        report.buttonsLineUp = tops[0] === tops[1];
        report.listScrolls = getComputedStyle(document.querySelector("#files .rows")).overflowY;
        report.pickersShown = !byId("file-pickers").hidden;
        report.resultHidden = byId("upload-result").hidden;
        // Upload with nothing chosen opens the dialog, rather than sending nothing.
        report.emptyOpensDialog = opened(fileInput, submit);
        report.folderPickerClicked = opened(folderInput, function () { byId("choose-folder").click(); });
        report.filesPickerClicked = opened(fileInput, function () { byId("choose-files").click(); });
      } },
      // One file, from the top of the page, as after a page load.
      { run: function () {
        pick(fileInput, [new File(["one"], "a.txt")]);
        report.onePicked = chosen();
        report.onePath = path();
        report.oneLabel = byId("path-label").textContent;
        path("~/renamed.txt");
        window.scrollTo(0, 0);
        submit();
      } },
      { when: idle, run: function () {
        report.oneResult = result();
        var box = byId("upload-result").getBoundingClientRect();
        // A pixel to spare: edges land on fractions.
        report.resultInView = box.top >= 0 && box.bottom <= window.innerHeight + 1;
      } },
      // The path follows what's chosen, until it's typed over.
      { run: function () {
        pick(fileInput, [new File(["a"], "a.txt")]);
        report.resultAfterChoice = result();
        pick(fileInput, [new File(["a"], "a.txt"), new File(["b"], "b.txt")]);
        report.followsChoice = path();
        path("~/mine/");
        pick(fileInput, [new File(["a"], "a.txt")]);
        report.keepsTyped = path();
      } },
      // Two files, and a folder given without its slash.
      { run: function () {
        markList();
        report.consoleEl = document.querySelector("#pane-rc .xterm-rows");
        path("");
        pick(fileInput, [new File(["b"], "b.txt"), new File(["c"], "c.txt")]);
        report.manyPicked = chosen();
        report.manyPath = path();
        report.manyLabel = byId("path-label").textContent;
        path("~/.kube");
        report.progress = [];
        var button = document.querySelector("#upload-form button.primary");
        new MutationObserver(function () { report.progress.push(button.textContent); }).observe(button, { childList: true });
        submit();
        // While it runs, nothing can change what's being sent, and leaving warns.
        report.busyPickers = byId("choose-files").disabled && byId("choose-folder").disabled;
        report.busyPath = byId("file-path").readOnly;
        report.leavingWarned = leavingIsWarned();
        report.replacedMidUpload = opened(fileInput, replace);
      } },
      { when: function () { return idle() && result().indexOf("2 files") >= 0; }, pause: 500, run: function () {
        report.manyResult = result();
        report.manyPathAfter = path();
        report.manyPickedAfter = chosen();
        report.uploadLabelAfter = document.querySelector("#upload-form button.primary").textContent;
        report.consoleKept = report.consoleEl === document.querySelector("#pane-rc .xterm-rows");
        delete report.consoleEl;
        report.idleAgain = !byId("choose-files").disabled && !byId("choose-folder").disabled && !byId("file-path").readOnly;
        report.leavingAfter = leavingIsWarned();
      } },
      { when: redrawn, run: function () { report.listRefreshed = redrawn(); } },
      // A whole folder, with an empty file in it.
      { run: function () {
        pick(folderInput, [inFolder("one.txt", "1", "box/one.txt"), inFolder("empty", "", "box/sub/empty")]);
        report.folderPicked = chosen();
        path("~/backup/");
        submit();
      } },
      { when: idle },
      // One refused, one fine: what was saved is listed, and the choice is cleared.
      { run: function () {
        markList();
        pick(folderInput, [inFolder("x", "x", "refused/x"), inFolder("fine", "y", "fine")]);
        path("~/");
        submit();
      } },
      { when: idle, run: function () {
        report.refusedResult = result();
        report.refusedBad = byId("upload-result").classList.contains("bad");
        report.partialPicked = chosen();
        report.partialPath = path();
      } },
      { when: redrawn, run: function () { report.partialRedrawn = redrawn(); } },
      // With a Remove's confirm open, the list stays: the form it answers for would go.
      { run: function () {
        markList();
        pick(fileInput, [new File(["u"], "under-confirm")]);
        path("~/under-confirm");
        submit();
        document.querySelector('#files form[action="/files/remove"] button').click();
        report.confirmOpen = byId("confirm").open;
      } },
      { when: idle, pause: 800, run: function () {
        report.keptUnderConfirm = !redrawn();
        byId("confirm").querySelector('button[value="cancel"]').click();
      } },
      // Too big is never sent; exactly the limit is.
      { run: function () {
        pick(fileInput, [new File([new Uint8Array(1048577)], "huge")]);
        path("~/huge");
        submit();
      } },
      { when: idle, run: function () {
        report.hugeResult = result();
        report.hugeKept = chosen();
        pick(fileInput, [new File([new Uint8Array(1048576)], "exact")]);
        path("~/exact");
        submit();
      } },
      { when: idle },
      // Refused many times over: three reasons, and how many more.
      { run: function () {
        pick(folderInput, [1, 2, 3, 4, 5].map(function (n) { return inFolder(String(n), "x", "refused/" + n); }));
        path("~/");
        submit();
      } },
      { when: idle, run: function () { report.manyRefusedResult = result(); } },
      // The connection drops.
      { run: function () {
        pick(folderInput, [inFolder("x", "x", "dropped/x")]);
        path("~/");
        report.oneInFolder = chosen();
        submit();
      } },
      { when: idle, run: function () { report.droppedResult = result(); } },
      // Too many: refused, and what was chosen before stays.
      { run: function () {
        pick(fileInput, [new File(["k"], "keep.txt")]);
        path("~/kept.txt");
        var lots = [];
        for (var i = 0; i < 1001; i++) { lots.push(new File([""], "f" + i)); }
        pick(fileInput, lots);
        report.tooManyResult = result();
        report.tooManyKeptPicked = chosen();
        report.tooManyKeptPath = path();
      } },
      // Nowhere to go.
      { run: function () {
        pick(fileInput, [new File(["a"], "blank-a"), new File(["b"], "blank-b")]);
        path("");
        submit();
        report.blankResult = result();
        pick(fileInput, [new File(["x"], "lone")]);
        path("");
        submit();
      } },
      { when: idle, run: function () { report.blankOneResult = result(); } },
      // Signed out partway.
      { run: function () {
        pick(folderInput, [inFolder("1", "1", "signedout/1"), inFolder("2", "2", "signedout/2")]);
        path("~/");
        submit();
      } },
      { when: idle, run: function () { report.signedOutResult = result(); } },
      // Replace picks one file, to its row's path, and leaves what's chosen alone.
      { run: function () {
        pick(fileInput, [new File(["d1"], "d1"), new File(["d2"], "d2")]);
        path("~/dest/");
        var seeMultiple = function () { report.replaceMultiple = fileInput.multiple; fileInput.removeEventListener("click", seeMultiple); };
        fileInput.addEventListener("click", seeMultiple);
        replace();
        pick(fileInput, [new File(["new"], "whatever")]);
        report.multipleAfterReplace = fileInput.multiple;
      } },
      { when: idle, run: function () {
        report.pendingPicked = chosen();
        report.pendingPath = path();
        submit();
      } },
      { when: idle },
      // A refused Replace leaves nothing for the next Upload to send.
      { run: function () {
        replace();
        pick(fileInput, [new File(["refuse-me"], "empty")]);
      } },
      { when: idle, run: function () {
        report.refusedReplaceResult = result();
        report.refusedReplacePath = path();
        report.refusedReplacePicked = chosen();
        report.refusedReplaceOpensDialog = opened(fileInput, submit);
      } },
      // Replace, then cancel: what was chosen and typed is still there.
      { run: function () {
        pick(fileInput, [new File(["e1"], "e1"), new File(["e2"], "e2")]);
        path("~/cancelled/");
        replace();
        fileInput.dispatchEvent(new Event("cancel"));
        report.cancelMultiple = fileInput.multiple;
        report.cancelPath = path();
        report.cancelPicked = chosen();
        pick(fileInput, [new File(["f"], "after-cancel")]);
        report.afterCancelPicked = chosen();
      } },
      // Replace with no cancel event, then Choose files: a plain choice, not a Replace.
      { run: function () {
        replace();
        byId("choose-files").click();
        pick(fileInput, [new File(["g"], "no-cancel")]);
        report.noCancelPicked = chosen();
      }, pause: 400 },
      // A browser with no folder picker hands back plain files.
      { run: function () {
        pick(folderInput, [new File(["p"], "plain.txt")]);
        report.plainFromFolder = chosen();
        report.plainFromFolderLabel = byId("path-label").textContent;
        pick(folderInput, []);
        report.emptyFolderResult = result();
      } }
    ];
  }

  // From an empty list: the first file's row appears.
  function firstUploadPage() {
    return [
      { run: function () {
        report.emptyBefore = Boolean(document.querySelector("#files .empty"));
        pick(byId("file-input"), [new File(["k"], "config")]);
        byId("file-path").value = "~/.kube/config";
        document.querySelector("#upload-form button.primary").click();
      } },
      { when: function () { return document.querySelector("#files .rows"); }, run: function () {
        report.emptyAfter = Boolean(document.querySelector("#files .empty"));
        report.firstRow = document.querySelector("#files .rows .rowname").textContent;
      } }
    ];
  }

  function signingInPage() {
    return [
      { run: function () {
        var code = byId("code");
        code.value = "pasted-code-123";
        code.dispatchEvent(new Event("paste", { bubbles: true }));
        report.pasted = true;
      } },
      { run: function () {
        var finish = byId("code-form").querySelector("button");
        report.finishText = finish.textContent;
        report.finishDisabled = finish.disabled;
      } }
    ];
  }

  function finishingCodex() {
    if (sessionStorage.getItem("codex-finish-probe-submitted")) {
      report.stayedOnPage = false;
      return [];
    }
    var finish = document.querySelector('form[action="/signin/codex/finish"]');
    var fetch = window.fetch;
    var replyToPoll;
    window.fetch = function (url, options) {
      if (url !== "/api/status") { return fetch(url, options); }
      return new Promise(function (resolve) { replyToPoll = resolve; });
    };
    finish.addEventListener("submit", function (event) {
      // Hold navigation open while the old status request is answered.
      event.preventDefault();
      report.finishSubmitted = true;
    }, { once: true });
    return [
      { when: function () { return replyToPoll; }, run: function () {
        finish.requestSubmit();
        sessionStorage.setItem("codex-finish-probe-submitted", "1");
        replyToPoll(new Response(null, { status: 401 }));
      } },
      { run: function () { report.stayedOnPage = document.body.contains(finish); } }
    ];
  }

  // Manage active conversations: its tabs, and folding it away, remembered
  // across a reload. Console on a held conversation: a tab of its own in the
  // Console box, kept through the reload too. Then Close tab, Paste, Copy, and
  // a tap on a terminal.
  function conversationsBox() {
    var heldRows = function () {
      return Array.prototype.map.call(document.querySelectorAll("#conversations [data-console]"),
        function (button) { return button.closest("li"); });
    };
    var conversationTabs = function () {
      return Array.prototype.map.call(document.querySelectorAll("#console .conversation-tab"), function (tab) {
        var icon = tab.querySelector(".activity");
        return {
          label: tab.querySelector(".label").textContent,
          tooltip: tab.title,
          selected: tab.getAttribute("aria-selected"),
          icon: icon.hidden ? null : icon.textContent,
          iconClass: icon.className
        };
      });
    };
    var shownPane = function () {
      var panes = Array.prototype.filter.call(document.querySelectorAll("#console .termframe > .terminal"), function (pane) {
        return !pane.hidden;
      });
      return panes.map(function (pane) { return pane.id; });
    };
    var shownActions = function () {
      return Array.prototype.filter.call(document.querySelectorAll("#console .panelhead > .actions"), function (bar) {
        return !bar.hidden;
      }).map(function (bar) { return bar.textContent; });
    };
    var focusedTerminal = function () {
      var area = document.activeElement;
      return area && area.classList.contains("xterm-helper-textarea") ? area.closest(".termframe > .terminal").id : null;
    };
    var touch = function (target, from, to) {
      var at = function (point) {
        return new Touch({ identifier: 1, target: target, clientX: point[0], clientY: point[1] });
      };
      target.dispatchEvent(new TouchEvent("touchstart", { touches: [at(from)], changedTouches: [at(from)], bubbles: true }));
      target.dispatchEvent(new TouchEvent("touchend", { touches: [], changedTouches: [at(to)], bubbles: true }));
    };

    var before = sessionStorage.getItem("conversations-probe-reloaded");
    if (before) {
      return [
        { run: function () {
          // What was seen before the reload, which started a new page and a new report.
          Object.assign(report, JSON.parse(before));
          report.afterReload = {
            folded: byId("conversations-body").hidden,
            expanded: byId("conversations-toggle").getAttribute("aria-expanded"),
            codexSelected: byId("conversations-tab-codex").getAttribute("aria-selected"),
            codexShown: !byId("conversations-codex").hidden,
            claudeShown: !byId("conversations-claude").hidden,
            tabs: conversationTabs().map(function (tab) { return [tab.label, tab.selected]; }),
            // From the status the page asks for at once, not its poll three seconds in.
            icons: conversationTabs().map(function (tab) { return tab.icon; }),
            panes: shownPane(),
            remembered: JSON.parse(localStorage.getItem("opsbox-console-conversations"))
          };
          byId("conversations-toggle").click();
          report.unfolded = !byId("conversations-body").hidden;
          // A Close asked about and dismissed, as Escape does: Paste's own OK,
          // further on, must not carry it out.
          document.querySelector('#conversations form[action="/conversations/close"] button').click();
        } },
        { run: function () {
          report.confirmAsked = byId("confirm").open;
          byId("confirm").requestClose();
        } },
        { run: function () {
          report.confirmDismissed = !byId("confirm").open;
          byId("term-copy").click();
        } },
        { run: function () {
          report.copy = { open: byId("copy-dialog").open, text: byId("copy-text").value };
          byId("copy-dialog").close();
          byId("term-paste").click();
        } },
        { run: function () {
          report.pasteOpen = byId("paste-dialog").open;
          byId("paste-text").value = "echo one\necho two";
          byId("paste-ok").click();
        }, pause: 600 },
        { run: function () {
          report.pasteClosed = !byId("paste-dialog").open;
          // Closing the tab in view: the console goes back to its first tab.
          document.querySelector("#console .panelhead > .actions:not([hidden]) button").click();
        }, pause: 300 },
        { run: function () {
          report.afterClose = {
            tabs: conversationTabs().map(function (tab) { return tab.label; }),
            rcSelected: byId("tab-rc").getAttribute("aria-selected"),
            panes: shownPane(),
            remembered: JSON.parse(localStorage.getItem("opsbox-console-conversations"))
          };
          // A tap on the terminal focuses it, which brings up a phone's keyboard.
          document.activeElement.blur();
          touch(byId("pane-rc"), [100, 100], [102, 101]);
          report.tapped = focusedTerminal();
          // A swipe scrolls instead.
          document.activeElement.blur();
          touch(byId("pane-rc"), [100, 100], [100, 180]);
          report.swiped = focusedTerminal();
          // A long press, held where it began: that's for selecting, not typing.
          document.activeElement.blur();
          var held = new Touch({ identifier: 1, target: byId("pane-rc"), clientX: 100, clientY: 100 });
          byId("pane-rc").dispatchEvent(new TouchEvent("touchstart", { touches: [held], changedTouches: [held], bubbles: true }));
        }, pause: 900 },
        { run: function () {
          var held = new Touch({ identifier: 1, target: byId("pane-rc"), clientX: 100, clientY: 100 });
          byId("pane-rc").dispatchEvent(new TouchEvent("touchend", { touches: [], changedTouches: [held], bubbles: true }));
          report.longPressed = focusedTerminal();
          // Codex's console only shows, so there's nothing to paste into, and a
          // tap on it brings up no keyboard.
          byId("tab-codex").click();
          report.pasteOnCodex = !byId("term-paste").hidden;
          document.activeElement.blur();
          touch(byId("pane-codex"), [100, 100], [101, 100]);
          report.tappedCodex = focusedTerminal();
        } }
      ];
    }
    return [
      { run: function () {
        // Folded on opening, whatever this browser did last time.
        report.opensFolded = byId("conversations-body").hidden;
        byId("conversations-toggle").click();
        report.first = { claudeShown: !byId("conversations-claude").hidden, codexShown: !byId("conversations-codex").hidden };
        // Paste and Copy, rendered hidden for a page without the script, shown by it.
        report.toolsShown = !document.querySelector("#console .termtools").hidden;
        window.scrollTo(0, document.body.scrollHeight);
        heldRows()[0].querySelector("[data-console]").click();
      }, pause: 400 },
      { run: function () {
        report.firstTab = {
          tabs: conversationTabs(),
          panes: shownPane(),
          actions: shownActions(),
          // Scrolled up to the console box.
          consoleTop: Math.round(byId("console").getBoundingClientRect().top),
          focused: focusedTerminal()
        };
        byId("conversations-tab-codex").click();
      } },
      { run: function () {
        report.onCodex = {
          codexShown: !byId("conversations-codex").hidden,
          claudeShown: !byId("conversations-claude").hidden,
          codexSelected: byId("conversations-tab-codex").getAttribute("aria-selected"),
          // The console box is left alone.
          panes: shownPane()
        };
        byId("conversations-tab-codex").dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));
      } },
      { run: function () {
        report.afterArrow = { claudeShown: !byId("conversations-claude").hidden, focused: document.activeElement.id };
        // Narrow, as on a phone: the new tab is past the strip's end, and must be scrolled to.
        document.querySelector('#console [role="tablist"]').style.maxWidth = "220px";
        heldRows()[1].querySelector("[data-console]").click();
      }, pause: 400 },
      { run: function () {
        var strip = document.querySelector('#console [role="tablist"]');
        var box = strip.getBoundingClientRect();
        var chosen = strip.querySelector('[aria-selected="true"]').getBoundingClientRect();
        report.secondTab = {
          tabs: conversationTabs(),
          panes: shownPane(),
          stripScrolled: strip.scrollLeft > 0,
          chosenInView: chosen.left >= box.left - 1 && chosen.right <= box.right + 1
        };
        strip.style.maxWidth = "";
        // The first one's Console again: its tab, not another.
        heldRows()[0].querySelector("[data-console]").click();
      }, pause: 300 },
      { run: function () {
        report.again = { tabs: conversationTabs().map(function (tab) { return [tab.label, tab.selected]; }) };
        heldRows()[1].querySelector("[data-console]").click();
      }, pause: 300 },
      { run: function () {
        byId("conversations-toggle").click();
        report.foldedTabsHidden = document.querySelector('#conversations [role="tablist"]').hidden;
        byId("conversations-toggle").click();
        byId("conversations-tab-codex").click();
        byId("conversations-toggle").click();
      } },
      { run: function () {
        report.folded = {
          hidden: byId("conversations-body").hidden,
          expanded: byId("conversations-toggle").getAttribute("aria-expanded")
        };
        sessionStorage.setItem("conversations-probe-reloaded", JSON.stringify(report));
        // Tabs kept for conversations since closed, Claude Code's and Codex's (which
        // Codex is listing without), and something that isn't an id at all.
        var kept = JSON.parse(localStorage.getItem("opsbox-console-conversations"));
        localStorage.setItem("opsbox-console-conversations",
          JSON.stringify(kept.concat(["conversation:2d8b8c50-3e4f-4071-8c1d-2e3f4a5b6c7d",
                                      "codex-conversation:01a23725-8241-7223-a1c4-0eddf6b618ff", 7, "__proto__"])));
        location.reload();
      }, pause: 5000 }
    ];
  }

  function codexTabs() {
    var codexRows = function () { return document.querySelectorAll("#conversations [data-codex-console]"); };
    var tabsNow = function () {
      return Array.prototype.map.call(document.querySelectorAll("#console .conversation-tab"), function (tab) {
        var icon = tab.querySelector(".activity");
        return { id: tab.id, label: tab.querySelector(".label").textContent, tooltip: tab.title,
                 selected: tab.getAttribute("aria-selected"), icon: icon.hidden ? null : icon.textContent,
                 iconClass: icon.className };
      });
    };
    var shownActions = function () {
      return Array.prototype.filter.call(document.querySelectorAll("#console .panelhead > .actions"), function (bar) {
        return !bar.hidden;
      }).map(function (bar) { return bar.textContent; });
    };
    var focusedPane = function () {
      var area = document.activeElement;
      return area && area.classList.contains("xterm-helper-textarea") ? area.closest(".termframe > .terminal").id : area.id;
    };
    var before = sessionStorage.getItem("codex-tabs-probe-reloaded");
    if (before) {
      // Reloaded while Codex Remote Control isn't listing its conversations.
      return [
        { run: function () {
          Object.assign(report, JSON.parse(before));
          report.unlisted = { tabs: tabsNow().map(function (tab) { return tab.label; }),
                              remembered: JSON.parse(localStorage.getItem("opsbox-console-conversations")) };
          // A Claude Code tab added, which saves the tabs again.
          document.querySelectorAll("#conversations [data-console]")[1].click();
        }, pause: 600 },
        { run: function () {
          report.unlistedSaved = JSON.parse(localStorage.getItem("opsbox-console-conversations"));
        } }
      ];
    }
    var pane = "#pane-codex-conversation-" + codexRows()[0].dataset.codexConsole;
    return [
      { run: function () { codexRows()[0].click(); }, pause: 600 },
      { when: function () { return document.querySelector(pane + " .xterm-helper-textarea"); }, run: function () {
        report.opened = { tabs: tabsNow(), pasteShown: !byId("term-paste").hidden,
                          statusHidden: byId("rc-status").hidden, actions: shownActions() };
        var icon = byId("tab-shell").querySelector("svg.tabicon").getBoundingClientRect();
        report.shellIcon = { width: icon.width, height: icon.height,
                             fontSize: parseFloat(getComputedStyle(byId("tab-shell")).fontSize) };
        // The providers' tabs, as the status the page asked for at once has them.
        report.remote = ["rc", "codex"].map(function (name) {
          var tab = byId("tab-" + name);
          var mark = tab.querySelector(".activity");
          return { mark: mark.textContent, markClass: mark.className, tooltip: tab.title,
                   label: tab.getAttribute("aria-label") };
        });
        // The server has ended it: a key goes nowhere, and Enter opens it again.
        typeInto(pane, "q");
      } },
      { run: function () { typeInto(pane, "\r"); }, pause: 800 },
      { run: function () { typeInto(pane, "w"); } },
      // The page in the background and back: the box may have closed it meanwhile.
      { run: function () { setHidden(true); } },
      { run: function () { setHidden(false); }, pause: 600 },
      // Closed while the box is still opening it. In one step, as the browser's
      // clock stands still while a request is unanswered.
      { run: function () {
        codexRows()[1].click();
        report.second = tabsNow();
        document.querySelector("#console .panelhead > .actions:not([hidden]) button").click();
      }, pause: 300 },
      { run: function () {
        report.afterClose = { tabs: tabsNow().map(function (tab) { return tab.label; }), focused: focusedPane(),
                              remembered: JSON.parse(localStorage.getItem("opsbox-console-conversations")) };
        // A Claude Code conversation the server ends while a field elsewhere is being typed in.
        document.querySelector("#conversations [data-console]").click();
        byId("file-path").focus();
      }, pause: 600 },
      { run: function () {
        report.endedElsewhere = { tabs: tabsNow().map(function (tab) { return tab.label; }), focused: focusedPane() };
        sessionStorage.setItem("codex-tabs-probe-reloaded", JSON.stringify(report));
        // The server's page after this is the one rendered with Codex not running.
        fetch("/files", { method: "POST", body: "" }).then(function () { location.reload(); });
      }, pause: 5000 }
    ];
  }

  // The list changing on the box while the page is open: a chat begun in the app,
  // and one opened here that has ended. The server's page and status change once
  // something is uploaded, so that is what tells it to.
  function conversationsLive() {
    var ids = function (selector) {
      return Array.prototype.map.call(document.querySelectorAll(selector), function (row) { return row.dataset.conversation; });
    };
    var openIds = function () { return ids("#conversations-claude > ul > li"); };
    var consoleTabs = function () {
      return Array.prototype.map.call(document.querySelectorAll("#console .conversation-tab"), function (tab) { return tab.id; });
    };
    var past = function () { return document.querySelector("#conversations-claude details.past"); };
    var startedWith;
    return [
      { run: function () {
        byId("conversations-toggle").click();
        document.querySelector("#conversations [data-console]").click();
      }, pause: 400 },
      { run: function () {
        startedWith = openIds().length;
        // As after Show all: what the page asks for from now on is the whole list.
        history.replaceState(null, "", "/?conversations=all");
        report.before = { open: openIds(), consoles: consoleTabs() };
        past().open = true;
        byId("file-path").value = "half typed";
        // An open confirm: its form must still be there to answer for.
        document.querySelector('#conversations form[action="/conversations/close"] button').click();
        fetch("/files", { method: "POST", body: "" });
      }, pause: 7000 },
      { run: function () {
        report.underDialog = { open: openIds(), asked: byId("confirm").open };
        byId("confirm").requestClose();
        past().querySelector("li button").focus();
        report.focusedBefore = document.activeElement.closest("li").dataset.conversation;
      } },
      { when: function () { return openIds().length !== startedWith; }, run: function () {
        var focused = document.activeElement;
        report.after = {
          open: openIds(),
          status: document.querySelector("#conversations-claude > ul > li .status").textContent,
          consoles: consoleTabs(),
          pastOpen: past().open,
          focused: focused.closest("li") ? [focused.closest("li").dataset.conversation, focused.textContent] : focused.id,
          typed: byId("file-path").value,
          folded: byId("conversations-body").hidden
        };
      }, pause: 7000 }
    ];
  }

  // Which page loads leave the conversations box unfolded: those the page causes, once each.
  function conversationsFolding() {
    var loads = JSON.parse(sessionStorage.getItem("folding-probe") || "[]");
    loads.push(byId("conversations-body").hidden ? "folded" : "unfolded");
    sessionStorage.setItem("folding-probe", JSON.stringify(loads));
    report.loads = loads;
    var unfold = function () { if (byId("conversations-body").hidden) { byId("conversations-toggle").click(); } };
    return [
      // Refreshed by the person, unfolded or not: opened anew.
      [{ run: function () { unfold(); location.reload(); }, pause: 5000 }],
      [{ run: function () { unfold(); document.querySelector("#conversations-claude .more a").click(); }, pause: 5000 }],
      // Open: the test's server answers without a page, so the load after it is asked for here.
      [{ run: function () { document.querySelector('#conversations form[action="/conversations/open"] button').click(); }, pause: 500 },
       { run: function () { location.reload(); }, pause: 5000 }],
      // Close, asked about and dismissed: that isn't a load, nor is the popup's own form.
      [{ run: function () { document.querySelector('#conversations form[action="/conversations/close"] button').click(); } },
       { run: function () { byId("confirm").querySelector('button[value="cancel"]').click(); } },
       { run: function () { location.reload(); }, pause: 5000 }],
      // Folded by the person, Open keeps it folded.
      [{ run: function () { document.querySelector('#conversations form[action="/conversations/open"] button').click(); }, pause: 500 },
       { run: function () { location.reload(); }, pause: 5000 }],
      [{ run: function () {} }]
    ][loads.length - 1];
  }

  // Codex's tabs kept while its list can't be had, and the list coming back on a page that's open.
  function conversationsKept() {
    var saved = function () { return JSON.parse(localStorage.getItem("opsbox-console-conversations")); };
    var tab = function () { return document.querySelector("#console .conversation-tab"); };
    if (!sessionStorage.getItem("kept-probe")) {
      return [{ run: function () {
        sessionStorage.setItem("kept-probe", "1");
        localStorage.setItem("opsbox-console-conversations", JSON.stringify(["codex-conversation:01a23725-8241-7223-a1c4-0eddf6b61851"]));
        location.reload();
      }, pause: 5000 }];
    }
    return [
      { run: function () {
        report.unlisted = { tab: Boolean(tab()), saved: saved() };
        fetch("/files", { method: "POST", body: "" });
      } },
      { when: tab, run: function () {
        report.listed = { tab: tab() && tab().id, saved: saved() };
        if (tab()) { tab().click(); }
      }, pause: 600 },
      { run: function () { document.querySelector("#console .panelhead > .actions:not([hidden]) button").click(); }, pause: 300 },
      { run: function () { report.closed = { tab: Boolean(tab()), saved: saved() }; } }
    ];
  }

  window.addEventListener("load", function () {
    setTimeout(function () {
      var drive = document.querySelector("script[data-drive]").dataset.drive;
      var drives = { uploads: uploadPage, "first-upload": firstUploadPage, providers: providerConsoles,
                     "codex-finish": finishingCodex, conversations: conversationsBox, "codex-tabs": codexTabs,
                     "conversations-live": conversationsLive,
                     "conversations-folding": conversationsFolding, "conversations-kept": conversationsKept };
      steps(drives[drive] ? drives[drive]() : document.querySelector("#code") ? signingInPage() : signedInPage());
    }, 200);
  });
})();

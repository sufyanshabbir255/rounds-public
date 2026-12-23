/* ---------------------------------------------------------------------------
   Rounds — code editor
   ---------------------------------------------------------------------------
   A dependency-free editor: a transparent <textarea> sitting exactly on top of
   a highlighted <pre>, with a line-number gutter beside them. No CodeMirror, no
   CDN, no build step — which keeps the whole app one `git clone` away from
   running, and keeps a strict CSP possible later.

   The alignment trick is the only fragile part: the textarea and the <pre>
   must share font, size, line-height, padding and wrapping exactly, or the
   caret drifts away from the text. Change one, change both.

   It also records how the code was written (keystrokes, pastes, active time)
   for the authorship panel. That is disclosed to the trainee in the UI — see
   the note under the editor. Nothing here is a cheating detector; see
   app/authorship.py for why that distinction matters.
--------------------------------------------------------------------------- */

(function () {
  "use strict";

  const KEYWORDS = new Set([
    "False", "None", "True", "and", "as", "assert", "async", "await", "break",
    "class", "continue", "def", "del", "elif", "else", "except", "finally",
    "for", "from", "global", "if", "import", "in", "is", "lambda", "nonlocal",
    "not", "or", "pass", "raise", "return", "try", "while", "with", "yield",
  ]);

  const BUILTINS = new Set([
    "abs", "all", "any", "bool", "dict", "enumerate", "filter", "float",
    "format", "input", "int", "isinstance", "len", "list", "map", "max", "min",
    "open", "print", "range", "repr", "reversed", "round", "set", "sorted",
    "str", "sum", "tuple", "type", "zip", "id", "self",
  ]);

  function escapeHtml(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  /* -------------------------------------------------- motion ------------
     Checked on every call rather than once at load: someone can turn this on
     in the middle of a session, and the answer has to be the current one.
     Everywhere motion is used below, `reduced` means the same thing —
     the end state, applied at once, with nothing in between. */
  function reduced() {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  /* Read a duration token so the JS fallbacks below cannot drift away from the
     CSS. They were hardcoded at 400ms against a 240ms fold; slowing the fold
     to 380ms would have put the guard inside the animation, firing first and
     cutting the fold off a hair before it landed. */
  function motionMs(name, fallback) {
    const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    const n = parseFloat(raw);
    if (!n) return fallback;
    return /ms$/.test(raw) ? n : n * 1000;
  }
  // Generous: the guard exists for a transition that never reports back at
  // all, so it only has to be later than the real thing, not close to it.
  function guardMs(name, fallback) { return motionMs(name, fallback) + 250; }

  /* Used track sizes as an interpolable list, with the divider left `auto`.
     Returns null for anything that is not the three-track workbench, so the
     caller can skip the pin rather than write a track list of the wrong
     shape. */
  function pinTracks(el, jsProp) {
    const parts = getComputedStyle(el)[jsProp].split(" ").filter(Boolean);
    if (parts.length !== 3) return null;
    if (!/^[\d.]+px$/.test(parts[0]) || !/^[\d.]+px$/.test(parts[2])) return null;
    return parts[0] + " auto " + parts[2];
  }

  /* A notice that appears by existing is a flinch; one that grows into place
     is an event you can follow. Height has to be measured rather than capped
     in CSS — a max-height big enough for the longest message makes every
     shorter one finish early and land with a snap.

     The measurement dance is: open it invisibly, read the height, shut it
     again, force the browser to commit that closed state, and only then
     release it. All in one turn, so nothing is painted mid-flight. */
  function openStrip(el, text, cls) {
    if (!el) return;
    if (text !== undefined) el.textContent = text;
    if (cls !== undefined) el.className = cls;
    el.hidden = false;
    if (reduced()) { el.classList.remove("shut"); el.style.maxHeight = ""; return; }

    el.style.maxHeight = "";
    el.classList.remove("shut");
    const target = el.scrollHeight;
    el.classList.add("shut");
    el.style.maxHeight = "0px";
    void el.offsetHeight;                    // commit the closed state
    el.classList.remove("shut");
    el.style.maxHeight = target + "px";
    // Let it go back to auto once open, so a later change of text is not
    // clipped by a height measured for the old message.
    once(el, "max-height", function () { el.style.maxHeight = ""; }, guardMs("--dur-strip", 320));
  }

  function shutStrip(el) {
    if (!el) return;
    if (reduced()) { el.hidden = true; return; }
    el.style.maxHeight = el.scrollHeight + "px";
    void el.offsetHeight;
    el.classList.add("shut");
    el.style.maxHeight = "0px";
    once(el, "max-height", function () { el.hidden = true; }, guardMs("--dur-strip", 320));
  }

  /* Run `fn` when a named property finishes transitioning on `el`, or after
     `ms` if it never does — an interrupted transition, a backgrounded tab or
     a property the browser declines to interpolate must not leave the element
     stuck half-open. Re-arming cancels the previous wait. */
  function once(el, prop, fn, ms) {
    if (el._waitOff) el._waitOff();
    function finish() { if (el._waitOff) el._waitOff(); fn(); }
    function onEnd(ev) {
      if (ev.target !== el || ev.propertyName !== prop) return;
      finish();
    }
    const timer = setTimeout(finish, ms);
    el.addEventListener("transitionend", onEnd);
    el._waitOff = function () {
      clearTimeout(timer);
      el.removeEventListener("transitionend", onEnd);
      el._waitOff = null;
    };
  }

  /* Tokenise far enough for readable highlighting. This is not a real Python
     parser and does not need to be — it handles strings, comments, numbers,
     keywords, builtins, decorators and def/class names, which covers what a
     trainee writes. Strings and comments are matched first so a `#` inside a
     string is not mistaken for a comment. */
  /* Written the way the platform writes them, so the hint matches the keys
     under the reader's hands. */
  const MAC = /Mac|iP(hone|ad|od)/.test(navigator.platform || navigator.userAgent);
  const FOLD_KEYS = MAC ? ["\u2325\u2318[", "\u2325\u2318]"] : ["Ctrl+Alt+[", "Ctrl+Alt+]"];

  function highlight(code) {
    const pattern = new RegExp(
      [
        "(?<str>(?:[rbfu]{0,2})(?:\"\"\"[\\s\\S]*?\"\"\"|'''[\\s\\S]*?'''|\"(?:\\\\.|[^\"\\\\\\n])*\"|'(?:\\\\.|[^'\\\\\\n])*'))",
        "(?<comment>#[^\\n]*)",
        "(?<decorator>@[A-Za-z_][\\w.]*)",
        "(?<num>\\b\\d[\\d_]*\\.?[\\d_]*(?:[eE][+-]?\\d+)?\\b)",
        "(?<word>\\b[A-Za-z_]\\w*\\b)",
      ].join("|"),
      "g"
    );

    let out = "";
    let last = 0;
    let match;
    while ((match = pattern.exec(code)) !== null) {
      out += escapeHtml(code.slice(last, match.index));
      const g = match.groups;
      const text = escapeHtml(match[0]);

      if (g.str) out += '<span class="t-str">' + text + "</span>";
      else if (g.comment) out += '<span class="t-com">' + text + "</span>";
      else if (g.decorator) out += '<span class="t-dec">' + text + "</span>";
      else if (g.num) out += '<span class="t-num">' + text + "</span>";
      else if (g.word) {
        const w = match[0];
        // A name directly after def/class is a definition, not a call.
        const before = code.slice(Math.max(0, match.index - 7), match.index);
        if (KEYWORDS.has(w)) out += '<span class="t-kw">' + text + "</span>";
        else if (/\b(def|class)\s+$/.test(before)) out += '<span class="t-def">' + text + "</span>";
        else if (BUILTINS.has(w)) out += '<span class="t-bi">' + text + "</span>";
        else out += text;
      } else out += text;

      last = match.index + match[0].length;
    }
    out += escapeHtml(code.slice(last));
    return out;
  }

  function initEditor(root) {
    const textarea = root.querySelector("textarea");
    const pre = root.querySelector(".ed-highlight");
    const gutter = root.querySelector(".ed-gutter");

    /* ------------------------------------------------ telemetry ---------- */
    const telemetry = {
      captured: 1,
      keystrokes: 0,
      paste_count: 0,
      pasted_chars: 0,
      largest_paste: 0,
      active_ms: 0,
      session_ms: 0,
      focus_losses: 0,
      away_ms: 0,
      longest_away_ms: 0,
      blocked_pastes: 0,
      blocked_chars: 0,
      largest_blocked: 0,
    };
    const openedAt = Date.now();
    let focusedAt = null;

    /* ---- leaving the page ------------------------------------------------
       Detects tab switches, alt-tab and minimising. It knows only that the
       page stopped being visible — never where they went. A second monitor or
       a phone triggers nothing at all, which is why this is a pattern to read
       rather than proof of anything.

       In assessment mode the count is shown, because a deterrent that nobody
       can see deters nobody. Outside it the tracking is silent: telling a
       trainee "you left the window" just teaches them to use a second screen.
    */
    const assessment = root.dataset.assessment === "1";
    const focusLimit = parseInt(root.dataset.focusLimit || "3", 10);
    const banner = document.getElementById("focus-warning");
    let leftAt = null;

    function onLeave() {
      if (leftAt !== null) return;
      leftAt = Date.now();
      stopActive();
    }

    function onReturn() {
      if (leftAt === null) return;
      const away = Date.now() - leftAt;
      leftAt = null;
      telemetry.focus_losses += 1;
      telemetry.away_ms += away;
      telemetry.longest_away_ms = Math.max(telemetry.longest_away_ms, away);
      if (document.activeElement === textarea) startActive();
      if (assessment) showWarning(away);
    }

    function showWarning(awayMs) {
      if (!banner) return;
      const n = telemetry.focus_losses;
      const over = n > focusLimit;
      // `wb-strip`, not `notice`: inside the editor column these are full-bleed
      // bands. A rounded card here breaks the panel edge and shoves the editor
      // down — the class was being overwritten with `notice` and doing exactly
      // that.
      openStrip(banner,
        over
          ? "You have left this page " + n + " times. This attempt will be marked "
            + "for your instructor to review. You can keep working — nothing is lost."
          : "You left this page for " + Math.round(awayMs / 1000) + "s. "
            + n + " of " + focusLimit + " allowed on this assessment.",
        "wb-strip " + (over ? "notice-fail" : "notice-warn"));
    }

    document.addEventListener("visibilitychange", function () {
      if (document.hidden) onLeave(); else onReturn();
    });
    window.addEventListener("blur", onLeave);
    window.addEventListener("focus", onReturn);

    function startActive() { if (focusedAt === null) focusedAt = Date.now(); }
    function stopActive() {
      if (focusedAt !== null) {
        telemetry.active_ms += Date.now() - focusedAt;
        focusedAt = null;
      }
    }

    textarea.addEventListener("focus", startActive);
    textarea.addEventListener("blur", stopActive);
    textarea.addEventListener("keydown", function (e) {
      // Count real content keys, not navigation or modifiers.
      if (e.key.length === 1 || e.key === "Enter" || e.key === "Backspace" || e.key === "Delete") {
        telemetry.keystrokes += 1;
      }
    });

    /* ---- pasting -------------------------------------------------------
       Blocked by default on every challenge. The block itself is easy to route
       around — devtools can set the textarea's value directly — so its job is
       to stop the casual paste, not the determined one.

       What matters as much as the block is that the ATTEMPT is recorded. A
       blocked paste of 540 characters followed by a submission of about 540
       hand-typed characters says considerably more than a plain paste would
       have. Only the size and count are kept, never the clipboard contents:
       someone will eventually paste a password into a code box by accident.
    */
    const pasteAllowed = root.dataset.allowPaste === "1";
    const pasteNotice = document.getElementById("paste-blocked");

    textarea.addEventListener("paste", function (e) {
      const text = (e.clipboardData || window.clipboardData).getData("text") || "";

      if (pasteAllowed) {
        telemetry.paste_count += 1;
        telemetry.pasted_chars += text.length;
        telemetry.largest_paste = Math.max(telemetry.largest_paste, text.length);
        return;
      }

      e.preventDefault();
      telemetry.blocked_pastes += 1;
      telemetry.blocked_chars += text.length;
      telemetry.largest_blocked = Math.max(telemetry.largest_blocked, text.length);
      showPasteBlocked(text.length);
    });

    // Dragging text in is the same move with a different gesture.
    textarea.addEventListener("drop", function (e) {
      if (pasteAllowed) return;
      const text = (e.dataTransfer && e.dataTransfer.getData("text")) || "";
      e.preventDefault();
      telemetry.blocked_pastes += 1;
      telemetry.blocked_chars += text.length;
      telemetry.largest_blocked = Math.max(telemetry.largest_blocked, text.length);
      showPasteBlocked(text.length);
    });

    let noticeTimer = null;
    function showPasteBlocked(length) {
      if (!pasteNotice) return;
      // Say plainly what happened. A paste that silently does nothing reads as
      // a broken text box, and the trainee deserves to know the rule rather
      // than discover it by things not working.
      openStrip(pasteNotice,
        "Pasting is turned off for this challenge — type your solution out. "
        + "(" + length + " characters not inserted.)",
        "wb-strip notice-warn");
      clearTimeout(noticeTimer);
      noticeTimer = setTimeout(function () { shutStrip(pasteNotice); }, 6000);
    }

    /* ------------------------------------------------ rendering ---------- */
    /* ------------------------------------------------ folding ------------
       The visible layer is a <pre> sitting exactly on top of the textarea, so
       a line hidden in one but not the other would put the caret on a
       different line from the code underneath it. Folding therefore has to
       change the textarea's own text, which makes the textarea a VIEW while
       anything is folded and `fullText` the only complete copy.

       That is a claim on the path a trainee's submission travels down, so it
       gets two rails rather than good intentions:
         - nothing is ever EDITED while folded. Every edit path calls
           ensureWhole() first, which restores the full text and carries the
           caret over to where it was pointing, so the keystroke lands in the
           right place in whole code.
         - nothing is ever READ while folded. Submit unfolds synchronously
           before the form serialises, and Run asks for fullValue().
       Between them the grader cannot see a folded document, whatever the
       trainee left collapsed on screen. */
    let fullText = null;          // set only while at least one fold is shut
    let visible = null;           // [{ text, n }] for the rows on screen, n 1-based
    const shut = new Set();       // header line indices into fullText

    function indentOf(line) {
      const m = line.match(/^[ \t]*/);
      return m ? m[0].replace(/\t/g, "    ").length : 0;
    }

    /* The block under line i is the run of lines below it indented deeper.
       Blank lines count only when a deeper line still follows, so the gap
       before the next statement is not swallowed into the fold. This is pure
       indentation, not Python: a commented-out `#for ...:` whose body is also
       commented folds too, which is what you want from a gutter. */
    function blockEnd(lines, i) {
      // A blank line heads nothing. Its indent reads as zero, so without this
      // every empty line in the file offered to fold the whole rest of the
      // block it happens to sit inside.
      if (!lines[i] || !lines[i].trim()) return i;
      const base = indentOf(lines[i]);
      let end = i;
      for (let j = i + 1; j < lines.length; j++) {
        if (!lines[j].trim()) continue;
        if (indentOf(lines[j]) > base) end = j; else break;
      }
      return end;
    }

    function source() { return (fullText === null ? textarea.value : fullText).split("\n"); }

    function rebuildView() {
      const lines = fullText.split("\n");
      const rows = [];
      let i = 0;
      while (i < lines.length) {
        rows.push({ text: lines[i], n: i + 1 });
        i = shut.has(i) ? blockEnd(lines, i) + 1 : i + 1;
      }
      visible = rows;
      textarea.value = rows.map(function (r) { return r.text; }).join("\n");
      render();
    }

    function unfoldAll() {
      if (fullText === null) return false;
      textarea.value = fullText;
      fullText = null;
      visible = null;
      shut.clear();
      render();
      return true;
    }

    // Offset in the view -> the same spot in the full text.
    function viewToFull(pos) {
      const upto = textarea.value.slice(0, pos).split("\n");
      const row = Math.min(upto.length - 1, visible.length - 1);
      const col = upto[upto.length - 1].length;
      const lines = fullText.split("\n");
      let off = 0;
      for (let i = 0; i < visible[row].n - 1; i++) off += lines[i].length + 1;
      return off + col;
    }

    /* Restore the whole document before it is edited, keeping the caret on
       the character it was on. Called by every path that changes the text. */
    function ensureWhole() {
      if (fullText === null) return false;
      const a = viewToFull(textarea.selectionStart);
      const b = viewToFull(textarea.selectionEnd);
      unfoldAll();
      textarea.setSelectionRange(a, b);
      return true;
    }

    // The same spot in the full text -> where it now sits in the view. A
    // position inside a block that is now hidden lands at the end of the
    // header line holding it, which is where you would expect to be left.
    function fullToView(pos) {
      const lines = fullText.split("\n");
      let line = 0, off = 0;
      while (line < lines.length - 1 && off + lines[line].length < pos) {
        off += lines[line].length + 1;
        line++;
      }
      const col = pos - off;
      let row = 0;
      for (let k = 0; k < visible.length; k++) {
        if (visible[k].n - 1 <= line) row = k; else break;
      }
      const viewLines = textarea.value.split("\n");
      let voff = 0;
      for (let k = 0; k < row; k++) voff += viewLines[k].length + 1;
      const onSameLine = visible[row].n - 1 === line;
      return voff + Math.min(onSameLine ? col : viewLines[row].length, viewLines[row].length);
    }

    /* Rewriting the textarea's value resets its selection, so every fold has
       to carry the caret over itself. Without this the caret jumps to the top
       of the file whenever you fold anything — and the unfold shortcut, which
       works from wherever the caret is, then aims at the wrong line. */
    function withCaret(change) {
      const caret = fullText === null
        ? textarea.selectionStart
        : viewToFull(textarea.selectionStart);
      change();
      if (fullText === null) textarea.setSelectionRange(caret, caret);
      else {
        const v = fullToView(caret);
        textarea.setSelectionRange(v, v);
      }
    }

    function toggleFold(index) {
      withCaret(function () {
        if (fullText === null) fullText = textarea.value;
        if (shut.has(index)) shut.delete(index); else shut.add(index);
        if (shut.size) rebuildView(); else unfoldAll();
      });
    }

    /* The innermost line above i whose block still reaches i — i's enclosing
       header. Walking up from i-1 finds the innermost first, and skipping
       blanks means a caret parked on an empty line still resolves to the
       block it sits in rather than to nothing. */
    function enclosing(lines, i) {
      for (let j = i - 1; j >= 0; j--) {
        if (!lines[j].trim()) continue;
        if (blockEnd(lines, j) >= i) return j;
      }
      return -1;
    }

    // Which line of the FULL text the caret is on, folded or not.
    function caretLine() {
      const src = fullText === null ? textarea.value : fullText;
      const pos = fullText === null ? textarea.selectionStart : viewToFull(textarea.selectionStart);
      return src.slice(0, pos).split("\n").length - 1;
    }

    function foldAtCaret() {
      const lines = source();
      const i = caretLine();
      // The line the caret is on, if it heads anything; otherwise fold the
      // block it is inside, which is what you mean when the caret is on a
      // body line rather than on the `for` above it.
      if (!shut.has(i) && blockEnd(lines, i) > i) return toggleFold(i), true;
      const j = enclosing(lines, i);
      if (j >= 0 && !shut.has(j)) return toggleFold(j), true;
      return false;
    }

    function unfoldAtCaret() {
      const lines = source();
      const i = caretLine();
      if (shut.has(i)) return toggleFold(i), true;
      const j = enclosing(lines, i);
      if (j >= 0 && shut.has(j)) return toggleFold(j), true;
      return false;
    }

    function foldAll() {
      withCaret(function () {
        if (fullText === null) fullText = textarea.value;
        const lines = fullText.split("\n");
        for (let i = 0; i < lines.length; i++) if (blockEnd(lines, i) > i) shut.add(i);
        if (shut.size) rebuildView(); else unfoldAll();
      });
    }

    /* Shortcuts. Matched on e.code, not e.key: holding Alt on a Mac turns [
       into a typographic quote, so key would never see the bracket.
       Ctrl/Cmd+Alt rather than the Ctrl+Shift+[ some editors use, because on
       macOS Chrome that is bound to "previous tab" at the browser level and
       cannot be taken back by preventDefault. */
    textarea.addEventListener("keydown", function (e) {
      if (!(e.ctrlKey || e.metaKey) || !e.altKey || e.shiftKey) return;
      let handled = false;
      if (e.code === "BracketLeft") handled = foldAtCaret();
      else if (e.code === "BracketRight") handled = unfoldAtCaret();
      else if (e.code === "Digit0") { foldAll(); handled = true; }
      else if (e.code === "KeyJ") { handled = unfoldAll(); }
      // Only swallow the key if it did something, so an unrecognised
      // combination still reaches the browser.
      if (handled) e.preventDefault();
    });

    gutter.addEventListener("mousedown", function (e) {
      const btn = e.target.closest(".ed-fold");
      if (!btn) return;
      // Keep focus in the textarea: losing it would stop the active-time
      // clock and leave the trainee's caret somewhere they did not put it.
      e.preventDefault();
      toggleFold(parseInt(btn.dataset.line, 10));
    });

    function render() {
      const code = textarea.value;
      /* If the text no longer has as many lines as the view claims, something
         wrote to the textarea behind the fold's back. Nothing in the app does
         that today — every edit path goes through ensureWhole() — but the
         failure mode is a gutter describing a document that is not there, so
         the fold state gives way to the text rather than the other way round. */
      if (visible && visible.length !== code.split("\n").length) {
        fullText = null;
        visible = null;
        shut.clear();
      }
      // Trailing newline keeps the last line visible while scrolling.
      pre.innerHTML = highlight(code) + "\n";

      const rows = visible || code.split("\n").map(function (t, i) {
        return { text: t, n: i + 1 };
      });
      // Foldability is judged against the full text, so a header stays
      // foldable — and its chevron stays put — while its own body is hidden.
      const src = source();
      let sig = "";
      const html = rows.map(function (r) {
        const isShut = shut.has(r.n - 1);
        const can = isShut || blockEnd(src, r.n - 1) > r.n - 1;
        sig += r.n + (can ? (isShut ? "s" : "o") : "") + ",";
        return '<div class="ed-row">'
          + (can
            ? '<button type="button" class="ed-fold' + (isShut ? " on" : "") + '"'
              + ' data-line="' + (r.n - 1) + '" tabindex="-1"'
              + ' aria-expanded="' + (isShut ? "false" : "true") + '"'
              + ' aria-label="' + (isShut ? "Unfold" : "Fold") + ' the block at line ' + r.n + '"'
              + ' title="' + (isShut ? "Unfold" : "Fold") + ' this block ('
              + FOLD_KEYS[isShut ? 1 : 0] + ')">'
              + '<svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true">'
              + '<path d="M2 3.4 5 6.6 8 3.4" fill="none" stroke="currentColor"'
              + ' stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>'
              + '</button>'
            : "")
          + '<span class="ed-n">' + r.n + '</span></div>';
      }).join("");
      if (gutter.dataset.sig !== sig) {
        gutter.innerHTML = html;
        gutter.dataset.sig = sig;
      }
      syncScroll();
    }

    function syncScroll() {
      pre.scrollTop = textarea.scrollTop;
      pre.scrollLeft = textarea.scrollLeft;
      gutter.scrollTop = textarea.scrollTop;
    }

    // Typing, deleting, autocomplete — anything the browser is about to apply
    // to the text. Unfolding here (rather than refusing the edit) means the
    // default action then lands on the caret ensureWhole() just remapped.
    textarea.addEventListener("beforeinput", ensureWhole);
    textarea.addEventListener("input", render);
    textarea.addEventListener("scroll", syncScroll);

    /* ------------------------------------------------ key handling ------- */
    textarea.addEventListener("keydown", function (e) {
      // setRangeText() below fires no beforeinput, so these two paths have to
      // ask for the whole document themselves — and before reading the
      // selection, which ensureWhole() moves.
      if (e.key === "Tab" || e.key === "Enter") ensureWhole();
      const start = this.selectionStart;
      const end = this.selectionEnd;

      // Tab inserts four spaces. Shift+Tab still moves focus, so the form
      // stays keyboard-navigable.
      if (e.key === "Tab" && !e.shiftKey) {
        e.preventDefault();
        this.setRangeText("    ", start, end, "end");
        render();
        return;
      }

      // Auto-indent: keep the current indentation on Enter, and add one level
      // after a line ending in a colon.
      if (e.key === "Enter") {
        const lineStart = this.value.lastIndexOf("\n", start - 1) + 1;
        const line = this.value.slice(lineStart, start);
        const indent = (line.match(/^[ \t]*/) || [""])[0];
        const extra = /:\s*$/.test(line) ? "    " : "";
        if (indent || extra) {
          e.preventDefault();
          this.setRangeText("\n" + indent + extra, start, end, "end");
          render();
        }
      }
    });

    /* ------------------------------------------------ submit ------------- */
    const form = textarea.closest("form");
    if (form) {
      form.addEventListener("submit", function () {
        // Before anything else: a folded view must never be what gets graded.
        // Listeners run before the browser serialises the form, so restoring
        // the text here is enough.
        unfoldAll();
        stopActive();
        onReturn();                 // close an open absence before reporting
        telemetry.session_ms = Date.now() - openedAt;
        const field = form.querySelector('input[name="telemetry"]');
        if (field) field.value = JSON.stringify(telemetry);
      });
    }

    render();
    return {
      textarea: textarea,
      render: render,
      // Run reads this rather than the textarea, so a fold does not have to
      // pop open just because someone wanted to check the samples.
      fullValue: function () { return fullText === null ? textarea.value : fullText; },
    };
  }

  /* -------------------------------------------------- run samples -------- */
  function initRunner(editor, root) {
    const button = document.getElementById("run-samples");
    const panel = document.getElementById("run-output");
    if (!button || !panel) return;

    button.addEventListener("click", async function () {
      button.disabled = true;
      const original = button.textContent;
      button.textContent = "Running…";
      panel.innerHTML = '<p class="muted">Running against the sample tests…</p>';

      try {
        const res = await fetch(root.dataset.runUrl, {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({ code: editor.fullValue() }),
        });
        if (!res.ok) {
          const detail = await res.json().catch(function () { return {}; });
          panel.innerHTML =
            '<div class="notice notice-fail">' +
            escapeHtml(detail.detail || "Could not run that — try again.") +
            "</div>";
          return;
        }
        const data = await res.json();
        panel.innerHTML = renderResults(data.results);
      } catch (err) {
        panel.innerHTML =
          '<div class="notice notice-fail">Could not reach the server.</div>';
      } finally {
        button.disabled = false;
        button.textContent = original;
      }
    });
  }

  function renderResults(results) {
    if (!results || !results.length) {
      return '<p class="muted">This challenge has no visible sample tests to run against.</p>';
    }
    const passed = results.filter(function (r) { return r.passed; }).length;
    let html =
      '<div class="notice notice-' + (passed === results.length ? "pass" : "warn") + '">' +
      passed + " of " + results.length + " sample test" +
      (results.length === 1 ? "" : "s") + " passed." +
      " <span class=\"muted\">This is a dry run — nothing was recorded.</span></div>";

    results.forEach(function (r) {
      html +=
        '<div class="card card-tight"><div class="row" style="justify-content:space-between">' +
        '<div class="row"><span class="pill pill-' + (r.passed ? "pass" : "fail") + '">' +
        (r.passed ? "Passed" : "Failed") + "</span><strong style=\"font-size:14px\">" +
        escapeHtml(r.name) + "</strong></div>" +
        '<span class="muted" style="font-size:12px">' + r.runtime_ms + " ms</span></div>";

      if (!r.passed) {
        html +=
          // Most challenges read nothing from standard input. Rendering the
          // Input column regardless leaves an empty black panel taking a
          // third of the row, which reads as something that failed to load
          // rather than as "there was no input".
          '<div class="' + (r.stdin ? "grid-3" : "grid-2") + '" style="margin-top:10px">' +
          (r.stdin
            ? '<div><div class="io-label">Input</div><pre class="io-block">' + escapeHtml(r.stdin) + "</pre></div>"
            : "") +
          '<div><div class="io-label">Expected</div><pre class="io-block">' + escapeHtml(r.expected) + "</pre></div>" +
          '<div><div class="io-label">You printed</div><pre class="io-block">' + escapeHtml(r.actual) + "</pre></div>" +
          "</div>";
        if (r.stderr) {
          html +=
            '<div style="margin-top:10px"><div class="io-label">Error</div><pre class="io-block">' +
            escapeHtml(r.stderr) + "</pre></div>";
        }
      }
      html += "</div>";
    });
    return html;
  }

  /* -------------------------------------------------- left pane tabs ----- */
  function initTabs() {
    const tabs = [].slice.call(document.querySelectorAll(".wb-tab"));
    if (!tabs.length) return;
    tabs.forEach(function (tab) {
      tab.addEventListener("click", function () {
        const want = tab.dataset.panel;
        tabs.forEach(function (t) { t.classList.toggle("on", t === tab); });
        document.querySelectorAll(".wb-scroll[data-panel]").forEach(function (panel) {
          panel.hidden = panel.dataset.panel !== want;
        });
      });
    });
  }

  /* -------------------------------------------------- pane layout -------
     Sizes and collapse state are both remembered, so a trainee who prefers a
     wide editor gets it on every challenge instead of re-dragging each time.
     localStorage throws outright in some private modes, hence the wrappers. */
  function readStored(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }
  function writeStored(key, value) {
    try { localStorage.setItem(key, value); } catch (e) { /* private mode */ }
  }

  /* -------------------------------------------------- collapse state ----
     Each axis holds at most one folded-away pane, so the whole layout is two
     small values. Everything else — which buttons are lit, which divider is
     a restore button, what the grid tracks are — is derived from them, which
     is why there is no way to get the three panes into a state that
     contradicts itself.

     Maximizing is not a fourth mode: it IS collapsing the other panes. One
     state machine, so "maximize the editor" and "collapse the problem and the
     results" land in exactly the same place, and a maximized pane always has
     its own restore button in its own header.
  */
  const COLLAPSE_STORE = "rounds.collapse";
  const PANE_NAMES = {
    left: "the problem", right: "the editor", editor: "the editor", results: "the results"
  };

  function initSplitters() {
    const panes = document.querySelector(".wb-panes");
    if (!panes) return;
    const right = panes.querySelector(".wb-right");
    const dividers = { x: panes.querySelector(".wb-divider-v"), y: right && right.querySelector(".wb-divider-h") };

    const state = { x: null, y: null };   // x: "left"|"right" · y: "editor"|"results"
    (function restore() {
      let saved = null;
      try { saved = JSON.parse(readStored(COLLAPSE_STORE) || "null"); } catch (e) { /* ignore */ }
      if (!saved) return;
      if (saved.x === "left" || saved.x === "right") state.x = saved.x;
      if (saved.y === "editor" || saved.y === "results") state.y = saved.y;
    })();

    /* display:none resets scrollTop, so a pane that comes back has jumped to
       the top and so has the code you were halfway down. Carry the positions
       across the class change.

       The memory has to outlive the fold, not just the class change: a hidden
       element reports scrollTop 0, so reading one back on the way IN would
       overwrite the very position being kept. Hence the clientHeight guard —
       only an element with layout gets to update the record. */
    const scrollMemory = new WeakMap();
    // Only the elements that own a scroll position. The syntax-highlight layer
    // and the line numbers are mirrors of the textarea, so they are restored
    // by re-firing its scroll event rather than being set directly — setting
    // them too would just be a second source of truth to keep in step.
    function scrollable() {
      return [].slice.call(document.querySelectorAll(".ed-input, .wb-scroll, .wb-output"));
    }
    function rememberScroll() {
      scrollable().forEach(function (el) {
        if (el.clientHeight > 0) scrollMemory.set(el, [el.scrollTop, el.scrollLeft]);
      });
    }
    function replayScroll() {
      scrollable().forEach(function (el) {
        const at = scrollMemory.get(el);
        // Reading clientHeight first also flushes layout, so the element is
        // measurable by the time we write to it.
        if (!at || el.clientHeight <= 0) return;
        el.scrollTop = at[0];
        el.scrollLeft = at[1];
        // The browser fires scroll a frame later, which would leave the
        // highlight a frame out of register with the text. Do it now instead.
        if (el.classList.contains("ed-input")) el.dispatchEvent(new Event("scroll"));
      });
    }

    /* Folding one pane is two steps that must not happen together: squeeze the
       grid track to zero, THEN take the pane out of the document. Doing both
       at once is what made a pane blink out of existence — display:none has
       nothing to interpolate, so there was no fold to watch. Reopening runs it
       backwards: put the pane back first so there is something to animate,
       then release the track.

       `wb-folding` carries the transition and is removed the moment the fold
       lands, so the divider stays a direct-manipulation handle: a permanent
       transition on the track list would put 240ms of rubber behind a drag. */
    function applyAxis(el, want, names, animate) {
      if (!el) return;
      const already = names.find(function (n) {
        return el.classList.contains("collapse-" + n);
      }) || null;
      if (already === want) return;

      // Whatever is no longer folded has to exist again before it can move.
      names.forEach(function (n) { if (n !== want) el.classList.remove("folded-" + n); });

      function settle() {
        el.classList.remove("wb-folding");
        // Drop the pin. Leaving it behind would nail the panes to the pixel
        // widths they happened to have during the fold, so the layout would
        // stop responding to the window and to --wb-split.
        el.style.removeProperty("grid-template-columns");
        el.style.removeProperty("grid-template-rows");
        names.forEach(function (n) { el.classList.toggle("folded-" + n, n === want); });
        replayScroll();
      }

      if (!animate || reduced()) {
        names.forEach(function (n) { el.classList.toggle("collapse-" + n, n === want); });
        settle();
        return;
      }

      /* ---- why this measures instead of just swapping classes ----
         `grid-template-columns` only interpolates when the two track lists
         are type-compatible track by track. The resting list has
         `minmax(240px, var(--wb-split, 1fr))` and the folded one has `0`,
         which are not, so the browser fell back to DISCRETE interpolation:
         the track jumped from full width to zero the moment eased progress
         crossed 0.5 — about 18% of the way in under a bouncing curve — while
         the transition object went on reporting the full duration and the
         right easing. Every earlier "the fold animates" check was reading
         that object, not the values it produced. Nothing was moving but the
         opacity.
         So: read the used track sizes (already resolved to px), apply the
         target classes and read them again, then pin the from-value, commit
         it, and release to the to-value. px to px always interpolates. This
         is FLIP, and it is measured rather than computed so `auto` tracks and
         a remembered `--wb-split` both come out right without special cases.
         The divider's track stays `auto` — pinning it to px would freeze it
         mid-transition while the element itself tries to widen into the
         restore rail. */
      const jsProp = el === panes ? "gridTemplateColumns" : "gridTemplateRows";
      const cssProp = el === panes ? "grid-template-columns" : "grid-template-rows";

      const from = pinTracks(el, jsProp);
      names.forEach(function (n) { el.classList.toggle("collapse-" + n, n === want); });
      const to = pinTracks(el, jsProp);

      if (from && to) {
        el.style.setProperty(cssProp, from);
        void el.offsetWidth;                 // commit the from-value
        el.classList.add("wb-folding");
        el.style.setProperty(cssProp, to);
      } else {
        // Not the three-track workbench (a narrow viewport collapses it to a
        // single column). Nothing to interpolate; just let the classes land.
        void el.offsetWidth;
        el.classList.add("wb-folding");
      }
      once(el, cssProp, settle, guardMs("--dur-fold", 380));
    }

    function applyState(animate) {
      rememberScroll();

      applyAxis(panes, state.x, ["left", "right"], animate !== false);
      applyAxis(right, state.y, ["editor", "results"], animate !== false);
      setRestore(dividers.x, state.x);
      setRestore(dividers.y, state.y);
      syncButtons();

      replayScroll();
      writeStored(COLLAPSE_STORE, JSON.stringify(state));
    }

    /* A divider with a folded pane on one side has nothing to resize, so it
       swaps roles: separator becomes button, for the pointer and for a screen
       reader both. Leaving role="separator" on something that no longer
       resizes anything would just be a lie. */
    function setRestore(divider, collapsed) {
      if (!divider) return;
      if (collapsed) {
        divider.dataset.restore = collapsed;
        divider.setAttribute("role", "button");
        divider.removeAttribute("aria-orientation");
        divider.setAttribute("aria-label", "Show " + PANE_NAMES[collapsed]);
      } else {
        delete divider.dataset.restore;
        divider.setAttribute("role", "separator");
        divider.setAttribute("aria-orientation", divider.dataset.axis === "x" ? "vertical" : "horizontal");
        divider.setAttribute("aria-label", divider.dataset.resizeLabel);
      }
    }

    // Maximized == every other pane on the axes that matter is folded away.
    function isMaxed(pane) {
      if (pane === "left") return state.x === "right";
      if (pane === "editor") return state.x === "left" && state.y === "results";
      return state.x === "left" && state.y === "editor";
    }

    function syncButtons() {
      document.querySelectorAll("[data-maximize]").forEach(function (btn) {
        const on = isMaxed(btn.dataset.maximize);
        btn.classList.toggle("on", on);
        const label = on ? "Restore the layout" : "Maximize " + PANE_NAMES[btn.dataset.maximize];
        btn.title = label;
        btn.setAttribute("aria-label", label);
        btn.setAttribute("aria-pressed", on ? "true" : "false");
      });
    }

    document.querySelectorAll("[data-collapse]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const pane = btn.dataset.collapse;
        if (pane === "left") state.x = "left"; else state.y = pane;
        applyState();
        // The pane the button lived in is gone, so send focus somewhere that
        // still exists — the divider that now undoes this.
        const divider = pane === "left" ? dividers.x : dividers.y;
        if (divider) divider.focus();
      });
    });

    document.querySelectorAll("[data-maximize]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const pane = btn.dataset.maximize;
        if (isMaxed(pane)) { state.x = null; state.y = null; }
        else if (pane === "left") { state.x = "right"; }
        else if (pane === "editor") { state.x = "left"; state.y = "results"; }
        else { state.x = "left"; state.y = "editor"; }
        applyState();
      });
    });

    /* ---------------------------------------------- drag to resize ----
       Drag to resize either axis. Three things make this a control rather
       than a gimmick: it is keyboard operable, the size is remembered, and
       double-click resets — any control that can put the layout somewhere
       awkward needs a way back that is not pixel-hunting.

       The floors live in the CSS grid (`minmax`), not here, so a drag
       physically cannot squeeze a pane out of existence. Folding one away is
       a separate, deliberate act with its own button.
    */
    ["x", "y"].forEach(function (axis) {
      const divider = dividers[axis];
      if (!divider) return;
      const cssVar = divider.dataset.var;
      const storeKey = divider.dataset.store;
      // The x divider sizes the panes grid; the y divider sizes its own column.
      const target = axis === "x" ? panes : divider.parentElement;
      divider.dataset.resizeLabel = divider.getAttribute("aria-label");

      const saved = readStored(storeKey);
      if (saved) target.style.setProperty(cssVar, saved);

      // Clamp BEFORE writing. The CSS grid's minmax() floors handle a value
      // that is merely small, but a drag past the edge produces a negative
      // one, and `minmax(240px, -800px)` is invalid — the browser drops the
      // whole track and both panes snap to full width. Found by dragging
      // 800px past the left edge.
      const MIN = axis === "x" ? 240 : 38;      // matches the CSS floors
      // Room the other pane keeps. On y that is 250, not 150: the editor row
      // also holds a 38px header, a 30px footer and sometimes a notice strip,
      // so a 150px floor left 82px of code — technically alive, useless.
      const KEEP = axis === "x" ? 320 : 250;

      function apply(px) {
        const frame = target.getBoundingClientRect();
        const total = axis === "x" ? frame.width : frame.height;
        const clamped = Math.max(MIN, Math.min(px, Math.max(MIN, total - KEEP)));
        target.style.setProperty(cssVar, Math.round(clamped) + "px");
      }

      function currentPx() {
        const box = axis === "x"
          ? document.querySelector(".wb-left").getBoundingClientRect()
          : document.querySelector(".wb-results").getBoundingClientRect();
        return axis === "x" ? box.width : box.height;
      }

      function reopen() {
        if (axis === "x") state.x = null; else state.y = null;
        applyState();
      }

      divider.addEventListener("pointerdown", function (e) {
        if (divider.dataset.restore) return;   // a button now, not a handle
        e.preventDefault();
        divider.setPointerCapture(e.pointerId);
        divider.classList.add("dragging");
        document.body.classList.add("wb-dragging-" + axis);

        const frame = target.getBoundingClientRect();

        function onMove(ev) {
          // Measured from the pane's own edge, so the handle stays under the
          // pointer instead of drifting.
          const px = axis === "x"
            ? ev.clientX - frame.left
            : frame.bottom - ev.clientY;
          apply(px);
        }

        function onUp() {
          divider.classList.remove("dragging");
          document.body.classList.remove("wb-dragging-" + axis);
          divider.removeEventListener("pointermove", onMove);
          divider.removeEventListener("pointerup", onUp);
          divider.removeEventListener("pointercancel", onUp);
          writeStored(storeKey, Math.round(currentPx()) + "px");
        }

        divider.addEventListener("pointermove", onMove);
        divider.addEventListener("pointerup", onUp);
        divider.addEventListener("pointercancel", onUp);
      });

      divider.addEventListener("click", function () {
        if (divider.dataset.restore) reopen();
      });

      divider.addEventListener("keydown", function (e) {
        if (divider.dataset.restore) {
          if (e.key !== "Enter" && e.key !== " ") return;
          e.preventDefault();
          reopen();
          return;
        }
        const step = e.shiftKey ? 48 : 16;
        const grow = axis === "x" ? "ArrowRight" : "ArrowUp";
        const shrink = axis === "x" ? "ArrowLeft" : "ArrowDown";
        if (e.key !== grow && e.key !== shrink) return;
        e.preventDefault();
        // On the y axis the results pane grows upward, so the keys invert.
        apply(currentPx() + (e.key === grow ? step : -step));
        writeStored(storeKey, Math.round(currentPx()) + "px");
      });

      // Double-click is the escape hatch, so it undoes both things this
      // divider can do to the layout: the size AND a folded pane.
      divider.addEventListener("dblclick", function () {
        target.style.removeProperty(cssVar);
        try { localStorage.removeItem(storeKey); } catch (err) { /* ignore */ }
        reopen();
      });
    });

    applyState(false);
  }

  document.addEventListener("DOMContentLoaded", function () {
    initTabs();
    initSplitters();
    const root = document.querySelector(".editor-shell");
    if (!root) return;
    const editor = initEditor(root);
    initRunner(editor, root);
  });
})();

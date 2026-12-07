import { updateDOM } from "./dom-update.js";

const unlinked = { id: "", title: "不关联任务" };
const han = /\p{Script=Han}/u;
const normalize = value => value.normalize("NFKC").trim().toLocaleLowerCase();
const compactPinyin = value => normalize(value).replace(/[\s'’-]+/g, "").replaceAll("ü", "v");
const phonetic = value => /^[a-zü][a-zü0-9\s'’-]*$/.test(value);

export function createFocusTaskPicker(panel, escape, onSelect) {
  const document = panel.ownerDocument;
  const view = document.defaultView;
  const dialog = panel.closest("dialog");
  const nativePopover = typeof view.HTMLElement.prototype.showPopover === "function";
  let choices = [], selected = "", query = "", active = null;
  let open = false, disabled = false, composing = false;
  let pinyin, loading = false, loadFailed = false;
  let dismissal, menuPosition = "";
  const index = new Map();

  function results() {
    const text = normalize(query);
    if (!text) return [unlinked, ...choices];
    const romanized = phonetic(text) ? compactPinyin(text) : "";
    return [unlinked, ...choices].filter(task => {
      if (normalize(task.title).includes(text)) return true;
      if (task === unlinked || !romanized || !pinyin || !han.test(task.title)) return false;
      if (!index.has(task.title)) {
        const syllables = pinyin(task.title, { toneType: "none", type: "array", nonZh: "consecutive" });
        index.set(task.title, {
          full: compactPinyin(syllables.join("")),
          initials: compactPinyin(syllables.map(syllable => syllable[0] || "").join("")),
        });
      }
      const { full, initials } = index.get(task.title);
      return full.includes(romanized) || initials.includes(romanized);
    });
  }

  function value() {
    return open ? query : choices.find(task => task.id === selected)?.title || "";
  }

  function activeOption(items) {
    const position = items.findIndex(task => task.id === active);
    return position === -1 ? "" : "focus-task-option-" + position;
  }

  function dropdown(items) {
    const searchingPinyin = phonetic(normalize(query));
    const status = searchingPinyin && loading ? "正在匹配拼音…"
      : searchingPinyin && loadFailed ? "拼音搜索暂不可用，可输入任务名称。"
      : items.length ? "" : "没有匹配的任务";
    return `<ul id="focus-task-options" role="listbox" aria-label="可选任务">
      ${items.map((task, position) => `<li id="focus-task-option-${position}" role="option"
        aria-selected="${task.id === selected}" data-active="${task.id === active}"
        data-focus-task-option="${escape(task.id)}">${escape(task.title)}</li>`).join("")}
      </ul><p id="focus-task-search-status" class="focus-task-search-status" role="status">${status}</p>`;
  }

  function positionMenu(revealInput = false) {
    const menu = panel.querySelector("#focus-task-menu");
    if (!open || !menu) return;
    const input = panel.querySelector("#focus-task-search");
    const viewport = view.visualViewport;
    const viewportLeft = viewport?.offsetLeft ?? 0;
    const viewportTop = viewport?.offsetTop ?? 0;
    const viewportWidth = viewport?.width ?? view.innerWidth;
    const viewportBottom = viewportTop + (viewport?.height ?? view.innerHeight);
    let anchor = input.getBoundingClientRect();
    const gap = 5, edge = 8;

    if (revealInput && dialog) {
      const bounds = dialog.getBoundingClientRect();
      const top = Math.max(viewportTop, bounds.top);
      // Expose the input and room for one option if a keyboard or short
      // viewport leaves too little space below the picker.
      const bottom = Math.min(bounds.bottom, viewportBottom - gap - edge - 52);
      if (anchor.bottom > bottom) dialog.scrollTop += anchor.bottom - bottom;
      else if (anchor.top < top) dialog.scrollTop += anchor.top - top;
      anchor = input.getBoundingClientRect();
    }

    const top = anchor.bottom + gap;
    const width = Math.min(anchor.width, Math.max(0, viewportWidth - 2 * edge));
    const left = Math.min(Math.max(anchor.left, viewportLeft + edge), viewportLeft + viewportWidth - edge - width);
    const room = Math.max(0, Math.floor(viewportBottom - top - edge));
    menuPosition = `top:${top}px;left:${left}px;width:${width}px;--focus-menu-room:${room}px`;
    menu.setAttribute("style", menuPosition);
  }

  function scrollToOption(menu, option) {
    const top = menu.getBoundingClientRect().top + menu.clientTop;
    const bounds = option.getBoundingClientRect();
    if (bounds.top < top) menu.scrollTop += bounds.top - top;
    else if (bounds.bottom > top + menu.clientHeight) menu.scrollTop += bounds.bottom - top - menu.clientHeight;
  }

  function redraw({ scroll = false, revealInput = false, resetScroll = false } = {}) {
    const root = panel.querySelector("#focus-task-picker");
    if (!root) return;
    const input = root.querySelector("#focus-task-search");
    const menu = root.querySelector("#focus-task-menu");
    const items = open ? results() : [];
    const option = activeOption(items);
    input.setAttribute("aria-expanded", String(open));
    if (option) input.setAttribute("aria-activedescendant", option);
    else input.removeAttribute("aria-activedescendant");
    if (!composing && input.value !== value()) input.value = value();
    menu.hidden = !open;
    updateDOM(menu, dropdown(items));
    if (!open) return;
    positionMenu(revealInput);
    if (nativePopover && !menu.matches(":popover-open")) menu.showPopover();
    if (resetScroll) menu.scrollTop = 0;
    if (scroll && option) scrollToOption(menu, root.querySelector("#" + option));
  }

  function loadPinyin() {
    if (loading || loadFailed || pinyin || !phonetic(normalize(query)) || !choices.some(task => han.test(task.title))) return;
    loading = true;
    import("pinyin-pro").then(module => {
      pinyin = module.pinyin;
    }).catch(() => {
      loadFailed = true;
    }).finally(() => {
      loading = false;
      if (open && !composing) redraw();
    });
  }

  function resetState() {
    open = composing = false;
    active = null;
    query = "";
    dismissal?.abort();
    const menu = panel.querySelector("#focus-task-menu");
    if (nativePopover && menu?.matches(":popover-open")) menu.hidePopover();
  }

  function close() {
    resetState();
    redraw();
  }

  function select(id) {
    selected = id;
    const input = panel.querySelector("#focus-task-search");
    if (document.activeElement?.id === "focus-task-menu") input?.focus({ preventScroll: true });
    close();
    input?.select();
    onSelect(id);
  }

  function openPicker() {
    if (open) return;
    open = true;
    dismissal = new AbortController();
    const options = { signal: dismissal.signal };
    document.addEventListener("click", event => {
      if (!panel.querySelector("#focus-task-picker")?.contains(event.target)) close();
    }, { ...options, capture: true });
    const reposition = () => positionMenu();
    const reveal = () => positionMenu(true);
    dialog?.addEventListener("close", close, options);
    dialog?.addEventListener("scroll", reposition, { ...options, passive: true });
    view.addEventListener("resize", reveal, options);
    view.visualViewport?.addEventListener("resize", reveal, options);
    view.visualViewport?.addEventListener("scroll", reposition, options);
  }

  function show() {
    if (open || disabled) return;
    openPicker();
    redraw({ revealInput: true, resetScroll: true });
  }

  const isSearch = target => target?.id === "focus-task-search";

  panel.addEventListener("focusin", event => { if (isSearch(event.target)) show(); });
  panel.addEventListener("focusout", event => {
    if (open && isSearch(event.target) && event.relatedTarget?.id !== "focus-task-menu") close();
    if (open && event.target.id === "focus-task-menu" && !isSearch(event.relatedTarget)) close();
  });
  panel.addEventListener("mousedown", event => {
    if (event.target.closest("[data-focus-task-option]")) event.preventDefault();
  });
  panel.addEventListener("click", event => {
    if (isSearch(event.target)) show();
    const option = event.target.closest("[data-focus-task-option]");
    if (open && !disabled && option) select(option.dataset.focusTaskOption);
  });

  function type(input, inComposition) {
    if (disabled) return;
    openPicker();
    active = null;
    query = input.value;
    if (inComposition) return;
    loadPinyin();
    redraw({ resetScroll: true });
  }

  panel.addEventListener("compositionstart", event => {
    if (isSearch(event.target)) composing = true;
  });
  panel.addEventListener("compositionend", event => {
    if (!isSearch(event.target)) return;
    composing = false;
    if (event.target === document.activeElement) type(event.target, false);
  });
  panel.addEventListener("input", event => {
    if (isSearch(event.target)) type(event.target, composing || event.isComposing);
  });
  panel.addEventListener("keydown", event => {
    const inSearch = isSearch(event.target);
    const inMenu = event.target.id === "focus-task-menu";
    if ((!inSearch && !inMenu) || disabled || composing || event.isComposing || event.keyCode === 229) return;
    if (event.key === "Escape" && open) {
      event.preventDefault();
      event.stopPropagation();
      if (inMenu) panel.querySelector("#focus-task-search")?.focus({ preventScroll: true });
      close();
      return;
    }
    if (!inSearch) return;
    if (event.key === "Enter" && open) {
      event.preventDefault();
      if (active !== null) select(active);
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    openPicker();
    const items = results();
    if (!items.length) return redraw();
    const step = event.key === "ArrowDown" ? 1 : -1;
    const position = items.findIndex(task => task.id === active);
    const next = position === -1 ? (step === 1 ? 0 : items.length - 1)
      : (position + step + items.length) % items.length;
    active = items[next].id;
    redraw({ scroll: true });
  });

  return {
    render(tasks, selectedId, unavailable) {
      choices = tasks;
      selected = selectedId;
      disabled = Boolean(unavailable);
      if (disabled) resetState();
      const items = open ? results() : [];
      const option = activeOption(items);
      return `<div class="focus-task-picker" id="focus-task-picker">
        <label for="focus-task-search">关联任务</label><span id="focus-task-optional">可选</span>
        <input id="focus-task-search" type="text" role="combobox" aria-autocomplete="list"
          aria-controls="focus-task-options" aria-describedby="focus-task-optional"
          aria-expanded="${open}" autocomplete="off"
          spellcheck="false" placeholder="搜索任务或拼音" value="${escape(value())}"
          ${option ? `aria-activedescendant="${option}"` : ""} ${disabled ? "disabled" : ""}>
        <div id="focus-task-menu" class="focus-task-menu" tabindex="-1"
          ${nativePopover ? 'popover="manual"' : ""} ${menuPosition ? `style="${menuPosition}"` : ""}
          ${open ? "" : "hidden"}>${dropdown(items)}</div>
      </div>`;
    },
    reset: close,
  };
}

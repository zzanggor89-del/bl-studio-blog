"""소통 자동화에 사용하는 페이지 주입 JavaScript.

예전 Electron 버전(naverBlogAuto)의 페이지 평가 코드를 Qt WebEngine
runJavaScript 환경에 맞게 옮긴 것이다. 각 스크립트는 ENGAGE_UNIT 전역 상수를
입력으로 받아 Promise를 반환하고, Qt가 그 결과 값을 콜백으로 전달한다.

- ENGAGE_POST_JS: 글 페이지에서 중복 댓글 확인 → 댓글창 열기 → 공감 →
  댓글 입력(60자 미만은 사람처럼 타이핑, 이상은 붙여넣기) → 등록
- ENGAGE_BUDDY_JS: blog.naver.com 상에서 BuddyAdd.naver 3단계 폼 전송
  (단계 사이 0.5~1초 / 3~5초 랜덤 대기, 일일 한도·중복 신청 감지)
- ENGAGE_COLLECT_JS: 이웃 새글 목록(ViewMoreBuddyPosts)에서 글 링크 추출
"""

ENGAGE_POST_JS = r"""
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const withTimeout = (promise, ms, fallback) =>
    Promise.race([promise, sleep(ms).then(() => fallback)]);
  const U = ENGAGE_UNIT;

  function getMainFrame() {
    if (window.self !== window.top) return null;
    return document.querySelector("#mainFrame");
  }
  function qInFrame(frame, selector) {
    try {
      if (!frame) return null;
      const doc = frame.contentDocument || frame.contentWindow?.document;
      return doc ? doc.querySelector(selector) : null;
    } catch { return null; }
  }
  function qAllInFrame(frame, selector) {
    try {
      if (!frame) return [];
      const doc = frame.contentDocument || frame.contentWindow?.document;
      return doc ? Array.from(doc.querySelectorAll(selector)) : [];
    } catch { return []; }
  }
  function queryOne(selector) {
    const found = document.querySelector(selector);
    if (found) return found;
    const frame = getMainFrame();
    return frame ? qInFrame(frame, selector) : null;
  }
  function queryAll(selector) {
    const results = Array.from(document.querySelectorAll(selector));
    const frame = getMainFrame();
    if (frame) results.push(...qAllInFrame(frame, selector));
    return results;
  }

  const waitForComments = (maxWaitTime = 10000) => new Promise((resolve) => {
    const startTime = Date.now();
    const check = () => {
      const area = queryOne('#naverComment_201_, [id^="naverComment_"], .u_cbox_area, .u_cbox_list_wrap, [class*="u_cbox"]');
      const iframe = queryOne('iframe[src*="comment"], iframe[src*="cbox"]');
      const visible = (area && area.style?.display !== "none" && area.parentElement !== null) || iframe;
      if (visible) return resolve(true);
      if (Date.now() - startTime > maxWaitTime) return resolve(false);
      setTimeout(check, 300);
    };
    check();
  });

  const clickCommentButton = async () => {
    const selectors = [
      "a.btn_comment.pcol2._cmtList",
      'a[class*="btn_comment"][class*="_cmtList"]',
      "a.btn_comment._cmtList",
      ".btn_comment._cmtList",
      ".btn_comment.pcol2",
      ".btn_comment",
    ];
    let button = null;
    let foundInFrame = false;
    for (const selector of selectors) {
      const buttons = queryAll(selector);
      if (buttons.length > 0) { button = buttons.length > 1 ? buttons[1] : buttons[0]; break; }
    }
    if (!button) {
      for (const selector of selectors) {
        const frame = getMainFrame();
        const frameButtons = qAllInFrame(frame, selector);
        if (frameButtons.length > 0) { button = frameButtons.length > 1 ? frameButtons[1] : frameButtons[0]; foundInFrame = true; break; }
      }
    }
    if (!button) return false;
    const area = queryOne('#naverComment_201_, [id^="naverComment_"], .u_cbox_area, .u_cbox_list_wrap, [class*="u_cbox"]');
    const iframe = queryOne('iframe[src*="comment"], iframe[src*="cbox"]');
    if ((area && area.style?.display !== "none" && area.parentElement !== null) || iframe) return true;
    if (foundInFrame && button) {
      try {
        button.click();
      } catch {
        const href = button.href || button.getAttribute("href");
        if (href) { window.location.href = href; return await waitForComments(); }
      }
    } else {
      button.click();
    }
    return await waitForComments();
  };

  const getLatestDocForComments = () => {
    let latest = document;
    const frame = getMainFrame();
    if (frame) {
      try {
        const frameDoc = frame.contentDocument || frame.contentWindow?.document;
        if (frameDoc) latest = frameDoc;
      } catch {}
    }
    const commentIframe = queryOne('iframe[src*="comment"], iframe[src*="cbox"]');
    if (commentIframe) {
      try {
        const iframeDoc = commentIframe.contentDocument || commentIframe.contentWindow?.document;
        if (iframeDoc) latest = iframeDoc;
      } catch {}
    }
    return latest;
  };

  const checkCommentInCurrentPage = (doc, blogId) => {
    try {
      for (const selector of ['[id^="naverComment_"]', ".u_cbox_area", ".u_cbox_list_wrap", ".u_cbox_list"]) {
        const area = doc.querySelector(selector);
        if (area) {
          const links = area.querySelectorAll("a.u_cbox_thumb_wrap[href], a.u_cbox_name[href]");
          for (const link of Array.from(links)) {
            const href = link.href || link.getAttribute("href");
            if (href && href.includes(`blog.naver.com/${blogId}`)) return true;
          }
        }
      }
      const iframe = doc.querySelector('iframe[src*="comment"], iframe[src*="cbox"]');
      if (iframe) {
        try {
          const iframeDoc = iframe.contentDocument || iframe.contentWindow?.document;
          if (iframeDoc) {
            const links = iframeDoc.querySelectorAll("a.u_cbox_thumb_wrap[href], a.u_cbox_name[href]");
            for (const link of Array.from(links)) {
              const href = link.href || link.getAttribute("href");
              if (href && href.includes(`blog.naver.com/${blogId}`)) return true;
            }
          }
        } catch {}
      }
    } catch {}
    return false;
  };

  const getCommentPageNumbers = (doc) => {
    const numbers = [];
    try {
      const wrap = doc.querySelector(".u_cbox_page_wrap");
      if (!wrap) return numbers;
      wrap.querySelectorAll(".u_cbox_page").forEach((el) => {
        const param = el.getAttribute("data-param");
        if (param) {
          const num = parseInt(param, 10);
          if (!isNaN(num) && !numbers.includes(num)) numbers.push(num);
        } else {
          const span = el.querySelector(".u_cbox_num_page");
          const text = span?.textContent?.trim();
          if (text) {
            const num = parseInt(text, 10);
            if (!isNaN(num) && !numbers.includes(num)) numbers.push(num);
          }
        }
      });
    } catch {}
    return numbers.sort((a, b) => a - b);
  };

  const navigateToPage = async (pageNum, doc) => {
    try {
      const wrap = doc.querySelector(".u_cbox_page_wrap");
      if (!wrap) return false;
      for (const el of Array.from(wrap.querySelectorAll(".u_cbox_page"))) {
        const param = el.getAttribute("data-param");
        const span = el.querySelector(".u_cbox_num_page");
        let target = null;
        if (param) target = parseInt(param, 10);
        else if (span) { const text = span.textContent?.trim(); if (text) target = parseInt(text, 10); }
        if (target === pageNum) {
          if (el.tagName === "STRONG") return true;
          if (el.tagName === "A") { el.click(); await sleep(1000); return true; }
        }
      }
    } catch {}
    return false;
  };

  const checkExistingComment = async (blogId, maxPages) => {
    const opened = await clickCommentButton();
    if (!opened) return false;
    await sleep(1000);
    let doc = getLatestDocForComments();
    const pageNumbers = getCommentPageNumbers(doc).slice(0, Math.max(1, maxPages));
    if (pageNumbers.length === 0) return checkCommentInCurrentPage(doc, blogId);
    const readCurrentPage = () => {
      const current = doc.querySelector('.u_cbox_page_wrap strong.u_cbox_page, .u_cbox_page_wrap .u_cbox_page[class*="current"]');
      if (!current) return null;
      const param = current.getAttribute("data-param");
      const span = current.querySelector(".u_cbox_num_page");
      if (param) return parseInt(param, 10);
      const text = span?.textContent?.trim();
      return text ? parseInt(text, 10) : null;
    };
    let currentPage = readCurrentPage();
    for (const pageNum of pageNumbers) {
      if (currentPage !== pageNum) {
        doc = getLatestDocForComments();
        const navigated = await navigateToPage(pageNum, doc);
        if (!navigated) continue;
        await sleep(1000);
        doc = getLatestDocForComments();
        currentPage = readCurrentPage();
      } else {
        doc = getLatestDocForComments();
      }
      if (checkCommentInCurrentPage(doc, blogId)) return true;
    }
    return false;
  };

  const queryInAllCommentContexts = (selector, filter) => {
    const docs = [];
    const seen = new Set();
    const push = (doc) => { if (!doc || seen.has(doc)) return; seen.add(doc); docs.push(doc); };
    push(document);
    const frame = getMainFrame();
    if (frame) {
      try { push(frame.contentDocument || frame.contentWindow?.document); } catch {}
    }
    push(getLatestDocForComments());
    for (const doc of docs) {
      try {
        const el = doc.querySelector(selector);
        if (el && (!filter || filter(el))) return el;
      } catch {}
    }
    return null;
  };

  const findWriteButton = () => {
    for (const selector of [".btn_write_comment", "a._naverCommentWriteBtn", 'a[class*="btn_write_comment"]', 'a[class*="_naverCommentWriteBtn"]']) {
      const button = queryInAllCommentContexts(selector);
      if (button) return button;
    }
    return null;
  };

  const findCommentTextarea = () => {
    for (const selector of ['[id*="write_textarea"]', '.u_cbox_text[contenteditable="true"]', ".u_cbox_text.u_cbox_text_mention", "#naverComment_201_", '[class*="u_cbox_text"]']) {
      const textarea = queryInAllCommentContexts(selector, (el) => el.hasAttribute("contenteditable") || el.getAttribute("contenteditable") === "true");
      if (textarea) return textarea;
    }
    return null;
  };

  const waitForElement = (finder, timeoutMs) => new Promise((resolve) => {
    const startTime = Date.now();
    const check = () => {
      const element = finder();
      if (element) return resolve(element);
      if (Date.now() - startTime > timeoutMs) return resolve(null);
      setTimeout(check, 200);
    };
    check();
  });

  const pasteCommentText = (element, text) => {
    element.focus();
    element.textContent = "";
    element.innerHTML = "";
    let inserted = false;
    try { inserted = document.execCommand("insertText", false, text); } catch { inserted = false; }
    if (!inserted) { element.textContent = text; element.innerHTML = text; }
    element.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "insertText", data: text }));
    element.dispatchEvent(new Event("change", { bubbles: true }));
    element.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }));
  };

  const typeTextLikeHuman = async (element, text) => {
    element.textContent = "";
    element.innerHTML = "";
    const chars = Array.from(text);
    for (let i = 0; i < chars.length; i++) {
      const current = chars.slice(0, i + 1).join("");
      element.textContent = current;
      element.innerHTML = current;
      element.dispatchEvent(new Event("input", { bubbles: true }));
      await sleep(Math.random() * 50 + 30);
    }
    element.dispatchEvent(new Event("change", { bubbles: true }));
    element.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }));
  };

  const findLikeButton = () => {
    for (const selector of [".my_reaction a.u_likeit_button._face", "a.u_likeit_button._face", "a.u_likeit_button._face.off", ".u_likeit_button._face"]) {
      const button = document.querySelector(selector);
      if (button && button.tagName === "A") return button;
      const frameButton = qInFrame(getMainFrame(), selector);
      if (frameButton && frameButton.tagName === "A") return frameButton;
    }
    return null;
  };

  const findHeartButton = () => {
    for (const selector of ['.my_reaction a.u_likeit_list_button[data-type="like"]', 'a.u_likeit_list_button[data-type="like"]', "a.u_likeit_list_button.double_heart", ".u_likeit_list.like a.u_likeit_list_button"]) {
      const button = document.querySelector(selector);
      if (button) return button;
      const frameButton = qInFrame(getMainFrame(), selector);
      if (frameButton) return frameButton;
    }
    return null;
  };

  const doLike = async () => {
    try {
      const likeButton = findLikeButton();
      if (!likeButton) return { ok: false, reason: "공감 버튼을 찾을 수 없습니다." };
      if (likeButton.classList.contains("on") || !likeButton.classList.contains("off")) {
        return { ok: true, skipped: true, reason: "이미 공감이 눌려있습니다." };
      }
      let heartButton = findHeartButton();
      if (!heartButton) {
        likeButton.dispatchEvent(new MouseEvent("mouseover", { bubbles: true, cancelable: true }));
        await sleep(300);
        heartButton = findHeartButton();
        if (!heartButton) { likeButton.click(); await sleep(500); heartButton = findHeartButton(); }
      }
      if (!heartButton) {
        heartButton = await new Promise((resolve) => {
          const start = Date.now();
          const tick = () => {
            const btn = findHeartButton();
            if (btn) return resolve(btn);
            if (Date.now() - start > 2000) return resolve(null);
            setTimeout(tick, 150);
          };
          tick();
        });
      }
      if (!heartButton) return { ok: false, reason: "하트 버튼을 찾을 수 없습니다." };
      heartButton.click();
      await sleep(500);
      return { ok: true };
    } catch (e) {
      return { ok: false, reason: String(e && e.message || e) };
    }
  };

  const prepareWriteForm = async () => {
    const writeButton = await waitForElement(findWriteButton, 6000);
    if (writeButton) { writeButton.click(); await sleep(1000); }
    else { await sleep(500); }
    const textarea = await waitForElement(findCommentTextarea, 5000);
    if (!textarea) return { ok: false, reason: "댓글 입력 영역을 찾을 수 없습니다." };
    textarea.focus();
    return { ok: true };
  };

  const fillComment = async (text) => {
    if (!String(text || "").trim()) return { ok: false, reason: "댓글 내용이 비어 있습니다." };
    const textarea = await waitForElement(findCommentTextarea, 5000);
    if (!textarea) return { ok: false, reason: "댓글 입력 영역을 찾을 수 없습니다." };
    textarea.focus();
    if (String(text).length >= 60) pasteCommentText(textarea, text);
    else await typeTextLikeHuman(textarea, text);
    await sleep(800);
    return { ok: true };
  };

  const clickSubmitButton = async () => {
    const selectors = [
      "button.u_cbox_btn_upload",
      'button[data-action="write#request"]',
      'button[data-area-code="RPC.write"]',
      'button[class*="u_cbox_btn_upload"]',
    ];
    const isReady = (btn) => {
      if (btn.disabled) return false;
      if (btn.classList.contains("u_cbox_btn_upload_disabled")) return false;
      if (btn.getAttribute("aria-disabled") === "true") return false;
      return true;
    };
    const deadline = Date.now() + 8000;
    while (Date.now() < deadline) {
      const doc = getLatestDocForComments();
      for (const selector of selectors) {
        const button = doc.querySelector(selector);
        if (button && isReady(button)) {
          button.scrollIntoView({ block: "center", inline: "nearest" });
          button.click();
          await sleep(1500);
          return { ok: true };
        }
      }
      await sleep(200);
    }
    return { ok: false, reason: "등록 버튼을 찾거나 클릭할 수 없습니다. (시간 초과)" };
  };

  const out = { like: null, comment: null };

  if (U.doComment && U.skipExisting && U.myBlogId) {
    const exists = await withTimeout(checkExistingComment(String(U.myBlogId), 5), 30000, "timeout");
    if (exists === true) {
      out.comment = { ok: true, skipped: true, reason: "이미 댓글을 단 글로 보입니다." };
    }
  }
  if (U.doComment && !out.comment) {
    await withTimeout((async () => {
      const opened = await clickCommentButton();
      await sleep(opened ? 1500 : 1000);
    })(), 30000, null);
  }
  if (U.doLike) {
    out.like = await withTimeout(doLike(), 30000, { ok: false, reason: "공감 결과 확인 30초 초과" });
  }
  if (U.doComment && !out.comment) {
    const prepared = await withTimeout(prepareWriteForm(), 30000, { ok: false, reason: "댓글 입력 준비 30초 초과" });
    if (!prepared.ok) {
      out.comment = prepared;
    } else {
      const filled = await withTimeout(fillComment(U.commentText), 45000, { ok: false, reason: "댓글 입력 45초 초과" });
      if (!filled.ok) {
        out.comment = filled;
      } else {
        const submitted = await withTimeout(clickSubmitButton(), 30000, { ok: false, reason: "댓글 등록 30초 초과" });
        out.comment = submitted.ok
          ? { ok: true }
          : { ok: false, reason: submitted.reason || "댓글 등록 실패" };
      }
    }
  }
  return out;
})()
"""

ENGAGE_BUDDY_JS = r"""
(async () => {
  const U = ENGAGE_UNIT;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const blogId = String(U.blogId || "").trim();
  if (!blogId) return { ok: false, reason: "blogId가 비어 있습니다." };
  const limitResult = { ok: true, skipped: true, dailyLimitReached: true, reason: "더 이상 이웃을 추가할 수 없습니다. 네이버 1일 신청 한도에 도달했습니다." };
  const pageText = () => String(document.body?.innerText || "").replace(/\s+/g, " ").trim();
  const isLimit = (body) => /더\s*이상\s*이웃을\s*추가할\s*수\s*없습니다/i.test(body);
  const isFull = (body) => /이웃수\s*5000명?\s*초과|5000명?\s*초과.*서로이웃/i.test(body);
  const waitFor = async (predicate, timeoutMs, intervalMs = 120) => {
    const started = Date.now();
    while (Date.now() - started < timeoutMs) {
      const value = predicate();
      if (value) return value;
      await sleep(intervalMs);
    }
    return null;
  };
  const setNativeValue = (node, value) => {
    const descriptor = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(node), "value");
    if (descriptor?.set) descriptor.set.call(node, value);
    else node.value = value;
    node.dispatchEvent(new Event("input", { bubbles: true }));
    node.dispatchEvent(new Event("change", { bubbles: true }));
  };
  const run = async () => {
    const ready = await waitFor(() => /BuddyAdd\.naver/i.test(location.href) || document.querySelector("#each_buddy_add, #message"), 12000, 200);
    let body = pageText();
    if (!ready) {
      const href = String(location.href || "");
      const loginRequired = /nidlogin\.login|nid\.naver\.com\/login/i.test(href) || /로그인(?:이|을)?\s*필요/i.test(body);
      return {
        ok: false,
        loginRequired,
        reason: loginRequired
          ? "네이버 로그인 화면으로 이동했습니다. 소통 탭에서 다시 로그인해 주세요."
          : `서로이웃 팝업 전환에 실패했습니다. 현재 화면: ${href.slice(0, 140) || "주소 없음"}`
      };
    }
    if (isLimit(body)) return limitResult;
    if (isFull(body)) return { ok: true, skipped: true, reason: "이웃 5000명 초과로 서로이웃을 맺을 수 없습니다." };
    if (/현재\s*서로이웃입니다/i.test(body)) return { ok: true, skipped: true, reason: "이미 서로이웃입니다." };
    if (/서로이웃을\s*신청하였습니다|서로이웃\s*신청\s*완료/i.test(body)) {
      return { ok: true, reason: "서로이웃 신청을 보냈습니다." };
    }

    // Naver may show a blocking alert only after the mutual-neighbor option's
    // Next button is clicked (for example, when the target already has 5,000
    // neighbors). Capture it inside the page so Qt never displays a modal that
    // stalls the automation.
    let closeRequested = false;
    let alertMessage = "";
    try { window.close = () => { closeRequested = true; }; } catch (_) {}
    try { window.alert = (message) => { alertMessage = String(message || ""); }; } catch (_) {}

    const relation = document.querySelector("#each_buddy_add");
    if (relation?.disabled || /서로이웃\s*신청을\s*받지\s*않는/i.test(body)) {
      return { ok: true, skipped: true, reason: "서로이웃 신청을 받지 않는 이웃입니다." };
    }

    // Step 1: use Naver's own popup controls so opener/session/CSRF state is
    // preserved.  A synthetic background POST was the source of the timeout.
    if (relation) {
      relation.click();
      relation.dispatchEvent(new Event("change", { bubbles: true }));
      const next = document.querySelector("._buddyAddNext, .button_next");
      if (!next) return { ok: false, reason: "서로이웃 관계 선택의 다음 버튼을 찾지 못했습니다." };
      next.click();
      await sleep(150);
      if (isLimit(alertMessage)) return limitResult;
      if (isFull(alertMessage)) return { ok: true, skipped: true, reason: "상대 이웃 수가 5000명을 초과해 서로이웃 신청을 할 수 없습니다." };
      if (/신청을\s*받지\s*않|신청할\s*수\s*없/i.test(alertMessage)) {
        return { ok: true, skipped: true, reason: alertMessage.slice(0, 160) || "서로이웃 신청을 할 수 없는 이웃입니다." };
      }
    }

    const messageNode = await waitFor(() => document.querySelector("#message, textarea[name='message']"), 12000);
    if (!messageNode) {
      body = pageText();
      if (isLimit(body)) return limitResult;
      if (/신청\s*진행중/i.test(body)) return { ok: true, skipped: true, reason: "이미 서로이웃 신청이 진행 중입니다." };
      return { ok: false, reason: "서로이웃 신청문구 입력 화면으로 넘어가지 못했습니다." };
    }
    setNativeValue(messageNode, String(U.message || "관심사가 비슷해 서로 편하게 소통하고 싶어 신청드립니다."));

    // Keep the popup alive long enough to return a deterministic result to
    // Qt even if Naver calls window.close() immediately after success.
    const submit = document.querySelector("._addBothBuddy, .button_next");
    if (!submit) return { ok: false, reason: "서로이웃 신청 완료 버튼을 찾지 못했습니다." };
    submit.click();
    const completed = await waitFor(() => {
      const text = pageText();
      if (isLimit(text)) return { kind: "limit", text };
      if (isFull(text)) return { kind: "full", text };
      if (/신청(?:이|을)?\s*(?:완료|보냈|되었습니다)|서로이웃\s*신청\s*완료/i.test(text)) return { kind: "success", text };
      if (/신청\s*진행중/i.test(text)) return { kind: "pending", text };
      if (closeRequested) return { kind: "closed", text };
      if (alertMessage) return { kind: "alert", text: alertMessage };
      return null;
    }, 15000);
    if (!completed) return { ok: false, reason: "서로이웃 신청 결과 확인 시간이 초과되었습니다." };
    if (completed.kind === "limit") return limitResult;
    if (completed.kind === "full") return { ok: true, skipped: true, reason: "이웃 5000명 초과로 서로이웃을 맺을 수 없습니다." };
    if (completed.kind === "alert" && /오류|실패|불가|초과/i.test(completed.text)) return { ok: false, reason: completed.text.slice(0, 160) };
    return { ok: true, reason: completed.kind === "pending" ? "서로이웃 신청이 진행 중입니다." : "서로이웃 신청을 보냈습니다." };
  };
  try {
    return await Promise.race([
      run(),
      new Promise((resolve) => setTimeout(() => resolve({ ok: false, reason: "서로이웃 처리 35초 초과" }), 35000))
    ]);
  } catch (e) {
    return { ok: false, reason: String(e && e.message || e) };
  }
})()
"""

ENGAGE_COLLECT_JS = r"""
(() => {
  const listItems = Array.from(document.querySelectorAll(".list_type_1 > li"));
  if (listItems.length === 0) {
    return { success: false, error: "리스트를 찾을 수 없습니다.", links: [], titles: [] };
  }
  const seen = new Set();
  const links = [];
  const titles = [];
  listItems.forEach((li) => {
    const link = li.querySelector("a.imgbox");
    const titleElement = li.querySelector("h5");
    const title = (titleElement?.textContent || "").trim() || link?.getAttribute("title") || "제목 없음";
    if (link) {
      const href = link.href;
      if (/blog\.naver\.com\/([^/]+)\/\d+/.test(href) && !seen.has(href)) {
        seen.add(href);
        links.push(href);
        titles.push(title);
      }
    }
  });
  return { success: true, links, titles };
})()
"""

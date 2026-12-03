(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  function h(tag, attrs) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === 'class') e.className = attrs[k]; else if (k === 'text') e.textContent = attrs[k]; else e.setAttribute(k, attrs[k]); });
    for (var i = 2; i < arguments.length; i++) { var c = arguments[i]; if (c == null) continue; (Array.isArray(c) ? c : [c]).forEach(function (n) { e.appendChild(typeof n === 'string' ? document.createTextNode(n) : n); }); }
    return e;
  }
  function post(path, body) {
    return fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin', body: JSON.stringify(body) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { return { ok: r.ok, status: r.status, j: j }; }); })
      .catch(function () { return { ok: false, status: 0, j: { error: 'Could not reach the server. Check your connection and try again.' } }; });
  }
  function showErr(el, msg) { el.textContent = msg || ''; el.hidden = !msg; if (msg) el.focus && el.setAttribute('tabindex', '-1'); }
  // 8.10.16: every wait shows the spinning ring: the button carries it while the request is in flight, and is restored after.
  function busy(btn, doing) {
    if (!btn) return function () {};
    var label = btn.textContent;
    btn.disabled = true; btn.textContent = '';
    btn.appendChild(h('span', { class: 'spin', 'aria-hidden': 'true' })); btn.appendChild(document.createTextNode(' ' + doing));
    return function () { btn.disabled = false; btn.textContent = label; };
  }
  var F = null, last = null;

  fetch('/api/story/form').then(function (r) { return r.json(); }).then(function (f) {
    F = f;
    $('form-loading').hidden = true;
    $('keep-days').textContent = f.retention_days;
    // 8.10.13: a person reads every story by default; the page says how often, and only describes automatic publishing if it is switched on
    var every = f.review_days === 7 ? 'usually within a week' : 'within about ' + f.review_days + ' days';
    if (f.publish === 'review') $('how-publish').innerHTML = '<strong>A member of the team reads every story before it is added to the library,</strong> ' + every + ', while it is kept encrypted. The wait also helps protect you: a story that appears later is harder to link to something that has just happened at work.';
    else if (f.publish === 'no_human') $('how-publish').innerHTML = '<strong>No person reads your story before it is published.</strong> Our checks remove names, contact details, dates and amounts, and replace places, organisations, job titles, team sizes and specific events with general words. You see exactly what would be published, and nothing is kept until you approve it. If anything could still identify you, it is not published: you are asked to change it. Your original words are never stored.';
    else $('how-publish').innerHTML = '<strong>If it passes every check, it is added to the library.</strong> If anything is in doubt, a member of the team checks it first, while it is kept encrypted.';
    f.themes.forEach(function (t) { $('s-theme').appendChild(h('option', { value: t.key, text: t.label })); $('rs-theme').appendChild(h('option', { value: t.key, text: t.label })); });
    // 8.10.14: narrative first — the AI on this computer drafts the title, summary and labels from her anonymised story.
    // With no local model she fills them in herself, so the form shows them instead.
    var topicsByTheme = {};
    (f.topics || []).forEach(function (t) { (topicsByTheme[t.theme] = topicsByTheme[t.theme] || []).push(t); });
    function fillTopics(sel, onlyTheme) {
      var cur = sel.value; sel.textContent = '';
      if (sel.id === 'pv-topic') sel.appendChild(h('option', { value: '', text: f.publish === 'no_human' ? 'Not found: please choose one' : 'Not found: the team will choose one' }));
      else sel.appendChild(h('option', { value: '', text: 'Choose one, or leave it to the checks' }));
      Object.keys(topicsByTheme).forEach(function (tk) {
        if (onlyTheme && tk !== onlyTheme) return;
        var g = h('optgroup', { label: (f.themes.find(function (x) { return x.key === tk; }) || {}).label || tk });
        topicsByTheme[tk].forEach(function (t) { var o = h('option', { value: t.key, text: t.label }); if (t.key === cur) o.selected = true; g.appendChild(o); });
        sel.appendChild(g);
      });
    }
    fillTopics($('s-topic')); fillTopics($('pv-topic'));
    $('s-theme').addEventListener('change', function () { fillTopics($('s-topic'), $('s-theme').value || null); });
    $('how-draft').hidden = !f.drafting;
    $('own-fields').hidden = !!f.drafting;
    f.sections.forEach(function (s) {
      var id = 'sec-' + s.key, hid = id + '-hint', cid = id + '-count', main = s.key === 'happened';
      var ta = h('textarea', { id: id, rows: s.key === 'happened' ? '7' : '3', maxlength: String(s.max), 'aria-describedby': hid + ' ' + cid });
      if (s.required) ta.setAttribute('required', '');
      var count = h('span', { class: 'small muted count', id: cid, 'aria-live': 'off', text: '0 of ' + s.max });
      ta.addEventListener('input', function () { count.textContent = ta.value.length + ' of ' + s.max; });
      var hint = main ? h('div', { class: 'small hint prompts', id: hid }, h('p', { text: 'In your own words. You might include:' }),
          h('ul', null, ['what happened', 'what you did, or tried', 'what helped, or would have helped', 'how it turned out (it’s fine if it isn’t over)'].map(function (t) { return h('li', { text: t }); })),
          h('p', { class: 'muted', text: 'The questions under “Add more detail” are optional.' }))
        : h('p', { class: 'small muted hint', id: hid, text: s.hint });
      var field = h('div', { class: 'field' + (main ? ' mainstory' : '') }, h('label', { for: id }, s.label), hint, ta, count);
      if (main && window.sheworksVoice) {          // 8.10.11: on-device speech only, as on the chat page
        var mic = window.sheworksVoice.button(ta, function () { ta.dispatchEvent(new Event('input')); },
          { label: 'Speak your story', after: 'Speech has no capital letters, so names may be harder for us to spot: please check the preview carefully.' });
        if (mic) { field.appendChild(h('div', { class: 'microw' }, mic[0])); field.appendChild(mic[1]); }
      }
      (main ? $('main-section') : $('sections')).appendChild(field);
    });
    Object.keys(f.approach_labels).forEach(function (k) { $('pv-approach').appendChild(h('option', { value: k, text: f.approach_labels[k] })); });
    Object.keys(f.outcome_labels).forEach(function (k) { $('pv-outcome').appendChild(h('option', { value: k, text: f.outcome_labels[k] })); });
    var radios = function (box, name, list) {
      list.forEach(function (o, i) { var id = name + '-' + o.key;
        box.appendChild(h('label', { class: 'check', for: id }, h('input', { type: 'radio', name: name, id: id, value: o.key }), ' ' + o.label)); });
    };
    radios($('approaches'), 'approach', f.approaches); radios($('outcomes'), 'outcome', f.outcomes);
    f.countries.forEach(function (c) { $('country').appendChild(h('option', { value: c, text: c || 'I’d rather not say' })); });
    f.resource_types.forEach(function (t) { $('rs-type').appendChild(h('option', { value: t.key, text: t.label })); });
    openFromHash();
  }).catch(function () { var el = $('form-loading'); if (el) el.textContent = 'The form could not be loaded. Please reload the page.'; });
  function openFromHash() {           // /share#suggest and /share#withdraw open their box, on arrival or when the address changes
    var id = location.hash.slice(1);
    if (id === 'suggest' || id === 'withdraw') { $(id).open = true; $(id).scrollIntoView(); var f = $(id).querySelector('input'); if (f) f.focus({ preventScroll: true }); }
  }
  window.addEventListener('hashchange', openFromHash);

  function picked(name) { var el = document.querySelector('input[name="' + name + '"]:checked'); return el ? el.value : ''; }
  function gather(fromPreview) {
    var sec = {};
    F.sections.forEach(function (s) { var el = fromPreview ? $('pv-' + s.key) : $('sec-' + s.key); sec[s.key] = el ? el.value : ''; });
    var useRead = fromPreview && !$('readas').hidden;                 // what she confirmed in "Title, summary and labels"
    return { sections: sec, theme: $('s-theme').value, approach: useRead ? $('pv-approach').value : picked('approach'),
             outcome_type: useRead ? $('pv-outcome').value : picked('outcome'), country: $('country').value,
             title: fromPreview ? $('pv-title').value : $('s-title').value,
             summary: fromPreview ? $('pv-summary').value : $('s-summary').value,
             topic: fromPreview ? $('pv-topic').value : $('s-topic').value,
             consents: { own: $('c-own').checked, publish: $('c-publish').checked, special: $('c-special').checked,
                         recognisable: (document.querySelector('input[name="recog"]:checked') || {}).value || null } };
  }
  function check(body, focus) {
    $('check').disabled = $('recheck').disabled = true;
    showCheckBusy();
    return post('/api/story/check', body).then(function (x) {
      hideCheckBusy();
      $('check').disabled = $('recheck').disabled = false;
      if (!x.ok) { showErr(focus === 'form' ? $('form-err') : $('send-err'), x.j.error || 'Something went wrong. Please try again.'); return; }
      showErr($('form-err'), ''); showErr($('send-err'), '');
      last = x.j; renderPreview(x.j);
      if (focus === 'form') { $('preview').hidden = false; $('preview').focus(); $('preview').scrollIntoView({ block: 'start' }); }
    });
  }
  // 8.10.16: while the check runs, show what is happening, step by step, as the chat page does while it waits.
  // The steps describe the real work; they appear on a timer, because the server answers in one go. After 15
  // seconds, say plainly that it is slow. The spinning ring is the waiting sign; it stops if motion is reduced.
  var busyTimers = [];
  function stopCheckBusy() { busyTimers.forEach(clearTimeout); busyTimers = []; }
  function showCheckBusy() {
    stopCheckBusy();
    var box = $('check-busy'); box.textContent = ''; box.hidden = false;
    box.appendChild(h('span', { class: 'spin', 'aria-hidden': 'true' }));
    var steps = ['Removing personal details from your story: names, places, dates and anything else that could identify you.',
      'Checking what is left for anything that could still identify you.'];
    if (F && F.drafting) steps.push('The AI on this computer is drafting a title, a summary and labels from your anonymised story. Nothing leaves this computer.');
    box.appendChild(h('p', { text: steps[0] }));
    steps.slice(1).forEach(function (t, i) { busyTimers.push(setTimeout(function () { if (!box.hidden) box.appendChild(h('p', { text: t })); }, 1200 * (i + 1))); });
    busyTimers.push(setTimeout(function () { if (!box.hidden) box.appendChild(h('p', { class: 'slow', text: 'This is taking longer than usual. You can keep waiting, or try a shorter story.' })); }, 15000));
  }
  function hideCheckBusy() { stopCheckBusy(); var box = $('check-busy'); box.hidden = true; box.textContent = ''; }
  $('story-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var b = gather(false);
    if (b.sections.happened.trim().length < 40) { showErr($('form-err'), 'Please describe what happened in at least a couple of sentences.'); $('sec-happened').focus(); return; }
    check(b, 'form');
  });
  $('recheck').addEventListener('click', function () { check(gather(true), 'preview'); });

  function renderPreview(p) {
    $('removed').textContent = p.removed.length ? 'We removed automatically: ' + p.removed.join(', ') + '. They are shown in square brackets.' : 'We found no personal details to remove.';
    var sup = $('support'); sup.textContent = '';
    if (p.support && p.support.message) {
      sup.appendChild(h('div', { class: 'help', role: 'note' }, h('p', null, h('strong', { text: p.support.title || 'Support is available' })), h('p', { text: p.support.message }),
        (p.support.resources || []).length ? h('ul', null, p.support.resources.map(function (r) { return h('li', { text: (r.name || r.label || '') + (r.contact ? ': ' + r.contact : '') }); })) : null));
    }
    var box = $('pv-sections'); box.textContent = '';
    F.sections.forEach(function (s) {
      var text = p.sections[s.key] || '';
      if (!text) return;
      var id = 'pv-' + s.key, ta = h('textarea', { id: id, rows: s.key === 'happened' ? '7' : '3', maxlength: String(s.max) });
      ta.value = text;
      var flags = (p.flags[s.key] || []).filter(function (f) { return f.severity !== 'safety'; });
      var list = flags.length ? h('ul', { class: 'flags', 'aria-label': 'Things to check in this part' }, flags.map(function (f) {
        var li = h('li', { class: 'flag f-' + f.severity }, h('mark', { text: f.match }), ' ',
          f.severity === 'sensitive' ? 'This is about ' + f.label + '. You can keep it with your explicit consent below, or remove it.' : 'This is ' + f.label + ', and it could identify you.');
        if (f.suggestion) {
          var b = h('button', { type: 'button', class: 'linkbtn', text: 'Replace with “' + f.suggestion + '”' });
          b.addEventListener('click', function () { if (ta.value.indexOf(f.match) > -1) { ta.value = ta.value.replace(f.match, f.suggestion); li.classList.add('fixed'); b.disabled = true; b.textContent = 'Replaced'; } });
          li.appendChild(h('span', null, ' ', b));
        }
        return li;
      })) : h('p', { class: 'small muted', text: 'Nothing else to check in this part.' });
      box.appendChild(h('div', { class: 'field pvsec' }, h('label', { for: id, text: s.label }), ta, list));
    });
    var sens = p.sensitive || [];
    $('c-special-row').hidden = !sens.length;
    if (sens.length) $('c-special-text').textContent = 'I give my explicit consent for the details about ' + sens.join(', ') + ' to be kept and shown in my anonymised story.';
    else $('c-special').checked = false;
    $('filed').textContent = '';
    $('filed').appendChild(h('div', null, h('p', null, h('strong', { text: 'How it will be filed' })),
      h('p', { class: 'small', text: 'Topic: ' + (p.topic_label || (F.publish === 'no_human' ? 'not found: please choose one below' : 'not found: change it below, or a member of the team will choose one')) + '.' }),
      h('p', { class: 'small', text: 'Title: ' + p.title }), h('p', { class: 'small', text: 'Summary: ' + p.summary }),
      h('p', { class: 'small muted', text: p.summary_by === 'fixed wording' ? 'The title and summary use fixed wording.'
        : p.summary_by === 'her own words' ? 'The title and summary are your own words.'
        : 'The summary was written by an AI model (' + p.summary_by + ') from your anonymised story, and checked by code.' })));
    var u = p.usefulness || {}; $('usefulnote').hidden = !u.message; $('usefulnote').textContent = u.message || '';
    var dr = p.drafted || {}; $('draftednote').hidden = !Object.keys(dr).length;
    $('draftednote').textContent = Object.keys(dr).length ? 'Drafted by the AI on this computer, from your anonymised story — check every field below and change what is not right. Nothing is kept until you confirm.' : '';
    $('readas').hidden = false; $('pv-title').value = p.title; $('pv-summary').value = p.summary; $('pv-topic').value = p.topic || '';
    $('pv-approach').value = p.approach; $('pv-outcome').value = p.stance;
    // 8.10.11: what the checks noticed, and what the fixed rules decided, in plain words
    var rk = $('risks'); rk.textContent = ''; rk.hidden = !(p.risks || []).length;
    if ((p.risks || []).length) rk.appendChild(h('div', null, h('p', null, h('strong', { text: 'What our checks noticed' })),
      h('ul', { class: 'small' }, p.risks.map(function (r) { return h('li', { text: r.reason }); })),
      h('p', { class: 'small muted', text: 'This helps us look after your story. It is never used to judge you or anyone else.' })));
    var d = $('decision'); d.textContent = ''; d.className = 'decision d-' + p.decision;
    var heads = { pass: 'It can be published', hold: 'Before it can be published', decline: 'It can’t be published as it is' };
    d.appendChild(h('p', null, h('strong', { text: heads[p.decision] })));
    if (p.decision === 'pass') d.appendChild(h('p', { class: 'small', text: 'Check the text above once more. When you approve it, it is added to the library.' }));
    else d.appendChild(h('ul', { class: 'small' }, p.reasons.map(function (r) { return h('li', { text: r.charAt(0).toUpperCase() + r.slice(1) + '.' }); })));
    if (p.decision === 'hold') d.appendChild(h('p', { class: 'small', text: 'You can change the text and check it again, or send it as it is for a member of the team to check.' }));
    if (p.decision === 'decline') d.appendChild(h('p', { class: 'small', text: 'Please change the text, then check it again.' }));
    $('send').textContent = p.decision === 'pass' ? 'Approve and publish' : 'Send it for the team to check';
    $('send').hidden = p.decision === 'decline';
    $('will').textContent = p.will === 'publish' ? 'If you send it now, it will be added to the library straight away.'
      : 'If you send it now, a member of the team will check it first, because: ' + p.reasons.join('; ') + '.';
  }

  $('send').addEventListener('click', function () {
    var b = gather(true);
    if (!b.consents.own || !b.consents.publish) { showErr($('send-err'), 'Please tick both boxes to confirm.'); ($('c-own').checked ? $('c-publish') : $('c-own')).focus(); return; }
    if (!b.consents.recognisable) { showErr($('send-err'), 'Please answer whether someone could recognise you, or anyone else, from your story.'); document.querySelector('input[name="recog"]').focus(); return; }
    if (b.consents.recognisable === 'yes') { showErr($('send-err'), 'Please change the details that could identify you or others, then check your changes.'); $('pv-happened') && $('pv-happened').focus(); return; }
    if (!$('c-special-row').hidden && !b.consents.special) { showErr($('send-err'), 'Your story mentions ' + last.sensitive.join(', ') + '. Tick the box to give your explicit consent, or remove those details and check your changes.'); $('c-special').focus(); return; }
    // 8.10.17: the button shows it is working, with the same spinning ring as the check, until the server answers.
    // The send runs the check once more before the story goes to the team, so the line under the button says why it is slow.
    var sendLabel = $('send').textContent;
    $('send').disabled = true;
    $('send').textContent = ''; $('send').appendChild(h('span', { class: 'spin', 'aria-hidden': 'true' })); $('send').appendChild(document.createTextNode(' Sending…'));
    var sb = $('send-busy'); sb.textContent = ''; sb.hidden = false;
    sb.appendChild(h('span', { class: 'spin', 'aria-hidden': 'true' }));
    sb.appendChild(h('p', { text: 'Checking your story once more, then sending it to the team. This is the same check as before, so it can take a little while.' }));
    post('/api/story/submit', b).then(function (x) {
      $('send').disabled = false; $('send').textContent = sendLabel; sb.hidden = true; sb.textContent = '';
      if (!x.ok) { showErr($('send-err'), x.j.error || 'Something went wrong. Please try again.'); return; }
      $('story-form').hidden = true; $('preview').hidden = true; $('done').hidden = false;
      $('done-msg').textContent = x.j.status === 'published' ? 'Your story has been added to the library. Thank you for helping other women.'
        : 'Your story is with the team, kept encrypted until they check it. If it is still waiting after ' + x.j.retention_days + ' days, it is deleted.';
      $('code').textContent = x.j.code;
      $('done').focus(); $('done').scrollIntoView({ block: 'start' });
    });
  });
  $('copy').addEventListener('click', function () {
    var t = $('code').textContent;
    (navigator.clipboard ? navigator.clipboard.writeText(t) : Promise.reject()).then(function () { $('copied').textContent = 'Copied.'; }, function () { $('copied').textContent = 'Select the code and copy it.'; });
  });
  function changesBox(x) {        // 8.10.11: the team changed her story: she sees their version and decides
    var box = $('wd-changes'); box.textContent = '';
    if (x.status !== 'awaiting_author') return;
    var parts = Object.keys(x.headings).filter(function (k) { return x.sections[k]; }).map(function (k) {
      var changed = (x.before || {})[k] !== x.sections[k];
      return h('div', { class: 'pvsec' }, h('p', null, h('strong', { text: x.headings[k] + (changed ? ' (changed by the team)' : '') })), h('p', { text: x.sections[k] }));
    });
    var ok = h('button', { type: 'button', class: 'primary', text: 'Approve the changes and publish' });
    ok.addEventListener('click', function () { var done = busy(ok, 'Publishing…'); post('/api/story/status', { code: $('wd-code').value, action: 'approve' }).then(function (y) {
      done(); $('wd-msg').textContent = y.ok ? 'Thank you. Your story has been added to the library.' : (y.j.error || 'Something went wrong. Please try again.'); if (y.ok) box.textContent = ''; }); });
    box.appendChild(h('div', { class: 'changes' }, h('p', { text: 'The team suggested these changes, to protect you or others. If you don’t approve them by ' + (x.expires_at || '').slice(0, 10) + ', your story is deleted.' }), parts, h('p', null, ok)));
  }
  $('wd-check').addEventListener('click', function () {
    var done = busy($('wd-check'), 'Checking…');
    post('/api/story/status', { code: $('wd-code').value }).then(function (x) {
      done();
      var says = { published: 'Your story is in the library.', review: 'Your story is waiting for a member of the team to check it.', awaiting_author: 'The team has suggested changes to your story. Please check them below.' };
      $('wd-msg').textContent = x.ok ? (says[x.j.status] || '') : (x.j.error || 'Something went wrong. Please try again.');
      if (x.ok) changesBox(x.j); else $('wd-changes').textContent = '';
    });
  });
  $('wd-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var done = busy(e.submitter, 'Removing…');
    post('/api/story/withdraw', { code: $('wd-code').value }).then(function (x) {
      done();
      $('wd-msg').textContent = x.ok ? 'Your story has been removed.' : (x.j.error || 'Something went wrong. Please try again.');
      if (x.ok) $('wd-code').value = '';
    });
  });
  $('rs-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var done = busy(e.submitter, 'Sending…');
    post('/api/resource/suggest', { link: $('rs-link').value, title: $('rs-title').value, content_type: $('rs-type').value, theme: $('rs-theme').value, why: $('rs-why').value })
      .then(function (x) {
        done();
        $('rs-msg').textContent = x.ok ? 'Thank you. The team will read it.' : (x.j.error || 'Something went wrong. Please try again.');
        if (x.ok) $('rs-form').reset();
      });
  });
})();

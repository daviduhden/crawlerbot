/* Centralized web localization. Catalogs are served by /api/i18n/<locale>.
 *
 * Responsibilities:
 *  - Normalize a saved/browser/requested locale to one of the four supported
 *    catalogs (DEFAULT is en-US).
 *  - Load the catalog JSON from the local server and apply translations using
 *    textContent/setAttribute only, so catalog strings are never parsed as HTML.
 *  - Fall back to the existing DOM text/placeholder when a key is missing, and
 *    retry loading the default locale if a non-default catalog fetch fails.
 *  - Persist the chosen locale in localStorage (guarded for private modes) and
 *    inject a locale <select> into the page top navigation.
 */
(function () {
  'use strict';
  var DEFAULT = 'en-US';
  var SUPPORTED = ['en-US', 'es-ES', 'ru-RU', 'zh-Hans'];
  var STORAGE_KEY = 'crawlerbot_locale';
  var catalog = {};
  var current = DEFAULT;

  // Accept exact tags case-insensitively, then map a bare language prefix
  // (en/es/ru/zh) to its supported regional catalog; unknown values use DEFAULT.
  function normalize(value) {
    if (!value) return DEFAULT;
    var raw = String(value).replace('_', '-');
    for (var i = 0; i < SUPPORTED.length; i++) {
      if (SUPPORTED[i].toLowerCase() === raw.toLowerCase()) return SUPPORTED[i];
    }
    var lang = raw.split('-')[0].toLowerCase();
    if (lang === 'en') return 'en-US';
    if (lang === 'es') return 'es-ES';
    if (lang === 'ru') return 'ru-RU';
    if (lang === 'zh') return 'zh-Hans';
    return DEFAULT;
  }

  // Missing keys fall back to the caller-provided fallback (often existing DOM
  // text), then to the key itself. `{name}` placeholders are substituted only
  // for own properties of params; unknown placeholders remain literal.
  function t(key, params, fallback) {
    var tpl = catalog[key] || fallback || key;
    if (!params) return tpl;
    return String(tpl).replace(/\{([a-zA-Z_][a-zA-Z0-9_]*)\}/g, function (m, name) {
      return Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : m;
    });
  }

  // Locale-safe DOM write: never use innerHTML for translated strings.
  function setText(el, text) {
    if (el && typeof text === 'string') el.textContent = text;
  }

  // Applies the loaded catalog to the static shell: html[lang], data-i18n
  // text nodes, data-i18n-placeholder attributes, nav/tab labels (keeping
  // leading icons) and the locale selector's selected value.
  function apply() {
    document.documentElement.lang = current;
    document.querySelectorAll('[data-i18n]').forEach(function (el) {
      var key = el.getAttribute('data-i18n');
      if (key) setText(el, t(key, null, el.textContent));
    });
    document.querySelectorAll('[data-i18n-placeholder]').forEach(function (el) {
      var key = el.getAttribute('data-i18n-placeholder');
      if (key) el.setAttribute('placeholder', t(key, null, el.getAttribute('placeholder') || ''));
    });
    // Navigation and main tabs use icons in their labels; translate by stable selectors.
    setText(document.getElementById('nav-groups'), '🌐 ' + t('web.nav.groups'));
    setText(document.getElementById('nav-queue'), '🗺 ' + t('web.nav.queue'));
    setText(document.getElementById('nav-graph'), '📊 ' + t('web.nav.graph'));
    setText(document.getElementById('nav-stats'), '📈 ' + t('web.nav.stats'));
    var tabMap = {
      dashboard: 'web.tab.dashboard',
      groups: 'web.tab.groups',
      feed: 'web.tab.feed',
      contacts: 'web.tab.contacts',
      osint: 'web.tab.osint',
      captchas: 'web.tab.captchas'
    };
    Object.keys(tabMap).forEach(function (name) {
      var btn = document.querySelector('[onclick*="switchTab(\'' + name + '\')"]');
      if (btn) {
        var icon = (btn.textContent || '').trim().split(/\s+/)[0] || '';
        setText(btn, (icon ? icon + ' ' : '') + t(tabMap[name]));
      }
    });
    var searchGroups = document.getElementById('groupSearchInput');
    if (searchGroups) searchGroups.setAttribute('placeholder', t('web.placeholder.search_groups', null, 'Search groups...'));
    var searchMembers = document.getElementById('osintSearchInput');
    if (searchMembers) searchMembers.setAttribute('placeholder', t('web.placeholder.search_members', null, 'Search members...'));
    var langSelect = document.getElementById('crawlerbotLocaleSelect');
    if (langSelect) langSelect.value = current;
  }

  // Fetches the catalog for the normalized locale, persists the choice and
  // applies it. A failed non-default fetch retries with DEFAULT (which is
  // itself persisted); if DEFAULT also fails, the previous catalog/DOM stays.
  function load(locale) {
    current = normalize(locale);
    try { localStorage.setItem(STORAGE_KEY, current); } catch (e) {}
    fetch('/api/i18n/' + encodeURIComponent(current))
      .then(function (r) { if (!r.ok) throw new Error('catalog fetch failed'); return r.json(); })
      .then(function (data) {
        catalog = (data && data.messages) || {};
        apply();
      })
      .catch(function () {
        if (current !== DEFAULT) load(DEFAULT);
      });
  }

  // Insert the locale picker once into the top navigation (or mainNav fallback).
  // Kept out of the static HTML so localized pages that do not load i18n.js
  // remain unaffected.
  function addSelector() {
    if (document.getElementById('crawlerbotLocaleSelect')) return;
    var nav = document.querySelector('.topnav') || document.getElementById('mainNav');
    if (!nav) return;
    var label = document.createElement('label');
    label.style.cssText = 'margin-left:auto;display:inline-flex;align-items:center;gap:4px;font-size:0.78rem;color:var(--text-muted);padding:0 6px;';
    var select = document.createElement('select');
    select.id = 'crawlerbotLocaleSelect';
    select.setAttribute('aria-label', 'Language');
    select.style.cssText = 'background:var(--surface);color:var(--text);border:1px solid var(--border);border-radius:6px;padding:2px 4px;font-size:0.78rem;';
    SUPPORTED.forEach(function (loc) {
      var opt = document.createElement('option');
      opt.value = loc;
      opt.textContent = loc;
      select.appendChild(opt);
    });
    select.value = current;
    select.addEventListener('change', function () { load(select.value); });
    label.appendChild(select);
    nav.appendChild(label);
  }

  // Resolve initial locale from localStorage, then browser language, then
  // DEFAULT, and expose the small global API used by dashboard scripts.
  var saved = null;
  try { saved = localStorage.getItem(STORAGE_KEY); } catch (e) {}
  current = normalize(saved || (navigator.language || DEFAULT));
  window.crawlerbotT = t;
  window.crawlerbotLocale = function () { return current; };
  window.crawlerbotSetLocale = load;

  // Defer DOM work until the document is parsed; scripts loaded late run
  // immediately. Either path adds the picker and loads the catalog.
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { addSelector(); load(current); });
  } else {
    addSelector();
    load(current);
  }
})();

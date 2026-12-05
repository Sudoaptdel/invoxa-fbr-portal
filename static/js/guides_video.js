/*
  Video guide pages: click-to-load player, chapter links, scroll reveals and the
  FAQ accordion. Plain ES5-style DOM code, no libraries, loaded with `defer`
  from templates/guides/video_detail.html so nothing here blocks first paint.

  Everything is gated behind `html.vg-js`: if the script never runs (JS off, or a
  cached 404), the facade play button stays hidden and the native controls of a
  self-hosted <video> still work, so the page is never left dead.
*/
(function () {
  'use strict';

  var root = document.documentElement;
  root.classList.add('vg-js');

  var reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function all(selector, scope) {
    return Array.prototype.slice.call((scope || document).querySelectorAll(selector));
  }

  /* ======================================================================
     1. PLAYER — facade: only the local thumbnail is painted until the
        visitor asks for the video.
     ====================================================================== */

  function screenOf(player) {
    return player.querySelector('.vg-screen');
  }

  function videoOf(player) {
    return player.querySelector('[data-vg-video]');
  }

  /* Warm the connection to Drive without rendering the iframe: a no-cors
     fetch resolves once the resource is in the HTTP cache, so the iframe that
     the click creates afterwards starts almost immediately. */
  function warmDrive(player) {
    if (player.getAttribute('data-vg-warmed') || !window.fetch) { return; }
    player.setAttribute('data-vg-warmed', '1');
    try {
      fetch(player.getAttribute('data-vg-embed'), { mode: 'no-cors', cache: 'force-cache' });
    } catch (error) { /* warm-up is optional; the click path still works */ }
  }

  function mountDriveFrame(player, autoplay) {
    var screen = screenOf(player);
    if (!screen || player.querySelector('.vg-media')) { return player.querySelector('.vg-media'); }
    var frame = document.createElement('iframe');
    frame.className = 'vg-media';
    frame.src = player.getAttribute('data-vg-embed') + (autoplay ? '?autoplay=1' : '');
    frame.title = 'Video: ' + (player.getAttribute('data-vg-title') || 'Invoxa tutorial');
    frame.setAttribute('allow', 'autoplay; fullscreen');
    frame.setAttribute('loading', 'lazy');
    frame.setAttribute('referrerpolicy', 'no-referrer');
    frame.setAttribute('allowfullscreen', '');
    frame.setAttribute('allowtransparency', 'true');
    screen.appendChild(frame);
    return frame;
  }

  /* The self-hosted <video> ships with native controls for no-JS visitors;
     once this runs we take over with the styled bar in the site's colours. */
  function wireSelfControls(player) {
    var video = videoOf(player);
    var bar = player.querySelector('[data-vg-controls]');
    if (!video || !bar || bar.getAttribute('data-vg-wired')) { return; }
    bar.setAttribute('data-vg-wired', '1');
    bar.hidden = false;
    video.controls = false;

    var toggle = bar.querySelector('[data-vg-toggle]');
    var seekbar = bar.querySelector('[data-vg-seekbar]');
    var current = bar.querySelector('[data-vg-current]');
    var total = bar.querySelector('[data-vg-duration]');
    var speed = bar.querySelector('[data-vg-speed]');
    var expand = bar.querySelector('[data-vg-fullscreen]');
    var dragging = false;

    function stamp(seconds) {
      if (!isFinite(seconds) || seconds < 0) { return '0:00'; }
      var mins = Math.floor(seconds / 60);
      var secs = Math.floor(seconds % 60);
      return mins + ':' + (secs < 10 ? '0' + secs : secs);
    }

    function syncIcon() {
      player.setAttribute('data-vg-playing', video.paused ? '0' : '1');
      toggle.setAttribute('aria-label', video.paused ? 'Play video' : 'Pause video');
    }

    toggle.addEventListener('click', function () {
      if (video.paused) { video.play(); } else { video.pause(); }
    });

    video.addEventListener('play', syncIcon);
    video.addEventListener('pause', syncIcon);
    video.addEventListener('ended', syncIcon);

    video.addEventListener('loadedmetadata', function () {
      total.textContent = stamp(video.duration);
      seekbar.max = String(Math.max(1, Math.floor(video.duration)));
    });

    video.addEventListener('timeupdate', function () {
      if (dragging) { return; }
      current.textContent = stamp(video.currentTime);
      seekbar.value = String(video.currentTime);
      seekbar.style.setProperty('--vg-fill', (video.currentTime / (video.duration || 1) * 100).toFixed(2) + '%');
    });

    seekbar.addEventListener('pointerdown', function () { dragging = true; });
    seekbar.addEventListener('change', function () { video.currentTime = parseFloat(seekbar.value); });
    seekbar.addEventListener('input', function () {
      current.textContent = stamp(parseFloat(seekbar.value));
      if (dragging) { video.currentTime = parseFloat(seekbar.value); }
    });
    seekbar.addEventListener('pointerup', function () { dragging = false; });
    seekbar.addEventListener('keyup', function () {
      video.currentTime = parseFloat(seekbar.value);
      seekbar.blur();
    });

    speed.addEventListener('change', function () {
      video.playbackRate = parseFloat(speed.value);
    });

    expand.addEventListener('click', function () {
      var host = player;
      if (document.fullscreenElement) {
        document.exitFullscreen();
      } else if (host.requestFullscreen) {
        host.requestFullscreen();
      } else if (video.webkitEnterFullscreen) {
        video.webkitEnterFullscreen(); /* iOS Safari */
      }
    });
  }

  function activate(player) {
    if (player.getAttribute('data-vg-active')) { return; }
    player.setAttribute('data-vg-active', '1');
    var source = player.getAttribute('data-vg-source');
    if (source === 'self') {
      wireSelfControls(player);
      var video = videoOf(player);
      if (video && video.paused) {
        var started = video.play();
        if (started && started.catch) { started.catch(function () { /* autoplay blocked */ }); }
      }
    } else {
      mountDriveFrame(player, true);
    }
  }

  all('[data-vg-player]').forEach(function (player) {
    var trigger = player.querySelector('[data-vg-play]');
    if (!trigger) { return; }
    trigger.addEventListener('click', function () { activate(player); });

    if (player.getAttribute('data-vg-source') === 'drive') {
      /* Pre-warm on intent, and again when the browser is idle, so the first
         click does not pay the TLS + Drive bootstrap cost. */
      ['pointerenter', 'focus'].forEach(function (type) {
        trigger.addEventListener(type, function () { warmDrive(player); }, { once: true });
      });
      var idle = window.requestIdleCallback || function (fn) { setTimeout(fn, 2500); };
      idle(function () { warmDrive(player); });
    }
  });

  /* ======================================================================
     2. CHAPTERS — "self" seeks the file, "drive" scrolls to the section.
        The links are real anchors, so without JS they still jump to the
        written step for that chapter.
     ====================================================================== */
  all('[data-vg-chapter]').forEach(function (link) {
    link.addEventListener('click', function (event) {
      var player = document.querySelector('[data-vg-player]');
      if (!player || player.getAttribute('data-vg-source') !== 'self') { return; }
      event.preventDefault();
      activate(player);
      var video = videoOf(player);
      var seconds = parseInt(link.getAttribute('data-vg-seek'), 10) || 0;
      if (video) {
        var seekTo = function () { video.currentTime = seconds; };
        if (video.readyState >= 1) { seekTo(); } else {
          video.addEventListener('loadedmetadata', seekTo, { once: true });
        }
        if (video.paused) { var p = video.play(); if (p && p.catch) { p.catch(function () {}); } }
      }
      player.scrollIntoView({ behavior: reduceMotion ? 'auto' : 'smooth', block: 'center' });
    });
  });

  /* ======================================================================
     3. FAQ ACCORDION — <details>/<summary> is the accessible skeleton (it
        works with JS off); this only adds the height animation.
     ====================================================================== */
  all('[data-vg-faq]').forEach(function (details) {
    var summary = details.querySelector('summary');
    var panel = details.querySelector('[data-vg-faq-panel]');
    if (!summary || !panel) { return; }

    function settle() {
      panel.style.height = '';
      panel.style.opacity = '';
      panel.style.overflow = '';
    }

    summary.addEventListener('click', function (event) {
      if (reduceMotion) { return; } /* instant open/close is the accessible floor */
      event.preventDefault();
      var closing = details.open;
      if (!closing) {
        details.open = true;
        panel.style.overflow = 'hidden';
        panel.style.opacity = '0';
        panel.style.height = '0px';
        requestAnimationFrame(function () {
          panel.style.transition = 'height 0.28s ease, opacity 0.28s ease';
          panel.style.height = panel.scrollHeight + 'px';
          panel.style.opacity = '1';
        });
        return;
      }
      panel.style.overflow = 'hidden';
      panel.style.transition = 'height 0.22s ease, opacity 0.18s ease';
      panel.style.height = panel.scrollHeight + 'px';
      requestAnimationFrame(function () { panel.style.height = '0px'; panel.style.opacity = '0'; });
      window.setTimeout(function () {
        details.open = false;
        panel.style.transition = '';
        settle();
      }, 230);
    });
  });

  /* ======================================================================
     4. SCROLL REVEALS — JS hides each element itself and reveals it on entry;
        groups marked [data-stagger] come in ~80ms apart. Fallback timeouts
        guarantee nothing can stay hidden if an intersection entry is missed.
     ====================================================================== */
  var reveals = all('.vg-reveal');
  if (!reduceMotion && 'IntersectionObserver' in window && reveals.length) {
    var pending = reveals.slice();

    all('[data-stagger]').forEach(function (group) {
      all('.vg-reveal', group).forEach(function (el, index) {
        el.style.transitionDelay = index * 80 + 'ms';
      });
    });

    function showElement(el) {
      if (!el.classList.contains('vg-reveal-hidden')) { return; }
      el.classList.add('vg-reveal-visible');
      window.setTimeout(function () {
        el.classList.remove('vg-reveal-hidden', 'vg-reveal-visible', 'vg-reveal-anim');
        el.style.transitionDelay = '';
      }, 900);
      var at = pending.indexOf(el);
      if (at > -1) { pending.splice(at, 1); }
    }

    function revealNow() {
      var vh = window.innerHeight;
      pending.slice().forEach(function (el) {
        var box = el.getBoundingClientRect();
        if (box.top < vh * 0.92 && box.bottom > 0) { showElement(el); }
      });
    }

    reveals.forEach(function (el) {
      el.classList.add('vg-reveal-anim', 'vg-reveal-hidden');
    });

    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) { return; }
        observer.unobserve(entry.target);
        showElement(entry.target);
      });
    }, { threshold: 0.08 });
    reveals.forEach(function (el) { observer.observe(el); });

    setTimeout(revealNow, 600);
    setTimeout(revealNow, 2500);
  }
})();

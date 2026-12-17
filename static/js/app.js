/* PaperLab Vanilla JS Utilities */

function getCookie(name) {
  const value = `; ${document.cookie}`;
  const parts = value.split(`; ${name}=`);
  if (parts.length === 2) return parts.pop().split(';').shift();
  return '';
}

function initSidebar() {
  const openBtn = document.getElementById('mobile-menu-open');
  const closeBtn = document.getElementById('mobile-menu-close');
  const backdrop = document.getElementById('mobile-sidebar-backdrop');
  const drawer = document.getElementById('mobile-sidebar-drawer');
  if (!openBtn || !drawer) return;

  function open() {
    drawer.classList.remove('-translate-x-full');
    if (backdrop) backdrop.classList.remove('hidden');
  }
  function close() {
    drawer.classList.add('-translate-x-full');
    if (backdrop) backdrop.classList.add('hidden');
  }
  openBtn.addEventListener('click', open);
  if (closeBtn) closeBtn.addEventListener('click', close);
  if (backdrop) backdrop.addEventListener('click', close);
}

function initNotificationsPopover() {
  const btn = document.getElementById('notif-toggle-btn');
  const panel = document.getElementById('notif-popover');
  if (!btn || !panel) return;
  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    panel.classList.toggle('hidden');
  });
  document.addEventListener('click', (e) => {
    if (!panel.contains(e.target) && !btn.contains(e.target)) {
      panel.classList.add('hidden');
    }
  });
}

function initCopyButtons() {
  document.querySelectorAll('[data-copy-target], [data-copy-text]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      let text = btn.getAttribute('data-copy-text') || '';
      const targetId = btn.getAttribute('data-copy-target');
      if (targetId) {
        const el = document.getElementById(targetId);
        if (el) {
          text = el.value !== undefined && el.tagName === 'TEXTAREA' ? el.value : el.textContent;
        }
      }
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text.trim());
        const original = btn.innerHTML;
        btn.textContent = 'Copied';
        setTimeout(() => {
          btn.innerHTML = original;
          if (window.lucide) window.lucide.createIcons();
        }, 1400);
      } catch (err) {
        console.error('Copy failed', err);
      }
    });
  });
}

function initCustomDateRangeToggle() {
  document.querySelectorAll('select[data-date-range-select]').forEach((sel) => {
    const targetId = sel.getAttribute('data-date-range-select');
    const container = document.getElementById(targetId);
    if (!container) return;
    const sync = () => {
      if (sel.value === 'custom') {
        container.classList.remove('hidden');
        container.classList.add('flex');
      } else {
        container.classList.add('hidden');
        container.classList.remove('flex');
      }
    };
    sel.addEventListener('change', sync);
    sync();
  });
}

document.addEventListener('DOMContentLoaded', () => {
  if (window.lucide) {
    window.lucide.createIcons();
  }
  initSidebar();
  initNotificationsPopover();
  initCopyButtons();
  initCustomDateRangeToggle();
});

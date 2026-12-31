// Public reset announcements, not the visitor's account usage.
(() => {
  const card = document.getElementById('codex-reset');
  const age = card.querySelector('.cr-age');
  const date = card.querySelector('.cr-date');
  const upcoming = document.getElementById('codex-upcoming');
  const deadline = upcoming.querySelector('time');
  const countdown = upcoming.querySelector('.cr-remaining');
  const localTime = new Intl.DateTimeFormat('zh-CN', {
    month: 'long', day: 'numeric', weekday: 'short',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  });
  const pollInterval = 60000;
  const cacheKey = 'notes.codex-reset.v1';
  const periods = [['年', 31536000], ['个月', 2592000], ['天', 86400], ['小时', 3600], ['分钟', 60]];
  let latest, scheduled, timer, expiry, request;
  let cached = true;

  function elapsed(seconds) {
    if (seconds < 45) return '刚刚';
    const [unit, length] = periods.find(([, length]) => seconds >= length) || ['分钟', 60];
    return Math.max(1, Math.round(seconds / length)) + unit + '前';
  }

  function renderUpcoming() {
    clearTimeout(expiry);
    const remaining = Date.parse(scheduled?.scheduled_for) - Date.now();
    upcoming.hidden = scheduled?.status !== 'scheduled' || !(remaining > 0);
    if (upcoming.hidden) return;

    const url = scheduled.source?.url;
    upcoming.href = /^https:\/\/x\.com\/\w+\/status\/\d+$/.test(url) ? url : card.href;
    deadline.dateTime = scheduled.scheduled_for;
    deadline.textContent = localTime.format(new Date(scheduled.scheduled_for));
    const minutes = Math.ceil(remaining / 60000);
    const hours = Math.floor(minutes / 60);
    const left = (hours ? hours + ' 小时 ' : '') + (minutes % 60 ? minutes % 60 + ' 分钟' : '');
    countdown.textContent = '距最晚时间还有 ' + left.trim() + (cached ? ' · 缓存' : '');

    // Hide at the deadline even between polls, without scheduling a long-running timeout.
    if (remaining <= 2 * pollInterval) {
      expiry = setTimeout(() => { upcoming.hidden = true }, remaining);
    }
  }

  function render() {
    renderUpcoming();
    if (!latest) {
      age.textContent = request ? '同步中' : '查看原站';
      date.textContent = request ? '' : '暂时无法同步';
      return;
    }
    const when = new Date(latest.announced_at);
    const seconds = (Date.now() - when.getTime()) / 1000;
    age.textContent = elapsed(seconds);
    date.dateTime = latest.announced_at;
    const day = (when.getMonth() + 1) + '月' + when.getDate() + '日';
    const clock = when.getHours() + ':' + String(when.getMinutes()).padStart(2, '0');
    date.textContent = day + ' ' + clock + (cached ? ' · 缓存' : '');
  }

  function valid(reset) {
    return typeof reset?.id === 'string' && reset.id.length > 0 &&
      Number.isFinite(Date.parse(reset.announced_at));
  }

  async function refresh() {
    if (request || document.hidden) return;
    request = new AbortController();
    const pending = request;
    const timeout = setTimeout(() => pending.abort(), 10000);
    render();
    try {
      const response = await fetch('https://codex-resets.com/api/v1/status', {
        cache: 'no-store', credentials: 'omit', referrerPolicy: 'no-referrer', signal: pending.signal
      });
      if (!response.ok) throw new Error('Status unavailable');
      const data = (await response.json()).data;
      const reset = data?.latest_reset;
      if (request !== pending) return;
      if (!valid(reset)) throw new Error('Missing reset');
      if (latest && Date.parse(reset.announced_at) < Date.parse(latest.announced_at)) {
        cached = true;
        return;
      }
      scheduled = data.scheduled_reset;
      latest = { id: reset.id, announced_at: reset.announced_at };
      cached = false;
      try { localStorage.setItem(cacheKey, JSON.stringify(latest)) } catch {}
    } catch {
      if (request === pending) cached = true;
    } finally {
      clearTimeout(timeout);
      if (request === pending) {
        request = null;
        render();
      }
    }
  }

  function pause() {
    clearInterval(timer);
    clearTimeout(expiry);
    timer = null;
    request?.abort();
    request = null;
  }
  function resume() {
    if (document.hidden || timer) return;
    refresh();
    timer = setInterval(refresh, pollInterval);
  }
  try {
    const previous = JSON.parse(localStorage.getItem(cacheKey));
    if (valid(previous)) latest = previous;
  } catch {}
  document.addEventListener('visibilitychange', () => document.hidden ? pause() : resume());
  window.addEventListener('pagehide', pause);
  window.addEventListener('pageshow', resume);
  window.addEventListener('online', refresh);
  resume();
})();
